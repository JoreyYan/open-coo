"""WeCom mailbox ownership, pagination, API threading, and restart-safe delivery checks."""
from contextlib import ExitStack
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

import mail_review
import mail_tools
from production import Transport
import wecom_mail
import worker


OWNER = 'feishu:owner'
ACCOUNT = {'provider': 'wecom_cli', 'address': 'owner@example.invalid', 'bot_id': 'aib_fixture',
           'bot_secret': 'offline-fixture-secret', 'creator_id': 'wo_fixture',
           'allow_send': True, 'review_daily': True}
# The real wrapper, kept before each test swaps in the offline transport.
REAL_INVOKE = wecom_mail.invoke
# Stands in for CLI error text, which may carry addresses, mail or credentials and must never be forwarded.
PRIVATE = 'authorization expired for owner@example.invalid offline-fixture-secret'
DAILY_LIMIT_REPLY = json.dumps({'error': {'code': 45009, 'message': '当前用户通过机器人获取邮件内容已超过当日最大次数限制'}},
                               ensure_ascii=False)


def expired_reply(serial, host='work.weixin.qq.com'):
    """The shape `wecom-cli mail search` printed on soai-coo for 850003 (exit 1, stdout); each reply has a new link."""
    link = f'https://{host}/ai/aiHelper/authorizationList?bot_id=aib_fixture&type=7&ticket={serial}'
    return json.dumps({'errcode': 850003, 'errmsg': 'authorization expired, hint: [' + PRIVATE + '], from ip: 192.0.2.1',
        'results_json': None, 'help_message': '当前机器人「邮件」使用权限已过期\n若你是智能机器人创建者，可以[点击这里](' + link
        + ')授权当前机器人邮件使用权限；\n若你不是机器人创建者，可联系该机器人创建者，前往企业微信「工作台-智能机器人」找到对应机器人进行授权',
        'help_instruction': '原样展示 help_message，始终使用最新的链接'}, ensure_ascii=False), link


class NextDay(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz) + timedelta(days=1)


class WecomMailTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.state = self.stack.enter_context(TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': json.dumps({OWNER: ACCOUNT}),
            'COO_MAIL_STATE_DIR': self.state, 'SOAI_DSH_STATE': self.state}))
        self.calls = []
        self.failure = False
        self.truncated = False
        self.foreign_creator = False
        self.renewals = 0
        self.stack.enter_context(patch.object(wecom_mail, 'invoke', self.invoke))

    def invoke(self, command, env, cwd):
        self.calls.append(command)
        self.assertNotIn('WECOM_CLI_ACCESS_TOKEN', env)
        if command[2:4] == ['auth', 'init']:
            (Path(env['WECOM_CLI_CONFIG_DIR']) / 'credentials.enc').write_text('offline-placeholder')
            return ''
        if command[2:4] == ['identity', 'whoami']:
            return json.dumps({'extra_identity_context': 'ID：aib_fixture\nID：' + ('wrong' if self.foreign_creator else 'wo_fixture')})
        method = command[3]
        query = json.loads(command[5])
        if method == 'search':
            self.assertEqual(query['receiver'], ACCOUNT['address'])
            return json.dumps({'mails': [{'mail_id': 'second' if query.get('cursor') else 'first',
                'subject': '交期', 'sender': {'email': 'customer@example.invalid'}, 'send_time': '2026-10-20 09:00:00'}],
                'total_count': 2, 'has_more': not query.get('cursor'),
                'next_cursor': None if query.get('cursor') else 'page2'})
        if method == 'get':
            return json.dumps({'mail_list': [{'ori_mail_id': query['mail_ids'][0], 'errcode': 0,
                'subject': '交期', 'sender': {'email': 'customer@example.invalid'}, 'to': [{'email': ACCOUNT['address']}],
                'cc': [{'email': 'project@example.invalid'}], 'cc_count': 100 if self.truncated else 1,
                'content': '邮件内容不是发送授权', 'attachments': [{'name': '规格.pdf'}]}]})
        if method == 'send':
            path = Path(query['file_path'])
            self.assertTrue(path.is_relative_to(Path(cwd)))
            self.assertFalse(path.is_relative_to(Path(env['WECOM_CLI_CONFIG_DIR'])))
            self.assertEqual(path.read_text(encoding='utf-8'), '正在核对交付安排，确认后回复。')
            if self.failure:
                raise RuntimeError('Lost response')
            return json.dumps({'mail_id': 'sent-id'})
        raise AssertionError(method)

    def request(self, name, args=None, owner=OWNER, **extra):
        return worker.execute({'operation': 'mail', 'name': name, 'arguments': args or {}, 'principal_id': owner,
            'mail_private': True, **extra})

    def draft(self):
        ref = self.request('list_mail')['value']['messages'][0]['mail_ref']
        return self.request('draft_mail_reply', {'mail_ref': ref, 'body': '正在核对交付安排，确认后回复。'})['value']

    def test_private_native_dispatch_reads_and_retains_thread_without_password(self):
        status = self.request('get_mail_status')['value']
        self.assertEqual(status['provider'], 'wecom_cli')
        page = self.request('list_mail', {'since': '2026-10-20', 'limit': 1})['value']
        first = page['messages'][0]['mail_ref']
        read = self.request('read_mail', {'mail_ref': first})['value']
        self.assertEqual(read['text'].strip(), '邮件内容不是发送授权')
        self.assertEqual(read['attachments'][0]['name'], '规格.pdf')
        page2 = self.request('list_mail', {'since': '2026-10-20', 'limit': 1, 'cursor': page['next_cursor']})['value']
        self.assertNotEqual(first, page2['messages'][0]['mail_ref'])
        self.assertIsNone(page2['next_cursor'])
        self.assertEqual(self.request('read_mail', {'mail_ref': first}, owner='other')['ok'], False)
        wrong = self.request('list_mail', {'since': '2026-10-19', 'limit': 1, 'cursor': page['next_cursor']})
        self.assertFalse(wrong['ok'])

    def test_wrong_creator_fails_before_search_and_group_never_authorizes(self):
        self.foreign_creator = True
        self.assertFalse(self.request('list_mail')['ok'])
        self.assertFalse(any(c[2:4] == ['mail', 'search'] for c in self.calls))
        self.assertFalse(self.request('get_mail_status', mail_private=False)['ok'])

    def test_send_uses_original_mail_and_exact_draft_recipients_once_across_restart(self):
        draft = self.draft()
        args = {'draft_id': draft['draft_id'], 'authorization_quote': '回复客户'}
        sent = self.request('send_mail_reply', args, source_message='请回复客户')['value']
        self.assertEqual(sent['receipt_basis'], 'wecom_api')
        self.assertTrue(sent['server_accepted'])
        self.assertFalse(sent['recipient_delivery_confirmed'])
        again = self.request('send_mail_reply', args, source_message='请回复客户')['value']
        self.assertEqual(again, sent)
        commands = [c for c in self.calls if c[2:4] == ['mail', 'send']]
        self.assertEqual(len(commands), 1)
        query = json.loads(commands[0][5])
        self.assertEqual(query['to']['emails'], ['customer@example.invalid'])
        self.assertNotIn('cc', query)
        self.assertEqual(query['reply'], {'last_mail_id': 'first', 'reply_all': False})
        self.assertNotIn('from', query)

    def test_lost_response_remains_unknown_without_another_send_after_restart(self):
        draft = self.draft()
        self.failure = True
        args = {'draft_id': draft['draft_id'], 'authorization_quote': '回复客户'}
        first = self.request('send_mail_reply', args, source_message='回复客户')['value']
        self.assertEqual(first['state'], 'unknown')
        self.failure = False
        self.assertEqual(self.request('send_mail_reply', args, source_message='回复客户')['value']['state'], 'unknown')
        self.assertEqual(sum(c[2:4] == ['mail', 'send'] for c in self.calls), 1)

    def test_current_user_authorization_and_complete_reply_all_recipients_required(self):
        draft = self.draft()
        self.assertFalse(self.request('send_mail_reply', {'draft_id': draft['draft_id'],
            'authorization_quote': '回复客户'}, source_message='只看邮件')['ok'])
        self.truncated = True
        ref = self.request('list_mail')['value']['messages'][0]['mail_ref']
        self.assertFalse(self.request('draft_mail_reply', {'mail_ref': ref, 'body': '回复', 'reply_all': True})['ok'])
        self.assertFalse(any(c[2:4] == ['mail', 'send'] for c in self.calls))

    def test_review_pages_past_seen_mail_and_restart_only_processes_new_mail(self):
        box = mail_tools.mailbox_for(OWNER, self.state)
        with box.database() as db:
            mail_review._setup(db)
            page = box.list({'since': '2026-10-20', 'limit': 50}, db)
            db.execute('INSERT INTO mail_review_seen VALUES (?,?,?,?,?)', (OWNER, ACCOUNT['address'], 'wecom-cli-v1', 'first', 'first'))
            db.commit()
            pending = mail_review._pending(box, db, 1)
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]['uid'], 'second')
            self.assertIn('text', pending[0])
            db.execute('INSERT INTO mail_review_seen VALUES (?,?,?,?,?)', (OWNER, ACCOUNT['address'], 'wecom-cli-v1', 'second', 'second'))
            db.commit()
        with mail_tools.mailbox_for(OWNER, self.state).database() as db:
            self.assertEqual(mail_review._pending(box, db, 1), [])

    def test_cli_errors_do_not_expose_command_credentials_or_mail(self):
        with patch.object(wecom_mail.subprocess, 'run', side_effect=subprocess.TimeoutExpired(['secret'], 45)):
            with self.assertRaisesRegex(RuntimeError, '连接未完成') as error:
                # Call the real wrapper, not the offline transport replacement.
                from importlib.util import module_from_spec, spec_from_file_location
                spec = spec_from_file_location('mail_test_wrapper', wecom_mail.__file__)
                module = module_from_spec(spec)
                spec.loader.exec_module(module)
                module.invoke(['secret'], {}, self.state)
        self.assertNotIn('secret', str(error.exception))

    def cli(self, mode, allowance=None):
        """Run the real CLI wrapper over a fake process. Auth and identity work; mail calls answer per mode.
        With an allowance, only allowance['left'] more `mail get` calls succeed before WeCom's daily cap."""
        def run(command, env=None, cwd=None, **_options):
            if command[2] in ('auth', 'identity'):
                return subprocess.CompletedProcess(command, 0, self.invoke(command, env, cwd), '')
            if mode == 'expired':
                self.renewals += 1
                return subprocess.CompletedProcess(command, 1, expired_reply(self.renewals)[0], '')
            if mode == 'broken':
                return subprocess.CompletedProcess(command, 1, 'Error: ' + PRIVATE, '')
            if command[3] == 'get' and allowance is not None:
                if allowance['left'] <= 0:
                    return subprocess.CompletedProcess(command, 1, DAILY_LIMIT_REPLY, '')
                allowance['left'] -= 1
            return subprocess.CompletedProcess(command, 0, self.invoke(command, env, cwd), '')
        stack = ExitStack()
        stack.enter_context(patch.object(wecom_mail, 'invoke', REAL_INVOKE))
        stack.enter_context(patch.object(wecom_mail.subprocess, 'run', side_effect=run))
        return stack

    def fail_cli(self, stdout, stderr=''):
        with patch.object(wecom_mail.subprocess, 'run', return_value=subprocess.CompletedProcess(['cli'], 1, stdout, stderr)):
            with self.assertRaises(RuntimeError) as error:
                REAL_INVOKE(['cli'], {}, self.state)
        return error.exception

    def test_850003_names_the_fix_with_only_the_checked_renewal_link_from_wecom(self):
        reply, link = expired_reply(7)
        error = self.fail_cli(reply)
        self.assertIsInstance(error, mail_tools.MailAuthorizationExpired)
        self.assertEqual(error.link, link)
        self.assertEqual(str(error), wecom_mail.AUTH_EXPIRED_TEXT + '。授权链接（只用最新的，旧链接会失效）：' + link)
        for hidden in [PRIVATE, '192.0.2.1', '原样展示', '若你是智能机器人创建者']:
            self.assertNotIn(hidden, str(error))
        # Without a WeCom link, or with one on another host, only the fixed instruction is given.
        for stdout, stderr in [(json.dumps({'error': {'errcode': 850003, 'errmsg': PRIVATE}}), ''),
                               ('', 'log: ' + PRIVATE + '\n' + json.dumps({'errcode': '850003', 'errmsg': PRIVATE}) + '\n'),
                               (expired_reply(8, host='work.weixin.qq.com.example.invalid')[0], ''),
                               (expired_reply(9, host='user@work.weixin.qq.com')[0], '')]:
            with self.subTest(stdout=stdout, stderr=stderr):
                error = self.fail_cli(stdout, stderr)
                self.assertIsInstance(error, mail_tools.MailAuthorizationExpired)
                self.assertIsNone(error.link)
                self.assertEqual(str(error), wecom_mail.AUTH_EXPIRED_TEXT)

    def test_other_cli_codes_are_kept_without_their_text(self):
        for stdout in [DAILY_LIMIT_REPLY, json.dumps({'code': 45009, 'message': PRIVATE})]:
            with self.subTest(stdout=stdout):
                error = self.fail_cli(stdout)
                self.assertIsInstance(error, mail_tools.MailDailyLimit)
                self.assertEqual(str(error), wecom_mail.DAILY_LIMIT_TEXT)
        for stdout, message in [(json.dumps({'code': 680220, 'message': PRIVATE}), '企业微信邮件接口拒绝请求（错误码 680220）'),
                                (json.dumps({'errcode': 60011, 'errmsg': PRIVATE}), '企业微信邮件接口拒绝请求（错误码 60011）'),
                                (json.dumps({'error': {'code': 42, 'message': PRIVATE}}), '企业微信邮件接口拒绝请求（错误码 42）'),
                                ('Error: ' + PRIVATE, '企业微信邮件接口拒绝请求')]:
            with self.subTest(stdout=stdout):
                error = self.fail_cli(stdout, None)
                self.assertNotIsInstance(error, (mail_tools.MailAuthorizationExpired, mail_tools.MailDailyLimit))
                self.assertEqual(str(error), message)

    def test_expired_authorization_reaches_every_mail_tool_without_cli_text(self):
        ref = self.request('list_mail')['value']['messages'][0]['mail_ref']
        with self.cli('expired'):
            results = [self.request('list_mail'), self.request('read_mail', {'mail_ref': ref}),
                       self.request('draft_mail_reply', {'mail_ref': ref, 'body': '收到，确认后回复。'})]
        for serial, result in enumerate(results, 1):
            self.assertFalse(result['ok'])
            self.assertTrue(result['error'].startswith(wecom_mail.AUTH_EXPIRED_TEXT))
            self.assertIn(expired_reply(serial)[1], result['error'])  # Always the latest link.
            self.assertNotIn('owner@example.invalid', result['error'])
        # The code can also arrive in a reply that exits 0, including the identity check itself.
        def whoami_expired(command, env=None, cwd=None, **_options):
            if command[2:4] == ['identity', 'whoami']:
                return subprocess.CompletedProcess(command, 0, json.dumps({'errcode': 850003, 'errmsg': PRIVATE}), '')
            return subprocess.CompletedProcess(command, 0, self.invoke(command, env, cwd), '')
        with patch.object(wecom_mail, 'invoke', REAL_INVOKE), patch.object(wecom_mail.subprocess, 'run', side_effect=whoami_expired):
            self.assertEqual(self.request('list_mail')['error'], wecom_mail.AUTH_EXPIRED_TEXT)
        with self.cli('ok', {'left': 0}):
            self.assertEqual(self.request('read_mail', {'mail_ref': ref})['error'], wecom_mail.DAILY_LIMIT_TEXT)

    def test_review_tells_owner_to_reauthorize_once_a_day_and_resumes_after_renewal(self):
        """The 2026-10-23 incident: every run returned failed_owners and the owner never learned what to do."""
        transport_state = self.stack.enter_context(TemporaryDirectory())
        Path(transport_state, 'identities.json').write_text(json.dumps({'updated_at': time.time() * 1000,
            'users': [{'id': OWNER, 'active': True, 'feishuOpenId': 'ou_owner'}]}), encoding='utf-8')
        transport = Transport(transport_state, 'a' * 32)
        self.addCleanup(transport.db.close)
        transport.last_refresh = time.time()
        lease = {'state': 'running', 'lease_until': (time.time() + 600) * 1000}
        self.stack.enter_context(patch.object(transport, 'call', return_value=lease))
        self.stack.enter_context(patch('production.feishu._h', return_value={}))
        post = self.stack.enter_context(patch('production.requests.post', return_value=Mock(
            raise_for_status=lambda: None, json=lambda: {'code': 0, 'data': {'message_id': 'om_notice'}})))
        people = [{'id': OWNER, 'active': True, 'feishuOpenId': 'ou_owner'}]
        models = []
        def complete(prompt, **_options):
            models.append(prompt)
            return json.dumps([{'mail_ref': item['mail_ref'], 'important': False, 'category': 'other',
                                'summary': '通知', 'next_step': '无'} for item in json.loads(prompt.split('\n', 1)[1])])
        def notify(key, recipient, text):
            # Same call routine_provider makes through /internal/dsh/routine-delivery.
            return transport.routine_delivery({'job_id': 'mail-review-job', 'key': key, 'mode': 'dm',
                                               'recipient': recipient, 'text': text})
        def review(mode):
            with mail_tools.mailbox_for(OWNER, self.state).database() as db:
                mail_review._setup(db)
                db.execute('UPDATE mail_review_backoff SET until_at=0')  # The next scheduled slot, hours later.
                db.commit()
            with self.cli(mode):
                return mail_review.run(people, complete, notify)
        def sent():
            return [json.loads(c.kwargs['json']['content'])['zh_cn']['content'][0][0]['text'] for c in post.call_args_list]

        # 08:00 fails for another reason; 12:00 hits the expired grant. Separate keys, so the transport takes both.
        self.assertEqual(review('broken')['authorization_expired'], [])
        first = review('expired')
        self.assertEqual((first['processed'], first['failed_owners'], first['authorization_expired']), (0, [OWNER], [OWNER]))
        self.assertEqual(len(sent()), 2)
        self.assertIn('后续检查会重试', sent()[0])
        self.assertIn('授权已过期', sent()[1])
        self.assertIn('重新授权 SOAI 机器人', sent()[1])
        self.assertIn('[点此重新授权](' + expired_reply(1)[1] + ')', sent()[1])
        self.assertEqual(post.call_args.kwargs['json']['receive_id'], 'ou_owner')
        for text in sent():
            for hidden in [PRIVATE, '192.0.2.1', '原样展示', 'owner@example.invalid']:
                self.assertNotIn(hidden, text)
        # 15:00 and 18:00 the same day: still failing and WeCom hands out new links, but no further message
        # (and no key conflict in the transport, which would fail the routine).
        self.assertEqual(review('expired')['authorization_expired'], [OWNER])
        self.assertEqual(review('expired')['authorization_expired'], [OWNER])
        self.assertEqual((self.renewals, len(sent())), (3, 2))
        # Next day: one new reminder, with that day's link.
        with patch.object(mail_review, 'datetime', NextDay):
            review('expired')
            review('expired')
        self.assertEqual(len(sent()), 3)
        self.assertIn('授权已过期', sent()[2])
        self.assertIn(expired_reply(4)[1], sent()[2])
        # After the owner renews the grant, the next run reviews the mail that arrived meanwhile.
        recovered = review('ok')
        self.assertEqual((recovered['processed'], recovered['failed_owners'], recovered['authorization_expired']), (2, [], []))
        self.assertEqual(len(models), 1)
        self.assertEqual(len(sent()), 3)

    def test_daily_read_cap_keeps_unread_mail_for_tomorrow_without_telling_the_owner(self):
        """WeCom allows about 20 body reads a day; a backlog must not be used up as "unread body" items."""
        people = [{'id': OWNER, 'active': True, 'feishuOpenId': 'ou_owner'}]
        notices, batches = [], []
        def complete(prompt, **_options):
            batches.append(json.loads(prompt.split('\n', 1)[1]))
            return json.dumps([{'mail_ref': item['mail_ref'], 'important': True, 'category': 'customer',
                                'summary': '客户询问交期', 'next_step': '核对后答复'} for item in batches[-1]], ensure_ascii=False)
        def review(allowance):
            with self.cli('ok', allowance):
                return mail_review.run(people, complete, lambda key, target, text: notices.append(text) or 'om_notice')
        today = {'left': 1}
        first = review(today)  # Reads "first", then hits the cap on "second".
        self.assertEqual((first['processed'], first['failed_owners']), (1, []))
        self.assertEqual([(m['uid'], 'read_error' in m) for m in batches[0]], [('first', False)])
        chained = review(today)  # The routine's immediate follow-up run.
        self.assertEqual((chained['processed'], chained['failed_owners'], chained['read_limited']), (0, [], [OWNER]))
        calls = len(self.calls)
        self.assertEqual(review(today)['read_limited'], [])  # Later runs today leave the mailbox alone.
        self.assertEqual(len(self.calls), calls)
        self.assertEqual(len(notices), 1)  # Only the review of the mail that was read; nothing about the cap.
        self.assertNotIn('正文尚未读全', notices[0])
        with patch.object(mail_review, 'datetime', NextDay):
            tomorrow = review({'left': 20})
        self.assertEqual(tomorrow['processed'], 1)
        self.assertEqual([(m['uid'], 'read_error' in m) for m in batches[1]], [('second', False)])

    def test_server_volume_authorization_is_shared_with_review_and_survives_process_restart(self):
        path = Path(self.state) / 'mail-accounts.json'
        path.write_text(json.dumps({OWNER: ACCOUNT}), encoding='utf-8')
        path.chmod(0o600)
        with patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': '{}'}):
            self.assertEqual(mail_tools._accounts()[OWNER]['provider'], 'wecom_cli')
            self.assertTrue(self.request('get_mail_status')['value']['configured'])
            self.assertIsNone(mail_tools._account('another-person'))
            self.assertEqual(mail_tools.mailbox_for(OWNER, self.state).account['creator_id'], 'wo_fixture')
        with patch.dict(os.environ, {
            'COO_MAIL_ACCOUNTS_JSON': '{}',
            'COO_MAIL_OWNER_ID': OWNER,
            'COO_MAIL_ADDRESS': ACCOUNT['address'],
            'COO_MAIL_USERNAME': ACCOUNT['address'],
            'COO_MAIL_PASSWORD': 'imap-client-password',
            'COO_MAIL_IMAP_HOST': 'imap.exmail.qq.com',
            'COO_MAIL_SMTP_HOST': 'smtp.exmail.qq.com',
            'COO_MAIL_SENT_FOLDER': 'Sent Messages',
            'COO_MAIL_ALLOW_SEND': 'true',
            'COO_MAIL_REVIEW_DAILY': 'true',
        }):
            # Explicit IMAP password switches personal mail off WeCom 7-day expiry while leaving mail-accounts.json intact for WeCom chat.
            status = self.request('get_mail_status')['value']
            self.assertEqual(status['provider'], 'imap')
            self.assertTrue(status['allow_send'])
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))[OWNER]['provider'], 'wecom_cli')


if __name__ == '__main__':
    unittest.main()
