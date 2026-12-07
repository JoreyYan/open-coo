"""Supplier-scoped work order options and ASN association in existing remarks."""
import re
from uuid import UUID

TAG = re.compile(r'\[委外工单:([0-9a-fA-F-]{36})\|(WW-[0-9]{2}[ACFHKLRTWY]{2})\]')
RESERVED = re.compile(r'\[委外工单:[^\]\r\n]*\]')

BATCH_FIELDS=('id','ww_no','po_no','po_line_no','item_name','zb_code','service_project',
    'year','gen','seq_start','qty','url_prefix','first_code','last_code','created_at')
# first_code / last_code are not ww_order columns: they are computed from year/gen/seq_start/qty
# (ww_order_api._decorate, same as the internal page). Selecting them made every read fail (42703).
COMPUTED_FIELDS=('first_code','last_code')
DB_FIELDS=tuple(f for f in BATCH_FIELDS if f not in COMPUTED_FIELDS)+('po_source','po_ref')

def _is_uuid(value):
    try: UUID(str(value)); return True
    except ValueError: return False

def supplier_batch_orders(ident):
    """Valid work orders whose purchase order belongs to the logged-in supplier, newest first.
    Ownership follows the portal's order list: the first supplier linked on the Feishu
    purchase record, or supplier_rid on an ERP purchase order. Rows that cannot be
    verified stay hidden."""
    import supplier_portal_api as portal
    sb=portal._sb()
    rows=[]
    while True:
        batch=sb.table('ww_order').select(','.join(DB_FIELDS)).eq('status','有效').order('id').range(len(rows),len(rows)+499).execute().data or []
        if not batch: break
        rows.extend(batch)
    refs=lambda source:sorted({r['po_ref'] for r in rows if r.get('po_source')==source and r.get('po_ref')})
    owned=set()
    erp_refs=[ref for ref in refs('erp') if _is_uuid(ref)]
    if erp_refs:
        for po in sb.table('erp_po').select('id,supplier_rid').in_('id',erp_refs).execute().data or []:
            if po.get('supplier_rid')==ident['sid']: owned.add(('erp',po['id']))
    feishu_refs=refs('feishu')
    if feishu_refs:
        # po_ref is the Feishu record ID, or the Supabase mirror ID when the order had none.
        mirror_ids=[ref for ref in feishu_refs if _is_uuid(ref)]
        mirrors={m['id']:m.get('feishu_record_id') for m in (sb.table('purchase_order').select('id,feishu_record_id')
            .in_('id',mirror_ids).execute().data or [])} if mirror_ids else {}
        mine=set()
        for p in portal._list_records(portal._PURCHASE_TABLE,portal._feishu_token()):
            sids=portal._linked(p.get('fields',{}).get('供应商',[]))
            if sids and sids[0]==ident['sid']: mine.add(p['record_id'])
        for ref in feishu_refs:
            if (mirrors.get(ref) or ref) in mine: owned.add(('feishu',ref))
    result=[r for r in rows if (r.get('po_source'),r.get('po_ref')) in owned]
    result.sort(key=lambda r:(str(r.get('created_at') or ''),r['id']),reverse=True)
    from ww_order_api import _decorate
    return [{k:r.get(k) for k in BATCH_FIELDS} for r in map(_decorate,result)]

def is_combination_line(name, code, combination_codes):
    return '组合加工' in str(name or '') or bool(code and code in combination_codes)

def asn_with_ww(row):
    remark = str(row.get('remark') or '')
    match = TAG.search(remark)
    return {**row, 'ww_order_id':match.group(1) if match else None,
            'ww_no':match.group(2) if match else None, 'remark':RESERVED.sub('',remark).strip()}

def asn_remark(remark, order=None):
    clean = RESERVED.sub('',str(remark or '')).strip()
    if not order: return clean
    UUID(order['id'])
    if not re.fullmatch(r'WW-[0-9]{2}[ACFHKLRTWY]{2}',order['ww_no']):
        raise ValueError('委外工单编号异常')
    return f"[委外工单:{order['id']}|{order['ww_no']}] {clean}".strip()

def supplier_work_orders(ident, po_rid, line_no):
    # Ownership is checked against the purchase order's supplier record ID,
    # not an editable supplier name supplied by the browser.
    import supplier_portal_api as portal
    if not po_rid: raise ValueError('请先选择采购单')
    try: line_no=int(line_no or 1)
    except (ValueError,TypeError): raise ValueError('采购单行号无效') from None
    if line_no<1: raise ValueError('采购单行号无效')
    sb=portal._sb()
    source='erp' if str(po_rid).startswith('erp:') else 'feishu'
    if source=='erp':
        from rd_purchase_api import get_erp_po
        po,lines=get_erp_po(po_rid)
        if not po or po.get('supplier_rid')!=ident['sid']: raise PermissionError('该采购单不属于当前账号')
        if po.get('cancelled'): raise ValueError('采购单已撤销')
        if not any(int(line.get('line_no') or 1)==line_no for line in lines): raise ValueError('采购单行不存在')
        po_no=po['order_no']; refs=[po['id']]
    else:
        token=portal._feishu_token()
        response=portal._rq.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{portal._ERP_APP_TOKEN}/tables/{portal._PURCHASE_TABLE}/records/{po_rid}',
            headers={'Authorization':'Bearer '+token},timeout=20)
        response.raise_for_status(); data=response.json()
        if data.get('code')!=0: raise RuntimeError('采购单读取失败')
        fields=((data.get('data') or {}).get('record') or {}).get('fields') or {}
        if ident['sid'] not in portal._linked(fields.get('供应商')): raise PermissionError('该采购单不属于当前账号')
        if '[已取消' in portal._txt(fields.get('备注')): raise ValueError('采购单已撤销')
        if not any(line['line_no']==line_no for line in portal.po_line_rows(fields)): raise ValueError('采购单行不存在')
        po_no=portal._txt(fields.get('订单号')).strip(); refs=[po_rid]
        mirrors=sb.table('purchase_order').select('id').eq('feishu_record_id',po_rid).execute().data or []
        refs += [p['id'] for p in mirrors]
    rows=[]
    while True:
        batch=sb.table('ww_order').select('id,ww_no,qty,item_name,zb_code,po_no,po_line_no,po_ref,po_source,status').eq('po_source',source).eq('po_no',po_no).eq('po_line_no',line_no).in_('po_ref',refs).eq('status','有效').order('id').range(len(rows),len(rows)+499).execute().data or []
        if not batch: break
        rows.extend(batch)
    return [{k:r.get(k) for k in ('id','ww_no','qty','item_name','zb_code','po_no','po_line_no')} for r in rows]
