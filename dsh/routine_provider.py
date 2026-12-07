"""COO business routines executed by the dsh durable worker, without its old scheduler or model loop."""
import dsh_config  # 本公司配置(值在 coo/site_config.json)
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import requests
from business import coo_agent, identity
from model_status import ModelQuotaUnavailable


def run(request):
    """Run one code-owned routine; model and notification calls return through the unified runtime."""
    os.environ['COO_SCHED'] = '0'
    os.environ['COO_INGEST'] = '0'
    os.environ['COO_MAIN_POST'] = '0'
    import app as operations
    os.environ['COO_INGEST'] = '1'
    directory = json.loads(Path(os.environ['SOAI_DSH_IDENTITIES']).read_text(encoding='utf-8'))['users']
    counts = defaultdict(int)
    for person in directory:
        counts[person['name']] += 1
    def directory_index():
        by_name = {p['name']: p['email'] or p['id'] for p in directory if counts[p['name']] == 1}
        return {'at': 0, 'by_open': {p['feishuOpenId']: p['email'] or p['id'] for p in directory},
            'by_email': {key: p['feishuOpenId'] for p in directory for key in [p['id'], p['email'], *p.get('emails', [])] if key},
            'by_name': by_name, 'by_name_open': {p['name']: p['feishuOpenId'] for p in directory if counts[p['name']] == 1},
            'names': set(counts)}
    identity._directory = directory_index
    def account_of(value):
        value = operations.remind._alias(value) or str(value or '').strip()
        if not value:
            return ''
        matches = [p for p in directory if value in {p['id'], p['email'], *p.get('emails', [])}
                   or (p['name'] == value and counts[value] == 1)]
        return (matches[0]['email'] or matches[0]['id']) if len(matches) == 1 else ''
    def recipient_of(account, name=''):
        canonical = account_of(account) or account_of(name)
        return directory_index()['by_email'].get(canonical, '')
    operations.remind._email_of = account_of
    operations.remind.is_internal = lambda account: bool(account and account_of(account))
    operations.remind._oid_of_name = lambda name: directory_index()['by_name_open'].get(name, '')
    operations.remind._resolve = recipient_of
    identity.set_current(identity.system_actor('dsh-routine:' + request['action']))
    quota_error = None
    def callback(path, value, transport=False):
        nonlocal quota_error
        if quota_error is not None:
            raise quota_error
        base = os.environ['SOAI_TRANSPORT_BASE'] if transport else os.environ['SOAI_RUNTIME_BASE']
        response = requests.post(base + path, headers={'X-SOAI-Internal-Key': os.environ['SOAI_INTERNAL_KEY']},
            json={'job_id': request['job_id'], **value}, timeout=660)
        try:
            value = response.json()
        except ValueError:
            response.raise_for_status()
            raise
        if not transport and path == '/routine-completion' and isinstance(value, dict) and (
                value.get('success') is not True and value.get('error') == 'dsh request failed: QUOTA'):
            quota_error = ModelQuotaUnavailable()
            raise quota_error
        response.raise_for_status()
        if not value.get('success'):
            raise RuntimeError(value.get('error') or 'dsh callback failed')
        return value
    def complete(prompt, system=None, model=None, max_tokens=2000, **_options):
        return callback('/routine-completion', {'prompt': (system + '\n\n' if system else '') + prompt,
            'max_tokens': max_tokens})['text']
    coo_agent.llm.complete_text = complete
    coo_agent.llm.chat_with_tools = lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('COO model loop is disabled'))
    scope = request['job_id']
    sent = defaultdict(int)
    def send(mode, recipient, text):
        token = hashlib.sha256((mode + ':' + recipient).encode()).hexdigest()[:24]
        index = sent[(scope, token)]
        sent[(scope, token)] += 1
        return callback('/internal/dsh/routine-delivery', {'key': f'{scope}:{token}:{index}',
            'mode': mode, 'recipient': recipient, 'text': text}, transport=True)['message_id']
    def reject_group(chat_id, text):
        raise ValueError('所有主动消息只允许私聊，不能向群广播')
    operations.feishu.send_text = reject_group
    operations.feishu.send_dm = lambda open_id, text: send('dm', open_id, text)
    def dispatch():
        nonlocal scope
        action = request['action']
        options = request.get('options') or {}
        if action == 'group-progress':
            if os.getenv('SOAI_DAVID_AUTONOMY') != 'on' or os.getenv('COO_GROUP_PROGRESS') == '0':
                return {'success': True, 'disabled': True}
            from group_progress import run as sync_progress
            return sync_progress(complete)
        if action == 'weekly-meeting':
            erp_base = coo_agent.erp.BASE.rstrip('/')
            resp = requests.post(
                f'{erp_base}/api/erp/coo/meeting-host/sessions/generate',
                headers={'X-COO-Key': os.getenv('COO_KEY', '')},
                json={'create_feishu_doc': True},
                timeout=120,
            )
            resp.raise_for_status()
            data = resp.json()
            sess = data.get('session') or {}
            boss_name = (os.getenv('SOAI_COO_DIGEST_TO') or dsh_config.default('SOAI_COO_DIGEST_TO')).strip()
            boss_oid = recipient_of(boss_name, boss_name)
            if boss_oid:
                frontend_base = (os.getenv('SOAI_FRONTEND_URL') or dsh_config.default('SOAI_FRONTEND_URL')).rstrip('/')
                doc_url = sess.get('doc_url') or '（飞书文档生成失败，请在主持台重新生成）'
                msg = (
                    f"【{sess.get('title') or '周一运营例会'} · 已自动备好】\n"
                    f"主题：{sess.get('theme') or ''}\n"
                    f"共整理 {len(sess.get('items') or [])} 项核对清单与 ERP 底牌卡。\n"
                    f"• 飞书例会文档：{doc_url}\n"
                    f"• 大飞周会主持台：{frontend_base}/erp/coo/meeting-host\n"
                    "你先过目，确认没问题后再发群。"
                )
                send('dm', boss_oid, msg)
            return {'success': True, 'session_id': sess.get('id'), 'doc_url': sess.get('doc_url')}
        if action == 'mail-review':
            from mail_review import run as review_mail
            def notify_mail(key, recipient, text):
                return callback('/internal/dsh/routine-delivery', {'key': key, 'mode': 'dm',
                    'recipient': recipient, 'text': text}, transport=True)['message_id']
            return review_mail(directory, complete, notify_mail)
        if action == 'schedule':
            operations.store.schedule_reap()
            rows = operations.store.schedule_due(5)
            for row in rows:
                scope = 'ai-schedule:' + str(row['id'])
                sent.clear()
                operations._run_schedule_row(row)
            return {'success': True, 'processed': len(rows)}
        methods = {'morning': operations.job_morning, 'evening': operations.job_evening,
            'watch': operations.job_watch, 'poll': operations.job_poll}
        if action in methods:
            methods[action]()
            status = operations._state['last'].get(action)
            if status and not status['ok']:
                raise RuntimeError(status['detail'])
            return {'success': True, 'status': status}
        if action == 'preview':
            text, suggestions = coo_agent.morning_text()
            return {'success': True, 'text': text, 'suggested': suggestions}
        if action == 'post':
            return {'success': True, **operations.remind.remind_all(dry=False)}
        if action == 'remind':
            return {'success': True, **operations.remind.remind_all(dry=options.get('dry', True))}
        if action == 'receipt':
            return {'success': True, **operations.receipt.send_digest(dry=options.get('dry', True),
                judge=options.get('judge', True), force_judge=options.get('force', False))}
        if action == 'evening-dispatch':
            return {'success': True, **operations.remind.evening_all(dry=options.get('dry', True))}
        if action == 'poll-manual':
            return operations.ingest.poll(options.get('chat_id'), options.get('chat_name'))
        raise ValueError('Unknown COO routine')

    try:
        return dispatch()
    finally:
        if quota_error is not None:
            raise quota_error
