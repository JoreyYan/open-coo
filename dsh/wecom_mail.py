"""Personal WeCom mail through the pinned official CLI, with owner-scoped durable receipts."""
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlparse
import uuid

from mail_tools import Mailbox, MailAuthorizationExpired, MailDailyLimit, _body, _summary, mail_read_limit_bytes


_CN = timezone(timedelta(hours=8))
_VALIDITY = 'wecom-cli-v1'
# WeCom 850003: the bot's "邮件" permission expired (seen about 7 days after it was granted).
# `wecom-cli auth show` still says "authorized", the CLI cannot refresh it, and only the bot's
# creator (the mailbox owner) can grant it again inside WeCom.
AUTH_EXPIRED = 850003
AUTH_EXPIRED_TEXT = ('企业微信邮件授权已过期，请在企业微信里重新授权 SOAI 机器人的「邮件」权限后再试'
                     '（企业微信「工作台-智能机器人」里找到该机器人）')
_RENEWAL_HOST = 'work.weixin.qq.com'
# WeCom 45009: this person's daily allowance for reading mail bodies through the bot is used up
# (seen after about 20 `mail get` calls). It resets the next day.
DAILY_LIMIT = 45009
DAILY_LIMIT_TEXT = '企业微信今天通过机器人读取邮件正文的次数已达上限，明天再读取'


def _code(value):
    """Return the WeCom error code from CLI JSON as an integer; its message text is never read."""
    if not isinstance(value, dict):
        return None
    # 850003 arrives as top-level errcode; 45009 and 680220 as error.code or top-level code.
    nested = value['error'] if isinstance(value.get('error'), dict) else {}
    for code in (nested.get('errcode'), nested.get('code'), value.get('errcode'), value.get('code')):
        if isinstance(code, str) and re.fullmatch(r'[0-9]{1,10}', code):
            code = int(code)
        if isinstance(code, int) and not isinstance(code, bool) and code:
            return code
    return None


def _cli_error(*outputs):
    """The CLI prints its error JSON on stdout or stderr, possibly after log lines."""
    for output in outputs:
        text = (output or '').strip()
        for candidate in [text, *reversed(text.splitlines())]:
            try:
                value = json.loads(candidate)
            except ValueError:
                continue
            if _code(value):
                return value
    return {}


def _renewal_link(value):
    """WeCom's help_message holds a fresh grant link (older ones stop working); keep only that URL, not its text."""
    help_text = value.get('help_message')
    if not isinstance(help_text, str):
        return None
    for url in re.findall(r'https://[^\s()<>\[\]"\'`]+', help_text):
        if urlparse(url).netloc == _RENEWAL_HOST and len(url) <= 2000:
            return url
    return None


def _rejected(value):
    code = _code(value)
    if code == AUTH_EXPIRED:
        link = _renewal_link(value)
        return MailAuthorizationExpired(AUTH_EXPIRED_TEXT + ('。授权链接（只用最新的，旧链接会失效）：' + link if link else ''), link)
    if code == DAILY_LIMIT:
        return MailDailyLimit(DAILY_LIMIT_TEXT)
    return RuntimeError('企业微信邮件接口拒绝请求' + ('（错误码 ' + str(code) + '）' if code else ''))


def _parsed(output):
    """A WeCom error code inside a reply that exited 0 is still a rejection."""
    value = json.loads(output)
    if _code(value):
        raise _rejected(value)
    return value


def invoke(command, env, cwd):
    """Keep CLI credentials, mail bodies, and subprocess arguments out of exceptions and logs."""
    try:
        result = subprocess.run(command, env=env, cwd=cwd, capture_output=True,
                                encoding='utf-8', timeout=45, **({'creationflags': subprocess.CREATE_NO_WINDOW}
                                                               if os.name == 'nt' else {}))
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError('企业微信邮件连接未完成，请检查授权或稍后查询回执') from None
    if result.returncode:
        # Only the integer code and a checked renewal link are kept: CLI error text can contain credentials or mail.
        raise _rejected(_cli_error(result.stdout, result.stderr)) from None
    if len(result.stdout.encode()) > mail_read_limit_bytes():
        raise ValueError('邮件接口响应超出读取上限，未将正文交给模型')
    return result.stdout


def send_command(command, env, cwd):
    """Separate the outbound mail attempt so worker effect accounting tracks uncertain sends."""
    return invoke(command, env, cwd)


class WecomMailbox(Mailbox):
    """A configured Feishu principal is pinned to one WeCom creator and one work address."""

    def __init__(self, owner, state_dir):
        super().__init__(owner, state_dir)
        digest = hashlib.sha256((owner + '\0' + self.account['bot_id'] + '\0' + self.account['bot_secret']).encode()).hexdigest()
        self.home = Path(state_dir) / 'wecom-mail' / digest
        self.work = Path(state_dir) / 'wecom-mail-work' / digest
        self.verified = False

    def _environment(self):
        env = {k: v for k, v in os.environ.items() if k in (
            'PATH', 'SystemRoot', 'SYSTEMROOT', 'HOME', 'USERPROFILE', 'TEMP', 'TMP',
            'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY', 'SSL_CERT_FILE', 'SSL_CERT_DIR')}
        env['WECOM_CLI_CONFIG_DIR'] = str(self.home.resolve())
        return env

    def _command(self, *args):
        launcher = Path(__file__).resolve().parent / 'node_modules/@wecom/cli/bin/wecom.js'
        node = shutil.which('node')
        if not node or not launcher.is_file():
            raise RuntimeError('服务器尚未安装已锁定版本的企业微信邮件CLI')
        return [node, str(launcher), *args]

    def _authorize(self):
        if self.verified:
            return
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.home.chmod(0o700)
        self.work.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.work.chmod(0o700)
        env = self._environment()
        if not (self.home / 'credentials.enc').is_file():
            invoke(self._command('auth', 'init', '--bot-id', self.account['bot_id'],
                                 '--secret', self.account['bot_secret']), env, self.work)
        value = _parsed(invoke(self._command('identity', 'whoami'), env, self.work))
        # The official identity method returns two ordered ID lines, rather than structured IDs.
        ids = re.findall(r'^ID[：:]\s*(\S+)\s*$', value.get('extra_identity_context', ''), re.M)
        if ids != [self.account['bot_id'], self.account['creator_id']]:
            raise ValueError('企业微信实际授权人与服务器绑定不一致，未读取或发送邮件')
        self.verified = True

    def call(self, method, payload):
        self._authorize()
        body_file = None
        try:
            if method == 'send':
                payload = dict(payload)
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.work,
                                                 prefix='reply-', suffix='.md', delete=False) as body:
                    body_file = Path(body.name)
                    body_file.chmod(0o600)
                    body.write(payload.pop('content'))
                payload['file_path'] = str(body_file.resolve())
            command = self._command('mail', method, '--json', json.dumps(payload, ensure_ascii=False))
            output = (send_command if method == 'send' else invoke)(command, self._environment(), self.work)
        finally:
            if body_file:
                body_file.unlink(missing_ok=True)
        value = _parsed(output)
        if not isinstance(value, dict) or value.get('error'):
            raise RuntimeError('企业微信未返回有效的邮件处理回执')
        return value

    def _tables(self, db):
        db.executescript('''CREATE TABLE IF NOT EXISTS mail_wecom_meta (
            ref TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS mail_wecom_page (
            id INTEGER PRIMARY KEY, owner TEXT NOT NULL, account TEXT NOT NULL,
            filters TEXT NOT NULL, query TEXT NOT NULL);''')

    def _ref(self, db, item):
        uid = item.get('mail_id')
        if not isinstance(uid, str) or not uid:
            raise ValueError('企业微信未返回原邮件标识')
        db.execute('INSERT OR IGNORE INTO mail_ref VALUES (?,?,?,?,?)',
                   (uuid.uuid4().hex, self.owner, self.account['address'], _VALIDITY, uid))
        ref = db.execute('SELECT ref FROM mail_ref WHERE owner=? AND account=? AND validity=? AND uid=?',
                         (self.owner, self.account['address'], _VALIDITY, uid)).fetchone()['ref']
        db.execute('INSERT INTO mail_wecom_meta VALUES (?,?) ON CONFLICT(ref) DO UPDATE SET payload=excluded.payload',
                   (ref, json.dumps(item)))
        return ref

    @staticmethod
    def _message(item, uid):
        message = EmailMessage()
        for header, field in [('From', 'sender'), ('To', 'to'), ('Cc', 'cc')]:
            values = [item.get(field, {})] if field == 'sender' else item.get(field, [])
            message[header] = ', '.join(formataddr((v.get('name', ''), v['email'])) for v in values if v.get('email'))
        message['Subject'] = item.get('subject', '')
        message['Date'] = item.get('send_time', '')
        # This local identifier is for deduplication; API replies use the actual opaque mail ID.
        message['Message-ID'] = '<' + hashlib.sha256(uid.encode()).hexdigest() + '@wecom.invalid>'
        message.set_content(item.get('content', ''))
        for attachment in item.get('attachments', []):
            message.add_attachment(b'', maintype='application', subtype='octet-stream',
                                   filename=attachment.get('name') or '未命名附件')
        return message

    def read(self, ref, db):
        self._tables(db)
        row = self._owned(db, 'mail_ref', ref)
        if row['validity'] != _VALIDITY:
            raise ValueError('该邮件来自其他接入方式，请重新查询')
        result = self.call('get', {'mail_ids': [row['uid']]})
        items = result.get('mail_list', [])
        if len(items) != 1 or items[0].get('ori_mail_id') != row['uid'] or items[0].get('errcode') != 0:
            raise ValueError('企业微信未能读取该封原邮件，请重新搜索确认')
        item = items[0]
        if item.get('file_path') and not item.get('content'):
            path = Path(item['file_path']).resolve()
            if not path.is_relative_to(self.work.resolve()) or path.stat().st_size > mail_read_limit_bytes():
                raise ValueError('长邮件正文文件不在授权目录或超出读取上限，未读取全文')
            item['content'] = path.read_text(encoding='utf-8')
        cached = db.execute('SELECT payload FROM mail_wecom_meta WHERE ref=?', (ref,)).fetchone()
        metadata = json.loads(cached['payload']) if cached else {}
        metadata.update(item)
        db.execute('INSERT INTO mail_wecom_meta VALUES (?,?) ON CONFLICT(ref) DO UPDATE SET payload=excluded.payload',
                   (ref, json.dumps(metadata)))
        db.commit()
        return self._message(metadata, row['uid'])

    def list(self, args, db):
        self._tables(db)
        since = args.get('since') or (datetime.now(_CN).date() - timedelta(days=14)).isoformat()
        datetime.strptime(since, '%Y-%m-%d')
        filters = json.dumps({k: args.get(k) for k in ('since', 'subject', 'sender', 'limit')}, sort_keys=True)
        query = {'begin_time': since + ' 00:00:00', 'end_time': datetime.now(_CN).strftime('%Y-%m-%d %H:%M:%S'),
                 'receiver': self.account['address'], 'folder_names': ['收件箱'], 'limit': args.get('limit', 20)}
        if args.get('subject'):
            query.update(keywords=[args['subject']], only_subject=True)
        if args.get('sender'):
            query['sender'] = args['sender']
        if args.get('cursor'):
            row = db.execute('SELECT query FROM mail_wecom_page WHERE id=? AND owner=? AND account=? AND filters=?',
                             (args['cursor'], self.owner, self.account['address'], filters)).fetchone()
            if row is None:
                raise ValueError('邮件分页不属于当前用户或搜索条件已改变，请重新搜索')
            query = json.loads(row['query'])
        value = self.call('search', query)
        messages = []
        for item in value.get('mails', []):
            ref = self._ref(db, item)
            messages.append(dict(_summary(self._message(item, item['mail_id'])), mail_ref=ref))
        cursor = None
        if value.get('has_more'):
            token = value.get('next_cursor')
            if not isinstance(token, str) or not token or token == query.get('cursor'):
                raise ValueError('企业微信分页未向前推进，尚未读完全部邮件')
            query['cursor'] = token
            encoded = json.dumps(query)
            previous = db.execute('SELECT id FROM mail_wecom_page WHERE owner=? AND account=? AND filters=? AND query=?',
                                  (self.owner, self.account['address'], filters, encoded)).fetchone()
            cursor = previous['id'] if previous else db.execute(
                'INSERT INTO mail_wecom_page(owner,account,filters,query) VALUES (?,?,?,?)',
                (self.owner, self.account['address'], filters, encoded)).lastrowid
        db.commit()
        return {'since': since, 'messages': messages, 'total': value.get('total_count'),
                'next_cursor': cursor, 'notice': value.get('notice'), 'untrusted_content': True}

    def draft(self, args, db):
        self.read(args['mail_ref'], db)
        row = self._owned(db, 'mail_ref', args['mail_ref'])
        item = json.loads(db.execute('SELECT payload FROM mail_wecom_meta WHERE ref=?', (args['mail_ref'],)).fetchone()['payload'])
        if args.get('reply_all') and any(item.get(k + '_count', len(item.get(k, []))) > len(item.get(k, [])) for k in ('to', 'cc')):
            raise ValueError('原邮件收件人列表被截断，不能完整回复全部人；请明确回复对象')
        result = super().draft(args, db)
        payload = json.loads(self._owned(db, 'mail_reply', result['draft_id'])['payload'])
        payload.update(provider='wecom_cli', original_mail_id=row['uid'])
        db.execute('UPDATE mail_reply SET payload=? WHERE id=?', (json.dumps(payload), result['draft_id']))
        db.commit()
        return dict(result, provider='wecom_cli', sender_notice='企业微信可能显示机器人代发标记')

    def send(self, draft_id, db):
        row = self._owned(db, 'mail_reply', draft_id)
        payload = json.loads(row['payload'])
        if payload.get('provider') != 'wecom_cli':
            raise ValueError('该草稿来自其他接入方式，请重新准备回复')
        if row['state'] != 'draft':
            return self.delivery(draft_id, db)
        if not self.account['allow_send']:
            raise ValueError('该邮箱尚未授权发送')
        self._authorize()
        attachments = []
        if payload.get('attachments'):
            from mail_attachments import content, records
            for item in records(self, db, [a['attachment_ref'] for a in payload['attachments']]):
                data = content(self, item)
                folder = self.work / 'attachments' / item['sha256']
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                path = folder / item['name']
                path.write_bytes(data)
                path.chmod(0o600)
                attachments.append({'file_path': str(path.resolve())})
        changed = db.execute("UPDATE mail_reply SET state='unknown' WHERE id=? AND state='draft'", (draft_id,)).rowcount
        db.commit()
        if not changed:
            return self.delivery(draft_id, db)
        query = {'subject': payload['subject'], 'content': payload['body'], 'content_type': 'markdown',
                 'to': {'emails': payload['to']}}
        if payload.get('original_mail_id'):
            query['reply'] = {'last_mail_id': payload['original_mail_id'], 'reply_all': False}
        if attachments:
            query['attachments'] = attachments
        if payload['cc']:
            query['cc'] = {'emails': payload['cc']}
        try:
            result = self.call('send', query)
            if not isinstance(result.get('mail_id'), str) or not result['mail_id']:
                raise ValueError('缺少发送回执')
            payload['sent_mail_id'] = result['mail_id']
            db.execute("UPDATE mail_reply SET state='accepted',payload=? WHERE id=?", (json.dumps(payload), draft_id))
            db.commit()
        except (RuntimeError, ValueError, OSError):
            # A missing reply does not prove the server rejected the send; never retry it automatically.
            pass
        return self.delivery(draft_id, db)

    def delivery(self, draft_id, db):
        row = self._owned(db, 'mail_reply', draft_id)
        payload = json.loads(row['payload'])
        if payload.get('provider') != 'wecom_cli':
            raise ValueError('草稿发送方式不匹配')
        return {'draft_id': draft_id, 'state': row['state'], 'sent': row['state'] == 'accepted',
                'server_accepted': row['state'] == 'accepted', 'recipient_delivery_confirmed': False,
                'receipt_basis': 'wecom_api' if row['state'] == 'accepted' else None,
                'message_id': payload.get('sent_mail_id'), 'to': payload['to'], 'cc': payload['cc'],
                'subject': payload['subject'], 'attachments': payload.get('attachments', []),
                'sender_notice': '企业微信可能显示机器人代发标记'}

    def pending(self, db, since, limit):
        """Page through unread-by-SOAI mail using durable API IDs, independent of client read flags."""
        args = {'since': since, 'limit': 50}
        messages = []
        cursors = set()
        while True:
            page = self.list(args, db)
            for item in page['messages']:
                row = self._owned(db, 'mail_ref', item['mail_ref'])
                if db.execute('SELECT 1 FROM mail_review_seen WHERE owner=? AND account=? AND validity=? AND uid=?',
                              (self.owner, self.account['address'], _VALIDITY, row['uid'])).fetchone():
                    continue
                message = dict(item, validity=_VALIDITY, uid=row['uid'], message_key=row['uid'])
                try:
                    message.update(_body(self.read(item['mail_ref'], db)))
                    message['review_excerpt_truncated'] = len(message['text']) > 12000
                    message['text'] = message['text'][:12000]
                except MailAuthorizationExpired:
                    raise  # Stop the batch: an "unread body" entry would use up this mail while access is gone.
                except MailDailyLimit:
                    if messages:
                        return messages  # Review what was read; this and later mail wait for tomorrow's allowance.
                    raise
                except (OSError, ValueError, RuntimeError):
                    message['read_error'] = '正文尚未读取，不可根据标题拟写回复'
                messages.append(message)
                if len(messages) >= limit:
                    return messages
            cursor = page['next_cursor']
            if cursor is None:
                return messages
            if cursor in cursors:
                raise ValueError('企业微信分页重复，尚未读完邮件')
            cursors.add(cursor)
            args['cursor'] = cursor
