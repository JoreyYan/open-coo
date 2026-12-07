"""Keep source quotations in downloadable evidence, separate from quality descriptions."""
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone


def validate(source):
    """Validate the verified COO source reference before storing its original wording."""
    if isinstance(source, dict) and source.get('kind') == 'email':
        if not re.fullmatch(r'soai-mail:[a-f0-9]{64}', str(source.get('message_id', ''))):
            raise ValueError('缺少真实邮件事件编号')
        for key, pattern in [('mail_ref', r'[a-f0-9]{32}'), ('sha256', r'[a-f0-9]{64}'),
                             ('uidvalidity', r'[0-9]+'), ('uid', r'[0-9]+'),
                             ('mailbox', r'[^\s<>@,;]+@[^\s<>@,;]+')]:
            if not re.fullmatch(pattern, str(source.get(key, ''))):
                raise ValueError('邮件来源证据字段无效：' + key)
        for key in ('from', 'to', 'subject', 'date', 'rfc_message_id', 'captured_at', 'content_type'):
            if not isinstance(source.get(key), str) or len(source[key]) > 2000 or '\0' in source[key]:
                raise ValueError('邮件来源证据字段无效：' + key)
        quote = source.get('quote')
        if (source.get('truncated') is not False or not isinstance(quote, str)
                or not quote.strip() or len(quote) > 50000):
            raise ValueError('邮件原始证据不完整或超过上限')
        return {key: source[key] for key in ('kind', 'message_id', 'mail_ref', 'mailbox', 'uidvalidity',
                'uid', 'rfc_message_id', 'from', 'to', 'subject', 'date', 'quote', 'content_type',
                'sha256', 'captured_at', 'truncated')} | {'sender_identity_verified': False}
    if not isinstance(source, dict) or not re.fullmatch(r'om_[A-Za-z0-9_-]+', str(source.get('message_id', ''))):
        raise ValueError('缺少原消息编号')
    if not re.fullmatch(r'oc_[A-Za-z0-9_-]+', str(source.get('chat_id', ''))):
        raise ValueError('缺少原群编号')
    quote = source.get('quote')
    if not isinstance(quote, str) or not quote.strip() or len(quote) > 24000:
        raise ValueError('缺少原始反馈证据')
    return {k: source[k] for k in ('message_id', 'chat_id', 'quote')}


def save(sb, source, by, previous_description=None):
    """Upload original feedback and retain searchable source identity in the existing files JSON."""
    source = validate(source)
    data = json.dumps({**source, **({'previous_description':previous_description} if previous_description else {})}, ensure_ascii=False, indent=2).encode('utf-8')
    path = 'quality-source/' + uuid.uuid4().hex + '.json'
    bucket = sb.storage.from_('tech-docs')
    bucket.upload(path, data, {'content-type': 'application/json; charset=utf-8'})
    email = source.get('kind') == 'email'
    return {'title': '邮件原始反馈.json' if email else '群内原始反馈.json', 'file_url': bucket.get_public_url(path),
            'kind': 'source_evidence', 'source_message_id': source['message_id'],
            **({'source_kind': 'email', 'source_mail_ref': source['mail_ref'], 'source_mailbox': source['mailbox']}
               if email else {'source_chat_id': source['chat_id']}),
            'sha256': hashlib.sha256(data).hexdigest(),
            **({'previous_description':previous_description} if previous_description else {}),
            'uploaded_by': by, 'at': datetime.now(timezone.utc).isoformat()}
