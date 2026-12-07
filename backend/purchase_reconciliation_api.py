"""Read-only reconciliation projection: one row per source ASN, no copied ledger."""
from collections import defaultdict
from decimal import Decimal
from flask import Blueprint, jsonify, current_app
from ww_kitting_api import actor, _sb

purchase_reconciliation_bp = Blueprint('purchase_reconciliation', __name__)


def read_all(sb, table, columns='*'):
    rows, offset = [], 0
    while True:
        page = sb.table(table).select(columns).order('id').range(offset, offset + 499).execute().data or []
        rows.extend(page)
        if len(page) < 500:
            return rows
        offset += 500


def project(asns, inspections):
    groups = defaultdict(dict)
    for item in inspections:
        if item.get('asn_id') and item.get('status') != '已作废':
            groups[item['asn_id']][item['id']] = item
    result, suppliers, seen = [], {}, set()
    for source in asns:
        if source['id'] in seen or source.get('status') in ('已取消', '已作废'):
            continue
        seen.add(source['id'])
        supplier_id = source.get('supplier_record_id') or ''
        # Missing identities stay separate instead of merging different suppliers by name.
        supplier_key = supplier_id or 'missing:' + source['id']
        suppliers[supplier_key] = {'id': supplier_key, 'name': source.get('supplier_name') or '供应商未记录'}
        checks = list(groups[source['id']].values())
        received = sum((Decimal(str(i.get('inbounded_qty') or 0)) for i in checks), Decimal(0))
        unknown = any(i.get('status') == '已入库' and not i.get('inbounded_qty') for i in checks)
        qty = Decimal(str(source.get('total_pcs') or 0))
        pending = any(i.get('status') == '待检' for i in checks)
        inspection_status = '未送检' if not checks else ('待检 / 部分检验' if pending else '已检验')
        stock_status = ('入库处理中' if any(i.get('status') == '入库处理中' for i in checks)
                        else '数量待核对' if unknown
                        else '已全部入库' if qty > 0 and received >= qty
                        else '部分入库' if received > 0 else '未入库')
        result.append({**{k: source.get(k) for k in (
            'id', 'asn_no', 'supplier_name', 'po_no', 'material', 'material_code',
            'created_at', 'status', 'tracking_no', 'remark')},
            'supplier_key': supplier_key, 'kind': source.get('kind') or '采购发货',
            'total_pcs': float(qty), 'inbounded_qty': float(received),
            'inspection_status': inspection_status, 'stock_status': stock_status,
            'inspection_results': ' / '.join(sorted({str(i['result']) for i in checks if i.get('result')})),
            'iqc_count': len(checks)})
    result.sort(key=lambda i: (i.get('created_at') or '', i['id']), reverse=True)
    return result, sorted(suppliers.values(), key=lambda s: (s['name'], s['id']))


@purchase_reconciliation_bp.get('/api/erp/purchase-reconciliation')
def reconciliation():
    try:
        actor()
        sb = _sb()
        items, suppliers = project(read_all(sb, 'supplier_asn'), read_all(
            sb, 'iqc_inspection', 'id,asn_id,status,result,inbounded_qty'))
        response = jsonify(success=True, items=items, suppliers=suppliers)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 401
    except Exception:
        current_app.logger.exception('Purchase reconciliation read failed')
        return jsonify(success=False, error='采购对账读取失败，请稍后重试'), 503
