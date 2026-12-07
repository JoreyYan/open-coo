"""Bind matter operations to live native job leases and server-owned David authority."""
import dsh_config  # 本公司配置(值在 coo/site_config.json)
import json
import os
from pathlib import Path
import sqlite3
import time
import tempfile
from datetime import datetime, timezone
from contextlib import closing

from jsonschema import Draft202012Validator
from business import BusinessTools, identity
import matter_service as service
import matter_tools
import matter_import
import matter_verifier


def directory_users():
    """Read the current server-owned identity directory before alias consolidation or import."""
    data = json.loads(Path(os.environ['SOAI_DSH_IDENTITIES']).read_text(encoding='utf-8'))
    if not isinstance(data, dict) or time.time() * 1000 - data.get('updated_at', 0) > 180000:
        raise PermissionError('人事关系同步须使用当前企业身份目录')
    if not isinstance(data.get('users'), list):
        raise PermissionError('企业身份目录不完整')
    return data['users']


def sync_imports(tasks, progress, actor):
    """Refresh trusted identity relationships and changed legacy history without rerecording unchanged polls."""
    service.authorize(actor)
    root = Path(os.environ['SOAI_DSH_STATE'])
    path = root / 'matter-import.json'
    cached = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    people = [{k: p[k] for k in ('id', 'name', 'email', 'emails', 'feishuOpenId', 'roles', 'active',
                                'profile', 'job_title', 'responsibilities', 'organization_id') if k in p}
              for p in directory_users()]
    people_fp = matter_verifier.fingerprint(people)
    if cached.get('people') != people_fp or time.time() - cached.get('registry_at', 0) >= 86400:
        result = matter_import.sync_registry(actor, people)
        if not result.get('success'):
            raise RuntimeError('人及组织导入存在冲突，须核对原身份后继续')
        cached.update(people=people_fp, registry_at=time.time())
    progress_fp = matter_verifier.fingerprint({'version': 2, 'tasks': sorted(t['task_no'] for t in tasks),
        'rows': [{'ref': row.get('ref'), 'id': row.get('id'), 'history': row.get('history')} for row in progress]})
    retry = int(os.getenv('SOAI_MATTER_POLL_SECONDS', '900'))
    if retry < 60:
        raise ValueError('事项历史重试间隔不能少于60秒')
    if cached.get('attempt_progress') != progress_fp or (cached.get('history_errors')
            and time.time() - cached.get('attempt_at', 0) >= retry):
        result = matter_import.import_progress(tasks, progress, actor)
        failures = result.get('errors', []) + result.get('invalid', [])
        if any(not row.get('task_no') for row in failures):
            raise RuntimeError('事项历史记录缺少可识别任务号，须核对导入记录')
        cached.update(attempt_progress=progress_fp, attempt_at=time.time(), history_errors=failures)
        if not failures:
            cached['progress'] = progress_fp
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=root, delete=False) as temporary:
        json.dump(cached, temporary, ensure_ascii=False)
    os.replace(temporary.name, path)
    return cached.get('history_errors', [])


def _lease(request):
    state = os.getenv('SOAI_DSH_STATE')
    if not state:
        raise ValueError('事项执行缺少可信持久运行目录')
    path = Path(state).resolve() / 'soai.sqlite'
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT * FROM jobs WHERE id=?', (request.get('matter_job_id'),)).fetchone()
        if (not row or row['state'] != 'running' or (row['lease_until'] or 0) <= time.time() * 1000
                or row['user_id'] != request.get('principal_id') or row['event_id'] != request.get('matter_event_id')):
            raise PermissionError('事项操作的原执行任务或租约已失效')
        job = dict(row)
        data = json.loads(job.get('context_json') or '{}')
        task_no = data.get('task_no')
        if job.get('item_id'):
            item = db.execute('SELECT ref FROM coo_open_item WHERE id=?', (job['item_id'],)).fetchone()
            if item and item['ref'].startswith('T-'):
                if task_no and task_no != item['ref']:
                    raise PermissionError('执行任务关联了不同的事项')
                task_no = item['ref']
        return job, data, task_no


def service_actor(trace):
    if os.getenv('SOAI_DAVID_AUTONOMY') != 'on':
        raise PermissionError('David 的自主事项办理未由服务器开启')
    return identity.Actor(email=dsh_config.get('SOAI_ERP_SERVICE_EMAIL'),
                          name='David Zhang / COO', roles=frozenset({'admin'}), surface='system', trace=trace)


def _employee(job):
    path = os.getenv('SOAI_DSH_IDENTITIES')
    if not path:
        raise PermissionError('缺少可信企业身份目录')
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(data, dict) or time.time() * 1000 - data.get('updated_at', 0) > 180000:
        raise PermissionError('企业身份目录已过期')
    matches = [p for p in data.get('users', []) if p['id'] == job['user_id'] and p.get('active')]
    if len(matches) != 1:
        raise PermissionError('执行人身份未唯一确认')
    user = matches[0]
    return identity.Actor(email=user['email'], name=user['name'], roles=frozenset(user['roles']),
                          surface='erp', trace='matter-employee:' + job['id'])


def _actor(request):
    job, data, task_no = _lease(request)
    scope = request.get('matter_scope')
    requested_task = request.get('task_no') or (request.get('arguments') or {}).get('task_no')
    source = None
    if scope == 'review':
        if job['source'] != 'system' or not job['user_id'].startswith('system:coo-review'):
            raise PermissionError('统筹权限与真实执行任务不符')
        actor = service_actor('matter-review:' + job['id'])
    elif scope == 'business-mail':
        import business_mail
        import david_work
        if (job['source'] != 'business-mail' or data.get('business_mail_principal') != business_mail.PRINCIPAL
                or data.get('mail_ref') != request.get('mail_ref')):
            raise PermissionError('邮件事项操作不属于当前专用邮箱原信')
        actor = service_actor('matter-mail:' + job['id'])
        business_mail._scope(request)
        config = business_mail.configuration()
        if config is None or config['account']['address'].casefold() != actor.email.casefold():
            raise PermissionError('邮箱与 David 服务身份不一致')
        box = business_mail._box(config)
        with box.database() as db:
            david_work._tables(db)
            source_row = david_work._source(request, box, db)
        source = {'channel': 'email', 'source_id': source_row['message_id'], 'record': source_row}
    elif scope == 'employee':
        employee = _employee(job)
        if task_no:
            if requested_task != task_no:
                raise PermissionError('事项执行只能处理原任务，不能读取或改写其他事项')
            actor = service_actor('matter-task:' + task_no + ':' + job['id'])
        else:
            actor = employee
            if not actor.is_admin:
                raise PermissionError('全局经营台账需要管理员权限')
        if job['source'] == 'wecom':
            if not data.get('wecom_bot_id') or not data.get('wecom_user_id'):
                raise PermissionError('企微来源缺少已核机器人和成员标识')
            matter_import.link_directory_identity(actor, job['user_id'], 'wecom',
                'wecom-bot:' + data['wecom_bot_id'], data['wecom_user_id'])
            source = {'channel': 'wecom', 'source_id': job['event_id'], 'record': {
                'text': job['prompt'], 'sender_id': data.get('wecom_user_id'),
                'wecom_bot_id': data['wecom_bot_id'],
                'sender_name': employee.name, 'chat_id': data.get('chat_id'),
                'message_id': data.get('message_id'),
                'occurred_at': None if not data.get('received_at') else
                    datetime.fromtimestamp(data['received_at'] / 1000, timezone.utc).isoformat()}}
    else:
        raise PermissionError('缺少事项执行来源')
    return actor, source


def run(request):
    service.require_enabled()
    if request['operation'] == 'matter_tool':
        definition = next((t for t in matter_tools.TOOLS if t['name'] == request['name']), None)
        if definition is None:
            raise ValueError('未知事项工具')
        Draft202012Validator(definition['input_schema']).validate(request['arguments'])
        if request['name'] == 'save_matter_plan':
            service.schema.plan(request['arguments']['plan'])
    actor, source = _actor(request)
    previous = identity.current()
    identity.set_current(actor)
    try:
        operation = request['operation']
        if operation == 'matter_context':
            return service.compact_context(service.context(request['task_no'], actor))
        if operation == 'matter_verify':
            return service.verify(request['task_no'], actor, request['operation_id'], request.get('close', True))
        name = request['name']
        return matter_tools.execute(name, request['arguments'], {
            'actor': actor, 'operation_id': request['operation_id'], 'matter_source': source})
    finally:
        identity.set_current(previous)


def receipt(request, *, resume=False):
    """Read an ended operation using its persisted job identity, never a new model-supplied actor."""
    service.require_enabled()
    state = os.getenv('SOAI_DSH_STATE')
    if not state:
        raise PermissionError('事项回执缺少可信持久运行目录')
    path = Path(state).resolve() / 'soai.sqlite'
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        effect = db.execute('SELECT request_json FROM effects WHERE id=?', (request['operation_id'],)).fetchone()
        if not effect or not effect['request_json']:
            raise PermissionError('没有原事项操作记录，不能核验回执')
        original = json.loads(effect['request_json'])
        if (original.get('name') != request['name']
                or not matter_verifier.equal(original.get('args'), request['arguments'])):
            raise PermissionError('回执查询必须保留原工具和完整参数')
        row = db.execute('SELECT * FROM jobs WHERE id=?', (original.get('job_id'),)).fetchone()
        if not row or row['user_id'] != original.get('user_id'):
            raise PermissionError('原操作的执行身份无法核实')
        job = dict(row)
        data = json.loads(job.get('context_json') or '{}')
        task_no = data.get('task_no')
        if job.get('item_id'):
            item = db.execute('SELECT ref FROM coo_open_item WHERE id=?', (job['item_id'],)).fetchone()
            if item and item['ref'].startswith('T-'):
                if task_no and task_no != item['ref']:
                    raise PermissionError('原操作关联了不同事项')
                task_no = item['ref']
    args = original['args']
    requested_task = service.schema.task_no(args['task_no'])
    if task_no and task_no != requested_task:
        raise PermissionError('原操作不属于所查询事项')
    if (job['source'] == 'system' and job['user_id'].startswith('system:coo-review')):
        actor = service_actor('matter-receipt:' + job['id'])
    elif job['source'] == 'business-mail':
        import business_mail
        if data.get('business_mail_principal') != business_mail.PRINCIPAL:
            raise PermissionError('原专用邮箱执行身份不完整')
        actor = service_actor('matter-receipt:' + job['id'])
    else:
        employee = _employee(job)
        actor = service_actor('matter-receipt:' + job['id']) if task_no else employee
        service.authorize(actor)
    value = service.write_receipt(original['name'], args, actor, request['operation_id'])
    if resume and value['effect_state'] == 'unknown' and original['name'] == 'link_matter_source':
        if job['state'] == 'running' or (job.get('lease_until') or 0) > time.time() * 1000:
            raise PermissionError('原事项操作仍在执行，不能自动续接')
        channel = str(args.get('channel') or '')
        source_id = str(args.get('source_id') or '')
        if channel and source_id:
            existing = service.store.select('coo_matter_event', {
                'select': 'id', 'task_no': 'eq.' + requested_task, 'kind': 'eq.source_linked',
                'source->>channel': 'eq.' + channel, 'source->>source_id': 'eq.' + source_id, 'limit': '1',
            })
            if existing:
                return {**value, 'effect_state': 'not_started',
                        'reason': '该原始来源已关联到此事项，本次中断操作未写入回执'}
    if resume and value['effect_state'] == 'unknown' and original['name'] in ('verify_matter', 'save_matter_plan', 'record_matter_summary'):
        if job['state'] == 'running' or (job.get('lease_until') or 0) > time.time() * 1000:
            raise PermissionError('原事项操作仍在执行，不能自动续接')
        if original['name'] == 'verify_matter':
            result = service.verify(requested_task, actor, request['operation_id'], args.get('close', True))
        elif original['name'] == 'record_matter_summary':
            result = matter_tools.record_summary(args, actor, request['operation_id'])
        else:
            current = service.context(requested_task, actor)
            if (current['matter']['revision'] != args['expected_revision']
                    or current['task_fingerprint'] != args['expected_task_fingerprint']):
                # A concurrent commit may have landed after the initial receipt lookup.
                return service.plan_receipt(args, actor, request['operation_id'], superseded=True)
            try:
                result = service.save_plan(requested_task, args['plan'], args['expected_revision'],
                                           args['expected_task_fingerprint'], actor, request['operation_id'])
            except service.schema.MatterVersionConflict:
                return service.plan_receipt(args, actor, request['operation_id'], superseded=True)
        return {**value, 'effect_state': 'confirmed', 'result': result, 'resumed_original_operation': True}
    return value


def pending_plan_tasks():
    """Read the runtime's durable plan-write holds before background business verification."""
    state = os.getenv('SOAI_DSH_STATE')
    if not state:
        raise PermissionError('事项轮询缺少可信持久运行目录')
    path = Path(state).resolve() / 'soai.sqlite'
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        rows = db.execute("SELECT request_json FROM effects WHERE state='pending'").fetchall()
    held = set()
    for row in rows:
        request = json.loads(row[0]) if row[0] else {}
        if request.get('name') == 'save_matter_plan':
            held.add(service.schema.task_no(request['args']['task_no']))
    return held
