"""Versioned supplier consolidations replace only covered outstanding supply.

Original purchase identities and warehouse receipts remain authoritative. The
receipt allocation below is a planning calculation, not proof of which CGDD
batch physically arrived.
"""
import copy
import math
import re
from datetime import date, datetime, timezone, timedelta
from uuid import UUID, uuid4

from po_references import kingdee_order_nos

TABLE = 'po_replan'
RPC = 'replace_po_replan'
MAX_LINES = 2000
MAX_COVERAGE = 5000
MAX_TRACE_NUMBERS = 100
MAPPING_STATUSES = {'matched', 'inferred', 'pending', 'conflict', 'legacy_group'}


class ReplanError(ValueError):
    """A rejected or unavailable consolidation with an explicit API status."""
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _text(value, name, limit=2000, required=False):
    if value is None:
        value = ''
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ReplanError(f'{name} 必须是明确文本且不超过 {limit} 字符')
    return value.strip()


def _qty(value, name, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReplanError(f'{name} 必须是有限数量')
    number = float(value)
    if not math.isfinite(number) or number < 0 or (positive and number <= 0):
        raise ReplanError(f'{name} 必须是{"正" if positive else "非负"}有限数量')
    return number


def _day(value, name, required=False):
    if value in (None, '') and not required:
        return None
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError()
    except ValueError as exc:
        raise ReplanError(f'{name} 必须是 YYYY-MM-DD') from exc
    return value


def _due(value):
    if value is None:
        return None
    if type(value) is not int or value < 0 or value > 253402300799000:
        raise ReplanError('计划交期必须是有效毫秒日期或 null')
    return value


def _original_numbers(value, name):
    """Validate explicit historical PO references without deriving coverage."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_TRACE_NUMBERS:
        raise ReplanError(f'{name}必须是明确文本列表且不超过{MAX_TRACE_NUMBERS}项')
    numbers = []
    for raw in value:
        number = _text(raw, name, 128, True)
        if not re.fullmatch(r'[0-9]{1,12}(?:-PO)?', number):
            raise ReplanError(f'{name}必须是合法旧采购编号，不能填写说明或候选猜测')
        if number not in numbers:
            numbers.append(number)
    return numbers


def validate_plan(payload):
    """Normalize an explicit source plan without inferring a PO/material mapping."""
    if not isinstance(payload, dict):
        raise ReplanError('采购重排计划必须是对象')
    try:
        ident = str(UUID(str(payload.get('id'))))
    except ValueError as exc:
        raise ReplanError('采购重排计划 ID 无效') from exc
    out = {'id': ident, 'source_label': _text(payload.get('source_label'), '来源', 500, True),
           'source_sha256': _text(payload.get('source_sha256'), '来源SHA256', 64, True),
           'source_date': _day(payload.get('source_date'), '来源日期', True),
           'supplier_rid': _text(payload.get('supplier_rid'), '供应商ID', 128, True),
           'supplier_name': _text(payload.get('supplier_name'), '供应商', 200, True)}
    if not re.fullmatch(r'[0-9a-f]{64}', out['source_sha256']):
        raise ReplanError('来源SHA256必须是64位小写十六进制')
    coverage, lines = payload.get('covered_orders'), payload.get('lines')
    if (not isinstance(coverage, list) or not coverage or len(coverage) > MAX_COVERAGE
            or not isinstance(lines, list) or not lines or len(lines) > MAX_LINES):
        raise ReplanError('必须明确提供覆盖旧采购行与新计划明细，且不超过容量限制')
    keys, normalized_coverage = set(), []
    for entry in coverage:
        if not isinstance(entry, dict):
            raise ReplanError('覆盖旧采购行必须是对象')
        item = {key: _text(entry.get(key), key, 128, True)
                for key in ('po_record_id', 'po_no', 'subitem_record_id', 'zb')}
        item['baseline_received'] = _qty(entry.get('baseline_received'), '覆盖基准已收')
        key = (item['po_record_id'], item['subitem_record_id'])
        if key in keys or not re.fullmatch(r'ZBR?-[0-9]{6}', item['zb']):
            raise ReplanError('覆盖旧采购行重复或ZB料号无效')
        keys.add(key)
        normalized_coverage.append(item)
    material_zbs = {item['subitem_record_id']: item['zb'] for item in normalized_coverage}
    if any(material_zbs[item['subitem_record_id']] != item['zb'] for item in normalized_coverage):
        raise ReplanError('同一物料ID不能对应不同ZB')
    normalized_lines, ids, source_rows = [], set(), set()
    for line in lines:
        if not isinstance(line, dict):
            raise ReplanError('新计划明细必须是对象')
        item = {key: _text(line.get(key), key, 128 if key != 'material_name' else 500,
                           key in ('id', 'subitem_record_id', 'zb', 'unit'))
                for key in ('id', 'subitem_record_id', 'zb', 'material_code', 'material_name', 'unit')}
        if item['id'] in ids or material_zbs.get(item['subitem_record_id']) != item['zb']:
            raise ReplanError('新计划行ID重复或物料未在明确覆盖范围内')
        ids.add(item['id'])
        source_row = line.get('source_row')
        if type(source_row) is not int or source_row <= 0 or source_row in source_rows:
            raise ReplanError('来源行必须是唯一正整数，同一来源行不能重复计量')
        source_rows.add(source_row)
        item.update(source_row=source_row, source_qty=_qty(line.get('source_qty'), '来源数量'),
                    qty=_qty(line.get('qty'), '新计划数量', True),
                    order_date=_day(line.get('order_date'), '下单日期'),
                    reply=_text(line.get('reply'), '供应商回复', 10000),
                    our_reply=_text(line.get('our_reply'), '我方回复', 10000),
                    status=_text(line.get('status'), '状态', 200),
                    kingdee_order_nos=kingdee_order_nos(line.get('kingdee_order_nos')))
        item['baseline_consumed_qty'] = _qty(line.get('baseline_consumed_qty', 0), '已核实基准到货')
        if item['baseline_consumed_qty'] > item['qty'] + 1e-6:
            raise ReplanError('已核实基准到货不能超过新计划数量')
        for key in ('reported_shipped_qty', 'reported_unshipped_qty'):
            item[key] = _qty(line[key], key) if line.get(key) is not None else None
        originals = _original_numbers(line.get('original_order_nos'), '原采购编号')
        mapping_status = line.get('mapping_status')
        if mapping_status is None:
            mapping_status = 'legacy_group' if len(originals) > 1 else 'inferred' if originals else 'pending'
        if not isinstance(mapping_status, str) or mapping_status not in MAPPING_STATUSES:
            raise ReplanError('旧新采购对应状态必须是matched/inferred/pending/conflict/legacy_group')
        if mapping_status in ('matched', 'inferred') and not originals:
            raise ReplanError('已对应或推定对应必须有明确行级旧采购编号')
        if mapping_status == 'pending' and originals:
            raise ReplanError('待核项不能填写行级旧号，请将可能来源放入候选编号')
        item.update(original_order_nos=[] if mapping_status == 'legacy_group' else originals,
                    mapping_status=mapping_status,
                    mapping_note=_text(line.get('mapping_note'), '对应说明', 4000),
                    candidate_order_nos=_original_numbers(line.get('candidate_order_nos'), '候选采购编号'))
        if mapping_status == 'legacy_group' and not item['mapping_note']:
            item['mapping_note'] = '旧版本仅登记合单覆盖范围，具体行级对应待核；覆盖旧单见计划头。'
        scheduled = line.get('scheduled') or []
        if not isinstance(scheduled, list) or len(scheduled) > 100:
            raise ReplanError('分批交期必须是列表且不超过100批')
        batches = []
        for batch in scheduled:
            if not isinstance(batch, dict):
                raise ReplanError('分批交期必须是对象')
            precision = batch.get('precision', 'undated')
            due = _due(batch.get('due_ms'))
            if precision not in ('day', 'month', 'undated') or (precision == 'undated' and due is not None):
                raise ReplanError('交期精度必须明确为day/month/undated，未定交期不能带日期')
            batches.append({'qty': _qty(batch.get('qty'), '分批数量', True), 'due_ms': due,
                            'date_text': _text(batch.get('date_text'), '交期原文', 2000), 'precision': precision})
        if sum(batch['qty'] for batch in batches) > item['qty'] + 1e-6:
            raise ReplanError('分批数量不能超过新计划数量')
        item['scheduled'] = batches
        normalized_lines.append(item)
    if set(material_zbs) - {line['subitem_record_id'] for line in normalized_lines}:
        raise ReplanError('被覆盖的每个物料都必须有新计划行，不能静默丢失供给')
    out.update(covered_orders=normalized_coverage, lines=normalized_lines)
    return out


def get_active_replans(sb=None):
    """Read every active version or fail explicitly instead of restoring old supply."""
    try:
        rows = (sb or _sb()).table(TABLE).select('*').eq('active', True).order('created_at').execute().data or []
        return [{**row, **validate_plan(row)} for row in rows]
    except ReplanError:
        raise
    except Exception as exc:
        raise ReplanError('采购重排计划读取失败；请核对 po_replan.sql，不能退回旧采购供给', 503) from exc


def replace_plan(payload, *, expected_version=None, operation_id, actor, sb=None):
    """Install a source version atomically; retain previous versions and exact retries."""
    normalized = validate_plan(payload)
    if type(expected_version) is not int and expected_version is not None:
        raise ReplanError('必须提供明确计划版本')
    if expected_version is not None and expected_version <= 0:
        raise ReplanError('计划版本必须是正整数')
    who = _text(actor, '操作人', 300, True)
    try:
        operation = str(UUID(str(operation_id)))
    except ValueError as exc:
        raise ReplanError('采购重排操作ID无效') from exc
    try:
        response = (sb or _sb()).rpc(RPC, {'p_id': normalized['id'], 'p_expected_version': expected_version,
            'p_operation_id': operation, 'p_payload': normalized, 'p_actor': who}).execute().data
    except Exception as exc:
        if isinstance(exc, ReplanError):
            raise
        code = str(getattr(exc, 'code', ''))
        status = 409 if code in ('40001', '23505') else 503
        raise ReplanError(str(exc) if status == 409 else '采购重排版本未确认保存，请刷新核对 po_replan.sql 后重试', status) from exc
    if not isinstance(response, dict) or response.get('id') != normalized['id']:
        raise ReplanError('采购重排版本保存回执不完整，请刷新核对', 503)
    return response


def update_line(plan_id, line_id, body, expected_version, actor, sb=None):
    """Edit explicit quantities/dates/replies through the same versioned commit."""
    if not isinstance(body, dict) or not body or set(body) - {'qty', 'due_ms', 'reply', 'our_reply', 'delivery_progress', 'scheduled'}:
        raise ReplanError('只允许修改重排计划数量、交期和回复')
    plans = [row for row in get_active_replans(sb) if row['id'] == plan_id]
    if len(plans) != 1:
        raise ReplanError('有效采购重排计划不存在或不唯一', 404)
    plan = copy.deepcopy(plans[0])
    if plan.get('version') != expected_version:
        raise ReplanError('采购重排计划已变化，请刷新后重试', 409)
    lines = [line for line in plan['lines'] if line['id'] == str(line_id)]
    if len(lines) != 1:
        raise ReplanError('采购重排行不存在或不唯一', 404)
    line = lines[0]
    old_qty = line['qty']
    if 'qty' in body:
        line['qty'] = _qty(body['qty'], '新计划数量', True)
        if len(line['scheduled']) == 1 and abs(line['scheduled'][0]['qty'] - old_qty) < 1e-6:
            line['scheduled'][0]['qty'] = line['qty']
    for key in ('reply', 'our_reply', 'scheduled'):
        if key in body:
            line[key] = body[key]
    if 'delivery_progress' in body:
        line['our_reply'] = body['delivery_progress']
    if 'due_ms' in body:
        due = _due(body['due_ms'])
        line['scheduled'] = [{'qty': line['qty'], 'due_ms': due, 'date_text':
            datetime.fromtimestamp(due / 1000, timezone(timedelta(hours=8))).date().isoformat() if due is not None else '',
            'precision': 'day' if due is not None else 'undated'}]
    return replace_plan(plan, expected_version=expected_version, operation_id=str(uuid4()), actor=actor, sb=sb)


def project_replans(plans, received_by_po_mat, received_by_po=None):
    """Build canonical supply and allocate only receipts after each frozen baseline.

    Dated batches consume new receipts before undated batches. No allocation is
    inferred across different materials, suppliers or plan versions.
    """
    covered, covered_nos, lines_out, supply, adjustments = set(), set(), [], [], []
    for stored in plans:
        plan = {**stored, **validate_plan(stored)}
        plan_covered_nos = list(dict.fromkeys(entry['po_no'] for entry in plan['covered_orders']))
        covered_nos.update(plan_covered_nos)
        received = {}
        for entry in plan['covered_orders']:
            key = (entry['po_record_id'], entry['subitem_record_id'])
            if key in covered:
                raise ReplanError('有效采购重排计划覆盖同一旧采购物料行，请核对版本', 409)
            covered.add(key)
            by_mat = received_by_po_mat.get(entry['po_record_id']) or {}
            current = float(by_mat.get(entry['subitem_record_id'], 0) or 0)
            if not math.isfinite(current) or current < 0:
                raise ReplanError('采购收货归集数据无效，请核对', 503)
            delta = max(current - entry['baseline_received'], 0)
            received[entry['subitem_record_id']] = received.get(entry['subitem_record_id'], 0) + delta
            if current < entry['baseline_received'] - 1e-6:
                adjustments.append({'plan_id': plan['id'], 'po_record_id': entry['po_record_id'],
                    'subitem_record_id': entry['subitem_record_id'], 'baseline_received': entry['baseline_received'],
                    'current_received': current, 'warning': '当前实收低于启用基准，待人工复核；未增加重排供给'})
        projected, batches = [], []
        for index, line in enumerate(plan['lines']):
            row = {**copy.deepcopy(line), 'replan_id': plan['id'], 'replan_version': stored.get('version'),
                   'covered_order_nos': plan_covered_nos,
                   'supplier': plan['supplier_name'], 'supplier_rid': plan['supplier_rid'],
                   'effective_qty': line['qty'], 'received_since_activation': 0.0, 'scheduled': [],
                   '_baseline_left': line['baseline_consumed_qty']}
            projected.append(row)
            explicit = sum(batch['qty'] for batch in line['scheduled'])
            scheduled = copy.deepcopy(line['scheduled'])
            if explicit < line['qty'] - 1e-6:
                scheduled.append({'qty': line['qty'] - explicit, 'due_ms': None,
                                  'date_text': '', 'precision': 'undated'})
            for sequence, batch in enumerate(scheduled):
                batches.append((batch['due_ms'] is None, batch['due_ms'] or 0, index, sequence, batch))
        for _, _, index, sequence, batch in sorted(batches, key=lambda item: item[:4]):
            row = projected[index]
            rid = row['subitem_record_id']
            baseline = min(row['_baseline_left'], batch['qty'])
            row['_baseline_left'] -= baseline
            allocated = min(received.get(rid, 0), batch['qty'] - baseline)
            received[rid] = max(received.get(rid, 0) - allocated, 0)
            remain = batch['qty'] - baseline - allocated
            row['received_since_activation'] += allocated
            row['effective_qty'] -= baseline + allocated
            row['scheduled'].append({**batch, 'received': baseline + allocated,
                'baseline_received': baseline, 'received_since_activation': allocated,
                'remain': remain, 'sequence': sequence + 1})
            if remain > 1e-6:
                supply.append({'zb': row['zb'], 'subitem_record_id': rid,
                    'po_no': ','.join(row['kingdee_order_nos']), 'po_record_id': f"replan:{plan['id']}:{row['id']}",
                    'kingdee_order_nos': row['kingdee_order_nos'], 'original_order_nos': row['original_order_nos'],
                    'mapping_status': row['mapping_status'], 'mapping_note': row['mapping_note'],
                    'candidate_order_nos': row['candidate_order_nos'], 'covered_order_nos': plan_covered_nos,
                    'old_order_nos': row['original_order_nos'], 'replan_id': plan['id'], 'line_id': row['id'],
                    'source_row': row['source_row'], 'unit': row['unit'], 'supplier_rid': plan['supplier_rid'],
                    'ordered': batch['qty'], 'received': baseline + allocated, 'remain': remain, 'due': batch['due_ms'],
                    'precision': batch['precision'], 'date_text': batch['date_text'], 'supplier': plan['supplier_name'],
                    'arrival_status': row['status'] or '未到货', 'concession': False, 'is_replan': True})
        for rid, excess in received.items():
            if excess > 1e-6:
                adjustments.append({'plan_id': plan['id'], 'subitem_record_id': rid,
                    'excess_received': excess, 'warning': '启用后新增实收超出重排数量，供给归零并待核对'})
        for row in projected:
            row.pop('_baseline_left')
        lines_out.extend(projected)
    covered_zbs = {(entry['po_record_id'], entry['zb']) for plan in plans for entry in plan['covered_orders']}
    return {'covered_keys': covered, 'covered_zb_keys': covered_zbs,
            'covered_order_nos': covered_nos,
            'covered_order_ids': {key[0] for key in covered},
            'lines': lines_out, 'supply': supply, 'adjustments': adjustments}
