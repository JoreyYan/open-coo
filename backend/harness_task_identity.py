"""Resolve active task identity before creating or supplementing registered work."""
import re
import unicodedata


class TaskRejected(ValueError):
    """A task precondition failed before a database mutation was attempted."""


def normalized(value):
    """Compare text without presentation whitespace or Unicode width differences."""
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or ''))).casefold()


def same_work(first, second):
    """Require the exact subject, assignee and context; unreferenced work also needs identical detail."""
    if not first.get('owner') or not first.get('title'):
        return False
    if any(normalized(first.get(k)) != normalized(second.get(k)) for k in ('title', 'owner', 'ref')):
        return False
    if registered_scope(first) != registered_scope(second) and registered_scope(first) and registered_scope(second):
        return False
    return bool(first.get('ref')) or normalized(first.get('detail')) == normalized(second.get('detail'))


def registered_scope(row):
    """Read the explicit scope header shared with COO's cross-service task projection."""
    first = str(row.get('detail') or '').split('\n', 1)[0]
    return first if first == '事项归属：系统' or first.startswith(('归属产品料号：', '归属新品项目：')) else ''


def active_matches(database, row, reject_ambiguous=False):
    """Read all active work for this assignee and retain only explicit identity matches."""
    if not row.get('owner'):
        return []
    data = database.table('harness_task').select('*').eq('owner', row['owner']).in_('status', ['open', 'proposed']).execute().data or []
    if len(data) >= 1000:
        raise TaskRejected('该负责人待办过多，无法确认查重完整性，请先整理原任务')
    matches = sorted((r for r in data if same_work(r, row)), key=lambda r: (r.get('created_at') or '', r['task_no']))
    if reject_ambiguous and not matches and not row.get('ref'):
        conflicts = [r for r in data if not r.get('ref') and normalized(r['title']) == normalized(row['title'])
                     and not (registered_scope(r) and registered_scope(row) and registered_scope(r) != registered_scope(row))]
        if conflicts:
            numbers = '、'.join(r['task_no'] for r in conflicts)
            raise TaskRejected(f'已有同标题未完成任务 {numbers}，关联信息不足以区分；请补充准确单号或上下文，不重复登记')
    return matches


def supplement(database, existing, requested, at):
    """Update the original work, preserving details and never letting a suggestion alter an accepted task."""
    if requested['status'] == 'proposed':
        return {**existing, 'reused': True, 'updated_existing': False}
    updates = {}
    for key in ('due_date', 'ref_url'):
        if requested.get(key) and requested[key] != existing.get(key):
            updates[key] = requested[key]
    extra, old = requested.get('detail') or '', existing.get('detail') or ''
    scope = registered_scope(requested) or registered_scope(existing)
    if scope:
        if registered_scope(existing):
            old = old.partition('\n')[2]
        if registered_scope(requested):
            extra = extra.partition('\n')[2]
        if registered_scope(requested) and requested.get('dept') and requested['dept'] != existing.get('dept'):
            updates['dept'] = requested['dept']
    detail = old
    if extra and normalized(extra) not in normalized(old):
        detail += ('\n\n' if detail else '') + extra
    if scope:
        detail = scope + ('\n' + detail if detail else '')
    if detail != (existing.get('detail') or ''):
        if len(detail) > 2000:
            raise TaskRejected(f"{existing['task_no']} 已有任务说明，请在原任务中整理补充，不能截断历史另建任务")
        updates['detail'] = detail
    if 'due_date' in updates:
        note = f"【{at}】截止日期：{existing.get('due_date') or '未设置'} → {updates['due_date']}（{requested.get('created_by') or '任务补充'}）"
        notes = (existing.get('ai_note') or '') + '\n' + note
        if len(notes) > 500:
            raise TaskRejected(f"{existing['task_no']} 备注空间不足，未修改截止日期；请先整理原任务")
        updates['ai_note'] = notes
    if existing['status'] == 'proposed':
        updates['status'] = 'open'
    if not updates:
        return {**existing, 'reused': True, 'updated_existing': False}
    updates['updated_at'] = at
    query = database.table('harness_task').update(updates).eq('id', existing['id']).eq('status', existing['status'])
    if existing.get('updated_at'):
        query = query.eq('updated_at', existing['updated_at'])
    query.execute()
    rows = database.table('harness_task').select('*').eq('id', existing['id']).execute().data or []
    if not rows or any(rows[0].get(k) != v for k, v in updates.items() if k != 'updated_at'):
        raise RuntimeError('原任务更新结果待核对，请查询原编号，不能重复新建')
    return {**rows[0], 'reused': True, 'updated_existing': True}


def tracked_suggestion(database, row):
    """Suppress repeat AI follow-up suggestions only for an exact, already active business document."""
    if row['status'] != 'proposed' or not row.get('owner'):
        return None
    title = row['title']
    if not re.match(r'^(?:催交期|补交期|跟进到货|跟进\s*QI-)', title):
        return None
    refs = set(re.findall(r'(?<![A-Za-z0-9_-])(?:\d{8}-(?:PO|RO)|QI-\d{8}-\d+)(?![A-Za-z0-9_-])', title + ' ' + (row.get('ref') or '')))
    if len(refs) != 1:
        return None
    ref = next(iter(refs))
    matches = database.table('coo_open_item').select('id,ref,owner_name,state').eq('ref', ref).eq('owner_name', row['owner']).in_('state', ['open', 'promised', 'waiting']).execute().data or []
    return {'reused': True, 'tracked_ref': ref, 'owner': row['owner'], 'status': 'open',
            'note': '该业务单已在持续跟进，未重复登记 AI 建议'} if matches else None
