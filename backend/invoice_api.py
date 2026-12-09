"""INVOICE / PL 出货单 API

核心流程：
  1. 选订单（订单表 ORDER_TABLE_ID）→ 看剩余可出
  2. 多选明细 + 填抬头（客户/主体/收货地址/运输/条款）
  3. 提交 → 生成 INVOICE 号 → 写主表 + 写明细 + 同步更新订单已出数量
  4. 自动渲染 INVOICE.pdf 和 PL.pdf 分别上传飞书附件字段
  5. 撤销：软删除（在备注打 [已撤销]）

编号规则：
  [产品类别2位][阶段1位][年后2位][第几周2位][周几1位][当日第几单2位]
  例：01R2617203 (变压器 + 研发 + 2026 + 第17周 + 周二 + 当日第3单)
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import io
import json
import requests
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from flask import Blueprint, request, jsonify, send_file
from jinja2 import Environment, FileSystemLoader
from master_data import reads_record, writes_tables
from order_items import order_item_view, shipped_quantity_view

try:
    from weasyprint import HTML as WeasyHTML
    _WEASY_OK = True
except (ImportError, OSError):
    _WEASY_OK = False


invoice_bp = Blueprint('invoice', __name__)


# ============ 表 ID 配置 ============
_ERP_APP_TOKEN    = site_config.get('ERP_APP_TOKEN')
_CUSTOMER_TABLE   = site_config.get('CUSTOMER_TABLE_ID')
_ORDER_TABLE      = site_config.get('ORDER_TABLE_ID')
_PRODUCT_TABLE    = site_config.get('PRODUCT_TABLE_ID')
_SELLER_TABLE     = site_config.get('SELLER_TABLE_ID')
_ADDRESS_TABLE    = site_config.get('ADDRESS_TABLE_ID')
_INVOICE_MASTER   = site_config.get('INVOICE_MASTER_ID')
_INVOICE_DETAIL   = site_config.get('INVOICE_DETAIL_ID')
_DELIVERY_TABLE   = site_config.get('DELIVERY_TABLE_ID')   # 交付计划批次
_OUTBOUND_MASTER  = site_config.get('OUTBOUND_MASTER_ID')   # 出库单主表
_OUTBOUND_DETAIL  = site_config.get('OUTBOUND_DETAIL_ID')   # 出库记录(明细)

_REVOKED_PREFIX = '[已撤销]'


# ============ 工具函数 ============

def _get_token():
    app_id = os.getenv('FEISHU_APP_ID')
    app_secret = os.getenv('FEISHU_APP_SECRET')
    if not app_id or not app_secret:
        return None
    r = requests.post(
        'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        json={'app_id': app_id, 'app_secret': app_secret}
    )
    return r.json().get('tenant_access_token')


def _list_records(table_id, token, page_size=500):
    from feishu_record_reader import list_records
    return list_records(_ERP_APP_TOKEN, table_id, token, page_size)


@reads_record('table_id', 'record_id')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _get_record(table_id, record_id, token):
    url = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records/{record_id}'
    r = requests.get(url, headers={'Authorization': f'Bearer {token}'})
    d = r.json()
    if d.get('code') == 0:
        return d['data']['record']
    return None


def _create_record(table_id, fields, token):
    url = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records'
    r = requests.post(url, headers={
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json'
    }, json={'fields': fields})
    return r.json()


def _update_record(table_id, record_id, fields, token):
    url = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records/{record_id}'
    r = requests.put(url, headers={
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json'
    }, json={'fields': fields})
    return r.json()


def _extract_text(val):
    if val is None:
        return ''
    if isinstance(val, str):
        return val
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, list):
        texts = []
        for item in val:
            if isinstance(item, dict):
                t = item.get('text') or item.get('name') or item.get('value') or ''
                if t and t != ',':
                    texts.append(str(t))
            elif item is not None:
                texts.append(str(item))
        return ''.join(texts)
    if isinstance(val, dict):
        return val.get('text') or val.get('name') or ''
    return str(val)


def _extract_linked_ids(val):
    if not isinstance(val, list):
        return []
    out = []
    for item in val:
        if isinstance(item, dict):
            out.extend(item.get('record_ids') or [])
    return out


# ============ INVOICE 编号生成 ============

_PRODUCT_CAT_CODE = {'变压器': '01', '电感': '02', '变压器+电感': '03'}
_STAGE_CODE = {'研发(包括小批量)': 'R', '量产': 'P'}


def _iso_week_no(d: date) -> int:
    """与飞书公式等效的周数：
       从当年1月1日所在周的周一起算，第1周。
       公式：INT((d - 1/1 + WEEKDAY(1/1,2) - 1) / 7) + 1
    """
    jan1 = date(d.year, 1, 1)
    jan1_wd = jan1.isoweekday()  # 周一=1，周日=7，与 WEEKDAY(x,2) 一致
    delta = (d - jan1).days + jan1_wd - 1
    return delta // 7 + 1


def generate_invoice_no(product_cat: str, stage: str, dt: date, daily_seq: int) -> str:
    """
    product_cat : 变压器 / 电感 / 变压器+电感 / 其他
    stage       : 研发(包括小批量) / 量产 / 其他
    dt          : 出单日期
    daily_seq   : 当日第几单（1-99）
    """
    p = _PRODUCT_CAT_CODE.get(product_cat, '00')
    s = _STAGE_CODE.get(stage, 'X')
    yy = dt.strftime('%y')
    ww = f'{_iso_week_no(dt):02d}'
    dow = str(dt.isoweekday())  # 1-7
    seq = f'{daily_seq:02d}'
    return f'{p}{s}{yy}{ww}{dow}{seq}'


def _next_daily_seq(product_cat: str, stage: str, dt: date, token: str) -> int:
    """查询今天已有多少张相同类型的单，返回下一个流水号"""
    p = _PRODUCT_CAT_CODE.get(product_cat, '00')
    s = _STAGE_CODE.get(stage, 'X')
    yy = dt.strftime('%y')
    ww = f'{_iso_week_no(dt):02d}'
    dow = str(dt.isoweekday())
    prefix = f'{p}{s}{yy}{ww}{dow}'
    try:
        records = _list_records(_INVOICE_MASTER, token)
    except Exception:
        records = []
    seqs = []
    for r in records:
        no = _extract_text(r.get('fields', {}).get('INVOICE号', ''))
        if no.startswith(prefix) and len(no) == len(prefix) + 2:
            try:
                seqs.append(int(no[-2:]))
            except ValueError:
                pass
    return (max(seqs) + 1) if seqs else 1


# ============ PDF 相关 ============

def _render_pdf(template_name: str, context: dict) -> bytes:
    if not _WEASY_OK:
        raise RuntimeError('WeasyPrint 未安装')
    backend_path = Path(__file__).parent
    env = Environment(loader=FileSystemLoader(str(backend_path / 'templates')))
    env.globals.update(site_config.template_globals())
    tpl = env.get_template(template_name)
    html_str = tpl.render(**context)
    base_url = f"file://{backend_path / 'fonts'}/"
    return WeasyHTML(string=html_str, base_url=base_url).write_pdf()


def _upload_pdf(pdf_bytes: bytes, file_name: str, token: str) -> str:
    url = 'https://open.feishu.cn/open-apis/drive/v1/medias/upload_all'
    files = {'file': (file_name, io.BytesIO(pdf_bytes), 'application/pdf')}
    data = {
        'file_name': file_name,
        'parent_type': 'bitable_file',
        'parent_node': _ERP_APP_TOKEN,
        'size': str(len(pdf_bytes)),
        'extra': json.dumps({"drive_route_token": _ERP_APP_TOKEN}),
    }
    r = requests.post(url, headers={'Authorization': f'Bearer {token}'}, files=files, data=data, timeout=60)
    d = r.json()
    if d.get('code') == 0:
        return d['data']['file_token']
    raise RuntimeError(f'PDF 上传失败: {d.get("msg")}')


# ============ GET endpoints ============

def _bump_delivery(table_id, rid, delta, token, date_ms=None, _seen=None):
    """交付计划某行的实际交付数量加/减 + 重算交付状态；改的是批次时，同步累加到所属订单项行。
    行上的数才是该项次的累计已交量，物料规划按行算未交量。"""
    def _bnum(v):
        try:
            return float(_extract_text(v)) if v not in (None, '') else 0.0
        except (ValueError, TypeError):
            return 0.0
    _seen = _seen or set()
    if rid in _seen:
        return
    _seen.add(rid)
    rec = _get_record(table_id, rid, token)
    if not rec:
        return
    f = rec.get('fields', {})
    new_actual = max(_bnum(f.get('实际交付数量', 0)) + delta, 0)
    plan_qty = _bnum(f.get('计划交付数量', 0))
    order_qty = _bnum(f.get('订单数量', 0))
    target = plan_qty if plan_qty > 0 else order_qty
    status = '待交付' if new_actual <= 0 else ('已交付' if target > 0 and new_actual >= target else '部分交付')
    fields = {'实际交付数量': new_actual, '交付状态': status}
    if date_ms:
        fields['实际交付日期'] = int(date_ms)
    _update_record(table_id, rid, fields, token)
    if str(f.get('订单数量') or '').strip():
        return                                   # 本身就是订单项行
    ono = _extract_text(f.get('客户订单号', '')).strip()
    line_no = _extract_text(f.get('项次', '')).strip()
    for r in _list_records(table_id, token):
        rf = r.get('fields', {})
        if (str(rf.get('订单数量') or '').strip()
                and _extract_text(rf.get('客户订单号', '')).strip() == ono
                and _extract_text(rf.get('项次', '')).strip() == line_no):
            _bump_delivery(table_id, r['record_id'], delta, token, date_ms, _seen)
            break


@invoice_bp.route('/api/erp/invoice/sellers', methods=['GET'])
def list_sellers():
    """出货主体列表"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        records = _list_records(_SELLER_TABLE, token)
        from master_data import disabled_ids, SELLER
        off = disabled_ids(SELLER)          # ERP 里停用的出货主体:开新单选不到
        sellers = []
        for r in records:
            if r['record_id'] in off:
                continue
            f = r.get('fields', {})
            sellers.append({
                'record_id': r['record_id'],
                'name':          _extract_text(f.get('主体简称', '')),
                'name_en':       _extract_text(f.get('公司名_英文', '')),
                'name_cn':       _extract_text(f.get('公司名_中文', '')),
                'address_en':    _extract_text(f.get('地址_英文', '')),
                'address_cn':    _extract_text(f.get('地址_中文', '')),
                'phone':         _extract_text(f.get('电话', '')),
                'email':         _extract_text(f.get('邮箱', '')),
                'tax_no':        _extract_text(f.get('税号', '')),
                'contact':       _extract_text(f.get('联系人', '')),
            })
        return jsonify({'success': True, 'sellers': sellers})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@invoice_bp.route('/api/erp/invoice/customers', methods=['GET'])
def list_customers_with_addresses():
    """客户列表 + 每个客户的地址"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        customer_recs = _list_records(_CUSTOMER_TABLE, token)
        address_recs  = _list_records(_ADDRESS_TABLE, token)

        from master_data import disabled_ids, CUSTOMER, ADDRESS
        off_cust, off_addr = disabled_ids(CUSTOMER), disabled_ids(ADDRESS)   # ERP 里停用的:开新单选不到
        # 按客户 record_id 聚合地址
        addr_by_customer = {}
        for ar in address_recs:
            if ar['record_id'] in off_addr:
                continue
            af = ar.get('fields', {})
            cust_ids = _extract_linked_ids(af.get('客户', []))
            addr_info = {
                'record_id':        ar['record_id'],
                'alias':            _extract_text(af.get('地址别名', '')),
                'receiver':         _extract_text(af.get('收货人', '')),
                'phone':            _extract_text(af.get('收货电话', '')),
                'address_en':       _extract_text(af.get('收货地址_英文', '')),
                'address_cn':       _extract_text(af.get('收货地址_中文', '')),
                'is_default':       bool(af.get('是否默认', False)),
                'remark':           _extract_text(af.get('备注', '')),
            }
            for cid in cust_ids:
                addr_by_customer.setdefault(cid, []).append(addr_info)

        customers = []
        for r in customer_recs:
            if r['record_id'] in off_cust:
                continue
            f = r.get('fields', {})
            short_name = _extract_text(f.get('简称', ''))
            full_name  = _extract_text(f.get('全称', ''))
            en_name    = _extract_text(f.get('客户_英文名', ''))
            rid = r['record_id']
            customers.append({
                'record_id': rid,
                'name':      short_name or full_name or rid,
                'full_name': full_name,
                'name_en':   en_name,
                'addresses': addr_by_customer.get(rid, []),
            })
        customers.sort(key=lambda x: x['name'])
        return jsonify({'success': True, 'customers': customers})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@invoice_bp.route('/api/erp/invoice/address', methods=['POST'])
def create_customer_address():
    """为某客户新增一条收货地址(收货人/电话/中英文地址),经 md_write 建主数据"""
    data = request.get_json(force=True) or {}
    cust_id = (data.get('customer_record_id') or '').strip()
    if not cust_id:
        return jsonify({'success': False, 'error': '缺少 customer_record_id'}), 400
    values = {'customer_id': cust_id, 'is_default': bool(data.get('is_default'))}
    for key, col in (('alias', 'alias'), ('receiver', 'consignee'), ('phone', 'phone'),
                     ('address_en', 'address_en'), ('address_cn', 'address_cn'), ('remark', 'remark')):
        v = (data.get(key) or '').strip()
        if v:
            values[col] = v
    import md_write
    try:
        res = md_write.create('客户收货地址', values, via='invoice-address')
        return jsonify({'success': True, 'record_id': res['id']})
    except md_write.MdWriteError as e:
        return jsonify({'success': False, 'error': str(e)}), e.status
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@invoice_bp.route('/api/erp/invoice/orders', methods=['GET'])
def list_orders_for_invoice():
    """
    GET /api/erp/invoice/orders?customer_name=乐马
    返回可出货的订单（订单状态=已下单 且 未完结）
    """
    filter_customer = (request.args.get('customer_name') or '').strip()
    include_finished = request.args.get('include_finished', '0') == '1'

    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 产品索引（JOIN 出 报关品名 / 商品名称_英文 / HS编码 / 材质 / 单件净重 / 单件毛重）
        def _pnum(v):
            try: return float(v) if v not in (None, '') else 0.0
            except (ValueError, TypeError): return 0.0
        product_map = {}
        for p in _list_records(_PRODUCT_TABLE, token):
            pf = p.get('fields', {})
            product_map[p['record_id']] = {
                'name':             _extract_text(pf.get('产品名称', '')),
                'part_no':          _extract_text(pf.get('产品料号', '')) or _extract_text(pf.get('自动料号', '')) or _extract_text(pf.get('手动料号', '')),
                'customs_name':     _extract_text(pf.get('报关品名', '')),
                'name_en':          _extract_text(pf.get('商品名称_英文', '')),
                'hs_code':          _extract_text(pf.get('HS编码', '')),
                'material':         _extract_text(pf.get('材质', '')),
                'unit_net_weight':  _pnum(pf.get('单件净重_KG', 0)),
                'unit_gross_weight': _pnum(pf.get('单件毛重_KG', 0)),
                'customer_part_no': _extract_text(pf.get('客户料号', '')),
                'usage':            _extract_text(pf.get('用途', '')),
            }

        records = _list_records(_ORDER_TABLE, token)
        orders = []
        for r in records:
            f = r.get('fields', {})
            order_no = _extract_text(f.get('订单号码', ''))
            status   = _extract_text(f.get('订单状态', ''))
            finished = _extract_text(f.get('是否完结', ''))
            customer = _extract_text(f.get('客户', ''))

            if not include_finished and finished == '订单完结':
                continue
            if filter_customer and customer and filter_customer not in customer:
                continue

            try:
                qty_total = float(_extract_text(f.get('下单数量（QTY）', 0)) or 0)
            except (ValueError, TypeError):
                qty_total = 0
            # 从产品 SingleLink 取 record_id -> 关联产品数据
            product_ids = _extract_linked_ids(f.get('产品', []))
            product_rid = product_ids[0] if product_ids else ''
            p = product_map.get(product_rid, {})
            item = order_item_view(
                _extract_text(f.get('备注', '')), product_ids=product_ids,
                product_name=p.get('name', '') or _extract_text(f.get('产品', '')),
                part_no=_extract_text(f.get('智子料号', '')) or p.get('part_no', ''),
            )
            # The standard INV flow ships an existing physical product. Recording
            # a free-text PO item does not create a tooling/accounting workflow.
            if (item['order_kind'] not in ('product', 'sample')
                    or item['item_metadata_status'] == 'needs_review'
                    or len(product_ids) != 1 or product_rid not in product_map):
                continue
            shipment = shipped_quantity_view(
                _extract_text(f.get('已出数量', '')), qty_total, finished,
            )

            orders.append({
                'record_id':     r['record_id'],
                'order_no':      order_no,
                'customer':      customer,
                'order_date':    _extract_text(f.get('下单日期', '')),
                'payment_terms': _extract_text(f.get('PAYMENT TERMS', '')),
                'unit_price':    _extract_text(f.get('单价（RMB）', '')),
                **item,
                'line_no':       item['customer_line_no'],
                'qty_total':     qty_total,
                **shipment,
                'status':        status,
                'finished':      finished,
                # ---- 从产品带出 ----
                'product_name':      p.get('name', '') or item['item_description'],
                'customs_name':      p.get('customs_name', ''),
                'product_name_en':   p.get('name_en', ''),
                'hs_code':           p.get('hs_code', ''),
                'material':          p.get('material', ''),
                'unit_net_weight':   p.get('unit_net_weight', 0),
                'unit_gross_weight': p.get('unit_gross_weight', 0),
                'customer_part_no':  p.get('customer_part_no', ''),
                'usage':             p.get('usage', ''),
            })
        orders.sort(key=lambda x: (x['qty_remain'] is None, -(x['qty_remain'] or 0), x['order_no']))
        return jsonify({'success': True, 'orders': orders})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@invoice_bp.route('/api/erp/invoice/delivery-batches', methods=['GET'])
def list_delivery_batches_for_invoice():
    """返回「待交付/部分交付」的交付计划批次，供开 INV 勾选。
    customs/产品信息从批次关联的订单→产品带出。query: customer_name=乐马"""
    filter_customer = (request.args.get('customer_name') or '').strip()
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        def _pnum(v):
            try: return float(_extract_text(v)) if v not in (None, '') else 0.0
            except (ValueError, TypeError): return 0.0
        # 产品 customs 索引
        product_map = {}
        for p in _list_records(_PRODUCT_TABLE, token):
            pf = p.get('fields', {})
            product_map[p['record_id']] = {
                'name': _extract_text(pf.get('产品名称', '')),
                'part_no': _extract_text(pf.get('产品料号', '')) or _extract_text(pf.get('自动料号', '')),
                'customs_name': _extract_text(pf.get('报关品名', '')),
                'name_en': _extract_text(pf.get('商品名称_英文', '')),
                'hs_code': _extract_text(pf.get('HS编码', '')),
                'material': _extract_text(pf.get('材质', '')),
                'unit_net_weight': _pnum(pf.get('单件净重_KG', 0)),
                'unit_gross_weight': _pnum(pf.get('单件毛重_KG', 0)),
                'customer_part_no': _extract_text(pf.get('客户料号', '')),
            }
        # 订单 → {customer, product_rid, unit_price}；并建 (订单号去零,料号)/订单号去零 索引供无 link 兜底
        def _nono(v):
            return _extract_text(v).strip().lstrip('0')
        order_map = {}
        order_by_key = {}   # (订单号去前导0, 智子料号) -> info
        order_by_no = {}    # 订单号去前导0 -> info
        for r in _list_records(_ORDER_TABLE, token):
            f = r.get('fields', {})
            pids = _extract_linked_ids(f.get('产品', []))
            info = {
                'record_id': r['record_id'],
                'customer': _extract_text(f.get('客户', '')),
                'product_rid': pids[0] if pids else '',
                'unit_price': _extract_text(f.get('单价（RMB）', '')),
            }
            order_map[r['record_id']] = info
            ono = _nono(f.get('订单号码', ''))
            pno = _extract_text(f.get('智子料号', '')).strip()
            if ono and pno:
                cur = order_by_key.get((ono, pno))
                if cur is None or (not cur['unit_price'] and info['unit_price']):
                    order_by_key[(ono, pno)] = info   # 同(单号,料号)优先保留有价的那条
            if ono and info['unit_price']:
                order_by_no.setdefault(ono, info)

        out = []
        for r in _list_records(_DELIVERY_TABLE, token):
            f = r.get('fields', {})
            status = _extract_text(f.get('交付状态', ''))
            if status == '已交付':
                continue
            order_qty = _pnum(f.get('订单数量', 0))
            plan_qty = _pnum(f.get('计划交付数量', 0))
            actual_qty = _pnum(f.get('实际交付数量', 0))
            target = plan_qty if plan_qty > 0 else order_qty
            remain = max(target - actual_qty, 0)
            if remain <= 0:
                continue
            order_ids = _extract_linked_ids(f.get('关联订单', []))
            order_rid = order_ids[0] if order_ids else ''
            b_no = _nono(f.get('客户订单号', ''))
            b_part = _extract_text(f.get('智子料号', '')).strip()
            # 一个料号=一个产品=一个价：单价/产品优先按「本批次料号+订单号」匹配订单行，
            # 关联订单 link 只作回写目标与兜底（link 可能指错行导致 H 料显示 L 价）
            om_part = order_by_key.get((b_no, b_part), {})
            om_link = order_map.get(order_rid, {})
            om_no   = order_by_no.get(b_no, {})
            om = om_part or om_link or om_no or {}
            unit_price = (om_part.get('unit_price') or om_link.get('unit_price')
                          or om_no.get('unit_price') or '')
            if not order_rid:
                order_rid = om.get('record_id', '')
            customer = om.get('customer', '')
            if filter_customer and customer and filter_customer not in customer:
                continue
            p = product_map.get(om.get('product_rid', ''), {})
            out.append({
                'batch_record_id': r['record_id'],
                'customer': customer,
                'order_no': _extract_text(f.get('客户订单号', '')),
                'line_no': _extract_text(f.get('项次', '')),
                'batch_no': _extract_text(f.get('批次序号', '')),
                'order_record_id': order_rid,
                'part_no': _extract_text(f.get('智子料号', '')),
                'product_desc': _extract_text(f.get('料品说明', '')),
                'order_qty': order_qty, 'plan_qty': plan_qty,
                'actual_qty': actual_qty, 'qty_remain': remain,
                'status': status or '待交付',
                'plan_date_ms': f.get('计划交付日期'),
                'linked_order': bool(order_rid),
                # 无订单数量 = 计划批次(订单项的子行);出货时优先选它,INV 直接挂上去
                'is_plan_batch': order_qty <= 0,
                # 从产品带出 customs
                'product_record_id': om.get('product_rid', ''),
                'product_name': p.get('name', ''),
                'unit_price': unit_price,
                'customs_name': p.get('customs_name', ''),
                'product_name_en': p.get('name_en', ''),
                'hs_code': p.get('hs_code', ''),
                'material': p.get('material', ''),
                'unit_net_weight': p.get('unit_net_weight', 0),
                'unit_gross_weight': p.get('unit_gross_weight', 0),
                'customer_part_no': p.get('customer_part_no', ''),
            })
        out.sort(key=lambda x: (x['order_no'], x['line_no'], x['batch_no']))
        return jsonify({'success': True, 'batches': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _invoiced_qty_by_outbound_detail(token, exclude_master_id=None):
    """每条出库明细已被开票多少 → {出库明细record_id: 已开票数量}

    由未撤销 INV 明细的「关联出库记录」反查得出,不存冗余字段,
    所以撤销 INV 后占用会自动释放。
    exclude_master_id: 编辑场景下排除自己那张 INV。
    """
    masters = {m['record_id']: m.get('fields', {}) for m in _list_records(_INVOICE_MASTER, token)}
    alive = {rid for rid, f in masters.items()
             if _REVOKED_PREFIX not in _extract_text(f.get('备注', ''))}
    if exclude_master_id:
        alive.discard(exclude_master_id)
    used = {}
    for d in _list_records(_INVOICE_DETAIL, token):
        df = d.get('fields', {})
        if _REVOKED_PREFIX in _extract_text(df.get('备注', '')):
            continue
        mids = _extract_linked_ids(df.get('关联出货单', []))
        if not mids or mids[0] not in alive:
            continue
        try:
            q = float(df.get('数量', 0) or 0)
        except (ValueError, TypeError):
            q = 0
        for od in _extract_linked_ids(df.get('关联出库记录', [])):
            used[od] = used.get(od, 0) + q
    return used


# INV必须挂出库单的规则从这天起执行(含当天)。之前的出库按历史平账挂着,
# 不进新开INV的关联池——历史补录走 补关联(invoice/outbound-orders),那边不设线。
_INV_LINK_CUTOFF = os.getenv('INV_OUTBOUND_CUTOFF', '2026-07-21')


def _cutoff_ms():
    try:
        d = datetime.strptime(_INV_LINK_CUTOFF, '%Y-%m-%d')
        return int(d.replace(tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)
    except Exception:
        return 0


@invoice_bp.route('/api/erp/outbound/pending-invoice', methods=['GET'])
def list_pending_invoice_outbounds():
    """待开票的出库明细(用途=出货,出库日期>=历史截止线)。query: customer_name=乐马
    每条返回 出库量/已开票/可开量,供开 INV 时勾选并分摊。
    include_history=1 可看截止线之前的(仅排查用)。"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    filter_customer = (request.args.get('customer_name') or '').strip()
    include_done = request.args.get('include_done', '0') == '1'
    include_history = request.args.get('include_history', '0') == '1'
    cutoff = 0 if include_history else _cutoff_ms()
    try:
        masters = {m['record_id']: m.get('fields', {}) for m in _list_records(_OUTBOUND_MASTER, token)}
        used = _invoiced_qty_by_outbound_detail(token)

        out = []
        for d in _list_records(_OUTBOUND_DETAIL, token):
            f = d.get('fields', {})
            if _REVOKED_PREFIX in _extract_text(f.get('备注', '')):
                continue
            no = _extract_text(f.get('关联出库单号', '')) or _extract_text(f.get('出库编号', ''))
            # 归属主表：优先 link，否则按单号匹配
            mrid, mf = '', {}
            for _id in _extract_linked_ids(f.get('出库单头表', [])):
                if _id in masters:
                    mrid, mf = _id, masters[_id]; break
            if not mf:
                for rid, x in masters.items():
                    if _extract_text(x.get('出库单号', '')) == no:
                        mrid, mf = rid, x; break
            if _REVOKED_PREFIX in _extract_text(mf.get('备注', '')):
                continue
            purpose = _extract_text(mf.get('用途分类', '')) or _extract_text(f.get('用途分类', ''))
            if purpose != '出货':
                continue
            customer = _extract_text(mf.get('客户', ''))
            if filter_customer and customer and filter_customer not in customer:
                continue
            _dms = mf.get('出库日期') or f.get('出库日期')
            if cutoff and (not _dms or _dms < cutoff):
                continue   # 截止线前的出库=历史平账,不进关联池
            try:
                qty = float(f.get('出库数量', 0) or 0)
            except (ValueError, TypeError):
                qty = 0
            done = used.get(d['record_id'], 0)
            remain = round(qty - done, 3)
            if not include_done and remain <= 0:
                continue
            out.append({
                'outbound_detail_record_id': d['record_id'],
                'outbound_master_record_id': mrid,
                'outbound_no':   no,
                'date_ms':       mf.get('出库日期') or f.get('出库日期'),
                'customer':      customer,
                'material':      _extract_text(f.get('物料', '')),
                # 服务项目=该出库行对应的成品(link产品表)——开INV拆行按它配对,别搞错品
                'product':       _extract_text(f.get('服务项目', '')),
                'product_record_id': (_extract_linked_ids(f.get('服务项目', [])) or [''])[0],
                'part_no':       _extract_text(f.get('我们的料号', '')),
                'qty':           qty,
                'invoiced_qty':  done,
                'qty_remain':    remain,
                'status':        '未开票' if done <= 0 else ('部分开票' if remain > 0 else '已开票'),
            })
        out.sort(key=lambda x: (x['date_ms'] or 0, x['outbound_no']), reverse=True)
        return jsonify({'success': True, 'items': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@invoice_bp.route('/api/erp/invoice/list', methods=['GET'])
def list_invoices():
    """出货单列表（含撤销状态）"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 拉辅助映射
        customer_recs = {r['record_id']: r.get('fields', {}) for r in _list_records(_CUSTOMER_TABLE, token)}
        seller_recs   = {r['record_id']: r.get('fields', {}) for r in _list_records(_SELLER_TABLE, token)}

        records = _list_records(_INVOICE_MASTER, token)
        detail_recs = _list_records(_INVOICE_DETAIL, token)

        # 按 INVOICE 主表 record_id 聚合明细数量
        detail_by_master = {}
        for dr in detail_recs:
            df = dr.get('fields', {})
            master_ids = _extract_linked_ids(df.get('关联出货单', []))
            for mid in master_ids:
                detail_by_master.setdefault(mid, []).append(dr)

        # 出库明细 record_id → 所属出库单号（供 INV 反查关联了哪些出库单）
        ob_no_by_detail = {}
        outbound_links_complete = True
        try:
            ob_masters = {m['record_id']: _extract_text(m.get('fields', {}).get('出库单号', ''))
                          for m in _list_records(_OUTBOUND_MASTER, token)}
            for od in _list_records(_OUTBOUND_DETAIL, token):
                odf = od.get('fields', {})
                no = _extract_text(odf.get('关联出库单号', '')) or _extract_text(odf.get('出库编号', ''))
                if not no:
                    for _m in _extract_linked_ids(odf.get('出库单头表', [])):
                        no = ob_masters.get(_m, '')
                        if no:
                            break
                ob_no_by_detail[od['record_id']] = no
        except Exception:
            outbound_links_complete = False
            import traceback; traceback.print_exc()

        result = []
        for r in records:
            f = r.get('fields', {})
            remark = _extract_text(f.get('备注', ''))

            cust_ids = _extract_linked_ids(f.get('客户', []))
            customer_name = ''
            if cust_ids and cust_ids[0] in customer_recs:
                cf = customer_recs[cust_ids[0]]
                customer_name = _extract_text(cf.get('简称', '')) or _extract_text(cf.get('全称', ''))

            seller_ids = _extract_linked_ids(f.get('出货主体', []))
            seller_name = ''
            if seller_ids and seller_ids[0] in seller_recs:
                seller_name = _extract_text(seller_recs[seller_ids[0]].get('主体简称', ''))

            details = detail_by_master.get(r['record_id'], [])
            total_qty = 0
            ob_qty = {}      # 出库单号 -> 本 INV 从它开走的数量
            unlinked_count = 0
            unlinked_qty = 0.0
            for d in details:
                df = d.get('fields', {})
                if _REVOKED_PREFIX in _extract_text(df.get('备注', '')):
                    continue
                try:
                    q = float(df.get('数量', 0) or 0)
                except (ValueError, TypeError):
                    q = 0
                total_qty += q
                od_ids = _extract_linked_ids(df.get('关联出库记录', []))
                if not od_ids:
                    unlinked_count += 1
                    unlinked_qty += q
                for od in od_ids:
                    no = ob_no_by_detail.get(od, '')
                    if no:
                        ob_qty[no] = ob_qty.get(no, 0) + q
            outbounds = [{'outbound_no': k, 'qty': round(v, 3)} for k, v in sorted(ob_qty.items())]

            inv_attachment = f.get('INVOICE_PDF', [])
            pl_attachment  = f.get('PL_PDF', [])
            inv_token = inv_attachment[0].get('file_token', '') if isinstance(inv_attachment, list) and inv_attachment else ''
            pl_token  = pl_attachment[0].get('file_token', '') if isinstance(pl_attachment, list) and pl_attachment else ''

            result.append({
                'master_record_id': r['record_id'],
                'invoice_no':       _extract_text(f.get('INVOICE号', '')),
                'date_ms':          f.get('出货日期'),
                'customer':         customer_name,
                'seller':           seller_name,
                'product_cat':      _extract_text(f.get('主要产品类别', '')),
                'stage':            _extract_text(f.get('出货阶段', '')),
                'shipping':         _extract_text(f.get('运输方式', '')),
                'terms':            _extract_text(f.get('价格条款', '')),
                'detail_count':     len(details),
                'total_qty':        total_qty,
                'outbounds':        outbounds,      # 关联的出库单 + 各开了多少
                'unlinked_count':   unlinked_count,  # 未关联出库的明细行数(历史单补录用)
                'unlinked_qty':     round(unlinked_qty, 3),
                'inv_pdf_token':    inv_token,
                'pl_pdf_token':     pl_token,
                'is_revoked':       _REVOKED_PREFIX in remark,
                'remark':           remark,
            })
        # 按出货日期倒序（最新在前）；同日期按单号倒序。
        # 不能只按单号排：字母 R>P，会把所有研发单顶到量产单前面，新开的单反而被埋。
        result.sort(key=lambda x: (x.get('date_ms') or 0, x['invoice_no']), reverse=True)
        return jsonify({'success': True, 'invoices': result, 'outbound_links_complete': outbound_links_complete})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 历史 INV 补关联出库 ============

@invoice_bp.route('/api/erp/invoice/unlinked-details', methods=['GET'])
def invoice_unlinked_details():
    """某张 INV 里还没关联出库记录的明细行(历史单补录用)。query: master_id"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    master_id = (request.args.get('master_id') or '').strip()
    if not master_id:
        return jsonify({'success': False, 'error': '缺少 master_id'}), 400
    try:
        out = []
        for d in _list_records(_INVOICE_DETAIL, token):
            df = d.get('fields', {})
            if _REVOKED_PREFIX in _extract_text(df.get('备注', '')):
                continue
            if master_id not in _extract_linked_ids(df.get('关联出货单', [])):
                continue
            if _extract_linked_ids(df.get('关联出库记录', [])):
                continue
            try:
                q = float(df.get('数量', 0) or 0)
            except (ValueError, TypeError):
                q = 0
            out.append({
                'invoice_detail_record_id': d['record_id'],
                'order_no': _extract_text(df.get('客户订单号', '')),
                'product':  _extract_text(df.get('产品', '')),
                'part_no':  _extract_text(df.get('智子料号', '')),
                'qty':      q,
            })
        return jsonify({'success': True, 'items': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _ob_detail_order_maps(token):
    """出库明细/主表索引 + 明细→主表归属"""
    ob_details = {d['record_id']: d.get('fields', {})
                  for d in _list_records(_OUTBOUND_DETAIL, token)}
    ob_masters = {m['record_id']: m.get('fields', {})
                  for m in _list_records(_OUTBOUND_MASTER, token)}
    no2master = {_extract_text(f.get('出库单号', '')): rid
                 for rid, f in ob_masters.items() if _extract_text(f.get('出库单号', ''))}

    def master_of(ob_rid):
        f = ob_details.get(ob_rid, {})
        for _id in _extract_linked_ids(f.get('出库单头表', [])):
            if _id in ob_masters:
                return _id
        no = _extract_text(f.get('关联出库单号', '')) or _extract_text(f.get('出库编号', ''))
        return no2master.get(no, '')
    return ob_details, ob_masters, master_of


@invoice_bp.route('/api/erp/invoice/outbound-orders', methods=['GET'])
def invoice_outbound_order_candidates():
    """可供 INV 整单关联的出库单(用途=出货):按整单口径给 出库量/已开票/剩余。
    一张 INV 对一张出库单是常态——出货多少就出库多少,不按明细行细扣。"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        ob_details, ob_masters, master_of = _ob_detail_order_maps(token)

        # 每张出库单的容量 = Σ未撤销明细出库数量
        cap = {}
        for rid, f in ob_details.items():
            if _REVOKED_PREFIX in _extract_text(f.get('备注', '')):
                continue
            m = master_of(rid)
            if not m:
                continue
            try:
                cap[m] = cap.get(m, 0) + float(f.get('出库数量', 0) or 0)
            except (ValueError, TypeError):
                pass

        # 整单口径占用:一条 INV 明细的量,对它链到的每个「不同出库单」各计一次
        inv_masters_alive = {m['record_id'] for m in _list_records(_INVOICE_MASTER, token)
                             if _REVOKED_PREFIX not in _extract_text(m.get('fields', {}).get('备注', ''))}
        used = {}
        for d in _list_records(_INVOICE_DETAIL, token):
            df = d.get('fields', {})
            if _REVOKED_PREFIX in _extract_text(df.get('备注', '')):
                continue
            mids = _extract_linked_ids(df.get('关联出货单', []))
            if not mids or mids[0] not in inv_masters_alive:
                continue
            try:
                q = float(df.get('数量', 0) or 0)
            except (ValueError, TypeError):
                q = 0
            orders = {master_of(od) for od in _extract_linked_ids(df.get('关联出库记录', []))}
            for m in orders:
                if m:
                    used[m] = used.get(m, 0) + q

        # 每张出库单里装的是什么(物料×数量),供按品对单时肉眼识别
        mats_by_m = {}
        for rid, f in ob_details.items():
            if _REVOKED_PREFIX in _extract_text(f.get('备注', '')):
                continue
            m = master_of(rid)
            if not m:
                continue
            nm = _extract_text(f.get('物料', '')) or _extract_text(f.get('我们的料号', '')) or '(未名)'
            try:
                q = float(f.get('出库数量', 0) or 0)
            except (ValueError, TypeError):
                q = 0
            mats_by_m.setdefault(m, {})
            mats_by_m[m][nm] = mats_by_m[m].get(nm, 0) + q

        out = []
        for m, capacity in cap.items():
            mf = ob_masters.get(m, {})
            if _REVOKED_PREFIX in _extract_text(mf.get('备注', '')):
                continue
            if _extract_text(mf.get('用途分类', '')) != '出货':
                continue
            u = used.get(m, 0)
            out.append({
                'outbound_master_record_id': m,
                'outbound_no': _extract_text(mf.get('出库单号', '')),
                'date_ms':     mf.get('出库日期'),
                'customer':    _extract_text(mf.get('客户', '')),
                'total_qty':   round(capacity, 3),
                'invoiced_qty': round(u, 3),
                'qty_remain':  round(capacity - u, 3),
                'materials':   ' / '.join(f'{k}×{v:g}' for k, v in mats_by_m.get(m, {}).items()),
            })
        out.sort(key=lambda x: (x['date_ms'] or 0, x['outbound_no']), reverse=True)
        return jsonify({'success': True, 'items': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@invoice_bp.route('/api/erp/invoice/link-outbound', methods=['POST'])
@writes_tables('INV出货单主表', 'INV出货明细', '出库单头表', '出库记录')  # 写完把这几张表刷进副本(W2-1)
def invoice_link_outbound():
    """历史 INV 按品(或整单)补关联出库单。
    Body: {"invoice_master_id": "...", "outbound_master_ids": [...],
           "invoice_detail_record_ids": [...](可选,只关联这几行——按品操作时传该品的行)}
    校验按整单口径:所选出库单剩余可开合计 ≥ 本次要关联的明细数量合计。
    明细的「关联出库记录」由后端自动分配(优先同料号),主表「关联出库单」并集更新。"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    body = request.get_json() or {}
    inv_mid = body.get('invoice_master_id')
    ob_mids = body.get('outbound_master_ids') or []
    only_rids = set(body.get('invoice_detail_record_ids') or [])
    if not inv_mid or not ob_mids:
        return jsonify({'success': False, 'error': '缺少 invoice_master_id / outbound_master_ids'}), 400
    try:
        ob_details, ob_masters, master_of = _ob_detail_order_maps(token)
        for m in ob_mids:
            if m not in ob_masters:
                return jsonify({'success': False, 'error': f'出库单不存在: {m}'}), 404

        # 该 INV 未关联的明细(传了 invoice_detail_record_ids 就只取那几行)
        unlinked = []
        for d in _list_records(_INVOICE_DETAIL, token):
            df = d.get('fields', {})
            if _REVOKED_PREFIX in _extract_text(df.get('备注', '')):
                continue
            if inv_mid not in _extract_linked_ids(df.get('关联出货单', [])):
                continue
            if _extract_linked_ids(df.get('关联出库记录', [])):
                continue
            if only_rids and d['record_id'] not in only_rids:
                continue
            try:
                q = float(df.get('数量', 0) or 0)
            except (ValueError, TypeError):
                q = 0
            unlinked.append({'rid': d['record_id'], 'qty': q,
                             'part_no': _extract_text(df.get('智子料号', ''))})
        if not unlinked:
            return jsonify({'success': False, 'error': '没有待关联的明细(可能已被关联)'}), 400
        need = sum(x['qty'] for x in unlinked)

        # 整单口径剩余(复用候选接口的算法)
        cand = json.loads(invoice_outbound_order_candidates().get_data(as_text=True))
        remain_by_m = {x['outbound_master_record_id']: x['qty_remain']
                       for x in cand.get('items') or []}
        total_remain = sum(remain_by_m.get(m, 0) for m in ob_mids)
        if need > total_remain + 1e-9:
            nos = ','.join(_extract_text(ob_masters[m].get('出库单号', '')) for m in ob_mids)
            return jsonify({'success': False,
                            'error': f'所选出库单({nos})整单剩余可开合计 {total_remain:g},'
                                     f'不够本 INV 待关联的 {need:g}'}), 400

        # 明细挂靠:在所选出库单的明细里优先找同料号/物料名匹配的,找不到取最大的一条。
        # 数量校验已在整单口径做过,这里的挂靠只用于溯源展示。
        ob_pool = []
        for rid, f in ob_details.items():
            if master_of(rid) in ob_mids and _REVOKED_PREFIX not in _extract_text(f.get('备注', '')):
                try:
                    q = float(f.get('出库数量', 0) or 0)
                except (ValueError, TypeError):
                    q = 0
                ob_pool.append({'rid': rid, 'qty': q,
                                'mat': _extract_text(f.get('物料', '')),
                                'part': _extract_text(f.get('我们的料号', ''))})
        ob_pool.sort(key=lambda x: -x['qty'])
        if not ob_pool:
            return jsonify({'success': False, 'error': '所选出库单没有有效明细'}), 400

        for it in unlinked:
            pick = next((o for o in ob_pool if it['part_no'] and
                         (o['part'] == it['part_no'] or it['part_no'] in o['mat'])), ob_pool[0])
            r = _update_record(_INVOICE_DETAIL, it['rid'], {'关联出库记录': [pick['rid']]}, token)
            if r.get('code') != 0:
                return jsonify({'success': False, 'error': f'写入失败: {r.get("msg")}'}), 500

        # 主表并集更新
        cur = _get_record(_INVOICE_MASTER, inv_mid, token) or {}
        cur_links = set(_extract_linked_ids((cur.get('fields') or {}).get('关联出库单', [])))
        cur_links.update(ob_mids)
        _update_record(_INVOICE_MASTER, inv_mid, {'关联出库单': sorted(cur_links)}, token)

        return jsonify({'success': True, 'linked': len(unlinked), 'qty': need})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ POST: 提交 ============

@invoice_bp.route('/api/erp/invoice/submit', methods=['POST'])
@writes_tables('INV出货单主表', 'INV出货明细', '订单', '交付计划批次', '出库单头表', '出库记录')  # 写完把这几张表刷进副本(W2-1)
def submit_invoice():
    """
    Body:
    {
      "date_ms": 1775606400000,
      "order_date_ms": 1775606400000,         // 下单日期，可选
      "customer_record_id": "rec...",
      "seller_record_id": "rec...",
      "address_record_id": "rec...",          // 可选
      "shipping_method": "BY AIR",
      "price_terms": "DDP",
      "product_category": "变压器",
      "stage": "研发(包括小批量)",
      "payment_terms": "B60 月結60天期票(25日)",
      "contract_no": "",
      "from_place": "CHINA",
      "to_place": "TAIWAN,CHINA",
      "vessel": "",
      "boxes": 0,
      "gross_weight": 0,
      "net_weight": 0,
      "volume": 0,
      "remark": "",
      "items": [
        {
          "order_record_id": "rec...",
          "order_no": "...",
          "product": "...",
          "part_no": "...",
          "hs_code": "",
          "product_name_en": "",
          "customs_name": "",
          "material": "",
          "qty": 10,
          "unit_price": 500,
          "unit_weight_kg": 0.5,
          "remark": "",
          "creator": ""
        }, ...
      ]
    }
    """
    data = request.get_json() or {}
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    # 必填校验
    required = ['date_ms', 'customer_record_id', 'seller_record_id',
                'product_category', 'stage', 'items']
    for f in required:
        if f not in data or data.get(f) in (None, '', []):
            return jsonify({'success': False, 'error': f'缺少字段: {f}'}), 400

    # 防重复提交：已存在 同客户+同出货日期+同明细行数+同总数量 的未撤销出货单 → 拦截。
    # 确要再开一张一模一样的，传 allow_duplicate=true 放行。
    if not data.get('allow_duplicate'):
        try:
            def _qnum(v):
                try: return float(v) if v not in (None, '') else 0.0
                except (ValueError, TypeError): return 0.0
            new_cnt = len(data.get('items') or [])
            new_total = sum(_qnum(it.get('qty')) for it in data.get('items') or [])
            agg = {}
            for dr in _list_records(_INVOICE_DETAIL, token):
                dfx = dr.get('fields', {})
                for mid in _extract_linked_ids(dfx.get('关联出货单', [])):
                    a = agg.setdefault(mid, [0, 0.0])
                    a[0] += 1
                    a[1] += _qnum(dfx.get('数量', 0))
            for m in _list_records(_INVOICE_MASTER, token):
                mf = m.get('fields', {})
                if _REVOKED_PREFIX in _extract_text(mf.get('备注', '')):
                    continue
                cust = _extract_linked_ids(mf.get('客户', []))
                if not cust or cust[0] != data.get('customer_record_id'):
                    continue
                try:
                    if int(mf.get('出货日期') or 0) != int(data.get('date_ms') or 0):
                        continue
                except (ValueError, TypeError):
                    continue
                cnt, tq = agg.get(m['record_id'], [0, 0.0])
                if cnt == new_cnt and abs(tq - new_total) < 0.5:
                    dup_no = _extract_text(mf.get('INVOICE号', ''))
                    return jsonify({
                        'success': False,
                        'error': f'疑似重复提交：已存在同客户、同出货日期、同明细数、同总量的出货单 {dup_no}。'
                                 f'若确实要再开一张相同的，请勾选“允许重复”后重试。',
                        'duplicate_of': dup_no,
                    }), 409
        except Exception:
            import traceback; traceback.print_exc()  # 防重检查自身出错不阻塞开单

    # 出库关联校验：INV 数量不允许超过出库可开量（硬拦截）。
    # 料号不一致只警告不拦——ZB-xxx 是对供应商的加工件编码，和成品料号本就不同。
    outbound_warnings = []
    try:
        _need = {}
        for it in data.get('items') or []:
            od = (it.get('outbound_detail_record_id') or '').strip()
            if not od:
                continue
            try:
                _need[od] = _need.get(od, 0) + float(it.get('qty') or 0)
            except (ValueError, TypeError):
                pass
        if _need:
            _used = _invoiced_qty_by_outbound_detail(token)
            _od_map = {d['record_id']: d.get('fields', {}) for d in _list_records(_OUTBOUND_DETAIL, token)}
            _errs = []
            for od, need in _need.items():
                f = _od_map.get(od)
                if f is None:
                    _errs.append(f'出库明细 {od} 不存在'); continue
                try:
                    total = float(f.get('出库数量', 0) or 0)
                except (ValueError, TypeError):
                    total = 0
                remain = total - _used.get(od, 0)
                if need > remain + 1e-6:
                    _errs.append(
                        f"出库单 {_extract_text(f.get('关联出库单号','')) or _extract_text(f.get('出库编号',''))}"
                        f"「{_extract_text(f.get('物料',''))}」可开 {remain:g}，本次要开 {need:g}，超出 {need-remain:g}")
            if _errs:
                return jsonify({'success': False,
                                'error': '开票数量超过出库可开量：' + '；'.join(_errs),
                                'outbound_errors': _errs}), 400
    except Exception:
        import traceback; traceback.print_exc()

    try:
        # 1) 生成 INVOICE 号
        ship_dt = datetime.fromtimestamp(int(data['date_ms']) / 1000).date()
        seq = _next_daily_seq(data['product_category'], data['stage'], ship_dt, token)
        invoice_no = generate_invoice_no(data['product_category'], data['stage'], ship_dt, seq)

        # 2) 构建主记录
        master_fields = {
            'INVOICE号':     invoice_no,
            '客户':          [data['customer_record_id']],
            '出货主体':      [data['seller_record_id']],
            '出货日期':      int(data['date_ms']),
            '主要产品类别':   data['product_category'],
            '出货阶段':       data['stage'],
            '当日第几单':     seq,
        }
        if data.get('address_record_id'):
            master_fields['收货地址'] = [data['address_record_id']]
        if data.get('order_date_ms'):
            master_fields['下单日期'] = int(data['order_date_ms'])
        for k_src, k_dst in [
            ('shipping_method', '运输方式'),
            ('price_terms', '价格条款'),
            ('payment_terms', 'PAYMENT_TERMS'),
            ('contract_no', '合同号'),
            ('from_place', '起运地'),
            ('to_place', '目的地'),
            ('vessel', '船名航次'),
            ('remark', '备注'),
        ]:
            v = data.get(k_src)
            if v not in (None, ''):
                master_fields[k_dst] = str(v)
        # 主表的箱数/毛重/净重/体积：从明细自动汇总
        def _numv(v, d=0.0):
            try: return float(v) if v not in (None, '') else d
            except (ValueError, TypeError): return d
        sum_boxes = 0.0; sum_gw = 0.0; sum_nw = 0.0; sum_vol = 0.0
        for _it in data.get('items') or []:
            _qty = _numv(_it.get('qty'))
            _un = _numv(_it.get('unit_net_weight'))     # 单件净重
            _ug = _numv(_it.get('unit_gross_weight'))   # 单件毛重
            sum_boxes += _numv(_it.get('boxes'))
            sum_nw += _qty * _un
            sum_gw += _qty * _ug
            sum_vol += _numv(_it.get('volume_cbm'))
        if sum_boxes > 0: master_fields['箱数'] = sum_boxes
        if sum_gw > 0: master_fields['毛重_KG'] = round(sum_gw, 3)
        if sum_nw > 0: master_fields['净重_KG'] = round(sum_nw, 3)
        if sum_vol > 0: master_fields['体积_CBM'] = round(sum_vol, 3)

        # 托盘汇总（只需数量）
        try:
            pallet_count = float(data.get('pallet_count') or 0)
        except (ValueError, TypeError):
            pallet_count = 0
        if pallet_count > 0:
            master_fields['托盘数'] = pallet_count

        # 主表「关联出库单」：本次涉及的出库单去重（明细的关联出库记录 → 其所属出库单）
        _ob_masters = []
        for _it in data.get('items') or []:
            _m = (_it.get('outbound_master_record_id') or '').strip()
            if _m and _m not in _ob_masters:
                _ob_masters.append(_m)
        if _ob_masters:
            master_fields['关联出库单'] = _ob_masters

        # 3) 创建主记录
        resp = _create_record(_INVOICE_MASTER, master_fields, token)
        if resp.get('code') != 0:
            return jsonify({'success': False, 'error': f"主记录创建失败: {resp.get('msg')}"}), 500
        master_record_id = resp['data']['record']['record_id']

        # 4) 创建明细 + 更新订单已出数量
        detail_errors = []
        detail_ids = []
        order_shipment_accum = {}  # order_record_id -> 本次累加的出货量
        batch_shipment_accum = {}  # 交付批次 record_id -> 本次累加的实出量

        for idx, it in enumerate(data.get('items') or []):
            def _num(v, d=0.0):
                try: return float(v) if v not in (None, '') else d
                except (ValueError, TypeError): return d

            qty = _num(it.get('qty'))
            unit_price = _num(it.get('unit_price'))
            # 单件重量来自产品（前端带过来），后端自动算总净重/总毛重
            unit_net = _num(it.get('unit_net_weight'))
            unit_gross = _num(it.get('unit_gross_weight'))
            boxes = _num(it.get('boxes'))
            volume = _num(it.get('volume_cbm'))

            # PART NO 优先用客户料号
            part_no_final = str(it.get('customer_part_no') or '').strip() or str(it.get('part_no') or '').strip()
            detail_fields = {
                '关联出货单': [master_record_id],
                '客户订单号': str(it.get('order_no') or ''),
                '产品':       str(it.get('product') or ''),
                '智子料号':   part_no_final,
                '报关品名':   str(it.get('customs_name') or ''),
                '商品名称_英文': str(it.get('product_name_en') or ''),
                'HS编码':     str(it.get('hs_code') or ''),
                '材质':       str(it.get('material') or ''),
                '数量':       qty,
                '单价_RMB':   unit_price,
                '单件重量_KG': unit_net,                   # 单件净重
                '单件毛重_KG': unit_gross,                 # 单件毛重
                '包装方式':   str(it.get('packing') or ''),
                '箱数':       boxes,
                '毛重_KG':    round(qty * unit_gross, 3),  # 总毛重 = 数量 × 单件毛重
                '体积_CBM':   volume,
                '下单人':     str(it.get('creator') or ''),
                '备注':       str(it.get('remark') or ''),
            }
            if it.get('order_record_id'):
                detail_fields['关联订单'] = [it['order_record_id']]
                order_shipment_accum[it['order_record_id']] = \
                    order_shipment_accum.get(it['order_record_id'], 0) + qty
            # 关联出库记录（B方案：INV 明细 ← 出库明细，数量按行分摊）
            if it.get('outbound_detail_record_id'):
                detail_fields['关联出库记录'] = [it['outbound_detail_record_id']]
            # 关联交付批次（INV 体现批次）+ 累计本次实出量回写批次
            if it.get('delivery_batch_record_id'):
                detail_fields['关联交付批次'] = [it['delivery_batch_record_id']]
                batch_shipment_accum[it['delivery_batch_record_id']] = \
                    batch_shipment_accum.get(it['delivery_batch_record_id'], 0) + qty

            resp = _create_record(_INVOICE_DETAIL, detail_fields, token)
            if resp.get('code') == 0:
                detail_ids.append(resp['data']['record']['record_id'])
            else:
                detail_errors.append({'index': idx, 'error': resp.get('msg')})

        # 5) 回写订单的"已出数量"
        order_update_errors = []
        for order_rid, add_qty in order_shipment_accum.items():
            rec = _get_record(_ORDER_TABLE, order_rid, token)
            if not rec:
                continue
            of = rec.get('fields', {})
            try:
                old_shipped = float(_extract_text(of.get('已出数量', 0)) or 0)
            except (ValueError, TypeError):
                old_shipped = 0
            new_shipped = old_shipped + add_qty
            upd = _update_record(_ORDER_TABLE, order_rid, {'已出数量': str(int(new_shipped) if new_shipped == int(new_shipped) else new_shipped)}, token)
            if upd.get('code') != 0:
                order_update_errors.append({'order_rid': order_rid, 'error': upd.get('msg')})

        # 5b) 回写交付计划：实际交付数量 += 本次实出量、实际交付日期、交付状态。
        #     勾的是批次时，同一项次的「订单项行」也要累加 —— 行上的数才是该项次的累计已交量，
        #     物料规划按行算未交量（只记批次会把挂在行上的交货漏掉）。
        for batch_rid, add_qty in batch_shipment_accum.items():
            _bump_delivery(_DELIVERY_TABLE, batch_rid, add_qty, token, date_ms=data['date_ms'])

        # 6) 准备 PDF 上下文 → 生成 INVOICE + PL 两份 PDF
        pdf_warning = ''
        try:
            # 抓取客户/主体/地址完整信息
            seller_rec = _get_record(_SELLER_TABLE, data['seller_record_id'], token)
            customer_rec = _get_record(_CUSTOMER_TABLE, data['customer_record_id'], token)
            addr_rec = _get_record(_ADDRESS_TABLE, data['address_record_id'], token) if data.get('address_record_id') else None

            sf = seller_rec.get('fields', {}) if seller_rec else {}
            cf = customer_rec.get('fields', {}) if customer_rec else {}
            af = addr_rec.get('fields', {}) if addr_rec else {}

            # 聚合客户订单号作为 CONTRACT NO.（前端没传就从 items 里取）
            contract_no_final = str(data.get('contract_no', '') or '').strip()
            if not contract_no_final:
                seen = []
                for _it in data.get('items') or []:
                    on = str(_it.get('order_no', '') or '').strip()
                    if on and on not in seen:
                        seen.append(on)
                contract_no_final = ', '.join(seen)

            # 聚合下单日期（取最早的那个，否则用前端传的）
            order_date_final = ''
            if data.get('order_date_ms'):
                order_date_final = datetime.fromtimestamp(int(data['order_date_ms']) / 1000).strftime('%Y/%m/%d')

            # 按出货主体选章（base64 内嵌，避免路径问题）
            seller_name_cn = _extract_text(sf.get('公司名_中文', '')) or _extract_text(sf.get('主体简称', ''))
            seal_path = _pick_company_seal(seller_name_cn)
            seal_url = ''
            if seal_path.exists():
                import base64 as _b64
                suffix = seal_path.suffix.lower().lstrip('.')
                mime = 'image/jpeg' if suffix in ('jpg', 'jpeg') else 'image/png'
                seal_url = f'data:{mime};base64,{_b64.b64encode(seal_path.read_bytes()).decode()}'

            context = {
                'invoice_no': invoice_no,
                'ship_date':  ship_dt.strftime('%Y/%m/%d'),
                'order_date': order_date_final,
                'seal_url':   seal_url,
                'seller': {
                    'name_en':    _extract_text(sf.get('公司名_英文', '')),
                    'name_cn':    seller_name_cn,
                    'address_en': _extract_text(sf.get('地址_英文', '')),
                    'phone':      _extract_text(sf.get('电话', '')),
                    'contact':    _extract_text(sf.get('联系人', '')),
                    'email':      _extract_text(sf.get('邮箱', '')),
                },
                'buyer': {
                    'name_en':    _extract_text(cf.get('客户_英文名', '')) or _extract_text(cf.get('全称', '')),
                    'name_cn':    _extract_text(cf.get('全称', '')),
                    'address_en': _extract_text(af.get('收货地址_英文', '')),
                    'receiver':   _extract_text(af.get('收货人', '')),
                    'phone':      _extract_text(af.get('收货电话', '')),
                },
                'shipping': data.get('shipping_method', ''),
                'terms':    data.get('price_terms', ''),
                'payment':  data.get('payment_terms', ''),
                'contract_no': contract_no_final,
                'from_place':  data.get('from_place', 'CHINA'),
                'to_place':    data.get('to_place', ''),
                'vessel':      data.get('vessel', ''),
                'remark':      data.get('remark', ''),
                'boxes':       float(data.get('boxes') or 0),
                'gross_weight': float(data.get('gross_weight') or 0),
                'net_weight':   float(data.get('net_weight') or 0),
                'volume':       float(data.get('volume') or 0),
                'items': [],
                'total_amount': 0.0,
                'total_qty':    0.0,
                'total_net_weight': 0.0,
                # 托盘汇总（PDF 底部显示 "Total X CTNs on Y PLTs"）
                'pallet_count':  pallet_count,
            }
            def _numx(v, d=0.0):
                try: return float(v) if v not in (None, '') else d
                except (ValueError, TypeError): return d

            total_amt = 0.0
            total_qty = 0.0
            total_nw = 0.0
            total_boxes = 0.0
            total_gw = 0.0
            total_vol = 0.0
            for it in data.get('items') or []:
                q = _numx(it.get('qty'))
                up = _numx(it.get('unit_price'))
                u_net = _numx(it.get('unit_net_weight'))
                u_gross = _numx(it.get('unit_gross_weight'))
                boxes_i = _numx(it.get('boxes'))
                vol_i = _numx(it.get('volume_cbm'))
                amt = q * up
                nw_i = q * u_net
                gw_i = q * u_gross
                total_amt += amt
                total_qty += q
                total_nw += nw_i
                total_boxes += boxes_i
                total_gw += gw_i
                total_vol += vol_i
                # PART NO 优先用客户料号
                pdf_part_no = str(it.get('customer_part_no') or '').strip() or str(it.get('part_no') or '').strip()
                # 金蝶料号与客户料号并列印(2026-12-09 起料号以金蝶为主;客户料号客户报关要用,照留)
                try:
                    import kingdee_codes
                    _kd_code = kingdee_codes.lookup(it.get('part_no'), it.get('customer_part_no'))
                except Exception:
                    _kd_code = ''
                # 交付订单/项次（写进 DESCRIPTION，标明这条交付哪个订单的哪个项次）
                _ono = str(it.get('order_no') or '').strip()
                _lno = str(it.get('line_no') or '').strip()
                _dref = (f'交付 PO {_ono} 项次{_lno}' if _ono and _lno else (f'交付 PO {_ono}' if _ono else ''))
                context['items'].append({
                    'delivery_ref': _dref,
                    'product':     it.get('product') or '',
                    'part_no':     pdf_part_no,
                    'kingdee_code': _kd_code,
                    'customs_name': it.get('customs_name') or '',
                    'product_name_en': it.get('product_name_en') or '',
                    'hs_code':     it.get('hs_code') or '',
                    'material':    it.get('material') or '',
                    'qty':         q,
                    'unit_price':  up,
                    'amount':      amt,
                    'unit_net_weight':   u_net,
                    'unit_gross_weight': u_gross,
                    'net_weight':  nw_i,
                    'gross_weight': gw_i,
                    'packing':     it.get('packing') or '',
                    'boxes':       boxes_i,
                    'volume':      vol_i,
                })
            # 打印前合并：同一 PART NO + 同一 PO 项次 + 同一单价的行合成一行。
            #
            # 拆开是因为一条 INV 明细只能挂一条出库记录（追溯需要，别改），
            # 但客户不关心这批货是我们哪次出库发的——他看到的应该是按他的 PO 行来。
            # 更要紧的是**箱数在这些行之间没法拆**：同一个 PO 项次的货装在同一批箱子里，
            # 两行都写箱数会重复计数，只写一行就出现"有数量没箱数"的空行。
            # 合并后箱数与总数自然对上，飞书里的明细仍是拆开的，追溯不受影响。
            _merged, _seen = [], {}
            for _it in context['items']:
                _k = (_it['part_no'], _it['delivery_ref'], _it['unit_price'])
                if _k in _seen:
                    _m = _seen[_k]
                    for _f in ('qty', 'amount', 'net_weight', 'gross_weight',
                               'boxes', 'volume'):
                        _m[_f] = round(_m[_f] + _it[_f], 6)
                else:
                    _seen[_k] = dict(_it)
                    _merged.append(_seen[_k])
            context['items'] = _merged

            context['total_amount'] = total_amt
            context['total_qty']    = total_qty
            context['total_net_weight'] = total_nw
            context['total_boxes']  = total_boxes
            context['total_gross_weight'] = total_gw
            context['total_volume'] = total_vol

            # INVOICE PDF
            inv_pdf = _render_pdf('invoice.html', context)
            inv_token = _upload_pdf(inv_pdf, f'INVOICE_{invoice_no}.pdf', token)

            # PL PDF
            pl_pdf = _render_pdf('packing_list.html', context)
            pl_token = _upload_pdf(pl_pdf, f'PL_{invoice_no}.pdf', token)

            # 更新主记录的附件字段
            _update_record(_INVOICE_MASTER, master_record_id, {
                'INVOICE_PDF': [{'file_token': inv_token}],
                'PL_PDF':      [{'file_token': pl_token}],
            }, token)
        except Exception as pe:
            import traceback; traceback.print_exc()
            pdf_warning = f'PDF 生成失败: {str(pe)}'

        return jsonify({
            'success': True,
            'invoice_no': invoice_no,
            'master_record_id': master_record_id,
            'detail_record_ids': detail_ids,
            'detail_errors': detail_errors,
            'order_update_errors': order_update_errors,
            'pdf_warning': pdf_warning,
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ POST: 撤销（软删除） ============

@invoice_bp.route('/api/erp/invoice/revoke', methods=['POST'])
@writes_tables('INV出货单主表', 'INV出货明细', '订单', '交付计划批次', '出库单头表', '出库记录')  # 写完把这几张表刷进副本(W2-1)
def revoke_invoice():
    data = request.get_json() or {}
    master_rid = data.get('master_record_id')
    if not master_rid:
        return jsonify({'success': False, 'error': '缺少 master_record_id'}), 400
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        rec = _get_record(_INVOICE_MASTER, master_rid, token)
        if not rec:
            return jsonify({'success': False, 'error': '主记录不存在'}), 404
        mf = rec.get('fields', {})
        invoice_no = _extract_text(mf.get('INVOICE号', ''))
        old_remark = _extract_text(mf.get('备注', ''))

        if _REVOKED_PREFIX in old_remark:
            return jsonify({'success': False, 'error': '该出货单已撤销'}), 400

        ts = datetime.now().strftime('%Y-%m-%d %H:%M')
        new_remark = f'{_REVOKED_PREFIX} 撤销于 {ts} · {old_remark}'.strip(' ·')

        upd = _update_record(_INVOICE_MASTER, master_rid, {'备注': new_remark}, token)
        if upd.get('code') != 0:
            return jsonify({'success': False, 'error': f'标记撤销失败: {upd.get("msg")}'}), 500

        # 关联明细 + 回退订单已出数量 + 回退交付批次实际交付
        details = _list_records(_INVOICE_DETAIL, token)
        marked = 0
        reversed_orders = {}
        reversed_batches = {}
        for d in details:
            df = d.get('fields', {})
            master_ids = _extract_linked_ids(df.get('关联出货单', []))
            if master_rid not in master_ids:
                continue
            d_remark = _extract_text(df.get('备注', ''))
            if _REVOKED_PREFIX not in d_remark:
                _update_record(_INVOICE_DETAIL, d['record_id'],
                               {'备注': f'{_REVOKED_PREFIX} 撤销于 {ts} · {d_remark}'.strip(' ·')},
                               token)
                marked += 1
            try:
                qty = float(df.get('数量', 0) or 0)
            except (ValueError, TypeError):
                qty = 0
            # 回退订单已出数量
            for oid in _extract_linked_ids(df.get('关联订单', [])):
                reversed_orders[oid] = reversed_orders.get(oid, 0) + qty
            # 回退交付批次实际交付数量
            for bid in _extract_linked_ids(df.get('关联交付批次', [])):
                reversed_batches[bid] = reversed_batches.get(bid, 0) + qty

        for oid, sub_qty in reversed_orders.items():
            rec = _get_record(_ORDER_TABLE, oid, token)
            if not rec:
                continue
            try:
                old_shipped = float(_extract_text(rec.get('fields', {}).get('已出数量', 0)) or 0)
            except (ValueError, TypeError):
                old_shipped = 0
            new_shipped = max(old_shipped - sub_qty, 0)
            _update_record(_ORDER_TABLE, oid,
                           {'已出数量': str(int(new_shipped) if new_shipped == int(new_shipped) else new_shipped)},
                           token)

        # 回退交付计划：实际交付数量 -= 本次撤销量（批次连带订单项行），并重算交付状态
        for bid, sub_qty in reversed_batches.items():
            _bump_delivery(_DELIVERY_TABLE, bid, -sub_qty, token)

        return jsonify({
            'success': True,
            'invoice_no': invoice_no,
            'marked_details': marked,
            'reversed_order_count': len(reversed_orders),
            'reversed_batch_count': len(reversed_batches),
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 报关单草单 + 申报要素 Excel 生成 ============

# 运输方式 → 报关单用语
_SHIPPING_CN_MAP = {
    'BY AIR': '航空运输',
    'BY SEA': '水路运输',
    'BY TRUCK': '公路运输',
    'BY EXPRESS': '航空运输',
}


def _pick_company_seal(company_name: str) -> Path:
    """按出货主体选章；未知主体时回退默认章"""
    backend = Path(__file__).parent
    name = (company_name or '').strip()

    candidates = []
    if '苏州' in name:
        candidates.extend([
            backend / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.jpg",
            backend / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.png",
        ])
    elif '陕西' in name or 'Shaanxi' in name or any(a in name for a in site_config.get_list('COMPANY_EN_ALIASES')):
        candidates.append(backend / '业务专用章.png')

    # 默认回退
    candidates.extend([
        backend / '业务专用章.png',
        backend / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.jpg",
    ])
    for p in candidates:
        if p.exists():
            return p
    return backend / '业务专用章.png'
_DEFAULT_COUNTRY_ORIGIN = '中国'
_DEFAULT_INNER_SOURCE  = '徐州市鼓楼区'   # 组合加工在代工厂完成,货源地按实际产地报

def _fill_customs_excel(master_rid: str, token: str) -> bytes:
    """
    打开报关模板 → 填入本次出货数据 → 返回 Excel 字节流
    模板路径：backend/templates/customs_declaration_template.xlsx
    """
    from openpyxl import load_workbook
    tpl_path = Path(__file__).parent / 'templates' / 'customs_declaration_template.xlsx'
    if not tpl_path.exists():
        raise RuntimeError(f'报关模板不存在: {tpl_path}')

    # 1. 读主记录 + 明细
    master = _get_record(_INVOICE_MASTER, master_rid, token)
    if not master:
        raise RuntimeError('主记录不存在')
    mf = master.get('fields', {})
    invoice_no = _extract_text(mf.get('INVOICE号', ''))

    all_details = _list_records(_INVOICE_DETAIL, token)
    details = []
    for d in all_details:
        df = d.get('fields', {})
        master_ids = _extract_linked_ids(df.get('关联出货单', []))
        if master_rid in master_ids:
            details.append(d)

    # 2. 客户 / 主体
    cust_ids = _extract_linked_ids(mf.get('客户', []))
    customer = _get_record(_CUSTOMER_TABLE, cust_ids[0], token) if cust_ids else None
    seller_ids = _extract_linked_ids(mf.get('出货主体', []))
    seller = _get_record(_SELLER_TABLE, seller_ids[0], token) if seller_ids else None

    # 3. 产品映射（为了补 客户料号/用途/材质）
    orders_all = _list_records(_ORDER_TABLE, token)
    order_map = {o['record_id']: o for o in orders_all}
    products_all = _list_records(_PRODUCT_TABLE, token)
    product_map = {p['record_id']: p for p in products_all}

    def _pnum(v, d=0.0):
        try: return float(v) if v not in (None, '') else d
        except (ValueError, TypeError): return d

    # 4. 每条明细补齐字段
    enriched = []
    for d in details:
        df = d.get('fields', {})
        order_ids = _extract_linked_ids(df.get('关联订单', []))
        product_pf = {}
        if order_ids and order_ids[0] in order_map:
            o = order_map[order_ids[0]]
            pr_ids = _extract_linked_ids(o.get('fields', {}).get('产品', []))
            if pr_ids and pr_ids[0] in product_map:
                product_pf = product_map[pr_ids[0]].get('fields', {})

        qty = _pnum(df.get('数量', 0))
        unit_price = _pnum(df.get('单价_RMB', 0))
        customer_part_no = _extract_text(product_pf.get('客户料号', '')).strip()
        # PART NO 优先用客户料号
        part_no = customer_part_no or _extract_text(df.get('智子料号', ''))
        enriched.append({
            'hs_code':       _extract_text(df.get('HS编码', '')) or _extract_text(product_pf.get('HS编码', '')),
            # 全部单据(订单/发票/箱单/报关单)统一以「报关品名」为准——
            # 用户 2026-09-01 定的基准。报关口径的通用品名要和 HS 编码的商品
            # 描述对得上,内部代号(HVCMC/CMCDMC 这类)直接报关会被要求解释。
            # 产品名称只在报关品名为空时兜底。
            'customs_name':  (_extract_text(df.get('报关品名', ''))
                              or _extract_text(product_pf.get('报关品名', ''))
                              or _extract_text(df.get('产品', ''))
                              or _extract_text(product_pf.get('产品名称', ''))),
            'name_en':       _extract_text(df.get('商品名称_英文', '')) or _extract_text(product_pf.get('商品名称_英文', '')),
            'material':      _extract_text(df.get('材质', '')) or _extract_text(product_pf.get('材质', '')),
            'customer_part_no': customer_part_no,
            'part_no':       part_no,
            'usage':         _extract_text(product_pf.get('用途', '')),
            'qty':           qty,
            'unit_price':    unit_price,
            'amount':        round(qty * unit_price, 2),
        })

    # 4b. 合并同商品(与发票/箱单同一规则)。
    # 一张 INV 里同一产品可能因挂不同出库记录被拆成几条明细,
    # 报关单如果照抄就会出现"同一个商品报了3个项号",申报要素也就对不上号。
    _mg, _seen = [], {}
    for _e in enriched:
        _k = (_e['hs_code'], _e['customs_name'], _e['customer_part_no'], _e['unit_price'])
        if _k in _seen:
            _seen[_k]['qty'] = round(_seen[_k]['qty'] + _e['qty'], 6)
            _seen[_k]['amount'] = round(_seen[_k]['amount'] + _e['amount'], 2)
        else:
            _seen[_k] = dict(_e)
            _mg.append(_seen[_k])
    enriched = _mg

    # 5. 加载模板填数
    wb = load_workbook(str(tpl_path))
    ws1 = wb['报关单草单']

    # A5 境内发货人（如果 seller 有就覆盖）
    if seller:
        sf = seller.get('fields', {})
        name_cn = _extract_text(sf.get('公司名_中文', '')) or _extract_text(sf.get('主体简称', ''))
        if name_cn:
            ws1['A5'] = name_cn

    # A7 境外收货人
    if customer:
        cf = customer.get('fields', {})
        name_en = _extract_text(cf.get('客户_英文名', '')) or _extract_text(cf.get('全称', '')) or _extract_text(cf.get('简称', ''))
        if name_en:
            ws1['A7'] = name_en

    # E7 运输方式
    ship_method = _extract_text(mf.get('运输方式', ''))
    if ship_method:
        ws1['E7'] = _SHIPPING_CN_MAP.get(ship_method, ship_method)

    # A11 合同协议号（拼接所有客户订单号）
    contract_nos = []
    for d in details:
        on = _extract_text(d.get('fields', {}).get('客户订单号', ''))
        if on and on not in contract_nos:
            contract_nos.append(on)
    ws1['A11'] = ', '.join(contract_nos) if contract_nos else _extract_text(mf.get('合同号', ''))

    # E11/G11/L11 贸易国/运抵国/指运港
    to_place_en = _extract_text(mf.get('目的地', ''))
    trade_country_cn = '中国台湾' if 'TAIWAN' in to_place_en.upper() else to_place_en or '中国台湾'
    ws1['E11'] = trade_country_cn
    ws1['G11'] = trade_country_cn
    ws1['L11'] = trade_country_cn

    # A13 包装种类（默认纸箱）、E13 件数、F13 毛重、G13 净重
    ws1['A13'] = '纸箱'
    boxes_total = _pnum(mf.get('箱数', 0))
    gw_total    = _pnum(mf.get('毛重_KG', 0))
    nw_total    = _pnum(mf.get('净重_KG', 0))
    if boxes_total:
        ws1['E13'] = int(boxes_total) if boxes_total == int(boxes_total) else boxes_total
    if gw_total:
        ws1['F13'] = round(gw_total, 3)
    if nw_total:
        ws1['G13'] = round(nw_total, 3)

    # J13 成交方式
    terms = _extract_text(mf.get('价格条款', ''))
    if terms:
        ws1['J13'] = terms

    # N13 保费默认（已在模板）

    # 项号 1~6（每个商品占 3 行：第 r 行主数据，r+1 行为申报要素简写，r+2 空或其它）
    item_rows = [19, 22, 25, 28, 31, 34]
    for idx, d in enumerate(enriched[:6]):
        r = item_rows[idx]
        ws1[f'A{r}'] = idx + 1
        ws1[f'B{r}'] = d['hs_code']
        # 商品名称及规格型号 = 报关品名 + 空格 + 客户料号
        desc = d['customs_name']
        if d['customer_part_no']:
            desc = f"{desc} {d['customer_part_no']}"
        ws1[f'D{r}'] = desc
        # 数量及单位
        ws1[f'G{r}'] = int(d['qty']) if d['qty'] == int(d['qty']) else d['qty']
        ws1[f'H{r}'] = '支'
        # 单价/总价/币制（三行合一单元格）
        ws1[f'J{r}'] = f"{d['unit_price']}\n{d['amount']}\n人民币"
        ws1[f'L{r}'] = _DEFAULT_COUNTRY_ORIGIN
        ws1[f'M{r}'] = trade_country_cn
        ws1[f'O{r}'] = _DEFAULT_INNER_SOURCE
        ws1[f'R{r}'] = '照章征税'
        # 下一行 D 填规格型号（申报要素简化版）
        spec_line = '|'.join([
            '电源零部件',
            '无牌',       # 品牌类型
            '不享惠',
            d['usage'] or '通用于测试电源器',
            '无牌',       # 品牌
            d['customer_part_no'] or '无型号',
            d['material'] or '铁氧体',
        ])
        ws1[f'D{r+1}'] = spec_line

    # 合计数量 / 合计金额
    total_qty_all = sum(d['qty'] for d in enriched)
    total_amt_all = sum(d['amount'] for d in enriched)
    ws1['F37'] = int(total_qty_all) if total_qty_all == int(total_qty_all) else total_qty_all
    ws1['J37'] = round(total_amt_all, 2)

    # 6. 申报要素（C列第1商品，G列第2商品；更多的暂用警告）
    # 模板只画了两块(标签B/值C、标签F/值G),第3个商品起要自己补标签,
    # 否则多出来的商品在申报要素里根本不出现——报关行只能手工补,等于没自动化
    ws2 = wb['申报要素']
    from openpyxl.utils import get_column_letter
    _LABELS = ['商品编码：', '商品名称：', '品牌类型:', '出口享惠情况:',
               '用途：', '品牌:', '型号：', '材质：']
    _LBL_COL, _STEP = 2, 4        # B 列起,每个商品占 4 列

    def fill_declaration(i, d):
        lbl = get_column_letter(_LBL_COL + i * _STEP)
        col = get_column_letter(_LBL_COL + i * _STEP + 1)
        for row, text in enumerate(_LABELS, start=2):
            if ws2[f'{lbl}{row}'].value in (None, ''):
                ws2[f'{lbl}{row}'] = text        # 模板没画的块补上标签
        ws2[f'{col}2'] = d['hs_code']
        ws2[f'{col}3'] = d['customs_name']
        ws2[f'{col}4'] = '无牌'
        ws2[f'{col}5'] = '不享惠'
        ws2[f'{col}6'] = d['usage'] or '通用于测试电源器的样品测试对比'
        ws2[f'{col}7'] = '无牌'
        ws2[f'{col}8'] = d['customer_part_no'] or '无型号'
        ws2[f'{col}9'] = d['material'] or '铁氧体'

    for _i, _d in enumerate(enriched):
        fill_declaration(_i, _d)

    # 7. 输出字节流
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


@invoice_bp.route('/api/erp/invoice/customs-excel', methods=['GET'])
def customs_excel():
    master_rid = request.args.get('master_record_id')
    if not master_rid:
        return jsonify({'success': False, 'error': '缺少 master_record_id'}), 400
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 先查出 invoice_no 做文件名
        master = _get_record(_INVOICE_MASTER, master_rid, token)
        invoice_no = _extract_text(master.get('fields', {}).get('INVOICE号', '')) if master else master_rid
        pdf_bytes = _fill_customs_excel(master_rid, token)
        filename = f'报关资料_{invoice_no}.xlsx'
        # URL 编码文件名（中文）
        from urllib.parse import quote
        return send_file(
            io.BytesIO(pdf_bytes),
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name=filename,
        )
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ PDF 下载 ============

@invoice_bp.route('/api/erp/invoice/download-pdf', methods=['GET'])
def download_invoice_pdf():
    file_token = request.args.get('file_token')
    if not file_token:
        return jsonify({'success': False, 'error': '缺少 file_token'}), 400
    kind = request.args.get('kind', 'invoice')  # invoice / pl
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        extra = json.dumps({'bitablePerm': {'tableId': _INVOICE_MASTER, 'rev': 0}})
        tmp_resp = requests.get(
            'https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
            headers={'Authorization': f'Bearer {token}'},
            params={'file_tokens': file_token, 'extra': extra},
            timeout=30,
        )
        tmp_data = tmp_resp.json()
        if tmp_data.get('code') == 0:
            urls = tmp_data.get('data', {}).get('tmp_download_urls', [])
            if urls:
                dl = requests.get(urls[0]['tmp_download_url'], timeout=60)
                if dl.status_code == 200:
                    return send_file(
                        io.BytesIO(dl.content),
                        mimetype='application/pdf',
                        as_attachment=False,
                        download_name=f'{kind}_{file_token}.pdf',
                    )
        return jsonify({'success': False, 'error': '下载失败', 'tmp_api_resp': tmp_data}), 500
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
