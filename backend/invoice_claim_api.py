"""Reissue payment documents without replaying shipment/inventory writes."""
import base64
import io
import os
import mimetypes
from copy import deepcopy
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from functools import wraps
from pathlib import Path
from uuid import UUID

from flask import Blueprint, jsonify, request, send_file
from invoice_claims import source_groups, validated_lines, signature, decimal

claim_bp = Blueprint('invoice_claim', __name__)
CN = timezone(timedelta(hours=8))
MIGRATION = '请先由负责人执行 backend/sql/invoice_payment_claim.sql'


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def endpoint(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            from ww_kitting_api import actor
            user = actor()
            if os.getenv('ERP_TABLES_WRITE') != 'local':
                raise ValueError('请款重开仅支持当前本地主库模式')
            return fn(user, *args, **kwargs)
        except PermissionError as exc:
            return jsonify(success=False, error=str(exc)), 401
        except ValueError as exc:
            return jsonify(success=False, error=str(exc)), 400
        except Exception as exc:
            code = str(getattr(exc, 'code', ''))
            if code in ('42P01', 'PGRST202', 'PGRST205', '42703'):
                return jsonify(success=False, need_sql=True, error=MIGRATION), 503
            if code in ('40001', '23505', 'P0001'):
                return jsonify(success=False, error=getattr(exc, 'message', '单据已变化，请重新载入核对')), 409
            import traceback
            traceback.print_exc()
            return jsonify(success=False, error='请款单操作失败，请重新载入核对；不要重复开具'), 503
    return wrapped


def _source(sb, source_id):
    import invoice_api as inv
    master = sb.table('erp_record').select('*').eq('table_id', inv._INVOICE_MASTER).eq('record_id', source_id).is_('deleted_at', 'null').execute().data or []
    if not master:
        raise ValueError('原INV不存在')
    mf = master[0]['fields']
    if '[已撤销]' in str(mf.get('备注') or ''):
        raise ValueError('原INV已撤销')
    details, offset = [], 0
    while True:
        batch = sb.table('erp_record').select('*').eq('table_id', inv._INVOICE_DETAIL).is_('deleted_at', 'null').contains('fields', {'关联出货单': [source_id]}).order('record_id').range(offset, offset + 499).execute().data or []
        details.extend(r for r in batch if '[已撤销]' not in str(r['fields'].get('备注') or ''))
        if len(batch) < 500:
            break
        offset += len(batch)
    if not details:
        raise ValueError('原INV没有有效明细')
    number = str(mf.get('INVOICE号') or '').strip()
    if not number:
        raise ValueError('原INV缺少编号')

    def md(table, field, required=True):
        ids = mf.get(field) or []
        if len(ids) != 1:
            if not required and not ids:
                return {}
            raise ValueError('原INV的' + field + '关联不明确')
        rec = inv._get_record(table, ids[0], 'erp-local-offline')
        if not rec:
            raise ValueError('原INV的' + field + '档案不可读取')
        return rec['fields']

    sf, cf, af = md(inv._SELLER_TABLE, '出货主体'), md(inv._CUSTOMER_TABLE, '客户'), md(inv._ADDRESS_TABLE, '收货地址', False)
    text = inv._extract_text
    seller_name = text(sf.get('公司名_中文')) or text(sf.get('主体简称'))
    context = {
        'seller': {'name_cn': seller_name, 'name_en': text(sf.get('公司名_英文')),
                   'address_en': text(sf.get('地址_英文')), 'phone': text(sf.get('电话')), 'contact': text(sf.get('联系人'))},
        'buyer': {'name_cn': text(cf.get('全称')) or text(cf.get('简称')), 'name_en': text(cf.get('客户_英文名')),
                  'address_en': text(af.get('收货地址_英文')) or text(af.get('收货地址_中文')),
                  'phone': text(af.get('收货电话')), 'receiver': text(af.get('收货人'))},
        'shipping': text(mf.get('运输方式')), 'terms': text(mf.get('价格条款')),
        'payment': text(mf.get('PAYMENT_TERMS')), 'contract_no': text(mf.get('合同号')),
        'from_place': text(mf.get('起运地')), 'to_place': text(mf.get('目的地')), 'vessel': text(mf.get('船名航次')),
    }
    seal = inv._pick_company_seal(seller_name)
    context['seal_url'] = ('data:' + (mimetypes.guess_type(str(seal))[0] or 'image/png') + ';base64,' + base64.b64encode(seal.read_bytes()).decode()) if seal.exists() else ''
    shipped = datetime.fromtimestamp(int(mf['出货日期']) / 1000, CN).date().isoformat()
    groups = source_groups(details)
    source_amount = sum((decimal(r['fields'].get('金额_RMB')) or
                         decimal(r['fields'].get('数量')) * decimal(r['fields'].get('单价_RMB'))
                         for r in details), Decimal(0))
    grouped_amount = sum((decimal(g['qty']) * decimal(g['unit_price']) for g in groups), Decimal(0))
    if abs(source_amount - grouped_amount) > Decimal('.01'):
        raise ValueError('原INV金额与数量乘单价不一致，请先核对，暂不能重开')
    snapshot = {'source_id': source_id, 'source_invoice_no': number, 'ship_date': shipped,
                'customer': text(cf.get('简称')) or text(cf.get('全称')), 'context': context, 'groups': groups,
                'versions': [{'table_id': r['table_id'], 'record_id': r['record_id'], 'version': r['last_modified_time']}
                             for r in [master[0], *details]]}
    return snapshot


def _unpaid(sb, number, source_id):
    aliases = [number] + [r['claim_no'] for r in sb.table('invoice_payment_claim').select('claim_no').eq('source_id', source_id).execute().data or []]
    receipts = sb.table('ar_receipt').select('id').in_('invoice_no', aliases).gt('amount', 0).limit(1).execute().data or []
    if receipts:
        raise ValueError('该原INV已有收款记录，请先由财务核对，不能重开')


def _prepare(sb, data):
    source_id = str(data.get('source_id') or '').strip()
    snapshot = _source(sb, source_id)
    _unpaid(sb, snapshot['source_invoice_no'], source_id)
    return snapshot


def _submission(sb, data, user):
    snapshot = _prepare(sb, data)
    if data.get('source_signature') != signature(snapshot):
        raise ValueError('原单或抬头档案已变化，请重新载入')
    try:
        issued = date.fromisoformat(str(data.get('issue_date') or ''))
    except ValueError:
        raise ValueError('请填写有效开具日期') from None
    if issued < date.fromisoformat(snapshot['ship_date']):
        raise ValueError('请款日期不能早于原出货日期')
    reason = str(data.get('reason') or '').strip()
    if not 1 <= len(reason) <= 500:
        raise ValueError('请填写1至500字的重开原因')
    lines, original, amount, adjustment = validated_lines(snapshot['groups'], data.get('lines'))
    snapshot['submission_hash'] = signature({**data, 'by': user})
    import invoice_api as inv
    return {'id': str(UUID(str(data.get('operation_id')))), 'source_id': snapshot['source_id'],
            'source_invoice_no': snapshot['source_invoice_no'], 'master_table': inv._INVOICE_MASTER,
            'detail_table': inv._INVOICE_DETAIL, 'issue_date': issued.isoformat(),
            'original_amount': original, 'amount': amount, 'adjustment': adjustment,
            'snapshot': snapshot, 'lines': lines, 'reason': reason, 'created_by': user}


def _kingdee_code(line):
    """补开单与原 INV 一样,在客户料号旁并列印金蝶料号;查不到就留空。"""
    try:
        import kingdee_codes
        return kingdee_codes.lookup(line.get('part_no'), line.get('customer_part_no'))
    except Exception:
        return ''


def document_context(claim, draft=False):
    snapshot = claim['snapshot']
    context = deepcopy(snapshot['context'])
    context.update(invoice_no='DRAFT - PAYMENT REISSUE' if draft else claim['claim_no'],
                   ship_date=claim['issue_date'].replace('-', '/'), order_date='',
                   original_invoice_no=snapshot['source_invoice_no'], original_ship_date=snapshot['ship_date'],
                   remark=('Reissued for payment only; no additional shipment. Replaces original invoice for payment collection. '
                           + claim['reason']),
                   total_amount=float(claim['amount']), total_qty=sum(float(x['qty']) for x in claim['lines']),
                   total_qty_text=format(sum(Decimal(x['qty']) for x in claim['lines']), 'f'),
                   items=[{**x, 'qty': float(x['qty']), 'unit_price': float(x['unit_price']), 'amount': float(x['amount']),
                           'unit_price_text': format(Decimal(x['unit_price']), 'f'),
                           'qty_text': format(Decimal(x['qty']), 'f').rstrip('0').rstrip('.') if '.' in x['qty'] else x['qty'],
                           'product_name_en': x['description_en'],
                           'kingdee_code': _kingdee_code(x),
                           'delivery_ref': 'PO ' + x['order_no'] + (' Item ' + x['po_line'] if x.get('po_line') else '')}
                          for x in claim['lines']])
    if claim.get('status') and claim['status'] != 'active':
        context['invoice_no'] += ' - ' + claim['status'].upper()
    return context


def render_document(claim, draft=False):
    import invoice_api as inv
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    if not inv._WEASY_OK:
        raise ValueError('PDF生成服务暂不可用，请稍后重试')
    root = Path(__file__).parent
    env = Environment(loader=FileSystemLoader(str(root / 'templates')), autoescape=select_autoescape(['html']))
    html = env.get_template('invoice.html').render(**document_context(claim, draft))
    return inv.WeasyHTML(string=html, base_url=(root / 'fonts').as_uri() + '/').write_pdf()


@claim_bp.route('/api/erp/invoice-claims/prepare', methods=['POST'])
@endpoint
def prepare(user):
    snapshot = _prepare(_sb(), request.get_json() or {})
    return jsonify(success=True, source=snapshot, source_signature=signature(snapshot))


@claim_bp.route('/api/erp/invoice-claims/preview', methods=['POST'])
@endpoint
def preview(user):
    claim = _submission(_sb(), request.get_json() or {}, user)
    return send_file(io.BytesIO(render_document(claim, True)), mimetype='application/pdf', download_name='payment-invoice-preview.pdf')


@claim_bp.route('/api/erp/invoice-claims/issue', methods=['POST'])
@endpoint
def issue(user):
    data, sb = request.get_json() or {}, _sb()
    operation = str(UUID(str(data.get('operation_id'))))
    existing = sb.table('invoice_payment_claim').select('*').eq('id', operation).execute().data or []
    if existing:
        if existing[0]['snapshot'].get('submission_hash') != signature({**data, 'by': user}):
            raise ValueError('请求编号已用于其他内容，请重新载入')
        return jsonify(success=True, claim=_public(existing[0]))
    payload = _submission(sb, data, user)
    render_document(payload, True)  # Fail before issuing if PDF generation is unavailable.
    row = sb.rpc('issue_invoice_payment_claim', {'p_request': payload}).execute().data
    return jsonify(success=True, claim=_public(row))


def _public(row):
    return {k: v for k, v in row.items() if k not in ('snapshot', 'request_hash')}


@claim_bp.route('/api/erp/invoice-claims', methods=['GET'])
@endpoint
def claim_list(user):
    rows, offset = [], 0
    while True:
        page = _sb().table('invoice_payment_claim').select('id,claim_no,source_id,source_invoice_no,issue_date,original_amount,amount,adjustment,status,reason,created_by,created_at').order('created_at', desc=True).order('id').range(offset, offset + 499).execute().data or []
        rows.extend(page)
        if len(page) < 500:
            break
        offset += len(page)
    return jsonify(success=True, items=rows)


@claim_bp.route('/api/erp/invoice-claims/<claim_id>/pdf', methods=['GET'])
@endpoint
def pdf(user, claim_id):
    claim_id = str(UUID(claim_id))
    rows = _sb().table('invoice_payment_claim').select('*').eq('id', claim_id).execute().data or []
    if not rows:
        raise ValueError('请款单不存在')
    row = rows[0]
    return send_file(io.BytesIO(render_document(row)), mimetype='application/pdf', as_attachment=True, download_name=row['claim_no'] + '.pdf')


@claim_bp.route('/api/erp/invoice-claims/<claim_id>/cancel', methods=['POST'])
@endpoint
def cancel(user, claim_id):
    reason = str((request.get_json() or {}).get('reason') or '').strip()
    if not 1 <= len(reason) <= 500:
        raise ValueError('请填写1至500字的撤销原因')
    row = _sb().rpc('cancel_invoice_payment_claim', {'p_request': {'id': str(UUID(claim_id)), 'by': user, 'reason': reason}}).execute().data
    return jsonify(success=True, claim=_public(row))
