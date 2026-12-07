"""Read-only projections of registered work; source failures never imply completion."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata

import store
import task_progress

CATEGORIES = {'purchase': '采购供应', 'quality': '品质改善', 'rd': '研发技术',
              'delivery': '计划交付', 'sales': '业务客户', 'production': '生产工艺',
              'finance': '财务结算', 'operations': '运营与系统', 'other': '待分类'}


def registered_assignment(row):
    """Expose explicit task scope for model read-back without guessing a product."""
    first = str(row.get('detail') or '').split('\n', 1)[0].strip()
    if first == '事项归属：系统':
        return {'scope_kind': 'system', 'product_code': '', 'customer_code': ''}
    if first.startswith('归属新品项目：'):
        label = first[len('归属新品项目：'):].strip()
        return {'scope_kind': 'new_product', 'product_code': '', 'customer_code': label}
    if first.startswith('归属产品料号：'):
        rest = first[len('归属产品料号：'):]
        codes_part, _, cust_part = rest.partition('｜客户料号：')
        return {'scope_kind': 'product', 'product_code': codes_part.strip(), 'customer_code': cust_part.strip()}
    return {'scope_kind': 'unassigned', 'product_code': '', 'customer_code': ''}


def category_of(source, row):
    """Prefer registered business categories; legacy content classification remains provisional."""
    dept = row.get('dept')
    registered = registered_assignment(row)['scope_kind'] != 'unassigned'
    if (row.get('source') == 'board' or registered) and dept in CATEGORIES:
        return dept, False
    ref = str(row.get('ref') or row.get('context_ref') or '').upper()
    primary = str(row.get('title') or row.get('question') or '').upper()
    if source != 'erp' and (ref.startswith('QI-') or row.get('source') == 'issue'):
        return 'quality', True
    if ref.endswith('-PO') or ref.startswith('PO-'):
        return 'purchase', True
    if 'ERP' in primary and any(word in primary for word in ('改造', '开发', '权限')):
        return 'operations', True
    rules = [('purchase', ('采购', '催料', '补料', '催交期', '供应商', '请购', '报价', '物料申请', '物料交期', '返工返料')),
             ('quality', ('品质', '质量', 'IQC', '8D', '不良', 'CPK', 'PPK', '检验', '客诉', '异常', '焊锡不足', '感值公差', '漏感')),
             ('rd', ('研发', 'BOM', '图纸', '设计', '试制', '样机')),
             ('finance', ('财务', '付款', '发票', '对账', '应收', '应付')),
             ('production', ('生产', '产线', '工艺', 'SOP', '治具', '拉载', '焊锡导入')),
             ('delivery', ('交付', '出货', '交货', '发货', '交期')),
             ('sales', ('业务', '客户', '订单', '销售', '合同')),
             ('operations', ('制度', '规范', '权限', 'ERP', '系统', '培训'))]
    fallback = dept if dept in CATEGORIES else 'other'
    for text in (primary, str(row.get('detail') or '').upper()):
        for key, words in rules:
            if any(word in text for word in words):
                return key, True
    return ('quality' if ref.startswith('QI-') else fallback), True


def read_table(table):
    """Read every page in stable primary-key order, failing if storage is unavailable."""
    if not store.ok():
        raise RuntimeError('storage unavailable')
    rows = []
    offset = 0
    while True:
        page = store.select(table, {'select': '*', 'order': 'id.asc',
                                    'limit': '500', 'offset': str(offset)})
        if not isinstance(page, list):
            raise ValueError('invalid table response')
        rows.extend(page)
        if len(page) < 500:
            return rows
        offset += len(page)


def _date(value):
    if not value:
        return None
    try:
        # A date-only ERP deadline includes the whole business day in China.
        text = str(value)
        if len(text) == 10:
            text += 'T23:59:59+08:00'
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except ValueError:
        return None


def _history(row):
    history = []
    for event in row.get('history') or []:
        if not isinstance(event, dict):
            continue
        entry = {key: event[key] for key in ('at', 'kind', 'state', 'text', 'note', 'evidence', 'due_at', 'waiting_on', 'by')
                 if key in event}
        if event.get('kind') in ('progress','progress-evidence') and event.get('source'):
            try:
                entry['source'] = task_progress.normalize_source(event['source'])
            except ValueError:
                # Invalid historical provenance is not a verified communication receipt.
                pass
        history.append(entry)
    return history


def _progress_evidence(row):
    """Project sourced reports without turning ordinary notes into communication evidence."""
    evidence = {}
    for event in row['history']:
        source = event.get('source')
        if event.get('kind') not in ('progress','progress-evidence') or not source or not event.get('text'):
            continue
        key = json.dumps([row['ref'], source['channel'], source['source_id']], ensure_ascii=False)
        item_id = 'progress:' + hashlib.sha256(key.encode()).hexdigest()
        item = {'id': item_id, 'source': source, 'text': event['text'], 'at': event.get('at'),
                'reported_at': event.get('at'), 'occurred_at': source.get('occurred_at'),
                'by': event.get('by'), 'waiting_on': event.get('waiting_on') or ''}
        current = evidence.get(item_id)
        if current is None or (_date(item['at']) or datetime.min.replace(tzinfo=timezone.utc)) >= (
                _date(current['at']) or datetime.min.replace(tzinfo=timezone.utc)):
            evidence[item_id] = item
    return sorted(evidence.values(), key=lambda event: _date(event['at']) or datetime.min.replace(tzinfo=timezone.utc))


def _latest(*values):
    """Compare persisted timestamps with their timezone offsets intact."""
    return max(filter(None, values), key=lambda value: _date(value) or datetime.min.replace(tzinfo=timezone.utc), default=None)


def project(source, row, now):
    """Expose business progress without session prompts, transport secrets, or model judgments."""
    erp = source == 'erp'
    category, inferred = category_of(source, row)
    inquiry = source == 'inquiry'
    state = row.get('status') if erp or inquiry else row.get('state')
    state = state or 'open'
    evidence = row.get('done_note') if erp else row.get('close_reason')
    if inquiry:
        # A returned answer is evidence of a reply, not evidence of resolution.
        status = {'answered': 'answered', 'closed': 'review', 'declined': 'dropped'}.get(state, 'waiting')
    elif state in ('done', 'closed'):
        status = 'done' if erp else ('verified' if source == 'dsh' and evidence else 'review')
    else:
        status = state if state in ('open', 'promised', 'waiting', 'proposed', 'dropped') else 'review'
    due = row.get('due_date') if erp else row.get('due_at')
    active = status not in ('done', 'verified', 'dropped', 'review')
    deadline = _date(due)
    history = _history(row)
    if erp:
        history = [{'at': row.get('created_at'), 'kind': '登记任务', 'text': row.get('detail') or row.get('title')}]
        if row.get('done_at'):
            history.append({'at': row['done_at'], 'kind': 'ERP 登记完成', 'text': evidence or '未填写完成说明'})
        if row.get('ai_note'):
            history.append({'at': row.get('updated_at'), 'kind': '任务备注', 'text': row['ai_note']})
    if inquiry:
        history = [{'at': row.get('created_at'), 'kind': '发起问询', 'text': row.get('question')}]
        if row.get('answer'):
            history.append({'at': row.get('answered_at'), 'kind': '对方回复', 'text': row['answer']})
    if not inquiry and row.get('close_reason'):
        history.append({'at': row.get('closed_at'), 'kind': '台账关闭说明', 'text': row['close_reason']})
    ref = row.get('task_no') if erp else (row.get('thread_no') if inquiry else row.get('ref'))
    reconciliation = re.search(r'【重复登记归并】主任务 (T-\d{8}-\d+)', row.get('ai_note') or '') if erp and state == 'dropped' else None
    return {'id': source + ':' + str(row['id']), 'sources': [source],
        'superseded_by': reconciliation.group(1) if reconciliation else None,
        'created_at': row.get('created_at') or row.get('opened_at'),
        'aliases': [], 'communications': [],
        'matter_key': 'ref:' + str(ref).strip() if ref else source + ':' + str(row['id']),
        'category': category, 'category_inferred': inferred,
        'ref': row.get('task_no') if erp else (row.get('thread_no') if inquiry else row.get('ref')),
        'related_ref': row.get('context_ref') if inquiry else (row.get('ref') if erp else None),
        'title': row.get('question') if inquiry else row.get('title'),
        'owner': row.get('owner') if erp else (row.get('to_name') if inquiry else row.get('owner_name')),
        'owner_email': row.get('to_email') if inquiry else row.get('owner_email'),
        'status': status, 'source_state': state, 'due_at': due,
        'overdue': bool(active and deadline and deadline < now),
        'next_nudge_at': row.get('next_nudge_at') if active else None,
        'last_nudge_at': row.get('last_reminded_at') if erp else row.get('last_nudge_at'),
        'nudge_count': row.get('remind_count') if erp else row.get('nudge_count'),
        'updated_at': row.get('updated_at') or row.get('answered_at') or row.get('closed_at')
                      or (history[-1].get('at') if history else None) or row.get('created_at') or row.get('opened_at'),
        'detail': row.get('detail') if erp else None, 'answer': row.get('answer') if inquiry else None,
        'scope_hint': next((line for line in [str(row.get('detail') or '').split('\n', 1)[0]]
                            if line == '事项归属：系统' or line.startswith(('归属产品料号：', '归属新品项目：'))), ''),
        'evidence': evidence, 'history': history}


def _normalized(value):
    """Ignore presentation spacing and Unicode width, preserving words and identifiers."""
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or ''))).casefold()


def _business_refs(value):
    """Extract complete supported ERP document numbers, never a meeting or supplier name."""
    return set(re.findall(r'(?<![\w-])(?:\d{8}-(?:PO|RO)|(?:QI|T|Q|RTN|ASN)-\d{8}-\d+)(?![\w-])',
                          str(value or '').upper()))


def _merge_progress(target, row):
    """Keep source histories and reminder receipts when two records describe one responsibility."""
    target['sources'] = list(dict.fromkeys(target['sources'] + row['sources']))
    target['history'].extend({**h, 'source_ref': row['ref']} for h in row['history'])
    target['history'].sort(key=lambda h: _date(h.get('at')) or datetime.min.replace(tzinfo=timezone.utc))
    target['updated_at'] = _latest(target['updated_at'], row['updated_at'])
    target['last_nudge_at'] = _latest(target['last_nudge_at'], row['last_nudge_at'])
    target['nudge_count'] = max(target['nudge_count'] or 0, row['nudge_count'] or 0)


def consolidate(items, now):
    """Count work once; attach inquiries separately without transferring ownership or completion.

    Duplicate ERP tasks require the same nonempty title, owner, context and China
    creation day. Different explicit business numbers and undated records stay separate.
    Inquiry topics must each resolve to exactly one matter; ambiguous topics remain visible
    in unassigned communications. All matching is deterministic and performs no writes.
    """
    work = [r for r in items if r['sources'] != ['inquiry']]
    inquiries = [r for r in items if r['sources'] == ['inquiry']]
    by_number = {(r['ref'], r['owner']): r for r in work if 'erp' in r['sources']}
    superseded = set()
    for row in work:
        target = by_number.get((row['superseded_by'], row['owner'])) if row.get('superseded_by') else None
        if target and target is not row and not target.get('superseded_by') and all(
                _normalized(target[k]) == _normalized(row[k]) for k in ('title', 'related_ref')):
            target['aliases'].append({'ref': row['ref'], 'id': row['id'], 'status': row['status'],
                                      'due_at': row['due_at'], 'reason': '已归并至主任务，停止单独跟进'})
            _merge_progress(target, row)
            superseded.add(row['id'])
    work = [r for r in work if r['id'] not in superseded]
    tasks = sorted((r for r in work if 'erp' in r['sources']),
                   key=lambda r: (r['created_at'] or '9999', r['ref'] or r['id']))
    duplicates, removed = {}, set()
    for task in tasks:
        created = _date(task['created_at'])
        # A matching meeting is evidence of identity only with the exact subject,
        # assignee and creation day; broad topic similarity is insufficient.
        if not all((task['title'], task['owner'], task['related_ref'], created)):
            continue
        day = created.astimezone(timezone(timedelta(hours=8))).date().isoformat()
        key = (_normalized(task['title']), task['owner'], _normalized(task['related_ref']), day, task['scope_hint'])
        target = duplicates.get(key)
        if not target:
            duplicates[key] = task
            continue
        target['aliases'].append({'ref': task['ref'], 'id': task['id'], 'status': task['status'],
                                  'due_at': task['due_at'], 'reason': '同日、同事项、同负责人、同来源'})
        _merge_progress(target, task)
        # A deadline supplement does not change work completion. An unresolved copy
        # keeps the responsibility open even if another copy was marked complete.
        if task['status'] not in ('done', 'verified', 'dropped', 'proposed'):
            target['status'] = task['status']
        if task['due_at']:
            target['due_at'] = task['due_at']
        target['overdue'] = bool(target['status'] not in ('done', 'verified', 'dropped', 'review')
                                 and _date(target['due_at']) and _date(target['due_at']) < now)
        removed.add(task['id'])
    work = [r for r in work if r['id'] not in removed]
    # Exact document numbers in task subjects join existing document matters, not
    # every work item that happens to mention the same supplier or project.
    documents = {r['ref'] for r in work if r['ref'] and _business_refs(r['ref']) == {r['ref']}
                 and not r['ref'].startswith(('T-', 'Q-'))}
    for row in work:
        refs = _business_refs(row['related_ref']) | _business_refs(row['title'])
        if len(refs) == 1 and refs <= documents:
            row['matter_key'] = 'ref:' + next(iter(refs))
        row['supplier'], row['project'] = None, None
        if row['ref'] and re.fullmatch(r'\d{8}-(?:PO|RO)', row['ref']):
            supplier = re.search(re.escape(row['ref']) + r'\s+(.+?)\s+剩\s*\d', row['title'] or '')
            project = re.search(r'影响\s+([A-Z][A-Z0-9-]+)\s+缺口', row['title'] or '')
            row['supplier'] = supplier.group(1) if supplier else None
            row['project'] = project.group(1) if project else None
    unassigned = []
    for inquiry in inquiries:
        topics = [t.strip() for t in re.split(r'\s+/\s+|[；;]', inquiry['related_ref'] or '') if t.strip()]
        targets, unmatched = {}, []
        for topic in topics:
            normalized = _normalized(topic)
            matches = {}
            for row in work:
                refs = {row['ref'], *(a['ref'] for a in row['aliases'])}
                exact = topic in refs or ('ref:' + topic == row['matter_key'])
                contextual = normalized and normalized == _normalized(row['related_ref'])
                if exact or contextual:
                    matches.setdefault(row['matter_key'], row)
            if len(matches) == 1:
                targets.update(matches)
            else:
                unmatched.append(topic)
        if unmatched or not targets:
            unassigned.append({**inquiry, 'unmatched_topics': unmatched,
                               'linked_refs': []})
        else:
            for row in targets.values():
                row['communications'].append(inquiry)
    return work, unassigned


def build(native_read, now=None):
    """Aggregate independent sources and report unavailable sources explicitly, without writes."""
    now = now or datetime.now(timezone.utc)
    rows, sources = [], []
    for source, reader in [('erp', lambda: read_table('harness_task')),
                           ('legacy', lambda: read_table('coo_open_item')),
                           ('inquiry', lambda: read_table('ai_inquiry')),
                           ('dsh', native_read)]:
        try:
            data = reader()
            projected = [project(source, row, now) for row in data]
            rows.extend(projected)
            sources.append({'id': source, 'ok': True, 'count': len(data)})
        except Exception:
            # Remote errors can contain credentials or private request data.
            sources.append({'id': source, 'ok': False, 'count': None, 'error': '读取失败，请稍后刷新或联系管理员'})
    # Follow-up receipts first join their original task number and assignee.
    tasks = {(r['ref'], r['owner']): r for r in rows if r['sources'] == ['erp'] and r['owner']}
    merged = []
    for row in rows:
        target = tasks.get((row['ref'], row['owner'])) if row['sources'][0] in ('legacy', 'dsh') else None
        if target:
            _merge_progress(target, row)
            if row['next_nudge_at'] and target['status'] in ('open', 'proposed'):
                target['next_nudge_at'] = row['next_nudge_at']
            if row['due_at'] and not target['due_at'] and target['status'] == 'open' and row['status'] in ('open', 'promised', 'waiting'):
                target['due_at'] = row['due_at']
                target['overdue'] = row['overdue']
            if row['status'] == 'promised' and target['status'] == 'open':
                target['status'] = 'promised'
            if row['status'] == 'waiting' and target['status'] == 'open':
                target['status'] = 'waiting'
        else:
            merged.append(row)
    merged, communications = consolidate(merged, now)
    for row in merged:
        row['progress_evidence'] = _progress_evidence(row)
    merged.sort(key=lambda r: (not r['overdue'], r['status'] in ('done', 'verified', 'dropped'),
                               r['due_at'] or '9999', r['id']))
    return {'success': True, 'read_at': now.isoformat(), 'partial': any(not s['ok'] for s in sources),
            'sources': sources, 'items': merged, 'unassigned_communications': communications}
