"""Authoritative receipt snapshots for ASN capacity. Unknown receipts stay conservative."""
import math
import re
from uuid import UUID
from po_qty import po_line_rows, link_ids, _text


def amount(value):
    n = float(value or 0)
    if not math.isfinite(n) or n < 0:
        raise ValueError('数量必须是有效的非负数')
    return n


def read_rows(query):
    rows = []
    while True:
        page = query.order('id').range(len(rows), len(rows) + 499).execute().data or []
        rows.extend(page)
        if len(page) < 500:
            return rows


def capacity(sb, po, line, code, ordered, received, stock, row=None):
    if not code:
        raise ValueError('物料编码缺失，无法核对申报占用，请先补齐采购物料编码')
    result = sb.rpc('reserve_supplier_asn', {
        'p_po': po, 'p_line': int(line), 'p_code': code,
        'p_ordered': amount(ordered), 'p_received': amount(received),
        'p_stock_by_asn': stock, 'p_row': row,
    }).execute().data
    if not isinstance(result, dict):
        raise ValueError('占用数量校验未返回有效结果，请联系管理员')
    return result


def snapshot(po, fields, batches, material_id, line_no, erp_lines=None, erp_receipts=None):
    if fields.get('是否到货') == '全部到货' or '[已取消' in _text(fields.get('备注')) or fields.get('草单状态') == '已驳回':
        raise ValueError('采购单已收齐、取消或驳回，不能继续申报')
    if erp_lines is not None:
        selected = next((x for x in erp_lines if int(x.get('line_no') or 1) == line_no), None)
        if not selected: raise ValueError('采购物料行不存在')
        code = selected.get('zb_code') or selected.get('rd_code') or ''
        if not code or sum(1 for x in erp_lines if (x.get('zb_code') or x.get('rd_code')) == code) != 1:
            raise ValueError('采购单物料行编码缺失或重复，请先核对')
        movements = [x for x in (erp_receipts or []) if x.get('material_code') == code]
        received = sum(amount(x.get('qty')) for x in movements)
        return {'line':line_no,'ordered':amount(selected.get('qty')),'received':received,
                'stock':{'__iqc_receipt_pool':received},'code':code}
    linked = [b['fields'] for b in batches if po in link_ids(b.get('fields',{}).get('关联采购订单'))
              and '[已撤销]' not in _text(b.get('fields',{}).get('批次备注'))]
    total = sum(amount(_text(b.get('入库数量'))) for b in linked)
    by_mat = {}
    for b in linked:
        ids = link_ids(b.get('物料'))
        if ids: by_mat[ids[0]] = by_mat.get(ids[0],0) + amount(_text(b.get('入库数量')))
    lines = po_line_rows(fields,total,by_mat)
    selected = [x for x in lines if x['material_record_id'] == material_id]
    if len(selected) != 1:
        raise ValueError('采购物料行无法唯一确认，请先核对采购单')
    ln = selected[0]; stock = {}
    for b in linked:
        if len(lines) > 1 and material_id not in link_ids(b.get('物料')): continue
        refs = set(re.findall(r'ASN-\d{8}-\d+', _text(b.get('批次备注')) + ' ' + _text(b.get('备注'))))
        if len(refs) == 1:
            ref = refs.pop(); stock[ref] = stock.get(ref,0) + amount(_text(b.get('入库数量')))
    return {'line':ln['line_no'],'ordered':ln['qty'],'received':ln['received'],'stock':stock}


def request_uuid(value):
    try: return str(UUID(str(value)))
    except (ValueError,TypeError,AttributeError): raise ValueError('申报请求标识无效，请刷新页面后重试') from None
