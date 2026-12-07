"""交付计划 API（基于客户跟催表 + 订单联动 + 分批交付）

飞书表「交付计划批次」DELIVERY_TABLE_ID（ERP base）：
  一行 = 一个交付批次。同一订单+项次的多批，订单/项次列重复。
功能：
  - 粘贴客户跟催表导入（自动解析 + 按订单号关联订单）
  - 列表（按订单+项次聚合，展示分批）
  - 加批次 / 改批次(勾交付) / 删批次
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import time
import re
import requests
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from flask import Blueprint, request, jsonify

from po_qty import po_lines, allocate_received   # 采购表一行多物料的拆行口径
from subcontract_api import is_service_category, is_process_supplier  # 服务位/代工厂口径,两边必须一致
from master_data import reads_record, reads_table, writes_tables
from order_items import order_item_view

delivery_bp = Blueprint('delivery', __name__)

_ERP = site_config.get('ERP_APP_TOKEN')
_DELIV = site_config.get('DELIVERY_TABLE_ID')
_ORDER = site_config.get('ORDER_TABLE_ID')
_SUBITEM_T = site_config.get('SUBITEM_TABLE_ID')   # 子件建档(ZB编码)
_WAREHOUSE = site_config.get('WAREHOUSE_TABLE_ID')  # 仓库(在库)
_OUT_MASTER = site_config.get('OUTBOUND_MASTER_ID')
_OUT_DETAIL = site_config.get('OUTBOUND_DETAIL_ID')
_PURCHASE = site_config.get('PURCHASE_TABLE_ID')
_BOM = site_config.get('BOM_TABLE_ID')  # 子件列表(BOM)
_INV_MASTER = site_config.get('INVOICE_MASTER_ID')  # 出货单主表
_INV_DETAIL = site_config.get('INVOICE_DETAIL_ID')  # 出货明细

# 采购目的=研发样品 的料：入库计在库，但不算量产可用量（物料规划单列「研发在库」）
_RND_PURPOSE = '研发样品'


def _token():
    aid = os.getenv('FEISHU_APP_ID'); sec = os.getenv('FEISHU_APP_SECRET')
    if not aid or not sec:
        return None
    r = requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                      json={'app_id': aid, 'app_secret': sec}, timeout=15)
    return r.json().get('tenant_access_token')


@reads_table('tid')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _list_records(tid, token):
    out = []; pt = None
    while True:
        params = {'page_size': 500}
        if pt: params['page_token'] = pt
        r = requests.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP}/tables/{tid}/records',
                         headers={'Authorization': f'Bearer {token}'}, params=params, timeout=60)
        d = r.json().get('data', {})
        out.extend(d.get('items') or [])
        if not d.get('has_more'): break
        pt = d.get('page_token')
        if not pt: break
    return out


def _create(tid, fields, token):
    r = requests.post(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP}/tables/{tid}/records',
                      headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                      json={'fields': fields}, timeout=30)
    return r.json()


@reads_record('tid', 'record_id')
def _get_record(tid, record_id, token):
    """Read the source order through the authoritative adapter before creating demand."""
    response = requests.get(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP}/tables/{tid}/records/{record_id}',
        headers={'Authorization': f'Bearer {token}'}, timeout=30)
    payload = response.json()
    if payload.get('code') == 1254043:
        return None
    response.raise_for_status()
    if payload.get('code') != 0:
        raise RuntimeError('关联订单读取失败，尚未创建交付批次')
    return (payload.get('data') or {}).get('record')


def _order_item(fields):
    """Read the shared item classification without guessing a product from its label."""
    return order_item_view(
        _txt(fields.get('备注', '')), product_ids=_linked_ids(fields.get('产品', [])),
        product_name=_txt(fields.get('产品', '')), part_no=_txt(fields.get('智子料号', '')),
    )


def _is_production_order(item):
    """Only product orders enter production BOM demand; samples/tooling stay separate."""
    return item['order_kind'] == 'product' and item['item_metadata_status'] != 'needs_review'


def _order_line_identity(value):
    """Compare numeric customer item numbers without changing their source display."""
    text = _txt(value).strip()
    return (text.lstrip('0') or '0') if text.isdecimal() else text


def _update(tid, rid, fields, token):
    r = requests.put(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP}/tables/{tid}/records/{rid}',
                     headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                     json={'fields': fields}, timeout=30)
    return r.json()


def _delete(tid, rid, token):
    r = requests.delete(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP}/tables/{tid}/records/{rid}',
                        headers={'Authorization': f'Bearer {token}'}, timeout=30)
    return r.json()


def _txt(v):
    if v is None: return ''
    if isinstance(v, str): return v
    if isinstance(v, (int, float)): return str(v)
    if isinstance(v, list):
        return ''.join((it.get('text') or it.get('name') or '') if isinstance(it, dict) else str(it) for it in v)
    if isinstance(v, dict): return v.get('text') or v.get('name') or ''
    return str(v)


def _linked_ids(v):
    out = []
    if isinstance(v, list):
        for it in v:
            if isinstance(it, dict): out.extend(it.get('record_ids') or [])
    return out


def _erp_pos():
    """ERP 自建采购单(伪装成飞书采购表记录);失败返回空,绝不影响主流程"""
    try:
        from rd_purchase_api import erp_virtual_pos
        return erp_virtual_pos()
    except Exception:
        return []


def _erp_batches():
    """ERP 自有批次(只在 Supabase 记账、不建飞书记录)伪装成仓库表记录;失败返回空,绝不影响主流程"""
    try:
        from inv_ledger_api import erp_virtual_batches
        return erp_virtual_batches()
    except Exception:
        return []


def _norm_order(s):
    """归一化订单号：去非数字 + 去前导0"""
    digits = re.sub(r'\D', '', str(s or ''))
    return digits.lstrip('0') or digits


def _canon_order_no(s):
    """存储格式规范化：客户门户导出的 10xxxxxxx 实为 010xxxxxxx，补前导0"""
    v = str(s or '').strip()
    if re.fullmatch(r'10\d{7}', v):
        return '0' + v
    return v


def _date_ms(s):
    """把 2026-05-04 / 2026/5/4 / 2026年5月4日 转 unix ms"""
    if not s: return None
    m = re.search(r'(\d{4})\D+(\d{1,2})\D+(\d{1,2})', str(s))
    if not m: return None
    try:
        return int(datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).timestamp() * 1000)
    except (ValueError, OverflowError):
        return None


def _num(v):
    try:
        return float(re.sub(r'[^\d.\-]', '', str(v))) if v not in (None, '') else None
    except (ValueError, TypeError):
        return None


def _parse_urgency(s):
    s = str(s or '')
    if 'NG' in s.upper(): return 'NG'
    if '遲' in s or '迟' in s: return '遲'
    if '急' in s: return '急'
    return '正常'


def _order_map(token):
    """{归一化订单号: record_id}"""
    m = {}
    for r in _list_records(_ORDER, token):
        no = _txt(r.get('fields', {}).get('订单号码', ''))
        if no:
            m[_norm_order(no)] = r['record_id']
    return m


def _parse_followup(text):
    """解析客户跟催表粘贴内容，返回每行 19 列的列表。
    兼容客户供应商门户(Supplier Portal)的真实粘贴格式：
      - 数据行制表符分隔(19列，行首为日期 2026-xx-xx)
      - 前面常带换行分隔的表头/导航噪声 —— 自动跳过(只认日期开头的行)
      - 備註列含未加引号的换行 → 数据跨多个物理行 → 自动合并到上一行
    """
    DATE = re.compile(r'^\d{4}[-/]\d{1,2}[-/]\d{1,2}\b')
    rows = []
    for ln in text.replace('\r', '').split('\n'):
        cols = ln.split('\t')
        if DATE.match(cols[0].strip()):
            rows.append(cols)               # 新数据行
        elif rows and len(rows[-1]) < 19 and ln.strip():
            # 续行(备注换行造成)：并到上一行最后一格，再接上剩余列
            rows[-1][-1] = rows[-1][-1] + '\n' + cols[0]
            rows[-1].extend(cols[1:])
        # 其它(表头/噪声)忽略
    return [r for r in rows if len(r) >= 15]


# ==================== 端点 ====================

@delivery_bp.route('/api/erp/delivery/import', methods=['POST'])
@writes_tables('交付计划批次')  # 写完把这几张表刷进副本(W2-1)
def import_followup():
    """粘贴客户跟催表导入。Body: {text: "<整段制表符分隔的表格>"}
    列序（客户跟催表）：
      0催料日期 1厂区 2采购人员 3状态 4订单单号 5项次 6客户料号 7料品说明
      8数量 9需求日 10厂商回复日 11备注 12供应商名称 13供应商代码 14制造商型号
      15旧订单(跳过) 16订单类型 17订单日期 18预计天数
    """
    data = request.get_json() or {}
    text = data.get('text') or ''
    if not text.strip():
        return jsonify({'success': False, 'error': '没有内容'}), 400
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        omap = _order_map(token)
        # 已有记录去重键：订单号+项次+智子料号（避免重复导入/重试产生重复行）
        existing = set()
        for r in _list_records(_DELIV, token):
            f = r.get('fields', {})
            existing.add((_txt(f.get('客户订单号', '')), _txt(f.get('项次', '')), _txt(f.get('智子料号', ''))))
        created = 0; linked = 0; skipped = 0; dup = 0; errors = []
        for cols in _parse_followup(text):
            def c(idx): return cols[idx].strip() if idx < len(cols) else ''
            cust_order = _canon_order_no(c(4))
            if not cust_order:
                skipped += 1
                continue
            if (cust_order, c(5), c(14)) in existing:
                dup += 1
                continue
            fields = {
                '客户订单号': cust_order,
                '项次': c(5),
                '客户料号': c(6),
                '料品说明': c(7),
                '智子料号': c(14),
                '厂区': c(1),
                '采购人员': c(2),
                '紧急度': _parse_urgency(c(3)),
                '客户备注': c(11),
                '供应商主体': c(12),
                '供应商代码': c(13),
                '订单类型': c(16) if c(16) in ('發貨單', 'PO項目') else None,
                '交付状态': '待交付',
            }
            qn = _num(c(8))
            if qn is not None: fields['订单数量'] = qn
            for src, dst in [(9, '客户需求日'), (10, '厂商回复日'), (0, '催料日期'), (17, '订单日期')]:
                ms = _date_ms(c(src))
                if ms: fields[dst] = ms
            etd = _num(c(18))
            if etd is not None: fields['预计天数'] = etd
            # 关联订单
            rid = omap.get(_norm_order(cust_order))
            if rid:
                fields['关联订单'] = [rid]
                linked += 1
            # 清掉 None
            fields = {k: v for k, v in fields.items() if v is not None and v != ''}
            resp = _create(_DELIV, fields, token)
            if resp.get('code') == 0:
                created += 1
                existing.add((cust_order, c(5), c(14)))  # 本次内也去重
            else:
                errors.append({'order': cust_order, 'msg': resp.get('msg')})
        return jsonify({
            'success': True,
            'created': created, 'linked_to_order': linked,
            'skipped': skipped, 'duplicate': dup, 'errors': errors,
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _is_non_shipment_invoice(mf):
    """Revoked or pure advance-payment/deposit proforma INVs must not count as shipped goods."""
    note = _txt((mf or {}).get('备注', ''))
    return '[已撤销]' in note or '预付款' in note or 'Advance payment' in note


@delivery_bp.route('/api/erp/delivery/list', methods=['GET'])
def list_delivery():
    """列出所有交付计划行，按 订单号+项次 聚合，每组下挂批次。"""
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        rows = _list_records(_DELIV, token)
        # 反查：每个批次被哪些 INV 出过（出货明细.关联交付批次 → 关联出货单 → INV主表）
        inv_by_batch = {}
        try:
            masters = {m['record_id']: m.get('fields', {}) for m in _list_records(_INV_MASTER, token)}
            def _ftoken(v):
                return v[0].get('file_token', '') if isinstance(v, list) and v and isinstance(v[0], dict) else ''
            for d in _list_records(_INV_DETAIL, token):
                df = d.get('fields', {})
                batch_ids = _linked_ids(df.get('关联交付批次', []))
                if not batch_ids:
                    continue
                for mid in _linked_ids(df.get('关联出货单', [])):
                    mf = masters.get(mid, {})
                    if _is_non_shipment_invoice(mf):   # 撤销或纯预付款 INV 不算实物出货
                        continue
                    inv = {
                        'invoice_no': _txt(mf.get('INVOICE号', '')),
                        'inv_pdf': _ftoken(mf.get('INVOICE_PDF')),
                        'pl_pdf': _ftoken(mf.get('PL_PDF')),
                        'date_ms': mf.get('出货日期'),
                    }
                    for bid in batch_ids:
                        lst = inv_by_batch.setdefault(bid, [])
                        if inv['invoice_no'] and inv['invoice_no'] not in [x['invoice_no'] for x in lst]:
                            lst.append(inv)
        except Exception:
            import traceback; traceback.print_exc()
        items = []
        for r in rows:
            f = r.get('fields', {})
            items.append({
                'record_id': r['record_id'],
                'order_record_id': (_linked_ids(f.get('关联订单', [])) or [None])[0],
                'customer_order_no': _txt(f.get('客户订单号', '')),
                'line_no': _txt(f.get('项次', '')),
                'customer_part_no': _txt(f.get('客户料号', '')),
                'model_no': _txt(f.get('智子料号', '')),
                'product_desc': _txt(f.get('料品说明', '')),
                'order_qty': f.get('订单数量'),
                'customer_due_date': f.get('客户需求日'),
                'supplier_reply_date': f.get('厂商回复日'),
                'expedite_date': f.get('催料日期'),
                'factory_area': _txt(f.get('厂区', '')),
                'buyer': _txt(f.get('采购人员', '')),
                'urgency': _txt(f.get('紧急度', '')),
                'customer_note': _txt(f.get('客户备注', '')),
                'order_type': _txt(f.get('订单类型', '')),
                'order_date': f.get('订单日期'),
                'eta_days': f.get('预计天数'),
                'batch_no': f.get('批次序号'),
                'plan_qty': f.get('计划交付数量'),
                'plan_date': f.get('计划交付日期'),
                'actual_qty': f.get('实际交付数量'),
                'actual_date': f.get('实际交付日期'),
                'status': _txt(f.get('交付状态', '')),
                'remark': _txt(f.get('备注', '')),
                'invoices': inv_by_batch.get(r['record_id'], []),
            })
        return jsonify({'success': True, 'items': items})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@delivery_bp.route('/api/erp/delivery/batch', methods=['POST'])
@writes_tables('交付计划批次')  # 写完把这几张表刷进副本(W2-1)
def add_batch():
    """给某条交付行加一个新批次（复制该行的订单/项次/客户列，填批次信息）。
    Body: {source_record_id, batch_no, plan_qty, plan_date_ms, remark}
    """
    data = request.get_json() or {}
    src = data.get('source_record_id')
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 读源行的客户/订单列，复制过来
        rows = _list_records(_DELIV, token)
        srow = next((r for r in rows if r['record_id'] == src), None)
        if not srow:
            return jsonify({'success': False, 'error': '源行不存在'}), 404
        sf = srow.get('fields', {})
        # 批次=我方计划交付,只复制标识用的文本/选择/关联列(不含订单量/需求日/数字日期字段,
        # 避免数字字段转换失败 NumberFieldConvFail)
        copy_keys = ['客户订单号', '项次', '客户料号', '智子料号', '料品说明',
                     '厂区', '采购人员', '供应商主体', '供应商代码', '订单类型', '紧急度']
        fields = {}
        for k in copy_keys:
            if k in sf and sf[k] not in (None, '', []):
                fields[k] = sf[k]
        if data.get('batch_no') is not None:
            fields['批次序号'] = float(data['batch_no'])
        if data.get('plan_qty') is not None:
            fields['计划交付数量'] = float(data['plan_qty'])
        if data.get('plan_date_ms'):
            fields['计划交付日期'] = int(data['plan_date_ms'])
        if data.get('remark'):
            fields['备注'] = str(data['remark'])
        fields['交付状态'] = '待交付'
        resp = _create(_DELIV, fields, token)
        if resp.get('code') != 0:
            return jsonify({'success': False, 'error': resp.get('msg')}), 500
        return jsonify({'success': True, 'record_id': resp['data']['record']['record_id']})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@delivery_bp.route('/api/erp/delivery/from-order', methods=['POST'])
@writes_tables('交付计划批次')  # 写完把这几张表刷进副本(W2-1)
def add_from_order():
    """从未完结且明确关联产品的产品订单新建生产交付批次。
    源订单缺失、已完结或属于样品 / 模具 / 待核分类时不创建记录。
    Body: {order_record_id(必填), customer_order_no, line_no, customer_part_no,
           model_no, product_desc, order_qty, batch_no, plan_qty, plan_date_ms, remark}
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': '交付批次请求必须是 JSON 对象'}), 400
    order_rid = data.get('order_record_id')
    if not isinstance(order_rid, str) or not order_rid.strip():
        return jsonify({'success': False, 'error': '请选择关联订单'}), 400
    order_rid = order_rid.strip()
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        order = _get_record(_ORDER, order_rid, token)
        if not order:
            return jsonify({'success': False, 'error': '关联订单不存在，尚未创建交付批次'}), 404
        source = order.get('fields') or {}
        if _txt(source.get('是否完结', '')).strip() == '订单完结':
            return jsonify({'success': False, 'error': '历史订单已完结，不能重新生成交付需求'}), 400
        if not _is_production_order(_order_item(source)):
            return jsonify({'success': False, 'error': '仅有效产品订单可生成生产交付批次；请先核对订单分类'}), 400
        if not _linked_ids(source.get('产品', [])):
            return jsonify({'success': False, 'error': '源订单未关联正式产品，请先核对，不能按品名推断'}), 400
        fields = {'关联订单': [order_rid], '交付状态': '待交付'}
        # 文本/选择类
        for key, fld in [('customer_order_no', '客户订单号'), ('line_no', '项次'),
                         ('customer_part_no', '客户料号'), ('model_no', '智子料号'),
                         ('product_desc', '料品说明'), ('remark', '备注')]:
            v = data.get(key)
            if v not in (None, ''):
                fields[fld] = _canon_order_no(v) if key == 'customer_order_no' else str(v)
        # 数字类
        for key, fld in [('order_qty', '订单数量'), ('batch_no', '批次序号'), ('plan_qty', '计划交付数量')]:
            v = data.get(key)
            if v not in (None, ''):
                try: fields[fld] = float(v)
                except (ValueError, TypeError): pass
        if data.get('plan_date_ms'):
            fields['计划交付日期'] = int(data['plan_date_ms'])
        resp = _create(_DELIV, fields, token)
        if resp.get('code') != 0:
            return jsonify({'success': False, 'error': resp.get('msg')}), 500
        return jsonify({'success': True, 'record_id': resp['data']['record']['record_id']})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@delivery_bp.route('/api/erp/delivery/batch/<record_id>', methods=['PUT'])
@writes_tables('交付计划批次')  # 写完把这几张表刷进副本(W2-1)
def update_batch(record_id):
    """改批次：批次序号/计划数量/计划日期/实际数量/实际日期/状态/备注/紧急度/关联订单。
    order_record_id: 传 record_id 设置关联订单；传空字符串则取消关联。
    """
    data = request.get_json() or {}
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        fields = {}
        for key, fld, kind in [
            ('batch_no', '批次序号', 'num'), ('plan_qty', '计划交付数量', 'num'),
            ('actual_qty', '实际交付数量', 'num'),
            ('plan_date_ms', '计划交付日期', 'date'), ('actual_date_ms', '实际交付日期', 'date'),
            ('supplier_reply_date_ms', '厂商回复日', 'date'), ('customer_due_date_ms', '客户需求日', 'date'),
            ('status', '交付状态', 'text'), ('remark', '备注', 'text'), ('urgency', '紧急度', 'text'),
        ]:
            if key in data and data[key] is not None:
                if kind == 'num': fields[fld] = float(data[key])
                elif kind == 'date': fields[fld] = int(data[key])
                else: fields[fld] = str(data[key])
        # 关联订单（Link）：非空设置；空字符串取消关联
        if 'order_record_id' in data:
            orid = data['order_record_id']
            fields['关联订单'] = [orid] if orid else []
            # 同步带出客户订单号（若提供）
            if data.get('customer_order_no'):
                fields['客户订单号'] = _canon_order_no(data['customer_order_no'])
        # 撤销交付：状态回待交付，清空实交数量/日期（None 清除 Feishu 字段）
        if data.get('undo'):
            fields['交付状态'] = '待交付'
            fields['实际交付数量'] = None
            fields['实际交付日期'] = None
        if not fields:
            return jsonify({'success': False, 'error': '没有要更新的字段'}), 400
        resp = _update(_DELIV, record_id, fields, token)
        if resp.get('code') != 0:
            return jsonify({'success': False, 'error': resp.get('msg')}), 500
        return jsonify({'success': True})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@delivery_bp.route('/api/erp/delivery/batch/<record_id>', methods=['DELETE'])
@writes_tables('交付计划批次')  # 写完把这几张表刷进副本(W2-1)
def delete_batch(record_id):
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        resp = _delete(_DELIV, record_id, token)
        if resp.get('code') != 0:
            return jsonify({'success': False, 'error': resp.get('msg')}), 500
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@delivery_bp.route('/api/erp/delivery/unlinked-invoices', methods=['GET'])
def unlinked_invoices():
    """未关联交付批次的历史出货明细 + 各自的候选批次（同订单的批次），供手动关联。"""
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        masters = {m['record_id']: m.get('fields', {}) for m in _list_records(_INV_MASTER, token)}
        batches = _list_records(_DELIV, token)
        bmap = {b['record_id']: b.get('fields', {}) for b in batches}
        b_by_order = {}
        for b in batches:
            for oid in _linked_ids(b.get('fields', {}).get('关联订单', [])):
                b_by_order.setdefault(oid, []).append(b['record_id'])
        out = []
        for d in _list_records(_INV_DETAIL, token):
            f = d.get('fields', {})
            if _linked_ids(f.get('关联交付批次', [])):
                continue
            mids = _linked_ids(f.get('关联出货单', []))
            if any(_is_non_shipment_invoice(masters.get(m, {})) for m in mids):
                continue   # 撤销或纯预付款 INV 不进对账列表
            invs = [_txt(masters.get(m, {}).get('INVOICE号', '')) for m in mids]
            cand_ids = []
            for oid in _linked_ids(f.get('关联订单', [])):
                cand_ids += b_by_order.get(oid, [])
            cand_ids = list(dict.fromkeys(cand_ids))
            if not cand_ids:
                continue
            candidates = [{
                'batch_record_id': bid,
                'line_no': _txt(bmap[bid].get('项次', '')),
                'batch_no': _txt(bmap[bid].get('批次序号', '')),
                'model_no': _txt(bmap[bid].get('智子料号', '')),
                'plan_qty': bmap[bid].get('计划交付数量'),
                'order_qty': bmap[bid].get('订单数量'),
                'actual_qty': bmap[bid].get('实际交付数量'),
            } for bid in cand_ids]
            out.append({
                'detail_record_id': d['record_id'],
                'invoice_no': ','.join(filter(None, invs)),
                'customer_order_no': _txt(f.get('客户订单号', '')),
                'product': _txt(f.get('产品', '')),
                'part_no': _txt(f.get('智子料号', '')),
                'qty': f.get('数量'),
                'candidates': candidates,
            })
        out.sort(key=lambda x: (x['customer_order_no'], x['invoice_no']))
        return jsonify({'success': True, 'items': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _deliv_index(token):
    """交付计划：record_id → fields；(客户订单号, 项次) → 订单项行 record_id（有订单数量的那行）"""
    rows = _list_records(_DELIV, token)
    by_id = {r['record_id']: r.get('fields', {}) for r in rows}
    line_of = {}
    for r in rows:
        f = r.get('fields', {})
        if str(f.get('订单数量') or '').strip():
            line_of[(_txt(f.get('客户订单号', '')).strip(), _txt(f.get('项次', '')).strip())] = r['record_id']
    return by_id, line_of


def _bump_delivered(rid, delta, by_id, line_of, token, date_ms=None):
    """某行交付计划的实际交付数量加/减，并重算交付状态；挂在批次上的同步累加到订单项行。
    行上的数才是该项次的累计已交量 —— 物料规划按行算未交量。"""
    f = by_id.get(rid)
    if f is None:
        return
    new_actual = max((_num(_txt(f.get('实际交付数量', ''))) or 0) + delta, 0)
    plan = _num(_txt(f.get('计划交付数量', ''))) or 0
    oq = _num(_txt(f.get('订单数量', ''))) or 0
    target = plan if plan > 0 else oq
    status = '待交付' if new_actual <= 0 else ('已交付' if target > 0 and new_actual >= target else '部分交付')
    fields = {'实际交付数量': new_actual, '交付状态': status}
    if date_ms:
        fields['实际交付日期'] = int(date_ms)
    _update(_DELIV, rid, fields, token)
    f['实际交付数量'] = new_actual
    if not str(f.get('订单数量') or '').strip():
        lid = line_of.get((_txt(f.get('客户订单号', '')).strip(), _txt(f.get('项次', '')).strip()))
        if lid and lid != rid:
            _bump_delivered(lid, delta, by_id, line_of, token, date_ms)


@delivery_bp.route('/api/erp/delivery/link-invoice-detail', methods=['POST'])
@writes_tables('交付计划批次', 'INV出货明细')  # 写完把这几张表刷进副本(W2-1)
def link_invoice_detail():
    """手动把一条历史出货明细关联到交付批次，并把数量回写进实际交付数量。
    Body: {detail_record_id, batch_record_id}；batch_record_id 留空=解除关联并回退数量。
    （原来只写关联关系不回写数量，补挂完未交量一点不变）"""
    data = request.get_json() or {}
    did = data.get('detail_record_id')
    bid = data.get('batch_record_id')
    if not did:
        return jsonify({'success': False, 'error': '缺少 detail_record_id'}), 400
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        detail = next((d for d in _list_records(_INV_DETAIL, token) if d['record_id'] == did), None)
        if not detail:
            return jsonify({'success': False, 'error': '出货明细不存在'}), 404
        df = detail.get('fields', {})
        qty = _num(_txt(df.get('数量', ''))) or 0
        old_ids = _linked_ids(df.get('关联交付批次', []))
        old = old_ids[0] if old_ids else ''
        if old == (bid or ''):
            return jsonify({'success': True, 'unchanged': True})
        resp = _update(_INV_DETAIL, did, {'关联交付批次': [bid] if bid else []}, token)
        if resp.get('code') != 0:
            return jsonify({'success': False, 'error': resp.get('msg')}), 500
        moved = {}
        if qty:
            by_id, line_of = _deliv_index(token)
            if old:
                _bump_delivered(old, -qty, by_id, line_of, token)
                moved['unlinked'] = {'record_id': old, 'qty': -qty}
            if bid:
                _bump_delivered(bid, qty, by_id, line_of, token)
                moved['linked'] = {'record_id': bid, 'qty': qty}
        return jsonify({'success': True, 'qty': qty, **moved})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _ms_names(v):
    """多选字段 → 选项名列表"""
    out = []
    if isinstance(v, list):
        for x in v:
            out.append(x if isinstance(x, str) else (x.get('text') or x.get('name') or ''))
    elif v:
        out.append(_txt(v))
    return [x.strip() for x in out if x and x.strip()]


def _invoiced_by_order(token):
    """发票口径的已交量：出货明细(非撤销)按 (客户订单号去前导0, 我方料号) 汇总。

    返回 {(订单号, 料号): {'qty': 总量, 'items': [[开票日ms, 数量], ...按日期升序]}}。
    带日期是为了让交付排程能显示「这批货实际哪天出的、比交期晚几天」，
    只给总量的话，9/13 开的 INV 会被算到 8/25 那批上，页面看不出迟交。

    交付计划行/批次的「实际交付数量」只有开票时挂对了那一行才回写，挂漏了就永远不动；
    订单表「已出数量」是人工维护的文本字段，历史值已经对不上。出货明细是出货的原始凭据，
    拿它兜底（和另两处取大，不相加，避免重复计）。
    注意：明细的「智子料号」列新单存的是客户料号（M12-000235 这种），老单存我方料号，
    用交付计划行的 客户料号→智子料号 折回来，否则按料号汇总一条都对不上。
    batch_items 仅包含唯一、同订单/料号且关联订单身份一致的批次链接；
    unassigned_items 保留其余历史凭据。两者分开，避免该批数量或日期被FIFO再次核销。
    """
    cust2model = {}
    delivery_rows = _list_records(_DELIV, token)
    batches, line_orders = {}, defaultdict(set)
    for r in delivery_rows:
        f = r.get('fields', {})
        if str(f.get('订单数量') or '').strip():
            key = (_txt(f.get('客户订单号', '')).strip().lstrip('0'),
                   _order_line_identity(f.get('项次', '')),
                   _txt(f.get('智子料号', '')).strip())
            line_orders[key].update(_linked_ids(f.get('关联订单', [])))
    for r in delivery_rows:
        f = r.get('fields', {})
        c = _txt(f.get('客户料号', '')).strip()
        m = _txt(f.get('智子料号', '')).strip()
        if c and m:
            cust2model.setdefault(c, m)
        if not str(f.get('订单数量') or '').strip():
            po = _txt(f.get('客户订单号', '')).strip().lstrip('0')
            orders = set(_linked_ids(f.get('关联订单', []))) or line_orders.get(
                (po, _order_line_identity(f.get('项次', '')), m), set())
            batches[r['record_id']] = {'identity': (po, m), 'orders': orders}
    masters = {m['record_id']: m.get('fields', {}) for m in _list_records(_INV_MASTER, token)}
    out = {}
    for d in _list_records(_INV_DETAIL, token):
        f = d.get('fields', {})
        if '[已撤销]' in _txt(f.get('备注', '')):
            continue
        mids = _linked_ids(f.get('关联出货单', []))
        if any(_is_non_shipment_invoice(masters.get(m, {})) for m in mids):
            continue
        ono = _txt(f.get('客户订单号', '')).strip().lstrip('0')
        part = _txt(f.get('智子料号', '')).strip()
        q = _num(_txt(f.get('数量', ''))) or 0
        if not (ono and part and q):
            continue
        ship = next((masters.get(m, {}).get('出货日期') for m in mids
                     if masters.get(m, {}).get('出货日期')), None)
        identity = (ono, cust2model.get(part, part))
        e = out.setdefault(identity, {'qty': 0.0, 'items': [], 'unassigned_items': [], 'batch_items': {}})
        e['qty'] += q
        item = [int(ship) if ship else 0, q]
        e['items'].append(item)      # [开票日, 数量]
        targets = list(dict.fromkeys(bid for bid in _linked_ids(f.get('关联交付批次', [])) if bid in batches))
        invoice_orders = set(_linked_ids(f.get('关联订单', [])))
        target = batches[targets[0]] if len(targets) == 1 else None
        matches = target and any(mid in masters for mid in mids) and target['identity'] == identity and (
            not invoice_orders or not target['orders'] or bool(invoice_orders & target['orders']))
        # One detail cannot allocate its full quantity to several delivery batches.
        if matches:
            e['batch_items'].setdefault(targets[0], []).append(item)
        else:
            e['unassigned_items'].append(item)
    for e in out.values():
        e['items'].sort(key=lambda x: x[0] or 0)              # 按开票日先后
        e['unassigned_items'].sort(key=lambda x: x[0] or 0)
        for items in e['batch_items'].values():
            items.sort(key=lambda x: x[0] or 0)
    return out


@delivery_bp.route('/api/erp/delivery/readiness', methods=['GET'])
def readiness():
    """交付就绪度 V1（定性）：未完结订单的需求 → 产品 → BOM 核心物料(铁芯/PCB)
    → 在库/是否自采/备料周期 → 齐套/缺料/无BOM。
    可选 query: types=铁芯,PCB（覆盖核心类型，默认 铁芯+PCB）
    """
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 核心类型（默认 铁芯 + PCB）
        raw_types = (request.args.get('types') or '').strip()
        core_keys = [t.strip() for t in raw_types.split(',') if t.strip()] or ['鐵芯', '铁芯', 'Core', 'PCB']

        def is_core(typ):
            return any(k in typ for k in core_keys)

        # 1. BOM：从属产品 → 核心物料列表
        # ERP 自有批次(返修回货等)不在飞书仓库表,BOM 的「在库数量」lookup 看不到,按物料名补上
        _erp_stock_by_name = defaultdict(float)
        for _eb in _erp_batches():
            _ef = _eb.get('fields', {})
            if '[已撤销]' in _txt(_ef.get('批次备注', '')):
                continue
            _erp_stock_by_name[_txt(_ef.get('物料', ''))] += _num(_txt(_ef.get('在库数量', ''))) or 0
        bom = {}
        for r in _list_records(_BOM, token):
            f = r.get('fields', {})
            typ = _txt(f.get('类型', ''))
            if not is_core(typ):
                continue
            _nm = _txt(f.get('物料名称', ''))
            stock = (_num(_txt(f.get('在库数量', ''))) or 0) + _erp_stock_by_name.get(_nm, 0.0)
            mat = {
                'name': _nm,
                'type': typ,
                'stock': stock,
                'self_proc': _txt(f.get('是否自采', '')),
                'lead_weeks': f.get('备料周期（周）'),
                'maker_spec': _txt(f.get('生产厂家型号规格', '')),
            }
            for pn in _ms_names(f.get('从属产品')):
                bom.setdefault(pn, []).append(mat)

        # 2. 未完结订单的需求
        inv_delivered = _invoiced_by_order(token)
        items = []
        for r in _list_records(_ORDER, token):
            f = r.get('fields', {})
            if _txt(f.get('是否完结', '')) == '订单完结':
                continue
            if not _is_production_order(_order_item(f)):
                continue
            product = _txt(f.get('产品', '')).strip()
            if not product:
                continue
            qty = _num(_txt(f.get('下单数量（QTY）', ''))) or 0
            # 「已出数量」是人工维护的文本字段，和发票明细汇总取大
            shipped = max(_num(_txt(f.get('已出数量', ''))) or 0,
                          (inv_delivered.get((_txt(f.get('订单号码', '')).strip().lstrip('0'),
                                              _txt(f.get('智子料号', '')).strip())) or {}).get('qty', 0.0))
            remain = max(qty - shipped, 0)
            if remain <= 0:
                continue
            # 产品 → BOM（精确，其次包含匹配）
            mats = bom.get(product)
            if mats is None:
                for k, v in bom.items():
                    if k and (k in product or product in k):
                        mats = v
                        break
            mats = mats or []
            # 按 1 成品=1 核心料 估算：每个核心料的在库 vs 未交数量
            tracked = []  # 有填在库的核心料的在库量
            for m in mats:
                st = m['stock']
                if st is None:
                    m['cover'] = None       # 没填在库,未跟踪
                    m['short'] = None
                    m['bottleneck'] = False
                else:
                    tracked.append(st)
                    m['cover'] = st >= remain
                    m['short'] = max(remain - st, 0)   # 这个料还差多少
                    m['bottleneck'] = st < remain
            makeable = min(tracked) if tracked else None   # 现有库存最多能做多少(瓶颈料决定)
            shortfall = max(remain - makeable, 0) if makeable is not None else None
            if not mats:
                ready = 'no_bom'
            elif makeable is None:
                ready = 'untracked'         # 核心料都没填在库
            elif makeable >= remain:
                ready = 'enough'            # 库存够交
            else:
                ready = 'short'            # 差料
            items.append({
                'order_no': _txt(f.get('订单号码', '')),
                'product': product,
                'part_no': _txt(f.get('智子料号', '')),
                'customer': _txt(f.get('客户', '')),
                'qty': qty, 'shipped': shipped, 'remain': remain,
                'due': f.get('PromiseDate'),
                'materials': mats,
                'readiness': ready,
                'makeable': makeable,       # 现有库存最多可交
                'shortfall': shortfall,     # 还差多少
            })
        items.sort(key=lambda x: (x.get('due') or 9_000_000_000_000))
        summary = {
            'total': len(items),
            'enough': sum(1 for x in items if x['readiness'] == 'enough'),
            'short': sum(1 for x in items if x['readiness'] == 'short'),
            'untracked': sum(1 for x in items if x['readiness'] == 'untracked'),
            'no_bom': sum(1 for x in items if x['readiness'] == 'no_bom'),
        }
        return jsonify({'success': True, 'items': items, 'summary': summary})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== P2 物料规划（按BOM绑定 + ZB编码精确三池 + 按交期分配）====================

def _mat_zb(field, rid2zb):
    """物料Link字段 → ZB编码(经子件建档 record_id)"""
    if isinstance(field, list) and field:
        rids = field[0].get('record_ids') or []
        if rids:
            return rid2zb.get(rids[0])
    return None


@delivery_bp.route('/api/erp/purchase/sync-received', methods=['POST'])
def sync_received():
    """用真实入库流水反填采购单的「实际到货数量」+「是否到货」。

    入库批次关联了采购订单，所以每张采购单实际到了多少是确定的；
    而「实际到货数量」字段一直没人填（全表为 0），导致在途量按全额算。
    body: {dry_run: true} 只预览不写。
    """
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    dry = bool((request.get_json() or {}).get('dry_run'))
    try:
        # 入库按采购单归集：只认「关联采购订单」link
        # (「采购订单」文本字段返回的是全部候选项,不是本条实际关联的单)
        by_rid = defaultdict(float)
        for b in _list_records(_WAREHOUSE, token):
            f = b.get('fields', {})
            if '[已撤销]' in _txt(f.get('批次备注', '')):
                continue
            q = _num(_txt(f.get('入库数量', ''))) or 0
            for pid in _linked_ids(f.get('关联采购订单', [])):
                by_rid[pid] += q

        changed, preview, skipped = 0, [], []
        for r in _list_records(_PURCHASE, token):
            f = r.get('fields', {})
            # 只处理未完结的单——在途才是我们关心的；历史已到货单不碰
            if _txt(f.get('是否到货', '')) == '全部到货':
                continue
            if '[已取消' in _txt(f.get('备注', '')):
                continue
            no = _txt(f.get('订单号', '')).strip()
            got = by_rid.get(r['record_id'], 0)
            if got <= 0:
                continue
            # 一张单买多个料时「数量」是逗号串(如 "1200,1200"),按物料拆开求和(见 po_qty)
            _lines = po_lines(f)
            multi = len(_lines) > 1
            ordered = sum(q for _, q in _lines)
            row = {'po_no': no, 'ordered': ordered, 'received': got,
                   'remain': max(ordered - got, 0), 'multi_item': multi}
            preview.append(row)
            if not dry:
                # 采购表没有「实际到货数量」字段(建字段被权限拒)，把到货情况写进备注，
                # 在飞书里也能看到。在途计算本身不依赖它——用的是真实入库流水。
                mark = f'[已到货 {got:g}/{ordered:g}]' if ordered else f'[已到货 {got:g}]'
                old_rm = _txt(f.get('备注', ''))
                base = re.sub(r'\[已到货[^\]]*\]\s*', '', old_rm).strip()
                new_rm = (mark + (' ' + base if base else '')).strip()
                if new_rm != old_rm:
                    resp = _update(_PURCHASE, r['record_id'], {'备注': new_rm}, token)
                    if resp.get('code') == 0:
                        changed += 1
        return jsonify({'success': True, 'dry_run': dry,
                        'updated': changed, 'count': len(preview),
                        'rows': preview, 'multi_item_rows': skipped})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _take_shipment_items(queue, quantity):
    """Consume dated shipment quantities from a private FIFO queue."""
    taken = []
    while quantity > 0 and queue:
        date, available = queue[0]
        amount = min(available, quantity)
        if amount > 0:
            taken.append([date, amount])
            quantity -= amount
        if available <= amount:
            queue.pop(0)
        else:
            queue[0][1] -= amount
    return taken


def _shipment_dates(items, actual_date=None):
    """Use the recorded actual date for the latest shipment, ahead of invoice dates."""
    dates = [date for date, qty in items if date and qty > 0]
    if actual_date:
        dates = [date for date in dates if date <= actual_date] + [actual_date]
    return (min(dates), int(actual_date) if actual_date else max(dates)) if dates else (None, None)


def _planning_inputs(token):
    """物料规划的全部输入:供给池(按 ZB)、成品池(按产品)、BOM 绑定、未交需求(交付计划口径)。

    planning() 与 物料需求(forecast_api.material_requirements)共用这一份,
    两边看到的在库/在途/已发工厂/未交量必须是同一个数。只读不写。
    """
    from infrastructure.supabase_client import SupabaseManager
    # 1. 子件建档 record_id → ZB；有「关联产品」的是委外成品件(与委外对账同一识别口径)
    rid2zb = {}
    prods_of_rid = {}      # 子件rid → [关联产品名,...]
    name_of_rid = {}
    for r in _list_records(_SUBITEM_T, token):
        f0 = r.get('fields', {})
        zb = _txt(f0.get('物料编号', ''))
        if zb:
            rid2zb[r['record_id']] = zb
        name_of_rid[r['record_id']] = _txt(f0.get('产品名称', '')).strip()
        _pn = [p.strip() for p in _txt(f0.get('关联产品', '')).split(',') if p.strip()]
        if _pn:
            prods_of_rid[r['record_id']] = _pn

    # 加工类供应商(变压器加工):其成品入库=可直接交付的成品,不是造货的材料
    _sup_cat = {}
    try:
        for s in _list_records(site_config.get('SUPPLIER_TABLE_ID'), token):
            _sup_cat[s['record_id']] = _txt(s.get('fields', {}).get('供应商类别', '')).strip()
    except Exception:
        pass

    # 采购单先读出来：在库要按「采购目的」拆量产/研发，在途也要用
    # 自建采购单(ERP 侧,不在飞书)并进来,否则新单一批准,在途就少一块
    purchases = _list_records(_PURCHASE, token) + _erp_pos()
    purchase_map = {p['record_id']: p.get('fields', {}) for p in purchases}

    # 2. 三池(按ZB) + 成品池(按产品)
    stock = defaultdict(float)       # 在库-量产(材料,可用于造货)
    stock_rnd = defaultdict(float)   # 在库-研发(实物在仓,但不算量产可用量)
    finished_raw = defaultdict(float)  # tuple(关联产品名,...) → 成品在库
    for r in _list_records(_WAREHOUSE, token) + _erp_batches():
        f = r.get('fields', {})
        if '[已撤销]' in _txt(f.get('批次备注', '')):
            continue
        qty = _num(_txt(f.get('在库数量', ''))) or 0
        if qty <= 0:
            continue
        # 批次性质继承自它那张采购单。研发样品单独归池，不参与瓶颈/分配计算；
        # 采购单缺失或采购目的为空的按量产算(早期单,此前一直计在可用量里)。
        _pids = _linked_ids(f.get('关联采购订单', []))
        _pof = purchase_map.get(_pids[0], {}) if _pids else {}
        _purpose = _txt(_pof.get('采购目的', ''))

        # 成品识别(与委外对账同口径):子件挂了「关联产品」且来自加工类供应商
        # (或子件名带"组合加工") → 可直接交付的成品,单独归成品池,不进材料池。
        # 否则仓库里的成品(如 代工厂组合加工 1959颗)对规划完全不可见。
        _srids = _linked_ids(f.get('物料', []))
        _srid = _srids[0] if _srids else ''
        _pnames = prods_of_rid.get(_srid)
        _mat_nm = name_of_rid.get(_srid, '')
        if _pnames and (_purpose != _RND_PURPOSE or ('组合加工' in _mat_nm and '样品' not in _mat_nm)):
            _sids = _linked_ids(_pof.get('供应商', []))
            _cat = _sup_cat.get(_sids[0], '') if _sids else ''
            if is_process_supplier(_cat, _mat_nm):
                finished_raw[tuple(_pnames)] += qty
                continue

        zb = _mat_zb(f.get('物料'), rid2zb)
        if not zb:
            continue
        # 批次备注带「未验证」「不可用」的(如某家二供的板子还在等客户承认)不算量产可用,
        # 与研发样品同池单列展示
        _brm = _txt(f.get('批次备注', ''))
        if _purpose == _RND_PURPOSE or ('未验证' in _brm) or ('不可用' in _brm):
            stock_rnd[zb] += qty
        else:
            stock[zb] += qty

    # 已发工厂 = 代工厂手上真实结存，直接引用委外对账
    #   结存 = 期初盘点 + 盘点日后发料 − 按BOM回冲
    # （旧实现是 Σ出库(用途=生产)，既不认期初盘点、也不回冲已消耗的料，
    #   会把 ERP 上线前发的料当不存在、把已做成成品的料当还在工厂手上）
    factory = defaultdict(float)
    factory_missing = defaultdict(list)   # ZB → [{supplier, balance}] 结存为负=数据缺失
    try:
        from subcontract_api import _compute as _sub_compute
        for s in _sub_compute(''):
            for m in s.get('materials', []):
                bal = float(m.get('balance') or 0)
                if bal < 0:
                    # 负结存 = 该代工厂没录期初(ERP上线前发料缺记录)。
                    # 不计入可用量，但必须单独标出来——不能悄悄当 0，
                    # 否则"数据缺失"会被误读成"工厂手上没料"。
                    factory_missing[m['subitem_code']].append(
                        {'supplier': s['supplier'], 'balance': round(bal, 3),
                         'has_opening': bool(s.get('opening_date'))})
                else:
                    factory[m['subitem_code']] += bal
    except Exception:
        import traceback; traceback.print_exc()
        # 兜底：退回旧口径，至少不空白
        masters = {_txt(m['fields'].get('出库单号', '')): m['fields']
                   for m in _list_records(_OUT_MASTER, token)}
        for r in _list_records(_OUT_DETAIL, token):
            f = r.get('fields', {})
            m = masters.get(_txt(f.get('关联出库单号', '')) or _txt(f.get('出库编号', '')), {})
            if _txt(m.get('用途分类', '')) != '生产' or '[已撤销]' in _txt(m.get('备注', '')):
                continue
            zb = _mat_zb(f.get('物料'), rid2zb)
            if zb:
                factory[zb] += _num(_txt(f.get('出库数量', ''))) or 0

    # 在途采购 = 订单量 − 该采购单的实际入库流水
    # （旧实现用「实际到货数量」字段，靠人工维护；没填的部分到货单会被
    #   当成全额在途。改用真实入库记录，不依赖人工填写）
    # 已入库量按采购单归集。
    # 注意：不能用「采购订单」文本字段——它返回的是该关联字段的全部候选项
    # (如 "00000247-PO,00000157-PO,00000095,...")，不是本条实际关联的那张单。
    # 只认「关联采购订单」link 里的 record_id。
    received_by_po = defaultdict(float)      # 采购单 record_id → 已入库合计
    received_by_po_mat = defaultdict(lambda: defaultdict(float))   # 采购单 → 物料 record_id → 已入库(一单多物料时分物料)
    warehouse_receipts = _list_records(_WAREHOUSE, token)
    for r in warehouse_receipts:
        f = r.get('fields', {})
        if '[已撤销]' in _txt(f.get('批次备注', '')):
            continue
        q = _num(_txt(f.get('入库数量', ''))) or 0
        _mats = _linked_ids(f.get('物料', []))
        for _pid in _linked_ids(f.get('关联采购订单', [])):
            received_by_po[_pid] += q
            if _mats:
                received_by_po_mat[_pid][_mats[0]] += q

    # Consolidations replace outstanding supply, while original PO/receipt identities remain intact.
    from po_replan import get_active_replans, project_replans
    from po_replan_views import received_maps
    purchase_replans = get_active_replans(SupabaseManager().client)
    replan_by_mat, replan_totals = received_maps(purchase_replans, warehouse_receipts,
                                               [row for row in purchases if row.get('fields', {}).get('_erp_po')])
    replan_projection = project_replans(purchase_replans, replan_by_mat, replan_totals)

    # 采购执行表的「交期」兜底:采购员在看板回复的交期写在执行表,
    # 采购表「交货日期」没填时用它(按订单号join)
    exec_due = {}
    try:
        for r in _list_records(site_config.get('PROCUREMENT_EXEC_TABLE_ID'), token):
            f = r.get('fields', {})
            no = _txt(f.get('订单号', '')).strip()
            dd = f.get('交期')
            if no and dd and no not in exec_due:
                exec_due[no] = dd
    except Exception:
        pass

    intransit = defaultdict(float)   # 在途采购(未到货)
    intransit_conc = defaultdict(float)  # 其中「特采」批次(未承认子件也可用)
    intransit_pos = defaultdict(list)  # ZB → 明细:哪几张采购单、各到了多少
    eta = {}                          # ZB → 最早交货日期 ms
    for r in purchases:
        f = r.get('fields', {})
        if _txt(f.get('是否到货', '')) == '全部到货':
            continue
        if '[已取消' in _txt(f.get('备注', '')):
            continue   # 已取消采购单不算在途
        if _txt(f.get('草单状态', '')) == '已驳回':
            continue   # 已驳回草单(飞书自动化误发订单号)不算在途
        po_no = _txt(f.get('订单号', '')).strip()
        _due = f.get('交货日期') or exec_due.get(po_no)
        # 「特采」:客户允许限量使用未承认物料。PO备注带"特采"的批次,
        # 即使子件未承认也计入可用在途(如V9板首批1800片=900颗特采额度)
        conc = '特采' in _txt(f.get('备注', ''))
        # 采购表没有「实际到货数量」字段,实到量只认真实入库流水。
        # 一行多物料时按「采购标的」顺序拆开、数量逗号串对齐,各物料各算在途——
        # 老写法 _num 会把 "135000,90000" 拼成 13500090000 并全算给第一个物料
        if f.get('_erp_po'):
            # 自建单:采购标的是纯文本没有 link,行上的 ZB 码是落单时解析好的
            _zbs, _qs = f.get('_zb_codes') or [], f.get('_qtys') or []
            _got_erp = float(f.get('实际到货数量') or 0)
            _lines = [(z, (_qs[i] if i < len(_qs) else 0), 0.0) for i, z in enumerate(_zbs)]
            if _lines and _got_erp:
                _lines[0] = (_lines[0][0], _lines[0][1], _got_erp)
        else:
            _lines = allocate_received(po_lines(f), received_by_po.get(r['record_id'], 0),
                                       received_by_po_mat.get(r['record_id']))
        for _mat_rid, ordered, got in _lines:
            if ((r['record_id'], _mat_rid) in replan_projection['covered_keys'] or
                    (f.get('_erp_po') and (r['record_id'], _mat_rid) in replan_projection['covered_zb_keys'])):
                continue
            rem = ordered - got
            if rem <= 0:
                continue
            # 自建单行上存的就是 ZB 码本身,不用再过飞书 record_id 映射
            zb = _mat_rid if f.get('_erp_po') else (rid2zb.get(_mat_rid) if _mat_rid else None)
            if not zb:
                continue
            intransit[zb] += rem
            if conc:
                intransit_conc[zb] += rem
            intransit_pos[zb].append({
                'po_no': po_no, 'po_record_id': r['record_id'],
                'ordered': ordered, 'received': got, 'remain': rem,
                'due': _due, 'concession': conc,
                'supplier': _txt(f.get('供应商', '')),
                'arrival_status': _txt(f.get('是否到货', '')) or '未到货',
            })
            if _due and (zb not in eta or _due < eta[zb]):
                eta[zb] = _due

    for source in replan_projection['supply']:
        zb, rem, due = source['zb'], source['remain'], source['due']
        intransit[zb] += rem
        intransit_pos[zb].append(source)
        if due is not None and (zb not in eta or due < eta[zb]):
            eta[zb] = due

    # 特采批次的「已到量」:客户特采额度内的料,到货入库/发到工厂后仍然可用。
    # 老逻辑只放行在途,导致特采料一到货就从供给里消失(如V9板160片发代工厂后统筹看不见)
    conc_arrived = defaultdict(float)
    for r in purchases:
        f = r.get('fields', {})
        if '特采' not in _txt(f.get('备注', '')):
            continue
        # 一行多物料的特采单:到货量按物料分(同在途口径,见 po_qty)
        for _mat_rid, _ordered, _got in allocate_received(
                po_lines(f), received_by_po.get(r['record_id'], 0), received_by_po_mat.get(r['record_id'])):
            zb = rid2zb.get(_mat_rid) if _mat_rid else None
            if zb and _got > 0:
                conc_arrived[zb] += _got

    # 3. BOM 绑定(Supabase) + 产品承认书(最新一条=当前版本)
    mgr = SupabaseManager()
    approvals = {}
    try:
        for _r in (mgr.client.table('product_approval').select('*')
                   .order('created_at', desc=True).execute().data or []):
            approvals.setdefault(_r['product_name'], _r)
    except Exception:
        pass   # 表未建时不阻塞
    positions = mgr.client.table('bom_position').select('*').execute().data or []
    subrows = mgr.client.table('bom_position_subitem').select('*').execute().data or []
    subs_by_pos = defaultdict(list)
    for sb in subrows:
        subs_by_pos[sb['position_id']].append(sb)
    pos_by_product = defaultdict(list)
    for p in positions:
        pos_by_product[p['product_name']].append(p)

    # 4. 订单需求(按产品) + 产品型号(供前端跳交付计划用)
    inv_delivered = _invoiced_by_order(token)

    orders_by_product = defaultdict(list)
    partno_by_product = {}
    production_order_ids = {}
    item_scopes = defaultdict(set)
    po_scopes = defaultdict(set)
    po_customers = defaultdict(set)
    for r in _list_records(_ORDER, token):
        f = r.get('fields', {})
        item = _order_item(f)
        production_order = (_is_production_order(item)
                            and _txt(f.get('是否完结', '')).strip() != '订单完结')
        production_order_ids[r['record_id']] = production_order
        po_no = _txt(f.get('订单号码', '')).strip().lstrip('0')
        if po_no:
            po_scopes[po_no].add(production_order)
            customer_ids = _linked_ids(f.get('客户', []))
            customer = tuple(sorted(customer_ids)) if customer_ids else _txt(f.get('客户', '')).strip()
            po_customers[po_no].add(customer or None)
            if item['customer_line_no']:
                item_scopes[(po_no, _order_line_identity(item['customer_line_no']))].add(production_order)
        if not production_order:
            continue
        if _txt(f.get('是否完结', '')) == '订单完结':
            continue
        prod = _txt(f.get('产品', '')).strip()
        if not prod:
            continue
        _pn = _txt(f.get('智子料号', '')).strip()
        if _pn and prod not in partno_by_product:
            partno_by_product[prod] = _pn
        qty = _num(_txt(f.get('下单数量（QTY）', ''))) or 0
        shipped_q = max(_num(_txt(f.get('已出数量', ''))) or 0,
                        (inv_delivered.get((_txt(f.get('订单号码', '')).strip().lstrip('0'),
                                            _txt(f.get('智子料号', '')).strip())) or {}).get('qty', 0.0))
        remain = max(qty - shipped_q, 0)
        if remain <= 0:
            continue
        orders_by_product[prod].append({
            'order_no': _txt(f.get('订单号码', '')), 'remain': remain, 'qty': qty,
            'delivered': min(shipped_q, qty), 'due': f.get('PromiseDate'),
        })

    # 4b. 需求单元改为「交付计划」口径(与交付页周/月视图一致):
    #   有批次的订单项 → 每个批次一条(计划日);无批次 → 残量按 计划日→厂商回复日→客户需求日。
    #   订单表的 PromiseDate 常年空着(如0100170466),交付计划里才是真交期。
    product_by_partno = {v: k for k, v in partno_by_product.items()}
    d_lines, d_batches = [], defaultdict(list)
    delivery_records = _list_records(_DELIV, token)
    delivery_item_scopes = defaultdict(set)
    for r in delivery_records:
        f = r.get('fields', {})
        key = (_txt(f.get('客户订单号', '')).strip().lstrip('0'), _order_line_identity(f.get('项次', '')))
        delivery_item_scopes[key].update(production_order_ids[rid]
            for rid in _linked_ids(f.get('关联订单', [])) if rid in production_order_ids)
    for r in delivery_records:
        f = r.get('fields', {})
        linked_orders = _linked_ids(f.get('关联订单', []))
        po_no = _txt(f.get('客户订单号', '')).strip().lstrip('0')
        line_no = _order_line_identity(f.get('项次', ''))
        linked_scopes = [production_order_ids[rid] for rid in linked_orders if rid in production_order_ids]
        # 关联记录是明确身份。只有 PO 能唯一归到一个客户时才按文本项次兜底，不能跨客户同号猜测。
        unique_customer = len(po_customers[po_no]) == 1 and None not in po_customers[po_no]
        if linked_scopes:
            excluded = not all(linked_scopes)
        elif unique_customer and delivery_item_scopes[(po_no, line_no)]:
            # 未单独挂订单的批次沿用其交付项的明确关联；有冲突时不根据文本删除生产需求。
            excluded = delivery_item_scopes[(po_no, line_no)] == {False}
        else:
            excluded = unique_customer and (item_scopes.get((po_no, line_no)) == {False}
                                             or po_scopes.get(po_no) == {False})
        if excluded:
            continue
        row = {
            'record_id': r['record_id'],
            'order_ids': set(linked_orders),
            'order': _txt(f.get('客户订单号', '')).strip(),
            'line': _txt(f.get('项次', '')).strip(),
            'model': _txt(f.get('智子料号', '')).strip(),
            'order_qty': _num(_txt(f.get('订单数量', ''))) or 0,
            'batch_no': f.get('批次序号'),
            'plan_qty': _num(_txt(f.get('计划交付数量', ''))) or 0,
            'plan_date': f.get('计划交付日期'),
            'actual_qty': _num(_txt(f.get('实际交付数量', ''))) or 0,
            'actual_date': f.get('实际交付日期'),
            'due0': f.get('客户需求日'), 'reply': f.get('厂商回复日'),
        }
        row['scope'] = (po_no, line_no, row['model'])
        if str(f.get('订单数量') or '').strip():
            d_lines.append(row)
        else:
            d_batches[row['scope']].append(row)

    # 未交量以订单项行为准：订单数量 − 已交量。批次只用来排期,不再单独算未交量。
    # (原来有批次就只看 Σ(批次计划−批次实发),行上记的实发被忽略 → 交了货数字不动;
    #  批次计划合计和订单量对不上时还会多算或少算)
    demand_by_product = defaultdict(list)
    covered_orders = defaultdict(set)
    _now_ms = int(time.time() * 1000)
    _today_ms = int(datetime.fromtimestamp(_now_ms / 1000, timezone(timedelta(hours=8)))
                    .replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    parents, batches_of = defaultdict(list), defaultdict(list)
    for ln in d_lines:
        parents[ln['scope']].append(ln)
    unowned = defaultdict(list)
    for scope, batches in d_batches.items():
        for b in batches:
            candidates = parents[scope]
            if b['order_ids']:
                matched = [ln for ln in candidates if ln['order_ids'] & b['order_ids']]
                candidates = matched or [ln for ln in candidates if not ln['order_ids']]
            if len(candidates) == 1:
                batches_of[candidates[0]['record_id']].append(b)
            elif candidates:
                # The item/model is known even when its exact parent record is not.
                b['_candidate_ids'] = {ln['record_id'] for ln in candidates}
                unowned[scope].append(b)
    # 批次实交与该批关联INV取大；主行累计与批次合计取大，避免同一出货重复累计。
    _group = defaultdict(list)
    for ln in d_lines:
        bs0 = batches_of[ln['record_id']]
        invoice = inv_delivered.get((ln['order'].lstrip('0'), ln['model'])) or {}
        batch_items = invoice.get('batch_items', {})
        for b in bs0:
            b['_invoice_items'] = batch_items.get(b['record_id'], [])
            b['_known'] = max(b['actual_qty'], sum(item[1] for item in b['_invoice_items']), 0)
        ln['_own'] = max(ln['actual_qty'], sum(b['_known'] for b in bs0))
        ln['_extra'] = 0.0
        ln['_scoped_extra'] = 0.0
        ln['_scoped_items'] = []
        _group[(ln['order'].lstrip('0'), ln['model'])].append(ln)
    for _key, _lns in _group.items():
        _inv = inv_delivered.get(_key) or {'qty': 0.0, 'items': []}
        _unowned = [b for scope in dict.fromkeys(ln['scope'] for ln in _lns) for b in unowned[scope]]
        residual = {ln['record_id']: max(ln['_own'] - sum(b['_known'] for b in
                     batches_of[ln['record_id']]), 0) for ln in _lns}
        overflow = 0.0
        for b in _unowned:
            linked_items = _inv.get('batch_items', {}).get(b['record_id'], [])
            linked_qty = sum(item[1] for item in linked_items)
            quantity = max(b['actual_qty'], linked_qty, 0)
            if b['actual_date']:
                dates = [[b['actual_date'], quantity]]
            else:
                dates = [list(item) for item in linked_items]
                if quantity > linked_qty:
                    dates.append([0, quantity - linked_qty])
            candidates = [ln for ln in _lns if ln['record_id'] in b['_candidate_ids']]
            # Main-row aggregates may already contain this historical quantity.
            # Consume that credit once, within the batch's own candidate items.
            for ln in candidates:
                used = min(quantity, residual[ln['record_id']])
                residual[ln['record_id']] -= used
                quantity -= used
                ln['_scoped_items'] += _take_shipment_items(dates, used)
            for ln in candidates:
                used = min(quantity, max(ln['order_qty'] - ln['_own'] - ln['_scoped_extra'], 0))
                ln['_scoped_extra'] += used
                quantity -= used
                ln['_scoped_items'] += _take_shipment_items(dates, used)
            overflow += quantity
        registered = sum(x['_own'] + x['_scoped_extra'] for x in _lns) + overflow
        _pool = max(_inv['qty'] - registered, 0.0)
        _queue = [list(x) for x in _inv.get('unassigned_items', _inv['items']) if x[1] > 0]
        reserved = {b['record_id'] for ln in _lns for b in batches_of[ln['record_id']]}
        reserved.update(b['record_id'] for b in _unowned)
        for bid, items in _inv.get('batch_items', {}).items():
            if bid not in reserved:
                _queue.extend(list(x) for x in items if x[1] > 0)
        _queue.sort(key=lambda x: x[0] or 0)
        for _ln in sorted(_lns, key=lambda x: str(x['line'])):
            _take = min(_pool, max(_ln['order_qty'] - _ln['_own'] - _ln['_scoped_extra'], 0))
            _ln['_extra'] = _take
            _pool -= _take
            linked = sum(item[1] for b in batches_of[_ln['record_id']]
                         for item in b['_invoice_items'])
            # 已明确关联批次的INV不再进入历史FIFO日期池。
            scoped = sum(item[1] for item in _ln['_scoped_items'])
            _ln['_items'] = _take_shipment_items(_queue, max(_ln['_own'] + _ln['_scoped_extra'] + _take - linked - scoped, 0))
    for ln in sorted(d_lines, key=lambda x: (x['order'], x['model'], str(x['line']))):
        prod = product_by_partno.get(ln['model'])
        if not prod:
            continue
        covered_orders[prod].add(ln['order'])
        bs = sorted(batches_of[ln['record_id']],
                    key=lambda x: (x['batch_no'] or 0))
        delivered = ln['_own'] + ln['_scoped_extra'] + ln['_extra']
        target = max(ln['order_qty'] - delivered, 0)      # 该项次真正还欠的量
        # 先固定具体批次的实交，剩余未归属历史量才按批次先后核销。
        rows, left_d = [], max(delivered - sum(b['_known'] for b in bs), 0)
        _items = [list(x) for x in (ln.get('_items') or [])]
        _scoped_items = [list(x) for x in ln['_scoped_items']]

        def _history_items(quantity):
            """Preserve item-specific history before borrowing unassigned dates."""
            taken = _take_shipment_items(_scoped_items, quantity)
            return taken + _take_shipment_items(_items, max(quantity - sum(x[1] for x in taken), 0))

        known_items = {}
        for b in bs:
            assigned = [list(x) for x in b['_invoice_items']]
            assigned += _take_shipment_items(_items, max(b['_known'] - sum(x[1] for x in assigned), 0))
            known_items[b['record_id']] = assigned
        for b in bs:
            extra = min(max(b['plan_qty'] - b['_known'], 0), left_d)
            left_d -= extra
            used = b['_known'] + extra
            dated = known_items[b['record_id']] + _history_items(extra)
            _sf, _sl = _shipment_dates(dated, b['actual_date'] if used > 0 else None)
            rows.append({'order_no': ln['order'], 'line_no': ln['line'], 'batch_no': b['batch_no'],
                         'remain': max(b['plan_qty'] - used, 0), 'qty': b['plan_qty'], 'delivered': used,
                         'ship_first': _sf, 'ship_last': _sl,
                         'due': b['plan_date'] or ln['reply'] or ln['due0']})
        unplanned = max(ln['order_qty'] - sum(b['plan_qty'] for b in bs), 0)
        if unplanned > 0 or not bs:       # 没排批次、或批次计划少于订单量的部分
            used = min(unplanned, left_d)
            left_d -= used
            _sf, _sl = _shipment_dates(_history_items(used),
                                      ln['actual_date'] if used > 0 and not bs else None)
            rows.append({'order_no': ln['order'], 'line_no': ln['line'], 'batch_no': None,
                         'remain': unplanned - used, 'qty': unplanned or ln['order_qty'],
                         'delivered': used, 'ship_first': _sf, 'ship_last': _sl,
                         'due': ln['plan_date'] or ln['reply'] or ln['due0']})
        # 批次计划合计和订单量对不齐时，按订单项行的欠量截齐（多的从最后一条削，少的补到最后一条）
        total = sum(r['remain'] for r in rows)
        if total > target:
            cut = total - target
            for r in reversed(rows):
                take = min(r['remain'], cut)
                r['remain'] -= take
                cut -= take
                if cut <= 0:
                    break
        elif total < target and rows:
            rows[-1]['remain'] += target - total
        for r in rows:
            r['remain'] = round(r['remain'], 3)
            r['delivered'] = round(r['delivered'], 3)
            r['overdue'] = bool(r['due'] and r['due'] < _today_ms and r['remain'] > 0)
            # 迟交天数：这批货最后一张 INV 的开票日比交期晚几天（没开票的批次为 0）
            r['late_days'] = (int(round((r['ship_last'] - r['due']) / 86400000.0))
                              if r.get('ship_last') and r.get('due') and r['ship_last'] > r['due']
                              else 0)
            # 已交完的批次只在交期已过时保留一行，让人看到那一批实际出了多少
            if r['remain'] > 0 or (r['delivered'] > 0 and r['due'] and r['due'] < _now_ms):
                demand_by_product[prod].append(r)

    # 成品池归到产品名:优先匹配有BOM绑定的产品名,其次第一个
    finished = defaultdict(float)
    for _pnames, _q in finished_raw.items():
        _hit = next((p for p in _pnames if p in pos_by_product), _pnames[0])
        finished[_hit] += _q

    # 4.5 加工单在途(给工厂下的成品加工PO)。识别与成品池同口径:
    # 子件挂「关联产品」且 供应商类别=变压器加工(材料子件也挂关联产品,不能只看这个)
    def _multi_num(t):
        """早期单一张PO多行数量如'300,300' → 求和,不是300300"""
        parts = [p for p in re.split(r'[,，、/ ]+', str(t).strip()) if p]
        vals = []
        for p in parts:
            try:
                vals.append(float(p))
            except ValueError:
                pass
        return sum(vals) if vals else 0

    processing_by_prod = defaultdict(list)
    for r in purchases:
        f = r.get('fields', {})
        if _txt(f.get('是否到货', '')) == '全部到货':
            continue
        if '[已取消' in _txt(f.get('备注', '')):
            continue   # 已取消加工单不算在途
        if _txt(f.get('草单状态', '')) == '已驳回':
            continue   # 已驳回不算在途
        _srids = _linked_ids(f.get('采购标的', []))
        _srid = _srids[0] if _srids else ''
        _pnames = prods_of_rid.get(_srid)
        if not _pnames:
            continue
        _sids = _linked_ids(f.get('供应商', []))
        _cat = _sup_cat.get(_sids[0], '') if _sids else ''
        if not is_process_supplier(_cat, name_of_rid.get(_srid, '')):
            continue
        ordered = _multi_num(_txt(f.get('数量', '')))
        got = received_by_po.get(r['record_id'], 0)
        rem = ordered - got
        if rem <= 0:
            continue
        po_no = _txt(f.get('订单号', '')).strip()
        _hit = next((p for p in _pnames if p in pos_by_product), _pnames[0])
        processing_by_prod[_hit].append({
            'po_no': po_no, 'item': name_of_rid.get(_srid, ''),
            'ordered': ordered, 'received': round(got, 3), 'remain': round(rem, 3),
            'due': f.get('交货日期') or exec_due.get(po_no),
            'supplier': _txt(f.get('供应商', '')),
        })

    return {
        'rid2zb': rid2zb,
        'prods_of_rid': prods_of_rid,
        'name_of_rid': name_of_rid,
        'purchases': purchases,
        'purchase_map': purchase_map,
        'stock': stock,
        'stock_rnd': stock_rnd,
        'finished_raw': finished_raw,
        'factory': factory,
        'factory_missing': factory_missing,
        'received_by_po': received_by_po,
        'received_by_po_mat': received_by_po_mat,
        'exec_due': exec_due,
        'intransit': intransit,
        'intransit_conc': intransit_conc,
        'intransit_pos': intransit_pos,
        'purchase_replan_lines': replan_projection['lines'],
        'purchase_replan_adjustments': replan_projection['adjustments'],
        'eta': eta,
        'conc_arrived': conc_arrived,
        'approvals': approvals,
        'positions': positions,
        'subs_by_pos': subs_by_pos,
        'pos_by_product': pos_by_product,
        'orders_by_product': orders_by_product,
        'partno_by_product': partno_by_product,
        'demand_by_product': demand_by_product,
        'covered_orders': covered_orders,
        'finished': finished,
        'processing_by_prod': processing_by_prod,
    }


@delivery_bp.route('/api/erp/delivery/planning', methods=['GET'])
def planning():
    """物料规划V2：读BOM绑定 → 按ZB编码汇总 已发工厂/在库/在途采购 → 位置取合计、
    位置间取瓶颈 → 按交期把三池分配给订单。"""
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        _c = _planning_inputs(token)
        (pos_by_product, subs_by_pos, demand_by_product, orders_by_product, covered_orders,
         conc_arrived, factory, stock, intransit, intransit_conc, stock_rnd, eta,
         factory_missing, intransit_pos, finished, processing_by_prod, approvals,
         partno_by_product) = (_c[k] for k in (
            'pos_by_product', 'subs_by_pos', 'demand_by_product', 'orders_by_product', 'covered_orders',
            'conc_arrived', 'factory', 'stock', 'intransit', 'intransit_conc', 'stock_rnd', 'eta',
            'factory_missing', 'intransit_pos', 'finished', 'processing_by_prod', 'approvals',
            'partno_by_product'))

        # 5. 每个产品：池→位置(÷单耗折算成套)→瓶颈→按交期分配（成品直接可交,排最前）
        out = []
        SRC = ['成品在库', '已发工厂', '在库', '在途采购']
        for prod, poss in pos_by_product.items():
            # 交付计划口径优先;交付表没覆盖到的订单再用订单表兜底
            orders = list(demand_by_product.get(prod, []))
            orders += [o for o in orders_by_product.get(prod, [])
                       if o['order_no'] not in covered_orders.get(prod, set())]
            orders = sorted(orders, key=lambda x: (x.get('due') or 9_000_000_000_000))
            if not orders:
                continue
            pos_detail = []
            pf, ps, pt = [], [], []
            for p in poss:
                uq = float(p.get('unit_qty') or 1) or 1
                loss = float(p.get('loss_rate') or 0)
                euq = uq * (1 + loss)                # 有效单耗 = 单耗×(1+损耗率)
                sp = p.get('self_procured')
                sp = True if sp is None else bool(sp)   # 未设=默认自采
                if is_service_category(p.get('category')):
                    sp = False   # 服务位(生产制造/组合加工):是加工/成品不是物料,不进统筹瓶颈/催料
                subs_all = subs_by_pos.get(p['id'], [])
                # 只有「已承认+启用」的子件算可用供给;未承认的(如二供磁芯)单列展示
                subs_ok = [sb for sb in subs_all
                           if sb.get('is_active') and sb.get('approval_status') == '已承认']
                zbs = [sb['subitem_code'] for sb in subs_ok]
                zbs_all = [sb['subitem_code'] for sb in subs_all]
                zbs_un = [z for z in zbs_all if z not in zbs]     # 未承认子件
                # 特采已到量:未承认子件里来自特采PO的已到料,在特采额度内计入供给
                # (先抵发工厂的,再抵在库的,合计不超过该PO的实际已到量)
                cf_ = cs_ = 0.0
                for z in zbs_un:
                    allow = conc_arrived.get(z, 0)
                    if allow <= 0:
                        continue
                    cf = min(factory.get(z, 0), allow)
                    cs = min(stock.get(z, 0), allow - cf)
                    cf_ += cf
                    cs_ += cs
                f_ = sum(factory.get(z, 0) for z in zbs) + cf_
                s_ = sum(stock.get(z, 0) for z in zbs) + cs_
                # 在途 = 已承认子件全部 + 未承认子件中标了「特采」的批次
                t_ = (sum(intransit.get(z, 0) for z in zbs)
                      + sum(intransit_conc.get(z, 0) for z in zbs_un))
                r_ = sum(stock_rnd.get(z, 0) for z in zbs_all)   # 研发/未验证在库,仅展示
                etas = [eta[z] for z in zbs if z in eta] + [eta[z] for z in zbs_un
                                                            if z in eta and intransit_conc.get(z)]
                # 可做套数 = 物料数量 ÷ 有效单耗;非自采位置(供应商包料)不进我方瓶颈
                if sp:
                    pf.append(f_ / euq); ps.append(s_ / euq); pt.append(t_ / euq)
                # 该位置涉及的「数据缺失」代工厂（结存为负，未计入 factory）
                miss = []
                for z in zbs:
                    for x in factory_missing.get(z, []):
                        miss.append({**x, 'subitem_code': z})
                pos_detail.append({
                    'position_name': p['position_name'], 'position_code': p.get('position_code'),
                    'category': p.get('category'), 'factory': f_, 'stock': s_, 'intransit': t_,
                    'stock_rnd': r_,                  # 研发/未验证在库:实物在仓,不算量产可用
                    'unit_qty': uq,                   # 单耗
                    'loss_rate': loss,                # 损耗率(有效单耗=单耗×(1+损耗))
                    'self_procured': sp,              # False=供应商包料,不进我方瓶颈/催料
                    'sets_factory': round(f_ / euq, 1), 'sets_stock': round(s_ / euq, 1),
                    'sets_intransit': round(t_ / euq, 1),
                    'eta': min(etas) if etas else None,
                    'factory_missing': miss,          # 非空 = 工厂数不完整,别当真实值用
                    # 在途由哪几张采购单构成、每张到了多少（按交期排序）
                    # 未承认子件只列「特采」批次
                    'intransit_pos': sorted(
                        [d for z in zbs for d in intransit_pos.get(z, [])]
                        + [d for z in zbs_un for d in intransit_pos.get(z, []) if d.get('concession')],
                        key=lambda x: (x['due'] or 9e15)),
                    'subitems': [{
                        'code': sb['subitem_code'], 'name': sb['subitem_name'],
                        'approved': bool(sb.get('is_active')) and sb.get('approval_status') == '已承认',
                        'approval_status': sb.get('approval_status'),
                        'factory': factory.get(sb['subitem_code'], 0), 'stock': stock.get(sb['subitem_code'], 0),
                        'intransit': intransit.get(sb['subitem_code'], 0),
                        'stock_rnd': stock_rnd.get(sb['subitem_code'], 0),
                        'factory_missing': factory_missing.get(sb['subitem_code'], []),
                        'intransit_pos': intransit_pos.get(sb['subitem_code'], []),
                    } for sb in subs_all],
                })
            make_f = min(pf) if pf else 0
            make_s = min(ps) if ps else 0
            make_t = min(pt) if pt else 0
            fin = finished.get(prod, 0)
            # 瀑布分配：[成品→已发工厂→在库→在途]，按交期
            avail = [fin, make_f, make_s, make_t]
            alloc = []
            cum_q = cum_d = 0.0                       # 按交期先后跨订单累加：累计计划 / 累计已交
            for o in orders:
                need = o['remain']; got = 0; parts = []
                for i in range(len(avail)):
                    if need <= 0:
                        break
                    take = min(avail[i], need)
                    if take > 0:
                        parts.append({'src': SRC[i], 'qty': take}); avail[i] -= take; got += take; need -= take
                _q = float(o.get('qty') or 0)
                _d = float(o.get('delivered') or 0)
                cum_q += _q
                cum_d += _d
                alloc.append({**o, 'covered': got, 'short': max(o['remain'] - got, 0), 'sources': parts,
                              'delivered': round(_d, 3),
                              'gap': round(_q - _d, 3),          # 本行差距：计划 − 已交，正数=还欠
                              'cum_qty': round(cum_q, 3), 'cum_delivered': round(cum_d, 3),
                              'cum_gap': round(cum_d - cum_q, 3)})   # 负数=累计缺口，正数=提前交
            demand_total = sum(o['remain'] for o in orders)
            supply_total = fin + make_f + make_s + make_t
            proc = processing_by_prod.get(prod, [])
            _ap = approvals.get(prod)
            out.append({
                'product': prod, 'part_no': partno_by_product.get(prod, ''),
                'approval': ({'rev': _ap.get('rev'), 'status': _ap.get('status'),
                              'doc_url': _ap.get('doc_url')} if _ap else None),
                'positions': pos_detail,
                'makeable': {'finished': fin, 'factory': round(make_f, 1), 'stock': round(make_s, 1),
                             'intransit': round(make_t, 1), 'total': round(supply_total, 1)},
                'demand_total': demand_total,
                'gap': max(round(demand_total - supply_total, 1), 0),
                'orders': alloc,
                # 给工厂下的成品加工单(在途)
                'processing_pos': sorted(proc, key=lambda x: (x['due'] or 9e15)),
                'processing_remain': round(sum(x['remain'] for x in proc), 3),
            })
        out.sort(key=lambda x: -x['gap'])

        # 有订单但没绑BOM的产品(提示去绑)
        unbound = sorted(set(orders_by_product.keys()) - set(pos_by_product.keys()))
        # 有成品库存但没绑BOM的产品(数量不会体现在上面,单独列出防"消失")
        finished_no_bom = {p: round(q, 3) for p, q in finished.items()
                          if p not in pos_by_product and q > 0}

        return jsonify({'success': True, 'products': out, 'unbound_products': unbound,
                        'finished_no_bom': finished_no_bom})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
