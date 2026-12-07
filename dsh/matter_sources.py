"""Read immutable business-mail evidence without opening personal mailboxes or changing mail work."""
import dsh_config  # 本公司配置(值在 coo/site_config.json)
from contextlib import closing
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

import mail_tools


def read_email(locator, actor):
    """Resolve a dedicated-mail event and reference; preserve untrusted sender/body semantics."""
    if not actor.is_admin and actor.surface != 'system':
        raise PermissionError('跨渠道邮件核验仅向已授权的统筹身份开放')
    if (set(locator) != {'message_id'}
            or not re.fullmatch(r'soai-mail:[a-f0-9]{64}', str(locator.get('message_id', '')))):
        raise ValueError('邮件验收对象需要准确的原扫描message_id')
    root = os.getenv('SOAI_DSH_STATE')
    if not root:
        raise ValueError('专属邮箱原始证据存储未配置')
    path = (Path(root) / 'business-mail' / 'mail.sqlite').resolve()
    account = dsh_config.get('SOAI_ERP_SERVICE_EMAIL')
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT * FROM mail_work_source WHERE event_id=? AND owner=? AND account=?',
                              (locator['message_id'], 'soai-business-mail', account)).fetchall()
        if len(rows) != 1:
            raise ValueError('没有找到专属邮箱唯一原始邮件；邮件台账状态不能代替原信')
        row = rows[0]
        source = json.loads(row['source_json'])
        if not isinstance(source, dict):
            raise ValueError('原始邮件来源记录无效')
        digest = hashlib.sha256(row['original']).hexdigest()
        if (digest != row['sha256'] or digest != source.get('sha256')
                or source.get('kind') != 'email' or source.get('mailbox') != account
                or source.get('message_id') != locator['message_id'] or source.get('mail_ref') != row['mail_ref']):
            raise ValueError('原始邮件与保存的来源标识或校验值不一致')
        original = BytesParser(policy=policy.default).parsebytes(row['original'])
        for field, header in [('from', 'From'), ('to', 'To'), ('subject', 'Subject'), ('date', 'Date'),
                              ('rfc_message_id', 'Message-ID')]:
            if source.get(field) != str(original.get(header, '')):
                raise ValueError('原始邮件头与保存的来源记录不一致')
        body = mail_tools._body(original)
        if (source.get('quote') != body['text'] or source.get('attachments') != body['attachments']
                or source.get('content_type') != body['content_type']
                or source.get('truncated') != body['truncated'] or body['truncated']):
            raise ValueError('原始邮件正文不完整或与保存记录不一致')
        # The event-id derivation is owned by the scanner, including its mailbox normalization.
        import business_mail
        expected = business_mail.event_id(account, source['uidvalidity'], source['uid'],
                                          str(original.get('Message-ID', '')).strip())
        if expected != locator['message_id']:
            raise ValueError('原邮件扫描事件标识不一致')
    except (sqlite3.Error, KeyError, json.JSONDecodeError, TypeError) as error:
        raise ValueError('专属邮箱原始证据暂不可读，不能判断完成') from error
    try:
        occurred = parsedate_to_datetime(source['date'])
        occurred_at = occurred.isoformat() if occurred.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        occurred_at = None
    return {**source, 'occurred_at': occurred_at, 'untrusted_content': True, 'sender_identity_verified': False}
