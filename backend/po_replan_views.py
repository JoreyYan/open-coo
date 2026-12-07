"""Project one supplier consolidation into procurement and supplier views."""
from collections import defaultdict
from datetime import datetime, timezone, timedelta

from po_qty import _text, link_ids, po_lines
from po_replan import get_active_replans, project_replans

CHINA = timezone(timedelta(hours=8))


def _record_links(value):
    """Read local ERP stored link IDs or the assembled link-field response."""
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    return link_ids(value)


def received_maps(plans, warehouse, native_pos):
    """Resolve real PO receipts; native totals and warehouse rows are not added twice."""
    totals, materials = defaultdict(float), defaultdict(lambda: defaultdict(float))
    for record in warehouse:
        fields = record.get('fields') or {}
        if '[已撤销]' in _text(fields.get('批次备注')):
            continue
        try:
            qty = float(_text(fields.get('入库数量')) or 0)
        except ValueError:
            continue
        mids = _record_links(fields.get('物料'))
        for pid in _record_links(fields.get('关联采购订单')):
            totals[pid] += qty
            if mids:
                materials[pid][mids[0]] += qty
    keys, covered_codes = defaultdict(set), defaultdict(set)
    for plan in plans:
        for entry in plan['covered_orders']:
            keys[entry['po_record_id']].add(entry['subitem_record_id'])
            covered_codes[entry['po_record_id']].add(entry['zb'])
    for record in native_pos:
        rid, fields = record['record_id'], record.get('fields') or {}
        if rid not in keys or len(keys[rid]) != 1:
            continue
        source_lines = fields.get('_pdf_lines') or []
        codes = {line.get('zb_code') or line.get('rd_code') for line in source_lines} if source_lines else set(fields.get('_zb_codes') or [])
        if codes != covered_codes[rid] or len(codes) != 1:
            continue
        qty = float(fields.get('实际到货数量') or 0)
        mid = next(iter(keys[rid]))
        totals[rid] = max(totals[rid], qty)
        materials[rid][mid] = max(materials[rid][mid], qty)
    return materials, totals


def read_projection(warehouse, native_pos, plans=None):
    """Return the shared active plan projection using already loaded real receipts."""
    plans = get_active_replans() if plans is None else plans
    by_mat, totals = received_maps(plans, warehouse, native_pos)
    return project_replans(plans, by_mat, totals)


def execution_rows(projection):
    """Show source order quantities separately from the remaining planned supply."""
    rows = []
    for line in projection['lines']:
        schedules = [{**batch, 'due_date_text':
            datetime.fromtimestamp(batch['due_ms'] / 1000, CHINA).date().isoformat()
            if batch['due_ms'] is not None else ''} for batch in line['scheduled']]
        dates = [batch['due_ms'] for batch in schedules if batch['remain'] > 0 and batch['due_ms'] is not None]
        replies = [line['reply'], line['our_reply']]
        if line.get('reported_shipped_qty') is not None:
            left = line.get('reported_unshipped_qty')
            replies.append(f"供应商已报发货 {line['reported_shipped_qty']:g}pcs" + (f"；剩余未发 {left:g}pcs" if left is not None else ''))
        date_notes = ['%gpcs：%s' % (batch['remain'], batch['date_text'] or '交期待定') for batch in schedules if batch['remain'] > 0]
        if date_notes:
            replies.append('分批计划：' + '；'.join(date_notes))
        received = line['qty'] - line['effective_qty']
        rows.append({
            'record_id': f"replan:{line['replan_id']}:{line['id']}",
            'order_no': ' / '.join(line['kingdee_order_nos']),
            'original_order_nos': line['original_order_nos'],
            'kingdee_order_nos': line['kingdee_order_nos'],
            'mapping_status': line['mapping_status'], 'mapping_note': line['mapping_note'],
            'candidate_order_nos': line['candidate_order_nos'],
            'covered_order_nos': line['covered_order_nos'],
            'item_desc': line['material_name'], 'material_code': line['zb'],
            'unit': line['unit'],
            'qty': f"{line['qty']:g}", 'source_qty': line['source_qty'],
            'order_date_text': line['order_date'] or '',
            'order_date_ms': int(datetime.fromisoformat(line['order_date']).replace(tzinfo=CHINA).timestamp() * 1000) if line['order_date'] else None,
            'delivery_date_ms': min(dates) if dates else None,
            'due_date_text': datetime.fromtimestamp(min(dates) / 1000, CHINA).date().isoformat() if dates else '',
            'delivery_progress': '\n'.join(reply for reply in replies if reply),
            'supplier_reply': line['reply'], 'our_reply': line['our_reply'],
            'arrival_status': '计划已核销' if line['effective_qty'] <= 0 else line['status'] or '未到货',
            'actual_qty': f'{received:g}' if received else '', 'actual_date': '',
            'open_qty': line['effective_qty'], 'open_lines': None,
            'supplier': line['supplier'], 'service_project': line['material_name'],
            'pdf_file_token': '', 'is_replan': True, 'replan_version': line['replan_version'],
            'source_row': line['source_row'], 'scheduled': schedules,
            'reported_shipped_qty': line.get('reported_shipped_qty'),
            'reported_unshipped_qty': line.get('reported_unshipped_qty'),
            'receipt_basis': '基准实收及启用后实收按物料分配核销',
        })
    return rows


def fully_covered_orders(projection, purchases):
    """Archive a whole PO only when every actual material line is covered."""
    candidates = projection['covered_order_nos']
    covered = projection['covered_keys']
    covered_zbs = projection['covered_zb_keys']
    results = defaultdict(list)
    for record in purchases:
        fields, rid = record.get('fields') or {}, record['record_id']
        number = _text(fields.get('订单号')).strip()
        if number not in candidates:
            continue
        if fields.get('_erp_po'):
            source = fields.get('_pdf_lines') or []
            codes = [line.get('zb_code') or line.get('rd_code') for line in source] if source else fields.get('_zb_codes') or []
            results[number].append(bool(codes) and all((rid, code) in covered_zbs for code in codes))
        else:
            lines = po_lines(fields)
            results[number].append(bool(lines) and all(mid and (rid, mid) in covered for mid, _ in lines))
    return {number for number, checks in results.items() if checks and all(checks)}


def overlay_execution(execution, projection, purchases=None):
    """Retain old PO rows as history and display the replacement source lines once."""
    source_nos = projection['covered_order_nos']
    complete = fully_covered_orders(projection, purchases or [])
    relations = defaultdict(list)
    for line in projection['lines']:
        if line['mapping_status'] in ('matched', 'inferred'):
            for original in line['original_order_nos']:
                for number in line['kingdee_order_nos']:
                    if number not in relations[original]:
                        relations[original].append(number)
    out = []
    for row in execution:
        patch = {}
        if row['order_no'] in relations or row['order_no'] in source_nos:
            patch['kingdee_order_nos'] = relations.get(row['order_no'], [])
        if row['order_no'] in complete:
            out.append({**row, **patch, 'superseded_by_replan': True})
        else:
            out.append({**row, **patch, **({'partially_replanned': True} if row['order_no'] in source_nos else {})})
    return out + execution_rows(projection)
