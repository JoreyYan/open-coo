"""订单管理 API

订单表：ORDER_TABLE_ID，字段：
  订单号码 (Text) | 客户 (Link→客户表) | 产品 (Link→产品型号)
  下单数量(QTY) (Number) | 单价(RMB) (Text) | 下单日期 (Text) | PromiseDate (DateTime)
  PAYMENT TERMS (SingleSelect) | 订单状态 (SingleSelect) | 是否完结 (SingleSelect)
  智子料号 (Lookup,RO) | 已出数量 (Text) | 差额数量 (Formula,RO)
  备注 (Text) | 订单附件 (Attachment)
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import io
import json
import math
import requests
from datetime import datetime
from flask import Blueprint, request, jsonify, send_file
from master_data import reads_record, reads_table, writes_tables
from middleware.auth_middleware import require_auth
from order_items import (OrderItemError, encode_order_item_remark, finite_order_number,
                         order_item_view, shipped_quantity_view)

order_bp = Blueprint('order', __name__)

_ERP_APP_TOKEN  = site_config.get('ERP_APP_TOKEN')
_ORDER_TABLE    = site_config.get('ORDER_TABLE_ID')
_PRODUCT_TABLE  = site_config.get('PRODUCT_TABLE_ID')
_CUSTOMER_TABLE = site_config.get('CUSTOMER_TABLE_ID')


def _get_token():
    app_id = os.getenv('FEISHU_APP_ID')
    app_secret = os.getenv('FEISHU_APP_SECRET')
    if not app_id or not app_secret:
        return None
    r = requests.post(
        'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        json={'app_id': app_id, 'app_secret': app_secret}, timeout=15,
    )
    return r.json().get('tenant_access_token')


@reads_table('table_id')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _list_records(table_id, token, page_size=500, *, strict=False):
    out = []
    page_token = None
    while True:
        params = {'page_size': page_size}
        if page_token:
            params['page_token'] = page_token
        r = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records',
            headers={'Authorization': f'Bearer {token}'},
            params=params, timeout=60,
        )
        payload = r.json()
        if strict and payload.get('code') != 0:
            raise RuntimeError('读取关联记录失败，请稍后重试')
        d = payload.get('data', {})
        out.extend(d.get('items') or [])
        if not d.get('has_more'):
            break
        page_token = d.get('page_token')
    return out


def _list_fields(table_id, token):
    r = requests.get(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/fields',
        headers={'Authorization': f'Bearer {token}'}, timeout=30,
    )
    return r.json().get('data', {}).get('items') or []


def _create_record(table_id, fields, token):
    r = requests.post(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records',
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
        json={'fields': fields}, timeout=30,
    )
    return r.json()


@reads_record('table_id', 'record_id')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _get_record(table_id, record_id, token):
    r = requests.get(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records/{record_id}',
        headers={'Authorization': f'Bearer {token}'}, timeout=30,
        params={'automatic_fields': 'true'} if table_id == _ORDER_TABLE else None,
    )
    d = r.json()
    if d.get('code') == 0:
        return d.get('data', {}).get('record')
    return None


def _extract_text(v):
    if v is None: return ''
    if isinstance(v, str): return v
    if isinstance(v, (int, float)): return str(v)
    if isinstance(v, list):
        return ''.join(
            (it.get('text') or it.get('name') or '') if isinstance(it, dict) else str(it)
            for it in v
        )
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    return str(v)


def _extract_linked_ids(v):
    if not isinstance(v, list):
        return []
    out = []
    for it in v:
        if isinstance(it, dict):
            out.extend(it.get('record_ids') or [])
    return out


def _parse_order_date_ms(s):
    """把"下单日期"Text 字段尽量解析成 unix ms。兼容多种格式。
    返回 0 表示无法解析。
    """
    if not s:
        return 0
    s = str(s).strip()
    if not s:
        return 0
    import re
    from datetime import datetime
    # 抓 年/月/日 三个数字
    m = re.search(r'(\d{4})\D+(\d{1,2})\D+(\d{1,2})', s)
    if not m:
        return 0
    try:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return int(datetime(y, mo, d).timestamp() * 1000)
    except (ValueError, OverflowError):
        return 0


def _ensure_singleselect_option(table_id, field_name, option_name, token):
    """SingleSelect 字段没有该选项时自动追加。返回 True 表示选项可用。"""
    try:
        fields = _list_fields(table_id, token)
        target = None
        for f in fields:
            if f.get('field_name') == field_name and f.get('type') == 3:
                target = f
                break
        if not target:
            return False
        opts = (target.get('property') or {}).get('options') or []
        names = [o.get('name') for o in opts]
        if option_name in names:
            return True
        # 追加新选项
        new_opts = opts + [{'name': option_name}]
        field_id = target.get('field_id')
        r = requests.put(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/fields/{field_id}',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json={'field_name': field_name, 'type': 3, 'property': {'options': new_opts}},
            timeout=30,
        )
        d = r.json()
        if d.get('code') == 0:
            return True
        print(f'[order_api] 追加 SingleSelect 选项失败: {d.get("msg")}')
        return False
    except Exception as e:
        print(f'[order_api] _ensure_singleselect_option 异常: {e}')
        return False


# ==================== 端点 ====================

_INV_MASTER_T = site_config.get('INVOICE_MASTER_ID')
_INV_DETAIL_T = site_config.get('INVOICE_DETAIL_ID')
_DELIVERY_T = site_config.get('DELIVERY_TABLE_ID')


def _update_record(table_id, record_id, fields, token):
    r = requests.put(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records/{record_id}',
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
        json={'fields': fields}, timeout=30,
    )
    return r.json()


@order_bp.route('/api/erp/orders/reconcile-shipped', methods=['POST'])
@writes_tables('订单')  # 写完把这几张表刷进副本(W2-1)
def reconcile_shipped():
    """按出货明细（非撤销）核对订单的「已出数量」。默认只报差异。

    body {"apply": true} 写回，默认 mode=raise「只补不降」：只在发票汇总大于现值时抬上去。
    ERP 开票功能之前的出货不在发票表里（多数老订单发票汇总是 0），按发票覆盖会把正确的历史值抹掉，
    所以想覆盖必须显式传 mode="overwrite"。
    发票汇总同时按「关联订单」link 和「订单号码+料号」文本两种口径统计，取大的那个 ——
    历史明细常常没挂 link，只挂 link 会把已出货算成 0。
    """
    body = request.get_json() or {}
    do_apply = bool(body.get('apply'))
    mode = str(body.get('mode') or 'raise').lower()
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 出货明细的料号列新单存客户料号（M12-000235 这种），用交付计划行折回我方料号
        cust2model = {}
        for r in _list_records(_DELIVERY_T, token):
            f = r.get('fields', {})
            c = _extract_text(f.get('客户料号', '')).strip()
            m = _extract_text(f.get('智子料号', '')).strip()
            if c and m:
                cust2model.setdefault(c, m)
        masters = {m['record_id']: m.get('fields', {}) for m in _list_records(_INV_MASTER_T, token)}
        invoiced, invoiced_key = {}, {}
        for det in _list_records(_INV_DETAIL_T, token):
            f = det.get('fields', {})
            if '[已撤销]' in _extract_text(f.get('备注', '')):
                continue
            if any('[已撤销]' in _extract_text(masters.get(m, {}).get('备注', ''))
                   for m in _extract_linked_ids(f.get('关联出货单', []))):
                continue
            try:
                qty = float(_extract_text(f.get('数量', '')) or 0)
            except (TypeError, ValueError):
                qty = 0.0
            if not qty:
                continue
            for oid in _extract_linked_ids(f.get('关联订单', [])):
                invoiced[oid] = invoiced.get(oid, 0.0) + qty
            ono = _extract_text(f.get('客户订单号', '')).strip().lstrip('0')
            part = _extract_text(f.get('智子料号', '')).strip()
            if ono and part:
                k = (ono, cust2model.get(part, part))
                invoiced_key[k] = invoiced_key.get(k, 0.0) + qty

        diffs, applied, errors = [], 0, []
        for r in _list_records(_ORDER_TABLE, token):
            f = r.get('fields', {})
            try:
                stored = float(_extract_text(f.get('已出数量', '')) or 0)
            except (TypeError, ValueError):
                stored = 0.0
            by_link = invoiced.get(r['record_id'], 0.0)
            by_key = invoiced_key.get((_extract_text(f.get('订单号码', '')).strip().lstrip('0'),
                                       _extract_text(f.get('智子料号', '')).strip()), 0.0)
            # 有「订单号码+料号」口径就用它：同一张客户单下多个料号的明细常常全挂在一条订单行的 link 上
            got = by_key if by_key > 0 else by_link
            if abs(stored - got) < 0.001:
                continue
            try:
                ordered = float(_extract_text(f.get('下单数量（QTY）', '')) or 0)
            except (TypeError, ValueError):
                ordered = 0.0
            row = {
                'record_id': r['record_id'],
                'order_no': _extract_text(f.get('订单号码', '')),
                'product': _extract_text(f.get('产品', '')),
                'ordered': ordered, 'stored': stored, 'invoiced': got,
                'by_link': by_link, 'by_key': by_key,
                'delta': round(got - stored, 3),
            }
            diffs.append(row)
            if do_apply and (mode == 'overwrite' or got > stored):
                val = str(int(got) if got == int(got) else got)
                resp = _update_record(_ORDER_TABLE, r['record_id'], {'已出数量': val}, token)
                if resp.get('code') == 0:
                    applied += 1
                else:
                    errors.append({'order_no': row['order_no'], 'error': resp.get('msg')})
        diffs.sort(key=lambda x: -abs(x['delta']))
        return jsonify({'success': True, 'applied': do_apply, 'mode': mode, 'diff_count': len(diffs),
                        'raise_count': sum(1 for x in diffs if x['delta'] > 0),
                        'lower_count': sum(1 for x in diffs if x['delta'] < 0),
                        'written': applied, 'errors': errors, 'diffs': diffs})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@order_bp.route('/api/erp/orders/list', methods=['GET'])
def list_orders():
    """列出所有订单，支持 status / customer 筛选（query 参数）"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    status_filter = (request.args.get('status') or '').strip()
    customer_filter = (request.args.get('customer') or '').strip()

    try:
        records = _list_records(_ORDER_TABLE, token)
        out = []
        for r in records:
            f = r.get('fields', {})
            customer = _extract_text(f.get('客户', ''))
            status = _extract_text(f.get('订单状态', ''))
            if status_filter and status != status_filter:
                continue
            if customer_filter and customer_filter not in customer:
                continue

            try:
                qty_total = float(f.get('下单数量（QTY）', 0) or 0)
            except (ValueError, TypeError):
                qty_total = 0
            shipment = shipped_quantity_view(
                _extract_text(f.get('已出数量', '')), qty_total,
                _extract_text(f.get('是否完结', '')),
            )

            try:
                unit_price = float(_extract_text(f.get('单价（RMB）', 0)) or 0)
            except (ValueError, TypeError):
                unit_price = 0

            product_ids = _extract_linked_ids(f.get('产品', []))
            item = order_item_view(
                _extract_text(f.get('备注', '')), product_ids=product_ids,
                product_name=_extract_text(f.get('产品', '')),
                part_no=_extract_text(f.get('智子料号', '')),
            )

            order_date_text = _extract_text(f.get('下单日期', ''))
            _atts = f.get('订单附件') or []
            attachments = [{'name': a.get('name', ''), 'file_token': a.get('file_token', '')}
                           for a in _atts if isinstance(a, dict) and a.get('file_token')]
            out.append({
                'record_id':    r['record_id'],
                'order_no':     _extract_text(f.get('订单号码', '')),
                'customer':     customer,
                **item,
                'qty_total':    qty_total,
                **shipment,
                'unit_price':   unit_price,
                'amount':       qty_total * unit_price,
                'order_date':   order_date_text,
                'order_date_ms': _parse_order_date_ms(order_date_text),
                'promise_date': f.get('PromiseDate'),
                'payment_terms': _extract_text(f.get('PAYMENT TERMS', '')),
                'status':       status,
                'finished':     _extract_text(f.get('是否完结', '')),
                'has_attachment': bool(attachments),
                'attachments': attachments,
            })
        # 默认按下单日期倒序（最新订单在前），无下单日期的按 order_no 兜底
        out.sort(key=lambda x: (x.get('order_date_ms') or 0, x['order_no']), reverse=True)
        return jsonify({'success': True, 'orders': out})

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@order_bp.route('/api/erp/orders/customers', methods=['GET'])
def list_order_customers():
    """直接返回客户表的所有客户（订单表的「客户」字段已经是 Link 到这张表）"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        cust_records = _list_records(_CUSTOMER_TABLE, token)
        from master_data import disabled_ids, CUSTOMER
        off = disabled_ids(CUSTOMER)        # ERP 里停用的客户:开新单选不到
        all_customers = []
        for r in cust_records:
            if r['record_id'] in off:
                continue
            cf = r.get('fields', {})
            short = _extract_text(cf.get('简称', ''))
            full = _extract_text(cf.get('全称', ''))
            display = short or full
            if display:
                all_customers.append({
                    'record_id': r['record_id'],
                    'name': display,
                    'full_name': full or display,
                })
        all_customers.sort(key=lambda x: x['name'])
        return jsonify({'success': True, 'all_customers': all_customers})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@order_bp.route('/api/erp/orders/products', methods=['GET'])
def list_order_products():
    """按客户过滤的产品列表（复用产品型号表）。如未传 customer，返回全部产品。"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    customer_record_id = request.args.get('customer_record_id')
    try:
        from master_data import disabled_ids
        off = disabled_ids(_PRODUCT_TABLE)  # ERP 里停用的产品:开新单选不到
        recs = _list_records(_PRODUCT_TABLE, token)
        out = []
        for r in recs:
            if r['record_id'] in off:
                continue
            f = r.get('fields', {})
            if customer_record_id:
                linked = f.get('客户', [])
                ids = _extract_linked_ids(linked)
                if customer_record_id not in ids:
                    continue
            name = _extract_text(f.get('产品名称', '')) or r['record_id']
            part = _extract_text(f.get('产品料号', '')) or str(f.get('手动料号', ''))
            out.append({
                'record_id': r['record_id'],
                'name': name,
                'part_number': part,
                'display': f"{name}（{part}）" if part else name,
            })
        return jsonify({'success': True, 'products': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@order_bp.route('/api/erp/orders/create', methods=['POST'])
@writes_tables('订单')  # 写完把这几张表刷进副本(W2-1)
def create_order():
    """新建订单

    Body:
      order_no       *  订单号码
      customer_record_id *  客户表 record_id
      product_record_id    产品 record_id；普通产品必填，样品/模具可留空
      order_kind           product（默认）/ sample / tooling
      item_description     客户原文品名；样品/模具必填，不据此猜内部料号
      customer_line_no     客户 PO 项次文本
      unit                 原件单位；未明确时留空
      qty_total      *  大于 0 的有限下单数量
      unit_price        大于或等于 0 的有限单价 RMB；默认 0（支持免费样品）
      order_date        下单日期文本，比如 "2026/05/27"，可空
      promise_date_ms   交期 unix ms，可空
      payment_terms     B60 月結60天期票(25日) / TADV T/T IN ADVANCE
      status            默认 "已下单"
      remark            备注，可空
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': '订单请求必须是 JSON 对象'}), 400
    order_no = str(data.get('order_no', '')).strip()
    customer_rid = data.get('customer_record_id')  # 客户表的 record_id
    product_rid = data.get('product_record_id') or ''
    try:
        qty_total = finite_order_number(data.get('qty_total', 0), '下单数量')
        price_input = data.get('unit_price')
        unit_price = finite_order_number(0 if price_input in (None, '') else price_input,
                                         '单价', allow_zero=True)
        if not math.isfinite(qty_total * unit_price):
            raise OrderItemError('订单金额超出有效数值范围')
        encoded_remark = encode_order_item_remark(
            data.get('remark', ''), order_kind=data.get('order_kind', 'product'),
            item_description=data.get('item_description', ''),
            customer_line_no=data.get('customer_line_no', ''), unit=data.get('unit', ''),
        )
        item = order_item_view(encoded_remark, product_ids=[product_rid] if product_rid else [],
                               product_name='', part_no='')
    except OrderItemError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400

    if not (order_no and isinstance(customer_rid, str) and customer_rid.strip()
            and isinstance(product_rid, str)):
        return jsonify({
            'success': False,
            'error': '订单号码、客户必填，产品 record_id 必须是文本',
        }), 400
    customer_rid = customer_rid.strip()
    product_rid = product_rid.strip()
    if item['order_kind'] == 'product' and not product_rid:
        return jsonify({'success': False, 'error': '普通产品订单必须关联已建档产品'}), 400
    if item['order_kind'] == 'tooling' and product_rid:
        return jsonify({'success': False,
                        'error': '模具订单不能关联成品产品；母产品信息请填写在普通备注中'}), 400

    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        # 项目阶段闸门:未量产料号单笔订单金额不得超过上限(默认10万元)
        amount = qty_total * unit_price
        try:
            prod_rec = _get_record(_PRODUCT_TABLE, product_rid, token) if product_rid else {}
            if product_rid and not prod_rec:
                return jsonify({'success': False, 'error': '关联产品不存在，请重新选择已建档产品'}), 400
            _pf = prod_rec.get('fields') or {}
            prod_name = _extract_text(_pf.get('产品名称', ''))
            # 料号也带上:立项时写的是"拟用产品名",飞书里手工建档差一个字,
            # 只按名字匹配闸门就会静默放行(见 project_api._stage_of)
            prod_part = _extract_text(_pf.get('产品料号', '')) or str(_pf.get('手动料号', ''))
            if (prod_name or prod_part) and amount > 0:
                from project_api import order_stage_gate
                allowed, gate_err = order_stage_gate(prod_name, amount, prod_part.strip())
                if not allowed:
                    return jsonify({'success': False, 'error': gate_err}), 400
        except ImportError:
            pass

        # 构造 fields — 客户和产品都是 Link 字段，写 [record_id]
        fields = {
            '订单号码':       order_no,
            '客户':           [customer_rid],
            '下单数量（QTY）': qty_total,
            # 单价、下单日期、已出数量都是 Text 字段（飞书旧设计）
            '单价（RMB）':    str(unit_price),
            '已出数量':       '0',
            '订单状态':       str(data.get('status') or '已下单'),
            '是否完结':       '未完结',
            '备注':           encoded_remark,
        }
        if product_rid:
            fields['产品'] = [product_rid]
        order_date_str = str(data.get('order_date', '') or '').strip()
        if order_date_str:
            fields['下单日期'] = order_date_str
        if data.get('promise_date_ms'):
            try:
                fields['PromiseDate'] = int(data['promise_date_ms'])
            except (ValueError, TypeError):
                pass
        payment = str(data.get('payment_terms', '') or '').strip()
        if payment:
            fields['PAYMENT TERMS'] = payment
        resp = _create_record(_ORDER_TABLE, fields, token)
        if resp.get('code') != 0:
            return jsonify({
                'success': False,
                'error': f'创建订单失败: {resp.get("msg")}',
                'feishu_response': resp,
            }), 500

        rec = resp.get('data', {}).get('record', {})
        return jsonify({
            'success': True,
            'record_id': rec.get('record_id'),
            'order_no': order_no,
            **{key: item[key] for key in ('order_kind', 'item_description', 'customer_line_no',
                                          'unit', 'remark', 'item_metadata_status', 'item_metadata_error')},
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@order_bp.route('/api/erp/orders/<record_id>/attachment', methods=['POST'])
@writes_tables('订单')  # 写完把这几张表刷进副本(W2-1)
def upload_order_attachment(record_id):
    """给订单追加附件（客户 PO PDF 等）。

    multipart/form-data，文件字段名 files（可多个）或 file。
    追加写入订单表「订单附件」字段，保留已有附件。
    """
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    files = request.files.getlist('files')
    if not files and 'file' in request.files:
        files = [request.files['file']]
    if not files:
        return jsonify({'success': False, 'error': '没有收到文件'}), 400
    try:
        rec = _get_record(_ORDER_TABLE, record_id, token)
        if not rec:
            return jsonify({'success': False, 'error': '订单不存在'}), 404
        existing = rec.get('fields', {}).get('订单附件') or []
        tokens = [{'file_token': a.get('file_token')} for a in existing
                  if isinstance(a, dict) and a.get('file_token')]

        uploaded = []
        for fs in files:
            data = fs.read()
            if not data:
                continue
            name = fs.filename or 'attachment.pdf'
            up = requests.post(
                'https://open.feishu.cn/open-apis/drive/v1/medias/upload_all',
                headers={'Authorization': f'Bearer {token}'},
                files={'file': (name, io.BytesIO(data), fs.mimetype or 'application/pdf')},
                data={'file_name': name, 'parent_type': 'bitable_file',
                      'parent_node': _ERP_APP_TOKEN, 'size': str(len(data)),
                      'extra': json.dumps({'drive_route_token': _ERP_APP_TOKEN})},
                timeout=120,
            ).json()
            if up.get('code') != 0:
                return jsonify({'success': False, 'error': f'{name} 上传失败: {up.get("msg")}'}), 500
            ft = up['data']['file_token']
            tokens.append({'file_token': ft})
            uploaded.append({'name': name, 'file_token': ft})

        if not uploaded:
            return jsonify({'success': False, 'error': '文件内容为空'}), 400

        upd = requests.put(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_ORDER_TABLE}/records/{record_id}',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json={'fields': {'订单附件': tokens}}, timeout=30,
        ).json()
        if upd.get('code') != 0:
            return jsonify({'success': False, 'error': f'写附件字段失败: {upd.get("msg")}'}), 500
        return jsonify({'success': True, 'uploaded': uploaded, 'total': len(tokens)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@order_bp.route('/api/erp/orders/download-attachment', methods=['GET'])
def download_order_attachment():
    """代理下载订单附件（bitable 附件需临时下载链接）"""
    file_token = request.args.get('file_token')
    if not file_token:
        return jsonify({'success': False, 'error': '缺少 file_token'}), 400
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        extra = json.dumps({'bitablePerm': {'tableId': _ORDER_TABLE, 'rev': 0}})
        tmp = requests.get(
            'https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
            headers={'Authorization': f'Bearer {token}'},
            params={'file_tokens': file_token, 'extra': extra},
            timeout=30,
        )
        d = tmp.json()
        if d.get('code') == 0:
            urls = d.get('data', {}).get('tmp_download_urls', [])
            if urls:
                dl = requests.get(urls[0]['tmp_download_url'], timeout=60)
                if dl.status_code == 200:
                    return send_file(
                        io.BytesIO(dl.content),
                        mimetype='application/pdf',
                        as_attachment=False,
                        download_name=f'order_{file_token}.pdf',
                    )
        return jsonify({'success': False, 'error': '下载失败', 'tmp': d}), 500
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@order_bp.route('/api/erp/orders/<record_id>', methods=['GET'])
def get_order(record_id):
    """单订单详情"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        rec = _get_record(_ORDER_TABLE, record_id, token)
        if not rec:
            return jsonify({'success': False, 'error': '订单不存在'}), 404
        f = rec.get('fields', {})
        product_ids = _extract_linked_ids(f.get('产品', []))
        item = order_item_view(
            _extract_text(f.get('备注', '')), product_ids=product_ids,
            product_name=_extract_text(f.get('产品', '')),
            part_no=_extract_text(f.get('智子料号', '')),
        )
        qty_total = float(f.get('下单数量（QTY）', 0) or 0)
        shipment = shipped_quantity_view(
            _extract_text(f.get('已出数量', '')), qty_total,
            _extract_text(f.get('是否完结', '')),
        )
        unit_price = float(_extract_text(f.get('单价（RMB）', 0)) or 0)
        return jsonify({
            'success': True,
            'order': {
                'record_id':    rec['record_id'],
                'order_no':     _extract_text(f.get('订单号码', '')),
                'customer':     _extract_text(f.get('客户', '')),
                'customer_record_id': (_extract_linked_ids(f.get('客户', [])) or [''])[0],
                'edit_version': rec.get('last_modified_time'),
                **item,
                'qty_total':    qty_total,
                **shipment,
                'unit_price':   unit_price,
                'amount':       qty_total * unit_price,
                'order_date':   _extract_text(f.get('下单日期', '')),
                'promise_date': f.get('PromiseDate'),
                'payment_terms': _extract_text(f.get('PAYMENT TERMS', '')),
                'status':       _extract_text(f.get('订单状态', '')),
                'finished':     _extract_text(f.get('是否完结', '')),
                'attachments':  f.get('订单附件') or [],
            },
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


_EDIT_TEXT_FIELDS = {
    'order_no': '订单号码', 'order_date': '下单日期',
    'payment_terms': 'PAYMENT TERMS', 'status': '订单状态',
}
_EDIT_ITEM_FIELDS = ('order_kind', 'item_description', 'customer_line_no', 'unit', 'remark')
_EDIT_FIELDS = set(_EDIT_TEXT_FIELDS) | set(_EDIT_ITEM_FIELDS) | {
    'customer_record_id', 'product_record_id', 'qty_total', 'unit_price', 'promise_date_ms',
}


def _edit_order_item(fields):
    return order_item_view(_extract_text(fields.get('备注', '')),
                           product_ids=_extract_linked_ids(fields.get('产品', [])),
                           product_name='', part_no='')


def _po_item_identity(value):
    text = _extract_text(value).strip()
    return (text.lstrip('0') or '0') if text.isdecimal() else text


@order_bp.route('/api/erp/orders/<record_id>', methods=['PUT'])
@require_auth
@writes_tables('订单')
def update_order(record_id):
    """Update the submitted fields on one PO item, using the detail version."""
    import erp_local
    from erp_local_model import FieldError

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.keys() - _EDIT_FIELDS - {'edit_version'}:
        return jsonify({'success': False, 'error': '包含无法修改的订单字段'}), 400
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法连接订单数据服务'}), 503
    try:
        rec = _get_record(_ORDER_TABLE, record_id, token)
        if not rec:
            return jsonify({'success': False, 'error': '订单不存在'}), 404
        version = rec.get('last_modified_time')
        local = erp_local.mode() == 'local'
        if (local or version is not None) and (
                type(data.get('edit_version')) is not int or data['edit_version'] != version):
            return jsonify({'success': False, 'error': '订单已被更新，请重新打开后再修改'}), 409

        current = rec['fields']
        item = _edit_order_item(current)
        original_customer = (_extract_linked_ids(current.get('客户')) or [''])[0]
        original_po = _extract_text(current.get('订单号码'))
        old_product = item['product_record_id']
        fields = {}

        for key, field in _EDIT_TEXT_FIELDS.items():
            if key not in data:
                continue
            if not isinstance(data[key], str):
                raise OrderItemError(f'{field}必须是文本')
            value = data[key].strip()
            if key == 'order_no' and not value:
                raise OrderItemError('订单号码不能为空')
            if key == 'status' and value not in ('已下单', '预下单'):
                raise OrderItemError('请选择有效的订单状态')
            fields[field] = (value or None) if key == 'payment_terms' else value
        if 'promise_date_ms' in data:
            value = data['promise_date_ms']
            if value is not None and (type(value) is not int or not 0 < value <= 253402185599999):
                raise OrderItemError('交期必须是有效日期')
            fields['PromiseDate'] = value

        customer = data.get('customer_record_id', original_customer)
        product = data.get('product_record_id', old_product)
        if not isinstance(customer, str) or not isinstance(product, str):
            raise OrderItemError('请选择已建档的客户及产品')
        customer, product = customer.strip(), product.strip()
        if 'customer_record_id' in data:
            if not customer or not _get_record(_CUSTOMER_TABLE, customer, token):
                raise OrderItemError('请选择已建档的客户')
            fields['客户'] = [customer]

        kind = data.get('order_kind', item['order_kind'])
        if 'product_record_id' in data or 'order_kind' in data:
            if kind == 'product' and not product:
                raise OrderItemError('产品订单必须关联已建档产品')
            if kind == 'tooling' and product:
                raise OrderItemError('模具订单不能关联成品产品')
        if 'product_record_id' in data:
            fields['产品'] = [product] if product else []
        if any(key in data for key in _EDIT_ITEM_FIELDS):
            fields['备注'] = encode_order_item_remark(
                data.get('remark', item['remark']),
                **{key: data.get(key, item[key]) for key in _EDIT_ITEM_FIELDS if key != 'remark'},
            )

        if 'qty_total' in data:
            qty = finite_order_number(data['qty_total'], '下单数量')
            shipped = shipped_quantity_view(_extract_text(current.get('已出数量')), qty, '')['qty_shipped']
            if shipped is not None and qty < shipped:
                raise OrderItemError('下单数量不能小于已出货数量')
            fields['下单数量（QTY）'] = qty
        if 'unit_price' in data:
            fields['单价（RMB）'] = str(finite_order_number(data['unit_price'], '单价', allow_zero=True))

        po = fields.get('订单号码', original_po)
        line = _po_item_identity(data.get('customer_line_no', item['customer_line_no']))
        original_line = _po_item_identity(item['customer_line_no'])
        scope_changed = (customer, _po_item_identity(po), line) != (
            original_customer, _po_item_identity(original_po), original_line)
        if scope_changed or product != old_product or kind != item['order_kind']:
            shipped = shipped_quantity_view(_extract_text(current.get('已出数量')), 0, '')['qty_shipped']
            if shipped or any(record_id in _extract_linked_ids(row['fields'].get('关联订单'))
                              for table in (_DELIVERY_T, _INV_DETAIL_T)
                              for row in _list_records(table, token, strict=True)):
                return jsonify({'success': False, 'error':
                    '该订单已有交付或出货记录，不能更改客户、订单号、项次、订单类型或关联产品'}), 409
        if scope_changed and any(
            row['record_id'] != record_id
            and customer in _extract_linked_ids(row['fields'].get('客户'))
            and _po_item_identity(row['fields'].get('订单号码')) == _po_item_identity(po)
            and _po_item_identity(_edit_order_item(row['fields'])['customer_line_no']) == line
            for row in _list_records(_ORDER_TABLE, token, strict=True)
        ):
            return jsonify({'success': False, 'error': '此客户的订单号和项次已存在'}), 409

        if product != old_product or 'qty_total' in data or 'unit_price' in data:
            qty = finite_order_number(fields.get('下单数量（QTY）', current.get('下单数量（QTY）', 0)),
                                      '下单数量')
            old_price = _extract_text(current.get('单价（RMB）')) or 0
            price = finite_order_number(fields.get('单价（RMB）', old_price),
                                        '单价', allow_zero=True)
            amount = qty * price
            if not math.isfinite(amount):
                raise OrderItemError('订单金额超出有效数值范围')
        if product and (product != old_product or 'qty_total' in data or 'unit_price' in data):
            prod = _get_record(_PRODUCT_TABLE, product, token)
            if not prod:
                raise OrderItemError('关联产品不存在，请重新选择已建档产品')
            pf = prod['fields']
            from project_api import order_stage_gate
            allowed, error = order_stage_gate(
                _extract_text(pf.get('产品名称')), amount,
                (_extract_text(pf.get('产品料号')) or _extract_text(pf.get('手动料号'))).strip(),
            )
            if not allowed:
                raise OrderItemError(error)

        if fields:
            if local:
                erp_local.engine().update(_ORDER_TABLE, record_id, fields, expected_version=version)
            else:
                result = _update_record(_ORDER_TABLE, record_id, fields, token)
                if result.get('code') != 0:
                    return jsonify({'success': False, 'error': f"修改订单失败：{result.get('msg', '')}"}), 400
        return jsonify({'success': True, 'record_id': record_id, 'order_no': po})
    except OrderItemError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except FieldError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 409 if exc.code == 1254090 else 400
    except Exception:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': '保存结果未确认，请重新打开订单核对'}), 503
