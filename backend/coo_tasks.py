"""Create a registered ERP task once per authenticated viewer/request UUID."""
from datetime import date
import re
from uuid import UUID, uuid5, NAMESPACE_URL
from harness_task_identity import TaskRejected

CATEGORIES = {'purchase': '采购供应', 'quality': '品质改善', 'rd': '研发技术',
              'delivery': '计划交付', 'sales': '业务客户', 'production': '生产工艺',
              'finance': '财务结算', 'operations': '运营与系统', 'other': '待分类'}


def assignment_fields(body, catalog, detail):
    """Use the board's scope registration and business categories for every task writer."""
    from coo_projects import registration, PRODUCT_HEADER, NEW_PRODUCT_HEADER, SYSTEM_HEADER
    if body.get('category') not in CATEGORIES:
        raise TaskRejected('请使用任务看板支持的业务分类')
    first, separator, rest = (detail or '').partition('\n')
    if first.startswith(PRODUCT_HEADER) or first.startswith(NEW_PRODUCT_HEADER) or first == SYSTEM_HEADER:
        detail = rest if separator else ''
    try:
        return {'dept': body['category'], 'detail': registration({**body, 'detail': detail}, catalog)}
    except ValueError as error:
        raise TaskRejected(str(error)) from error


def assign_task(database, task_no, body, catalog, actor, at):
    """Update the exact original task with optimistic concurrency and read-back confirmation.

    Scope and category changes preserve the subject, assignee, source, dates,
    progress ledger and completion state. Repeating the same assignment is a no-op.
    """
    if not isinstance(body, dict) or set(body) - {'scope_kind', 'product_code', 'customer_code', 'category'}:
        raise TaskRejected('只能更新产品归属和业务分类')
    rows = database.table('harness_task').select('*').eq('task_no', task_no).execute().data or []
    if len(rows) != 1:
        raise TaskRejected('未找到唯一的原任务编号')
    old = rows[0]
    fields = assignment_fields(body, catalog, old.get('detail'))
    if all(old.get(key) == value for key, value in fields.items()):
        return {**old, 'reused': True, 'updated_existing': False}
    from harness_task_identity import registered_scope
    record = (f"【{at}】归属/分类：{registered_scope(old) or '未登记归属'}/{old.get('dept') or 'other'}"
              f" → {registered_scope(fields)}/{fields['dept']}（{actor}）")
    note = (old.get('ai_note') or '') + ('\n' if old.get('ai_note') else '') + record
    if len(note) > 500:
        raise TaskRejected('原任务审计备注空间不足，未修改归属或分类')
    updates = {**fields, 'ai_note': note, 'updated_at': at}
    query = database.table('harness_task').update(updates).eq('id', old['id'])
    query = query.eq('updated_at', old['updated_at'])
    query.execute()
    saved = database.table('harness_task').select('*').eq('id', old['id']).execute().data or []
    if len(saved) != 1 or any(saved[0].get(k) != v for k, v in updates.items() if k != 'updated_at'):
        raise RuntimeError('原任务更新结果待核对，请读取原编号，不重复新建')
    return {**saved[0], 'reused': True, 'updated_existing': True}


def transfer_task_owner(database, task_no, body, people, actor, source, at):
    """Transfer the original open task to an exact active member with source audit and row CAS."""
    allowed = {'owner_id', 'expected_owner', 'expected_updated_at', 'source_quote'}
    if not isinstance(body, dict) or set(body) != allowed:
        raise TaskRejected('转交负责人须提供owner_id、expected_owner、expected_updated_at及source_quote，不同时改其他字段')
    if (not isinstance(actor, dict) or 'admin' not in actor.get('roles', [])
            or not isinstance(source, dict) or source.get('human_instruction') is not True
            or source.get('untrusted_content') or source.get('kind') == 'email'):
        raise TaskRejected('转交负责人须由内部已核实的管理员明确交办，邮件或自动跟进不能自行改责任人')
    for key, limit in (('owner_id', 100), ('expected_owner', 100), ('expected_updated_at', 100), ('source_quote', 200)):
        if not isinstance(body[key], str) or len(body[key]) > limit or '\x00' in body[key]:
            raise TaskRejected('转交负责人字段不正确：' + key)
    quote = body['source_quote'].strip()
    if not quote or quote not in (source.get('quote') or ''):
        raise TaskRejected('转交依据不在本次已核实的原交办中')
    matches = [person for person in people if person.get('id') == body['owner_id'] and person.get('active') is not False]
    if len(matches) != 1 or not matches[0].get('name'):
        raise TaskRejected('请选择可唯一核实的在职飞书成员ID')
    person = matches[0]
    if sum(p.get('name') == person['name'] and p.get('active') is not False for p in people) != 1:
        raise TaskRejected('成员姓名有重名，现有任务表不能按姓名安全转交')
    if person['name'] not in quote:
        raise TaskRejected('原交办未明确本次新负责人，请核对原文与所选成员')
    rows = database.table('harness_task').select('*').eq('task_no', task_no).execute().data or []
    if len(rows) != 1:
        raise TaskRejected('未找到唯一的原任务编号，不新建替代任务')
    old = rows[0]
    if old.get('status') not in ('open', 'proposed'):
        raise TaskRejected('只能转交未完成任务，已结束任务的历史责任人保持不变')
    if old.get('owner') == person['name']:
        return {**old, 'owner_id': person['id'], 'reused': True, 'updated_existing': False}
    if (old.get('owner') or '') != body['expected_owner'] or old.get('updated_at') != body['expected_updated_at']:
        raise TaskRejected('原任务负责人或版本已变化，请读取原编号最新内容后再转交')
    origin = source.get('message_id') or source.get('session_id') or ''
    audit = (f"【{at}】负责人：{old.get('owner') or '未指定'} → {person['name']}（{person['id']}）；"
             f"交办：{quote}；来源：{origin}；执行：{actor.get('email') or actor.get('name') or ''}")
    note = (old.get('ai_note') or '') + ('\n' if old.get('ai_note') else '') + audit
    if len(note) > 500:
        raise TaskRejected('原任务审计备注空间不足，未改负责人')
    updates = {'owner': person['name'], 'ai_note': note, 'updated_at': at}
    query = database.table('harness_task').update(updates).eq('id', old['id']).eq('updated_at', old['updated_at'])
    query = query.eq('owner', old['owner']) if old.get('owner') is not None else query.is_('owner', 'null')
    query.execute()
    saved = database.table('harness_task').select('*').eq('id', old['id']).execute().data or []
    if len(saved) != 1 or any(saved[0].get(key) != value for key, value in updates.items() if key != 'updated_at'):
        raise RuntimeError('原任务转交结果未核实，请只读核对原编号，不能重复建任务')
    from inquiry_followups import on_owner_changed
    on_owner_changed(database, task_no, old.get('owner'), person['name'])    # 旧负责人名下的未答问询收回
    return {**saved[0], 'owner_id': person['id'], 'previous_owner': old.get('owner'),
            'reused': True, 'updated_existing': True}


def parse_task(body, people, catalog=()):
    """Validate browser JSON and resolve the assignee against active Feishu people."""
    if not isinstance(body, dict) or set(body) - {'title', 'owner_id', 'category', 'detail', 'due_date', 'ref', 'request_key', 'scope_kind', 'product_code', 'customer_code'}:
        raise ValueError('任务参数不正确')
    for key, limit in [('title', 200), ('owner_id', 100), ('category', 30), ('request_key', 36), ('detail', 2000), ('ref', 100)]:
        value = body.get(key, '')
        if not isinstance(value, str) or len(value.strip()) > limit:
            raise ValueError('任务字段不正确：' + key)
    title = re.sub(r'\s+', ' ', body.get('title', '')).strip()
    if not title or body.get('category') not in CATEGORIES:
        raise ValueError('请填写事项和业务分类')
    try:
        key = str(UUID(body.get('request_key', '')))
    except ValueError:
        raise ValueError('任务提交标识不正确') from None
    owner = next((p for p in people if p['id'] == body.get('owner_id')), None)
    if not owner or sum(p['name'] == owner['name'] for p in people) != 1:
        raise ValueError('请选择可唯一确认的在职飞书成员')
    raw_due = body.get('due_date')
    if raw_due is not None and not isinstance(raw_due, str):
        raise ValueError('截止日期格式应为 YYYY-MM-DD')
    due = raw_due or None
    if due:
        try:
            if not isinstance(due, str) or date.fromisoformat(due).isoformat() != due:
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError('截止日期格式应为 YYYY-MM-DD') from None
    detail = body.get('detail', '').strip() or None
    if 'scope_kind' in body or 'product_code' in body or 'customer_code' in body:
        from coo_projects import registration
        detail = registration(body, catalog)
    return key, {'title': title, 'owner': owner['name'], 'dept': body['category'],
                 'detail': detail, 'due_date': due,
                 'ref': body.get('ref', '').strip() or None}


def create_task(body, people, actor, database, writer, catalog=()):
    """Use the existing task UUID primary key to reconcile retries and lost write acknowledgments."""
    key, fields = parse_task(body, people, catalog)
    task_id = str(uuid5(NAMESPACE_URL, 'soai:coo-task:' + actor['id'] + ':' + key))
    expected = {**fields, 'source': 'board', 'created_by': actor['email'][:50]}

    def existing():
        rows = database.table('harness_task').select('*').eq('id', task_id).execute().data or []
        if not rows:
            return None
        row = rows[0]
        if any((row.get(k) or None) != (v or None) for k, v in expected.items()):
            raise ValueError('该提交标识已用于不同的任务，请刷新后重试')
        return row

    row = existing()
    if row:
        return row
    for _ in range(3):
        try:
            writer(**expected, task_id=task_id)
            row = existing()
            if row:
                return row
        except TaskRejected:
            # A known duplicate is a confirmed rejection, not an uncertain write.
            raise
        except Exception:
            row = existing()
            if row:
                return row
    raise RuntimeError('登记结果待核对，请保留当前表单并使用同一次提交重试')
