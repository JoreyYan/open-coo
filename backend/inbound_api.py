"""入库申请 API

核心流程：
  1. 选 1 张采购单（过滤掉"全部到货"）
  2. 填本次收货数量、单价、日期、备注（可选：来料检验）
  3. 提交 → 创建仓库批次 + 可选来料检验记录
  4. 根据累计入库量更新采购表「是否到货」
  5. 生成入库单 PDF 并上传到仓库表「入库单PDF」字段
  6. 撤销：软删除（批次备注加 [已撤销]） + 回退到货状态
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import io
import re
import json
import base64
import requests
from datetime import datetime
from pathlib import Path
from flask import Blueprint, request, jsonify, send_file
from batch_number import prepare_inbound, read_number, receipt_number, with_number
from jinja2 import Environment, FileSystemLoader

try:
    from weasyprint import HTML as WeasyHTML
    _WEASY_OK = True
except (ImportError, OSError):
    _WEASY_OK = False


from po_qty import po_lines, allocate_received, po_line_rows, split_text   # 采购表一行多物料的拆行口径
from master_data import reads_record, reads_table, writes_tables

inbound_bp = Blueprint('inbound', __name__)


# ============ 表 ID 配置 ============
_ERP_APP_TOKEN      = site_config.get('ERP_APP_TOKEN')
_PURCHASE_TABLE     = site_config.get('PURCHASE_TABLE_ID')
_WAREHOUSE_TABLE    = site_config.get('WAREHOUSE_TABLE_ID')
_MATERIAL_PROFILE   = site_config.get('MATERIAL_PROFILE_ID')
_SUPPLIER_TABLE     = site_config.get('SUPPLIER_TABLE_ID')
_QC_TABLE           = site_config.get('QC_TABLE_ID')
_OUTBOUND_MASTER    = site_config.get('OUTBOUND_MASTER_ID')  # 出库单主表
_OUTBOUND_DETAIL    = site_config.get('OUTBOUND_DETAIL_ID')  # 出库记录

_REVOKED_PREFIX = '[已撤销]'

# 允许走入库流程的采购目的（飞书「采购目的」单选实际存在的值：批量/研发样品/模具）
_INBOUND_PURPOSES = ('批量', '研发样品')
# 研发料：入库计在库，但不计入物料规划的量产可用量
_RND_PURPOSE = '研发样品'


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


@reads_table('table_id')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _list_records(table_id, token, page_size=500, require_complete=False):
    items = []
    page_token = None
    seen = set()
    while True:
        params = {'page_size': page_size}
        if page_token:
            params['page_token'] = page_token
        url = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records'
        r = requests.get(url, headers={'Authorization': f'Bearer {token}'}, params=params,
                         **({'timeout': 60} if require_complete else {}))
        value = r.json()
        if require_complete:
            r.raise_for_status()
            if value.get('code') != 0 or not isinstance(value.get('data', {}).get('items'), list):
                raise RuntimeError('库存来源读取失败，不能把缺失数据计为零。')
        data = value.get('data', {})
        items.extend(data.get('items') or [])
        if not data.get('has_more'):
            break
        page_token = data.get('page_token')
        if require_complete and (not page_token or page_token in seen):
            raise RuntimeError('库存来源分页不完整。')
        seen.add(page_token)
    return items


def _ensure_batch_number_unused(number, token):
    """Check both live sources, including revoked history; fail closed on read errors."""
    page_token = None
    while True:
        params = {'page_size': 500}
        if page_token:
            params['page_token'] = page_token
        response = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_WAREHOUSE_TABLE}/records',
            headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30)
        response.raise_for_status()
        result = response.json()
        if result.get('code') != 0:
            raise RuntimeError('Warehouse read unavailable')
        page = result.get('data') or {}
        for record in page.get('items') or []:
            fields = record.get('fields') or {}
            if read_number(_extract_text(fields.get('批次备注')), _extract_text(fields.get('备注'))) == number:
                raise ValueError(f'入库批号 {number} 已使用，请核对入库记录或填写下一流水号')
        if not page.get('has_more'):
            break
        page_token = page.get('page_token')
        if not page_token:
            raise RuntimeError('Incomplete warehouse response')
    from infrastructure.supabase_client import SupabaseManager
    sb = SupabaseManager().client
    for table, key in [('inv_movement', 'src_key'), ('inv_stock', 'batch_record_id')]:
        if sb.table(table).select(key).ilike('remark', f'%[入库批号:{number}]%').limit(1).execute().data:
            raise ValueError(f'入库批号 {number} 已使用，请核对入库记录或填写下一流水号')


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


def _pnum(v, d=0.0):
    try: return float(v) if v not in (None, '') else d
    except (ValueError, TypeError): return d


def _erp_pos():
    """ERP 自建采购单(伪装成飞书采购表记录);失败返回空,绝不挡入库"""
    try:
        from rd_purchase_api import erp_virtual_pos
        return erp_virtual_pos()
    except Exception:
        return []


def _erp_batches(require_complete=False):
    """ERP自有批次；完整库存查询传播失败，其余现有调用保留可选读取。"""
    try:
        from inv_ledger_api import erp_virtual_batches
        return erp_virtual_batches(require_complete=True) if require_complete else erp_virtual_batches()
    except Exception:
        if require_complete:
            raise
        return []


# ============ PDF / 印章 ============

def _mat_profile_name(fields):
    """子件建档记录取名:物料名称(历史字段)→产品名称(实际字段)"""
    return (_extract_text((fields or {}).get('物料名称', '')) or
            _extract_text((fields or {}).get('产品名称', '')))


def _pick_seal(company_name: str) -> Path:
    backend = Path(__file__).parent
    name = (company_name or '').strip()
    candidates = []
    if '苏州' in name:
        candidates.extend([
            backend / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.jpg",
            backend / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.png",
        ])
    elif '陕西' in name:
        candidates.append(backend / '业务专用章.png')
    candidates.extend([
        backend / '业务专用章.png',
        backend / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.jpg",
    ])
    for p in candidates:
        if p.exists():
            return p
    return backend / '业务专用章.png'


def _seal_data_url(seal_path: Path) -> str:
    if not seal_path.exists():
        return ''
    suffix = seal_path.suffix.lower().lstrip('.')
    mime = 'image/jpeg' if suffix in ('jpg', 'jpeg') else 'image/png'
    return f'data:{mime};base64,{base64.b64encode(seal_path.read_bytes()).decode()}'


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


# ============ 常用收货人列表 ============

@inbound_bp.route('/api/erp/inbound/receivers', methods=['GET'])
def list_receivers():
    """从采购表的「收货联系人」字段选项里拉出常用收货人列表"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        url = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_PURCHASE_TABLE}/fields'
        r = requests.get(url, headers={'Authorization': f'Bearer {token}'})
        items = r.json().get('data', {}).get('items') or []
        receivers = []
        for f in items:
            if f.get('field_name') in ('收获联系人', '收货联系人'):  # 飞书字段名曾改 货→获,两者都认
                for opt in f.get('property', {}).get('options', []):
                    name = opt.get('name', '')
                    if name:
                        receivers.append(name)
                break
        return jsonify({'success': True, 'receivers': receivers})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 拉取可入库的采购单 ============

@inbound_bp.route('/api/erp/inbound/purchase-orders', methods=['GET'])
def list_purchase_orders():
    """
    返回「未全部到货」的采购单，带已入库/剩余未到
    """
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 产品/供应商/物料索引
        materials = _list_records(_MATERIAL_PROFILE, token)
        material_map = {m['record_id']: m.get('fields', {}) for m in materials}
        suppliers = _list_records(_SUPPLIER_TABLE, token)
        supplier_map = {s['record_id']: s.get('fields', {}) for s in suppliers}

        # 已有仓库批次按采购单聚合
        batches = _list_records(_WAREHOUSE_TABLE, token)
        shipped_by_po = {}
        shipped_by_po_mat = {}      # 采购单 → 物料 record_id → 已入库(一单多物料时分物料)
        for b in batches:
            bf = b.get('fields', {})
            # 撤销的批次不计入
            if _REVOKED_PREFIX in _extract_text(bf.get('批次备注', '')):
                continue
            po_ids = _extract_linked_ids(bf.get('关联采购订单', []))
            try:
                qty_in = _pnum(bf.get('入库数量', 0))
            except Exception:
                qty_in = 0
            _bm = _extract_linked_ids(bf.get('物料', []))
            for pid in po_ids:
                shipped_by_po[pid] = shipped_by_po.get(pid, 0) + qty_in
                if _bm:
                    _d = shipped_by_po_mat.setdefault(pid, {})
                    _d[_bm[0]] = _d.get(_bm[0], 0) + qty_in

        # 采购单(自建单并进来:它不在飞书,但同样要能入库)
        purchases = _list_records(_PURCHASE_TABLE, token) + _erp_pos()
        out = []
        for p in purchases:
            pf = p.get('fields', {})
            status = _extract_text(pf.get('是否到货', ''))
            if status == '全部到货':
                continue  # 只返回未全部到货的
            if '[已取消' in _extract_text(pf.get('备注', '')):
                continue  # 已取消的单不能再入库
            if _extract_text(pf.get('草单状态', '')) == '已驳回':
                continue  # 已驳回草单可能被飞书自动化误发订单号,不是正式单

            # 批量 + 研发样品 都是实物料，都要入库。
            # 研发样品入库后不计入物料规划的可用库存（planning 里单独算「研发在库」），
            # 所以这里放行不会让研发料虚增量产可用量。
            # 模具/治具是资产不进物料仓；采购目的为空的多是早期单，保持原样不放行。
            purpose = _extract_text(pf.get('采购目的', ''))
            if purpose not in _INBOUND_PURPOSES:
                continue

            # 供应商
            sup_ids = _extract_linked_ids(pf.get('供应商', []))
            sup_name = ''
            sup_rid = ''
            if sup_ids:
                sup_rid = sup_ids[0]
                sf = supplier_map.get(sup_rid, {})
                sup_name = (_extract_text(sf.get('供应商厂家', '')) or
                            _extract_text(sf.get('供应商厂家名称', '')) or
                            _extract_text(pf.get('供应商', '')))
            else:
                sup_name = _extract_text(pf.get('供应商', ''))

            # 一张采购单可能挂多个物料(数量是逗号串,见 po_qty):每个物料一行,各算已入库/剩余。
            # 以前整单一行,数量 "135000,90000" 解析成 0,且入库只能记到第一个物料上
            _erp_zbs = pf.get('_zb_codes') or []
            for ln in po_line_rows(pf, shipped_by_po.get(p['record_id'], 0), shipped_by_po_mat.get(p['record_id'])):
                if ln['line_count'] > 1 and ln['remain'] <= 0:
                    continue   # 多物料单里已收齐的物料不再给选
                mat_rid = ln['material_record_id']
                mf = material_map.get(mat_rid, {}) if mat_rid else {}
                mat_name = (_mat_profile_name(mf) if mf else '') or ln['name']
                if pf.get('_erp_po'):     # 自建单:ZB 码在行上,飞书物料 link 是空的
                    _zb = _erp_zbs[ln['line_no'] - 1] if ln['line_no'] - 1 < len(_erp_zbs) else ''
                    mat_rid = ''
                    mf = {}
                out.append({
                    'record_id':    p['record_id'],
                    'line_key':     f"{p['record_id']}:{ln['line_no']}",
                    'line_no':      ln['line_no'],
                    'line_count':   ln['line_count'],
                    'order_no':     _extract_text(pf.get('订单号', '')),
                    'status':       status or '未到货',
                    'purpose':      purpose,
                    'purchaser':    _extract_text(pf.get('采购主体', '')),
                    'material_record_id': mat_rid,
                    'material_code': (_zb if pf.get('_erp_po') else
                                      (_extract_text(mf.get('物料编号', '')) if mf else '')),
                    'material':     mat_name,
                    'model_spec':   ln['spec'],
                    'supplier_record_id': sup_rid,
                    'supplier':     sup_name,
                    'qty_total':    ln['qty'],
                    'qty_shipped':  ln['received'],
                    'qty_remain':   ln['remain'],
                    'unit':         _extract_text(pf.get('单位', '')),
                    'unit_price':   ln['unit_price'],
                    'currency':     _extract_text(pf.get('交易币种', 'CNY')),
                    'deliver_date': pf.get('交货日期'),
                    'receive_addr': _extract_text(pf.get('收货地址', '')),
                    'receive_contact': _extract_text(pf.get('收获联系人', '') or pf.get('收货联系人', '')),
                    'service_project': _extract_text(pf.get('服务项目', '')),
                })
        out.sort(key=lambda x: (-x['qty_remain'], x['order_no'], x.get('line_no', 1)))
        return jsonify({'success': True, 'orders': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 提交入库 ============

@inbound_bp.route('/api/erp/inbound/rework', methods=['POST'])
@writes_tables('仓库')  # 写完把这几张表刷进副本(W2-1)
def submit_rework_inbound():
    """返修回货入库:原厂(如磁芯厂)把我方退回的不良修好发回来。

    和采购入库只差一条:**批次不连采购单**。于是采购单「已到货」不动,
    供应商结算单(只算连了采购单的批次)自动排除——这批料本来就是付过钱的。
    修好的料照常进良品仓、计在库数量,所以必须先过 IQC(从IQC入库带 from_iqc 进来)。
    body: {zb_code, material_name, qty, receive_date_ms, receiver_name, batch_remark, remark,
           iqc_files, shelf_location, return_no, asn_no}
    """
    data = request.get_json() or {}
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    qty = _pnum(data.get('qty'))
    zb = str(data.get('zb_code') or '').strip()
    if qty <= 0:
        return jsonify({'success': False, 'error': '入库数量必须大于 0'}), 400
    if not zb:
        return jsonify({'success': False, 'error': '缺少物料编号(ZB码),无法定位子件'}), 400
    try:
        prepare_inbound(data)
        _ensure_batch_number_unused(data['batch_number'], token)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception:
        return jsonify({'success': False, 'error': '批号重复检查失败，请稍后重试'}), 503
    iqc_files, iqc_err = _require_iqc(data)
    if iqc_err:
        return iqc_err
    try:
        mat_rid, mat_name = '', ''
        for m in _list_records(_MATERIAL_PROFILE, token):
            mf = m.get('fields', {})
            if _extract_text(mf.get('物料编号', '')).strip() == zb:
                mat_rid = m['record_id']
                mat_name = _mat_profile_name(mf)
                break
        if not mat_rid:
            return jsonify({'success': False, 'error': f'子件建档表里找不到 {zb}'}), 404
        rn = str(data.get('return_no') or '').strip()
        an = str(data.get('asn_no') or '').strip()
        tag = ('返修回货 ' + ' '.join(x for x in (rn, an) if x)).strip()
        _remark = str(data.get('remark', '') or '')
        if iqc_files:
            _remark = (_remark + ' ' if _remark else '') + f'[IQC {len(iqc_files)}件] ' + ' '.join(iqc_files)
        batch_remark = tag + ' · 不连采购单/不计应付'
        if data.get('batch_remark'):
            batch_remark += ' · ' + str(data.get('batch_remark'))
        receiver = str(data.get('receiver_name', '') or '').strip()
        if receiver:
            batch_remark = f'收货人: {receiver} · {batch_remark}'
        # 不建飞书仓库记录:飞书那边没有对应的采购单据,硬建只会让采购已到货/结算单跟着错。
        # 建 ERP 自有批次(Supabase 流水),实时库存/交付计划/出库选批次都能看到它。
        from inv_ledger_api import erp_batch_create
        from infrastructure.supabase_client import SupabaseManager
        shelf = str(data.get('shelf_location') or '').strip().upper()
        if shelf and not re.match(r'^[A-Z]-\d+-\d+$', shelf):
            shelf = ''
        _sbc = SupabaseManager().client
        # 同一张回货 ASN 可分批入库,每次一个新批次
        _base = an or rn or datetime.now().strftime('%Y%m%d%H%M%S')
        try:
            n_prev = len(_sbc.table('inv_movement').select('src_key')
                         .like('src_key', f'rework:{_base}#%').execute().data or [])
        except Exception:
            n_prev = 0
        key, batch_code = erp_batch_create(
            src_key=f'rework:{_base}#{n_prev + 1}', qty=qty, material_record_id=mat_rid,
            material=mat_name or str(data.get('material_name') or ''), material_code=zb, kind='返修回货',
            happened_ms=data.get('receive_date_ms'), counterparty=str(data.get('supplier') or ''),
            order_no=tag, remark=with_number(batch_remark, data['batch_number']) + ((' | ' + _remark) if _remark else ''),
            location=shelf or None)
        if shelf:
            try:
                _ex = _sbc.table('stock_location').select('id,qty') \
                    .eq('material_key', mat_rid).eq('location', shelf).execute().data or []
                if _ex:
                    _sbc.table('stock_location').update(
                        {'qty': float(_ex[0].get('qty') or 0) + qty}).eq('id', _ex[0]['id']).execute()
                else:
                    _sbc.table('stock_location').insert(
                        {'material_key': mat_rid, 'location': shelf, 'qty': qty}).execute()
            except Exception:
                import traceback; traceback.print_exc()
        return jsonify({'success': True, 'batch_record_id': key, 'batch_code': batch_code,
                        'order_no': tag, 'qty_shipped_total': qty, 'erp_batch': True,
                        'status_after': '返修回货 · ERP自有批次(不建飞书记录/不计采购到货/不计应付)',
                        'material': mat_name or data.get('material_name')})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@inbound_bp.route('/api/erp/inbound/upload-iqc', methods=['POST'])
def upload_iqc():
    """IQC资料上传(multipart 'file') → Supabase Storage(tech-docs桶 iqc/目录),返回公开URL。
    入库提交必须先传这里拿URL。"""
    fl = request.files.get('file')
    if not fl:
        return jsonify({'success': False, 'error': '缺少文件'}), 400
    try:
        import uuid as _uuid
        import mimetypes as _mt
        from infrastructure.supabase_client import SupabaseManager
        sb = SupabaseManager().client
        ext = os.path.splitext(fl.filename or '')[1][:10] or '.bin'
        path = f"iqc/{datetime.now().strftime('%Y%m')}/{_uuid.uuid4().hex[:10]}{ext}"
        mime = fl.mimetype or _mt.guess_type(fl.filename or '')[0] or 'application/octet-stream'
        sb.storage.from_('tech-docs').upload(path, fl.read(), {'content-type': mime})
        url = sb.storage.from_('tech-docs').get_public_url(path)
        return jsonify({'success': True, 'url': url, 'name': fl.filename})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _require_iqc(data):
    """所有入库强制IQC资料。返回 (iqc_files, error_response|None)。REQUIRE_IQC=0 可临时关闭。"""
    iqc_files = [str(u).strip() for u in (data.get('iqc_files') or []) if str(u).strip()]
    if os.getenv('REQUIRE_IQC', '1') != '0' and not iqc_files:
        return [], (jsonify({'success': False,
                             'error': '所有入库必须上传IQC资料(检验报告/照片),请先上传再提交'}), 400)
    return iqc_files, None


@inbound_bp.route('/api/erp/inbound/direct-capability', methods=['GET'])
def direct_inbound_capability():
    from admin_inbound import direct_capability
    return direct_capability()


@inbound_bp.route('/api/erp/inbound/direct', methods=['POST'])
@writes_tables('仓库')  # 写完把这几张表刷进副本(W2-1)
def submit_direct_inbound():
    from admin_inbound import direct_inbound
    return direct_inbound(request.get_json(silent=True) or {}, _submit_inbound_stock)


@inbound_bp.route('/api/erp/inbound/to-iqc', methods=['POST'])
def submit_receiving_iqc():
    from receiving_iqc import create_receiving_iqc
    return create_receiving_iqc(request.get_json(silent=True) or {})


@inbound_bp.route('/api/erp/inbound/submit', methods=['POST'])
@writes_tables('仓库')  # 写完把这几张表刷进副本(W2-1)
def submit_inbound():
    from receiving_iqc import receive_after_iqc
    return receive_after_iqc(request.get_json(silent=True) or {}, _submit_inbound_stock)


def _submit_inbound_stock(data=None, verified_admin=None):
    """
    Body:
    {
      "purchase_order_id": "rec...",
      "qty": 100,                   # 本次入库数量
      "unit_price": 141.25,         # 可选，不填则用采购单的
      "receive_date_ms": 1777603200000,
      "receiver_name": "张三",      # 文字，存到批次备注里
      "batch_remark": "",
      "remark": "",
      "with_qc": false,
      "qc": {                       # with_qc=true 时有
        "check_qty": 100,
        "defect_qty": 0,
        "defect_desc": "",
        "defect_types": ["外观不良"],
        "action": "让步接收"
      }
    }
    """
    data = dict(data) if data is not None else (request.get_json() or {})
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    po_id = data.get('purchase_order_id')
    qty = _pnum(data.get('qty'))
    if not po_id:
        return jsonify({'success': False, 'error': '缺少采购单'}), 400
    if qty <= 0:
        return jsonify({'success': False, 'error': '入库数量必须大于 0'}), 400
    try:
        prepare_inbound(data)
        _ensure_batch_number_unused(data['batch_number'], token)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception:
        return jsonify({'success': False, 'error': '批号重复检查失败，请稍后重试'}), 503
    # Only the server-authenticated direct route may pass this internal argument.
    from admin_inbound import DIRECT_INBOUND_OWNER
    if verified_admin == DIRECT_INBOUND_OWNER:
        iqc_files, iqc_err = [], None
    else:
        iqc_files, iqc_err = _require_iqc(data)
    if iqc_err:
        return iqc_err

    try:
        # 1. 读采购单。erp: 开头的是 ERP 自建采购单(只在 Supabase),批次走 ERP 自有批次
        _erp_po = _erp_lines = None
        if str(po_id or '').startswith('erp:'):
            from rd_purchase_api import get_erp_po, _po_fields
            _erp_po, _erp_lines = get_erp_po(po_id)
            if not _erp_po:
                return jsonify({'success': False, 'error': '采购单不存在'}), 404
            pof = _po_fields(_erp_po, _erp_lines)
        else:
            po = _get_record(_PURCHASE_TABLE, po_id, token)
            if not po:
                return jsonify({'success': False, 'error': '采购单不存在'}), 404
            pof = po.get('fields', {})
        if '[已取消' in _extract_text(pof.get('备注', '')):
            return jsonify({'success': False, 'error': '该采购单已取消,不能入库'}), 400
        order_no = _extract_text(pof.get('订单号', ''))
        # 一张采购单可能挂多个物料(数量是逗号串,见 po_qty):入库要指定这批是哪个物料
        lines = po_lines(pof)
        multi = len(lines) > 1
        qty_total = sum(q for _, q in lines)
        mat_ids = _extract_linked_ids(pof.get('采购标的', []))
        req_mat = str(data.get('material_record_id') or '').strip()
        if req_mat and req_mat not in mat_ids:
            return jsonify({'success': False, 'error': '所选物料不在这张采购单上'}), 400
        if multi and not req_mat:
            return jsonify({'success': False, 'error': '这张采购单有多个物料,请选择本次入库的是哪个物料'}), 400
        mat_rid = req_mat or (mat_ids[0] if mat_ids else '')

        # 2. 算已入库
        batches = _list_records(_WAREHOUSE_TABLE, token)
        qty_shipped_before = 0
        before_by_mat = {}          # 本单各物料已入库(看批次的「物料」link)
        dup_batch = None
        req_date = int(data.get('receive_date_ms') or 0)
        for b in batches:
            bf = b.get('fields', {})
            if _REVOKED_PREFIX in _extract_text(bf.get('批次备注', '')):
                continue
            po_ids = _extract_linked_ids(bf.get('关联采购订单', []))
            if po_id in po_ids:
                qty_shipped_before += _pnum(bf.get('入库数量', 0))
                _bm = _extract_linked_ids(bf.get('物料', []))
                if _bm:
                    before_by_mat[_bm[0]] = before_by_mat.get(_bm[0], 0) + _pnum(bf.get('入库数量', 0))
                # 同单+同量+同入库日期 → 疑似重复提交（列表按入库时间排序，
                # 回填历史日期的新记录不在最上面，用户常误以为没保存而重交）;多物料单还要是同一个物料
                if (_pnum(bf.get('入库数量', 0)) == qty and
                        int(bf.get('入库时间') or 0) == req_date and
                        (not multi or mat_rid in _bm) and
                        read_number(_extract_text(bf.get('批次备注')), _extract_text(bf.get('备注'))) == data['batch_number']):
                    dup_batch = bf

        if dup_batch is not None and not data.get('allow_duplicate'):
            return jsonify({
                'success': False, 'duplicate': True,
                'error': (f'该采购单已有一条 同数量({qty:g})+同入库日期 的入库记录'
                          f'（批次 {_extract_text(dup_batch.get("库存编码", ""))}）。'
                          '如确实要再入一条相同的，请在确认后重试。'),
            }), 409

        # 自建采购单:飞书仓库表的「关联采购订单」连不到它,批次改走 ERP 自有批次
        # (erp: 前缀,库存/出库/物料规划的读方本来就都并了 _erp_batches())
        if _erp_po:
            _line_no = int(data.get('line_no') or 1)
            if _line_no < 1 or _line_no > len(_erp_lines or []):
                return jsonify({'success': False, 'error': '采购物料行无效'}), 400
            _ln = _erp_lines[_line_no - 1]
            _zb = _ln.get('zb_code') or _ln.get('rd_code') or ''
            from inv_ledger_api import erp_batch_create
            _key, _code = erp_batch_create(
                f"erp_po:{_erp_po['id']}:{int(data.get('receive_date_ms') or 0)}:{qty:g}:{data['batch_number']}",
                qty, mat_rid or None, material=_ln.get('item_name') or '', material_code=_zb,
                kind='采购入库', happened_ms=data.get('receive_date_ms'),
                counterparty=_erp_po.get('supplier_name') or '',
                order_no=_erp_po.get('order_no') or '',
                remark=str(data.get('remark', '') or ''), location=data.get('shelf_location') or None,
                prefix='PO')
            _got_all = float(_erp_po.get('received_qty') or 0) + qty
            _ordered = sum(float(x.get('qty') or 0) for x in (_erp_lines or []))
            _sbx = __import__('rd_purchase_api')._sb()
            _sbx.table('erp_po').update({
                'received_qty': _got_all,
                'arrival_status': '全部到货' if _ordered and _got_all >= _ordered else '部分到货',
                'updated_at': datetime.now().isoformat(),
            }).eq('id', _erp_po['id']).execute()
            return jsonify({'success': True, 'batch_record_id': _key, 'batch_code': _code,
                            'order_no': _erp_po.get('order_no') or '',
                            'status_after': '全部到货' if _ordered and _got_all >= _ordered else '部分到货',
                            'qty_shipped_total': _got_all, 'erp_po': True,
                            'qc_record_id': '', 'qc_errors': [], 'pdf_warning': ''})

        # 3. 创建仓库批次
        _remark = str(data.get('remark', '') or '')
        if iqc_files:
            _remark = (_remark + ' ' if _remark else '') + f'[IQC {len(iqc_files)}件] ' + ' '.join(iqc_files)
        batch_fields = {
            '关联采购订单': [po_id],
            '入库数量':    str(int(qty) if qty == int(qty) else qty),
            '在库数量':    qty,  # 初始等于入库数量（扣除出库是自动计算）
            '批次备注':    str(data.get('batch_remark', '') or ''),
            '备注':        _remark,
        }
        if mat_rid:
            batch_fields['物料'] = [mat_rid]
        if data.get('receive_date_ms'):
            batch_fields['入库时间'] = int(data['receive_date_ms'])

        # 收货人是 User 字段，没拿到 user_id 的话写到批次备注里
        receiver = str(data.get('receiver_name', '') or '').strip()
        if receiver:
            existing_remark = batch_fields.get('批次备注', '')
            note = f'收货人: {receiver}'
            batch_fields['批次备注'] = f'{note} · {existing_remark}'.strip(' ·')

        create_resp = _create_record(_WAREHOUSE_TABLE, batch_fields, token)
        if create_resp.get('code') != 0:
            return jsonify({'success': False, 'error': f"仓库批次创建失败: {create_resp.get('msg')}"}), 500
        batch_rid = create_resp['data']['record']['record_id']

        # 货架编码(库位):入库时即分配,累加进 stock_location(与实时库存同一张表)
        shelf = str(data.get('shelf_location') or '').strip().upper()
        if shelf and re.match(r'^[A-Z]-\d+-\d+$', shelf):
            try:
                from infrastructure.supabase_client import SupabaseManager
                _sbc = SupabaseManager().client
                _mkey = mat_rid or ''   # 与实时库存同键(物料record_id)
                if _mkey:
                    _ex = _sbc.table('stock_location').select('id,qty')                         .eq('material_key', _mkey).eq('location', shelf).execute().data or []
                    if _ex:
                        _sbc.table('stock_location').update(
                            {'qty': float(_ex[0].get('qty') or 0) + qty}).eq('id', _ex[0]['id']).execute()
                    else:
                        _sbc.table('stock_location').insert(
                            {'material_key': _mkey, 'location': shelf, 'qty': qty}).execute()
            except Exception:
                import traceback; traceback.print_exc()
        # 双写:进销存流水影子账(失败不影响主流程,sync会兜底补齐)
        try:
            from inv_ledger_api import ledger_inbound
            ledger_inbound(batch_rid, qty,
                           happened_ms=data.get('receive_date_ms'),
                           material_record_id=mat_rid,
                           unit_price=_pnum(data.get('unit_price')) or None,
                           remark=_remark)
        except Exception:
            import traceback; traceback.print_exc()
        batch_code = _extract_text(create_resp['data']['record']['fields'].get('库存编码', ''))
        # AutoNumber 字段在创建响应中可能为空，需要重新读一次
        if not batch_code:
            import time as _t
            _t.sleep(0.3)  # 给飞书一点时间生成编码
            fresh = _get_record(_WAREHOUSE_TABLE, batch_rid, token)
            if fresh:
                batch_code = _extract_text(fresh.get('fields', {}).get('库存编码', ''))

        # 4. 更新采购单「是否到货」+ 把累计到货量写进备注
        #    采购表没有「实际到货数量」字段(建字段被权限拒)，写备注让飞书里也能看到，
        #    物料规划的在途量则始终按真实入库流水算，不依赖这里。
        total_shipped = qty_shipped_before + qty
        if lines:
            # 多物料单每个物料都到齐才算全部到货;单物料等同 总入库 >= 下单量
            _got = dict(before_by_mat)
            _got[mat_rid] = _got.get(mat_rid, 0) + qty
            _alloc = allocate_received(lines, total_shipped, _got)
            new_status = '全部到货' if all(g >= q for _, q, g in _alloc) else '部分到货'
            _mine = [(q, g) for m, q, g in _alloc if m == mat_rid] if multi else [(qty_total, total_shipped)]
        else:
            new_status = '全部到货' if total_shipped >= qty_total else '部分到货'
            _mine = [(qty_total, total_shipped)]
        # 入库单/回显按本物料算:多物料单的「采购总数/累计已到」是这个物料的
        slip_total = sum(q for q, _ in _mine)
        slip_after = sum(g for _, g in _mine)
        slip_before = max(slip_after - qty, 0)
        _po_fields = {'是否到货': new_status}
        try:
            _old_rm = _extract_text(pof.get('备注', ''))
            _base = re.sub(r'\[已到货[^\]]*\]\s*', '', _old_rm).strip()
            _mark = f'[已到货 {total_shipped:g}/{qty_total:g}]'
            _po_fields['备注'] = (_mark + (' ' + _base if _base else '')).strip()
        except Exception:
            pass
        _update_record(_PURCHASE_TABLE, po_id, _po_fields, token)

        # 5. 如果有 QC，创建来料检验记录
        qc_errors = []
        qc_record_id = ''
        if data.get('with_qc'):
            qc = data.get('qc') or {}
            qc_fields = {
                '检验单号':   f'QC-{batch_code or datetime.now().strftime("%Y%m%d%H%M%S")}',
                '收货日期':   int(data.get('receive_date_ms') or int(datetime.now().timestamp() * 1000)),
                '供应商':     _extract_text(pof.get('供应商', '')),
                '批次/型号':  batch_code,
                '收货数量':   qty,
                '检验数量':   _pnum(qc.get('check_qty', qty)),
                '不良数量':   _pnum(qc.get('defect_qty', 0)),
                '不良描述':   str(qc.get('defect_desc', '') or ''),
                '关联入库记录': [batch_rid],
            }
            # 物料名
            if mat_rid:
                mat_rec = _get_record(_MATERIAL_PROFILE, mat_rid, token)
                if mat_rec:
                    qc_fields['物料名称'] = _mat_profile_name(mat_rec.get('fields', {}))
            # 不良类型（多选）
            defect_types = qc.get('defect_types') or []
            if defect_types:
                qc_fields['不良类型'] = defect_types
            # 处理方式
            if qc.get('action'):
                qc_fields['处理方式'] = qc['action']
            qc_fields['跟进状态'] = '待处理'
            qc_resp = _create_record(_QC_TABLE, qc_fields, token)
            if qc_resp.get('code') == 0:
                qc_record_id = qc_resp['data']['record']['record_id']
            else:
                qc_errors.append(qc_resp.get('msg'))

        # 6. 生成入库单 PDF
        pdf_warning = ''
        try:
            # 主体印章
            purchaser = _extract_text(pof.get('采购主体', ''))
            seal_path = _pick_seal(purchaser)
            seal_url = _seal_data_url(seal_path)

            # 供应商名 + 联系人 / 电话
            sup_rec = None
            sup_ids = _extract_linked_ids(pof.get('供应商', []))
            if sup_ids:
                sup_rec = _get_record(_SUPPLIER_TABLE, sup_ids[0], token)
            sup_name = _extract_text(pof.get('供应商', ''))
            sup_contact = ''
            sup_phone = ''
            if sup_rec:
                sf = sup_rec.get('fields', {})
                sup_name = (_extract_text(sf.get('供应商厂家', '')) or
                            _extract_text(sf.get('供应商厂家名称', '')) or sup_name)
                sup_contact = _extract_text(sf.get('联系人', ''))
                sup_phone = _extract_text(sf.get('电话', ''))

            # 物料名/型号
            mat_name = ''
            mat_no = ''
            spec = _extract_text(pof.get('型号规格', ''))
            _li = next((i for i, (m, _) in enumerate(lines) if m == mat_rid), 0)
            if multi:
                spec = split_text(pof.get('型号规格'), len(lines))[_li]
            if mat_rid:
                mat_rec = _get_record(_MATERIAL_PROFILE, mat_rid, token)
                if mat_rec:
                    mf = mat_rec.get('fields', {})
                    mat_name = _mat_profile_name(mf)
                    mat_no = _extract_text(mf.get('物料编号', ''))

            # 日期
            if data.get('receive_date_ms'):
                rd = datetime.fromtimestamp(int(data['receive_date_ms']) / 1000)
            else:
                rd = datetime.now()

            _po_price = split_text(pof.get('单价'), len(lines))[_li] if multi else _extract_text(pof.get('单价', 0))
            unit_price = _pnum(data.get('unit_price') or _po_price)

            ctx = {
                'batch_code':       batch_code,
                'order_no':         order_no,
                'receive_date':     rd.strftime('%Y-%m-%d'),
                'purchaser':        purchaser,
                'seal_url':         seal_url,
                'supplier': {
                    'name':         sup_name,
                    'contact':      sup_contact,
                    'phone':        sup_phone,
                },
                'material': {
                    'name':         mat_name,
                    'no':           mat_no,
                    'spec':         spec,
                },
                'qty':              qty,
                'qty_total':        slip_total,
                'qty_shipped_before': slip_before,
                'qty_shipped_total': slip_after,
                'unit':             _extract_text(pof.get('单位', '')),
                'unit_price':       unit_price,
                'amount':           round(qty * unit_price, 2),
                'currency':         _extract_text(pof.get('交易币种', 'CNY')),
                'batch_remark':     str(data.get('batch_remark', '') or ''),
                'remark':           str(data.get('remark', '') or ''),
                'receiver':         receiver,
                'status_after':     new_status,
                'with_qc':          bool(data.get('with_qc')),
                'qc':               data.get('qc') or {},
            }
            pdf_bytes = _render_pdf('inbound_slip.html', ctx)
            file_name = f'入库单_{batch_code}_{order_no}.pdf'
            file_token = _upload_pdf(pdf_bytes, file_name, token)
            # 回写 入库单PDF
            _update_record(_WAREHOUSE_TABLE, batch_rid, {
                '入库单PDF': [{'file_token': file_token}]
            }, token)
        except Exception as pe:
            import traceback; traceback.print_exc()
            pdf_warning = f'PDF 生成失败: {str(pe)}'

        try:
            from po_sync import kick
            kick('inbound')   # 入库改变到货状态/入库量,镜像即时刷新
        except Exception:
            pass
        return jsonify({
            'success': True,
            'batch_record_id': batch_rid,
            'batch_code':      batch_code,
            'order_no':        order_no,
            'status_after':    new_status,
            'qty_shipped_total': slip_after,
            'material_record_id': mat_rid,
            'qc_record_id':    qc_record_id,
            'qc_errors':       qc_errors,
            'pdf_warning':     pdf_warning,
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 入库记录列表 ============

@inbound_bp.route('/api/erp/inbound/list', methods=['GET'])
def list_inbound():
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        materials = _list_records(_MATERIAL_PROFILE, token)
        material_map = {m['record_id']: m.get('fields', {}) for m in materials}
        suppliers = _list_records(_SUPPLIER_TABLE, token)
        supplier_map = {s['record_id']: s.get('fields', {}) for s in suppliers}
        purchases = _list_records(_PURCHASE_TABLE, token)
        purchase_map = {p['record_id']: p.get('fields', {}) for p in purchases}

        # 采购单 → 物料名 解析器；订单号索引（供早期无 link 的合并批次兜底）
        def _po_material_name(pf):
            po_mat_ids = _extract_linked_ids(pf.get('采购标的', []))
            if po_mat_ids:
                nm = _mat_profile_name(material_map.get(po_mat_ids[0], {}))
                if nm:
                    return nm
            return _extract_text(pf.get('采购标的', '')) or _extract_text(pf.get('型号规格', ''))
        po_by_no = {}
        for _pf in purchase_map.values():
            _ono = _extract_text(_pf.get('订单号', '')).strip()
            if _ono:
                po_by_no[_ono] = _pf

        # QC 记录按入库批次聚合
        qc_records = _list_records(_QC_TABLE, token)
        qc_by_batch = {}
        for qc in qc_records:
            qf = qc.get('fields', {})
            batch_ids = _extract_linked_ids(qf.get('关联入库记录', []))
            for bid in batch_ids:
                qc_by_batch.setdefault(bid, []).append({
                    'qc_no':     _extract_text(qf.get('检验单号', '')),
                    'check_qty': _pnum(qf.get('检验数量', 0)),
                    'defect_qty': _pnum(qf.get('不良数量', 0)),
                    'action':    _extract_text(qf.get('处理方式', '')),
                    'status':    _extract_text(qf.get('跟进状态', '')),
                })

        # ERP 自有批次(自建采购单入库、返修回货入库)并进来:飞书仓库表里没有它们,
        # 不并进来的话入库记录页看不到,撤销按钮也就无从点起
        batches = _list_records(_WAREHOUSE_TABLE, token) + _erp_batches()
        out = []
        for b in batches:
            f = b.get('fields', {})
            batch_remark = _extract_text(f.get('批次备注', ''))
            is_revoked = _REVOKED_PREFIX in batch_remark

            po_ids = _extract_linked_ids(f.get('关联采购订单', []))
            po_id = po_ids[0] if po_ids else ''
            po_fields = purchase_map.get(po_id, {})
            order_no = _extract_text(po_fields.get('订单号', '')) or _extract_text(f.get('采购订单', ''))

            mat_ids = _extract_linked_ids(f.get('物料', []))
            mat_rid = mat_ids[0] if mat_ids else ''
            mat_name = (_mat_profile_name(material_map.get(mat_rid, {})) or _extract_text(f.get('物料', ''))) if mat_rid else _extract_text(f.get('物料', ''))
            # 回退1：批次未连「物料」时，用关联采购单的「采购标的」补全物料名
            if not mat_name and po_fields:
                mat_name = _po_material_name(po_fields)
            # 回退2：早期无 link、多张单号拼在文本里 → 正则拆出 -PO 单号逐个查，去重拼接
            if not mat_name and order_no:
                names = []
                for tok in re.findall(r'\d+-[PR]O', order_no):
                    pf2 = po_by_no.get(tok)
                    if pf2:
                        nm = _po_material_name(pf2)
                        if nm and nm not in names:
                            names.append(nm)
                if names:
                    mat_name = ' / '.join(names)

            # 供应商 - 从采购单拿;ERP 自有批次没有采购单 link,用批次自带的文本
            sup_name = _extract_text(f.get('供应商', '')) if f.get('_erp_batch') else ''
            if not sup_name and po_fields:
                sup_ids = _extract_linked_ids(po_fields.get('供应商', []))
                if sup_ids:
                    sup_name = (_extract_text(supplier_map.get(sup_ids[0], {}).get('供应商厂家', '')) or
                                _extract_text(supplier_map.get(sup_ids[0], {}).get('供应商厂家名称', '')))

            pdf_token = ''
            pdf_att = f.get('入库单PDF', [])
            if isinstance(pdf_att, list) and pdf_att:
                pdf_token = pdf_att[0].get('file_token', '')

            out.append({
                'batch_record_id': b['record_id'],
                'batch_code':      _extract_text(f.get('库存编码', '')),
                'batch_number': receipt_number(_extract_text(f.get('库存编码')), _extract_text(f.get('批次备注')), _extract_text(f.get('备注'))),
                'order_no':        order_no,
                'purchase_order_id': po_id,
                'material':        mat_name,
                'supplier':        sup_name,
                'receive_date_ms': f.get('入库时间'),
                'qty_in':          _pnum(f.get('入库数量', 0)),
                'qty_out':         _pnum(f.get('出库数量', 0)),
                'qty_stock':       _pnum(f.get('在库数量', 0)),
                'batch_remark':    batch_remark,
                'remark':          _extract_text(f.get('备注', '')),
                'is_revoked':      is_revoked,
                'pdf_file_token':  pdf_token,
                'qc_list':         qc_by_batch.get(b['record_id'], []),
            })
        # 按创建顺序（批次号尾部流水号）倒序，而不是按入库时间：
        # 入库时间常被回填成历史日期，按它排的话新建的记录会沉到列表中部，
        # 用户看不到就会以为提交失败、再交一遍造成重复。
        def _seq(x):
            m = re.search(r'-(\d+)$', x['batch_code'] or '')
            return int(m.group(1)) if m else -1
        out.sort(key=lambda x: (_seq(x), x['receive_date_ms'] or 0), reverse=True)
        return jsonify({'success': True, 'batches': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 实时库存（按物料汇总在库，下钻批次→出库）============

@inbound_bp.route('/api/erp/inventory/current', methods=['GET'])
def current_inventory():
    """实时库存：数据源=仓库表(在库数量,出入库实时维护)，排除已撤销批次。
    按物料/子件汇总在库数量；每个物料下钻到入库批次(入库/在库量)；每个批次再连到其出库明细。
    material_code精确筛选ZB料号；keyword匹配物料、料号和供应商。任一主账来源失败时不返回部分合计。"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        def source(table):
            return _list_records(table, token, require_complete=True)
        materials = source(_MATERIAL_PROFILE)
        material_map = {m['record_id']: m.get('fields', {}) for m in materials}
        suppliers = source(_SUPPLIER_TABLE)
        supplier_map = {s['record_id']: s.get('fields', {}) for s in suppliers}
        purchases = source(_PURCHASE_TABLE)
        purchase_map = {p['record_id']: p.get('fields', {}) for p in purchases}

        # 采购单 → 物料名 解析器 + 订单号索引（与入库列表同款兜底）
        def _po_material_name(pf):
            po_mat_ids = _extract_linked_ids(pf.get('采购标的', []))
            if po_mat_ids:
                nm = _mat_profile_name(material_map.get(po_mat_ids[0], {}))
                if nm:
                    return nm
            return _extract_text(pf.get('采购标的', '')) or _extract_text(pf.get('型号规格', ''))
        po_by_no = {}
        for _pf in purchase_map.values():
            _ono = _extract_text(_pf.get('订单号', '')).strip()
            if _ono:
                po_by_no[_ono] = _pf

        # 出库明细按仓库批次聚合（排除已撤销出库单/明细）
        out_master_by_no = {}
        for m in source(_OUTBOUND_MASTER):
            mf = m.get('fields', {})
            no = _extract_text(mf.get('出库单号', ''))
            if no:
                out_master_by_no[no] = mf
        out_by_batch = {}
        for d in source(_OUTBOUND_DETAIL):
            df = d.get('fields', {})
            if _REVOKED_PREFIX in _extract_text(df.get('备注', '')):
                continue
            bids = _extract_linked_ids(df.get('关联仓库批次', []))
            if not bids:
                continue
            no = _extract_text(df.get('关联出库单号', '')) or _extract_text(df.get('出库编号', ''))
            mf = out_master_by_no.get(no, {})
            if _REVOKED_PREFIX in _extract_text(mf.get('备注', '')):
                continue
            info = {
                'out_no':      no,
                'out_date_ms': mf.get('出库日期') or df.get('出库日期'),
                'qty':         _pnum(df.get('出库数量', 0)),
                'purpose':     _extract_text(df.get('用途分类', '')) or _extract_text(mf.get('用途分类', '')),
                'party':       _extract_text(mf.get('客户', '')) or _extract_text(mf.get('供应商', '')),
            }
            for bid in bids:
                out_by_batch.setdefault(bid, []).append(info)

        # 仓库批次 → 按物料聚合
        mat_groups = {}
        for b in source(_WAREHOUSE_TABLE) + _erp_batches(require_complete=True):
            f = b.get('fields', {})
            if _REVOKED_PREFIX in _extract_text(f.get('批次备注', '')):
                continue

            po_ids = _extract_linked_ids(f.get('关联采购订单', []))
            po_id = po_ids[0] if po_ids else ''
            po_fields = purchase_map.get(po_id, {})
            order_no = _extract_text(po_fields.get('订单号', '')) or _extract_text(f.get('采购订单', ''))

            mat_ids = _extract_linked_ids(f.get('物料', []))
            mat_rid = mat_ids[0] if mat_ids else ''
            mat_name = (_mat_profile_name(material_map.get(mat_rid, {})) or _extract_text(f.get('物料', ''))) if mat_rid else _extract_text(f.get('物料', ''))
            if not mat_name and po_fields:
                mat_name = _po_material_name(po_fields)
            if not mat_name and order_no:
                names = []
                for tok in re.findall(r'\d+-[PR]O', order_no):
                    pf2 = po_by_no.get(tok)
                    if pf2:
                        nm = _po_material_name(pf2)
                        if nm and nm not in names:
                            names.append(nm)
                if names:
                    mat_name = ' / '.join(names)

            material_code = _extract_text(material_map.get(mat_rid, {}).get('物料编号', '')) or _extract_text(f.get('物料编号', ''))

            sup_name = ''
            if po_fields:
                sup_ids = _extract_linked_ids(po_fields.get('供应商', []))
                if sup_ids:
                    sup_name = (_extract_text(supplier_map.get(sup_ids[0], {}).get('供应商厂家', '')) or
                                _extract_text(supplier_map.get(sup_ids[0], {}).get('供应商厂家名称', '')))

            if not sup_name:
                sup_name = _extract_text(f.get('供应商', ''))     # ERP 自有批次没有采购单,供应商记在批次上

            qty_in = _pnum(f.get('入库数量', 0))
            qty_out = _pnum(f.get('出库数量', 0))
            qty_stock = _pnum(f.get('在库数量', 0))

            # 批次的性质继承自它那张采购单：研发样品进的料不算量产可用量。
            # 采购单缺失/采购目的为空的按量产算（早期单，此前一直计在可用量里）。
            po_purpose = _extract_text(po_fields.get('采购目的', ''))
            is_rnd = (po_purpose == _RND_PURPOSE)

            batch_info = {
                'batch_record_id': b['record_id'],
                'batch_code':      _extract_text(f.get('库存编码', '')),
                'batch_number': receipt_number(_extract_text(f.get('库存编码')), _extract_text(f.get('批次备注')), _extract_text(f.get('备注'))),
                'order_no':        order_no,
                'supplier':        sup_name,
                'receive_date_ms': f.get('入库时间'),
                'qty_in':          qty_in,
                'qty_out':         qty_out,
                'qty_stock':       qty_stock,
                'purpose':         po_purpose,
                'is_rnd':          is_rnd,
                'outbounds':       out_by_batch.get(b['record_id'], []),
            }

            key = mat_rid or mat_name or b['record_id']
            g = mat_groups.get(key)
            if not g:
                g = {'material': mat_name or '(未命名物料)', 'material_record_id': mat_rid,
                     'material_code': material_code,
                     'total_in': 0.0, 'total_out': 0.0, 'total_stock': 0.0,
                     'stock_prod': 0.0, 'stock_rnd': 0.0, 'scrap_out': 0.0, 'batches': []}
                mat_groups[key] = g
            if mat_name and (not g['material'] or g['material'] == '(未命名物料)'):
                g['material'] = mat_name
            g['total_in'] += qty_in
            g['total_out'] += qty_out
            g['total_stock'] += qty_stock
            if is_rnd:
                g['stock_rnd'] += qty_stock
            else:
                g['stock_prod'] += qty_stock
            # 报废出库单独归集,作为损耗率底数
            g['scrap_out'] += sum(o['qty'] for o in batch_info['outbounds']
                                  if o.get('purpose') == '报废')
            g['batches'].append(batch_info)

        groups = list(mat_groups.values())
        for g in groups:
            g['batch_count'] = len(g['batches'])
            g['total_in'] = round(g['total_in'], 3)
            g['total_out'] = round(g['total_out'], 3)
            g['total_stock'] = round(g['total_stock'], 3)
            g['stock_prod'] = round(g['stock_prod'], 3)
            g['stock_rnd'] = round(g['stock_rnd'], 3)
            g['scrap_out'] = round(g['scrap_out'], 3)
            g['batches'].sort(key=lambda x: (x['receive_date_ms'] or 0), reverse=True)
        # 有库存的排前，其次按在库量降序
        groups.sort(key=lambda x: (x['total_stock'] <= 0, -x['total_stock'], x['material']))

        # 库位分配(Supabase stock_location):一个物料的在库量可拆到多个库位(A-1-1=区-层-位)
        locations_complete = True
        try:
            from infrastructure.supabase_client import SupabaseManager
            _sb = SupabaseManager().client
            loc_map = {}
            for r in _sb.table('stock_location').select('*').execute().data or []:
                loc_map.setdefault(r['material_key'], []).append(
                    {'location': r['location'], 'qty': float(r.get('qty') or 0)})
            for g in groups:
                k = g.get('material_record_id') or g.get('material')
                g['locations'] = sorted(loc_map.get(k, []), key=lambda x: x['location'])
        except Exception:
            locations_complete = False
            for g in groups:
                g.setdefault('locations', [])

        code = (request.args.get('material_code') or '').strip().upper()
        keyword = (request.args.get('keyword') or '').strip()
        if code:
            groups = [g for g in groups if g['material_code'].upper() == code]
        if keyword:
            terms = keyword.casefold().split()
            groups = [g for g in groups if all(term in
                (' '.join([g['material'], g['material_code']] +
                          [b.get('supplier', '') for b in g['batches']])).casefold() for term in terms)]
        summary = {
            'material_count':          len(groups),
            'in_stock_material_count': sum(1 for g in groups if g['total_stock'] > 0),
            'batch_count':             sum(g['batch_count'] for g in groups),
            'total_stock':             round(sum(g['total_stock'] for g in groups), 3),
            'stock_prod':              round(sum(g['stock_prod'] for g in groups), 3),
            'stock_rnd':               round(sum(g['stock_rnd'] for g in groups), 3),
            'scrap_out':               round(sum(g['scrap_out'] for g in groups), 3),
        }
        return jsonify({'success': True, 'complete': True, 'materials': groups, 'summary': summary,
                        'source': 'current_inventory', 'queried_at': datetime.now().astimezone().isoformat(),
                        'filters': {'material_code': code, 'keyword': keyword},
                        'locations_complete': locations_complete,
                        'note': '仓库账面在库，合并飞书和ERP自有批次；在途、欠料和成品可做量不计入。'})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@inbound_bp.route('/api/erp/inventory/location/set', methods=['POST'])
def set_stock_location():
    """设置某物料的库位分配(整体替换)。
    Body: {material_key, allocations: [{location: 'A-1-1', qty: 2000}, ...]}
    库位格式 区-层-位,如 A-1-1;qty<=0 的行忽略。"""
    data = request.get_json() or {}
    key = str(data.get('material_key') or '').strip()
    allocs = data.get('allocations') or []
    if not key:
        return jsonify({'success': False, 'error': '缺少 material_key'}), 400
    cleaned = []
    for a in allocs:
        loc = str(a.get('location') or '').strip().upper()
        qty = _pnum(a.get('qty'))
        if not loc or qty <= 0:
            continue
        if not re.match(r'^[A-Z]-\d+-\d+$', loc):
            return jsonify({'success': False,
                            'error': f'库位「{loc}」格式不对,应为 区-层-位,如 A-1-1'}), 400
        cleaned.append({'material_key': key, 'location': loc, 'qty': qty})
    # 同库位合并
    merged = {}
    for c in cleaned:
        merged[c['location']] = merged.get(c['location'], 0) + c['qty']
    try:
        from infrastructure.supabase_client import SupabaseManager
        sb = SupabaseManager().client
        sb.table('stock_location').delete().eq('material_key', key).execute()
        rows = [{'material_key': key, 'location': l, 'qty': q} for l, q in merged.items()]
        if rows:
            sb.table('stock_location').insert(rows).execute()
        return jsonify({'success': True, 'locations':
                        sorted(({'location': l, 'qty': q} for l, q in merged.items()),
                               key=lambda x: x['location'])})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 撤销入库 ============

@inbound_bp.route('/api/erp/inbound/revoke', methods=['POST'])
@writes_tables('仓库')  # 写完把这几张表刷进副本(W2-1)
def revoke_inbound():
    data = request.get_json() or {}
    batch_rid = data.get('batch_record_id')
    if not batch_rid:
        return jsonify({'success': False, 'error': '缺少 batch_record_id'}), 400
    # ERP 自有批次(自建采购单入库、返修回货入库):飞书没有这条记录,走 Supabase 冲销
    if str(batch_rid or '').startswith('erp:'):
        try:
            from inv_ledger_api import erp_batch_revoke
            ok, err, info = erp_batch_revoke(batch_rid, remark=str(data.get('reason') or ''))
            if not ok:
                return jsonify({'success': False, 'error': err}), 409
            # 自建采购单:到货量减回去,到货状态重算
            _no = info.get('order_no') or ''
            if _no:
                try:
                    from rd_purchase_api import _sb as _rd_sb, get_erp_po
                    _po, _lines = get_erp_po('erp:' + _no)
                    if _po:
                        _left = max(float(_po.get('received_qty') or 0) - float(info.get('qty') or 0), 0)
                        _ordered = sum(float(x.get('qty') or 0) for x in (_lines or []))
                        _rd_sb().table('erp_po').update({
                            'received_qty': _left,
                            'arrival_status': ('未到货' if _left <= 0 else
                                               ('全部到货' if _ordered and _left >= _ordered else '部分到货')),
                            'updated_at': datetime.now().isoformat(),
                        }).eq('id', _po['id']).execute()
                except Exception:
                    import traceback; traceback.print_exc()
            return jsonify({'success': True, 'batch_code': info.get('batch_code') or batch_rid,
                            'erp_batch': True, 'qty_revoked': info.get('qty')})
        except Exception as e:
            import traceback; traceback.print_exc()
            return jsonify({'success': False, 'error': str(e)}), 500

    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        b = _get_record(_WAREHOUSE_TABLE, batch_rid, token)
        if not b:
            return jsonify({'success': False, 'error': '批次不存在'}), 404
        bf = b.get('fields', {})
        old_remark = _extract_text(bf.get('批次备注', ''))
        if _REVOKED_PREFIX in old_remark:
            return jsonify({'success': False, 'error': '该入库记录已撤销'}), 400

        ts = datetime.now().strftime('%Y-%m-%d %H:%M')
        new_remark = f'{_REVOKED_PREFIX} 撤销于 {ts} · {old_remark}'.strip(' ·')
        batch_code = _extract_text(bf.get('库存编码', ''))

        # 0. 拦截：本批次是否已被未撤销的出库引用？若有，要求先撤销那些出库单
        _OUTBOUND_DETAIL = site_config.get('OUTBOUND_DETAIL_ID')
        try:
            ob_details = _list_records(_OUTBOUND_DETAIL, token)
        except Exception:
            ob_details = []
        blocking_orders = []
        for dr in ob_details:
            df = dr.get('fields', {})
            d_remark = _extract_text(df.get('备注', ''))
            if _REVOKED_PREFIX in d_remark:
                continue  # 该出库已撤销，不阻塞
            linked = _extract_linked_ids(df.get('关联仓库批次', []))
            if batch_rid in linked:
                no = (_extract_text(df.get('关联出库单号', ''))
                      or _extract_text(df.get('出库编号', '')))
                if no and no not in blocking_orders:
                    blocking_orders.append(no)
        if blocking_orders:
            return jsonify({
                'success': False,
                'error': f'该入库批次已被未撤销的出库单引用，请先撤销以下出库单后再撤销入库：{", ".join(blocking_orders)}',
                'blocking_outbound_orders': blocking_orders,
            }), 409

        # 1. 软删除批次：备注打 [已撤销] 标记 + 在库数量置 0（彻底从库存中剔除）
        _update_record(
            _WAREHOUSE_TABLE,
            batch_rid,
            {'批次备注': new_remark, '在库数量': 0},
            token,
        )
        # 双写:流水影子账同步冲销
        try:
            from inv_ledger_api import ledger_revoke_inbound
            ledger_revoke_inbound(batch_rid)
        except Exception:
            import traceback; traceback.print_exc()

        # 2. 相关 QC 也标记撤销
        qc_records = _list_records(_QC_TABLE, token)
        for qc in qc_records:
            qf = qc.get('fields', {})
            batch_ids = _extract_linked_ids(qf.get('关联入库记录', []))
            if batch_rid in batch_ids:
                qc_desc = _extract_text(qf.get('不良描述', ''))
                if _REVOKED_PREFIX not in qc_desc:
                    new_desc = f'{_REVOKED_PREFIX} 撤销于 {ts} · {qc_desc}'.strip(' ·')
                    _update_record(_QC_TABLE, qc['record_id'], {'不良描述': new_desc}, token)

        # 3. 回退采购单到货状态
        po_ids = _extract_linked_ids(bf.get('关联采购订单', []))
        if po_ids:
            po_id = po_ids[0]
            po = _get_record(_PURCHASE_TABLE, po_id, token)
            if po:
                pof = po.get('fields', {})
                lines = po_lines(pof)
                qty_total = sum(q for _, q in lines)
                # 重新算所有未撤销的批次总入库量(多物料单另按物料归集)
                batches = _list_records(_WAREHOUSE_TABLE, token)
                sum_in = 0
                by_mat = {}
                for bb in batches:
                    bbf = bb.get('fields', {})
                    if _REVOKED_PREFIX in _extract_text(bbf.get('批次备注', '')):
                        continue
                    p_ids = _extract_linked_ids(bbf.get('关联采购订单', []))
                    if po_id in p_ids:
                        _q = _pnum(bbf.get('入库数量', 0))
                        sum_in += _q
                        _bm = _extract_linked_ids(bbf.get('物料', []))
                        if _bm:
                            by_mat[_bm[0]] = by_mat.get(_bm[0], 0) + _q
                _alloc = allocate_received(lines, sum_in, by_mat) if lines else []
                _done = all(g >= q for _, q, g in _alloc) if _alloc else (qty_total > 0 and sum_in >= qty_total)
                if sum_in > 0 and _done:
                    new_status = '全部到货'
                elif sum_in > 0:
                    new_status = '部分到货'
                else:
                    new_status = '未到货'
                _po_fields = {'是否到货': new_status}
                try:   # 撤销后累计到货量变了，备注同步回退
                    _old_rm = _extract_text(pof.get('备注', ''))
                    _base = re.sub(r'\[已到货[^\]]*\]\s*', '', _old_rm).strip()
                    _mark = f'[已到货 {sum_in:g}/{qty_total:g}]' if sum_in > 0 else ''
                    _po_fields['备注'] = ((_mark + ' ' + _base).strip() if _mark else _base)
                except Exception:
                    pass
                _update_record(_PURCHASE_TABLE, po_id, _po_fields, token)

        try:
            from po_sync import kick
            kick('inbound-revoke')
        except Exception:
            pass
        return jsonify({
            'success': True,
            'batch_code': batch_code,
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ PDF 下载 ============

@inbound_bp.route('/api/erp/inbound/download-pdf', methods=['GET'])
def download_inbound_pdf():
    file_token = request.args.get('file_token')
    if not file_token:
        return jsonify({'success': False, 'error': '缺少 file_token'}), 400
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        extra = json.dumps({'bitablePerm': {'tableId': _WAREHOUSE_TABLE, 'rev': 0}})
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
                        download_name=f'inbound_{file_token}.pdf',
                    )
        return jsonify({'success': False, 'error': '下载失败', 'tmp': d}), 500
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 返工返回入库 ============
#
# 场景：货物已经从仓库出库给代工厂（OUT-XXX），代工厂检出不合格部分（N 个），
# 这 N 个直接从代工厂寄给供应商返工，不经手仓库。但财务/责任上需要记录：
#   1. 这 N 个"逻辑上"从代工厂回到了我们手里（创建一条新的 仓库批次 X2）
#   2. 然后再走正常出库流程发给返工供应商（X2 在库 -= N 扣回 0）
#
# 这个接口只负责第 1 步：创建一条无 PO（或继承原 PO）的新仓库批次 X2，
# `入库数量 = N，在库数量 = N`，并在 批次备注 里记录上溯链。
#
# 约束：单个出库 detail 的 累计返工返回数量 ≤ 该 detail 的出库数量

_REWORK_PREFIX = '[返工返回]'

# 出库相关表（与 outbound_api.py 保持一致）
_OUTBOUND_MASTER_ID = site_config.get('OUTBOUND_MASTER_ID')
_OUTBOUND_DETAIL_ID = site_config.get('OUTBOUND_DETAIL_ID')


def _list_rework_returns_for_detail(batches, detail_rid):
    """从 仓库批次 中找出指向某个出库 detail 的所有 返工返回 批次，返回 (累计数量, 批次列表)"""
    total = 0.0
    rows = []
    marker = f'detail:{detail_rid}'
    for b in batches:
        bf = b.get('fields', {})
        remark = _extract_text(bf.get('批次备注', ''))
        if _REWORK_PREFIX not in remark:
            continue
        if marker not in remark:
            continue
        # 已撤销的不计入
        if _REVOKED_PREFIX in remark:
            continue
        try:
            qty = _pnum(bf.get('入库数量', 0))
        except Exception:
            qty = 0
        total += qty
        rows.append({
            'batch_record_id': b['record_id'],
            'batch_code': _extract_text(bf.get('库存编码', '')),
            'qty': qty,
            'remark': remark,
        })
    return total, rows


@inbound_bp.route('/api/erp/inbound/rework-return-candidates', methods=['GET'])
def list_rework_return_candidates():
    """
    返回所有"可发起返工返回"的出库明细：
      - 出库主单 用途=返工 或 任意（前端可筛选）
      - 主单未撤销
      - detail 未撤销
      - detail 关联了仓库批次
      - 已返回数量 < 出库数量（仍有返回额度）
    """
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        # 主单 / 明细 / 仓库批次 / 子件建档
        masters = _list_records(_OUTBOUND_MASTER_ID, token)
        details = _list_records(_OUTBOUND_DETAIL_ID, token)
        batches = _list_records(_WAREHOUSE_TABLE, token)
        materials = _list_records(_MATERIAL_PROFILE, token)
        material_map = {m['record_id']: m.get('fields', {}) for m in materials}

        # 主单索引：出库单号 -> {fields, ...}
        master_by_no = {}
        master_by_id = {}
        for r in masters:
            f = r.get('fields', {})
            no = _extract_text(f.get('出库单号', ''))
            if no:
                master_by_no[no] = {'record_id': r['record_id'], 'fields': f}
            master_by_id[r['record_id']] = {'fields': f, 'no': no}

        # 仓库批次索引：record_id -> fields
        batch_map = {}
        for b in batches:
            batch_map[b['record_id']] = b.get('fields', {})

        out = []
        for dr in details:
            df = dr.get('fields', {})
            d_remark = _extract_text(df.get('备注', ''))
            if _REVOKED_PREFIX in d_remark:
                continue

            order_no = (_extract_text(df.get('关联出库单号', ''))
                        or _extract_text(df.get('出库编号', '')))
            if not order_no:
                continue

            # 主单可能找不到（历史孤儿明细：旧出库记录没有同步建主单）
            # 此时退化使用 detail 自身字段，仍然允许做返工返回
            master_info = master_by_no.get(order_no)
            master_rid = ''
            party_name = ''
            purpose = _extract_text(df.get('用途分类', ''))
            date_ms = df.get('出库日期')
            if master_info:
                mf = master_info['fields']
                m_remark = _extract_text(mf.get('备注', ''))
                if _REVOKED_PREFIX in m_remark:
                    continue
                master_rid = master_info['record_id']
                party_name = (_extract_text(mf.get('客户', ''))
                              or _extract_text(mf.get('供应商', '')))
                purpose = _extract_text(mf.get('用途分类', '')) or purpose
                date_ms = mf.get('出库日期') or date_ms

            batch_ids = _extract_linked_ids(df.get('关联仓库批次', []))
            if not batch_ids:
                continue
            batch_rid = batch_ids[0]

            try:
                qty_out = _pnum(df.get('出库数量', 0))
            except Exception:
                qty_out = 0
            if qty_out <= 0:
                continue

            returned, _rows = _list_rework_returns_for_detail(batches, dr['record_id'])
            remaining = qty_out - returned
            if remaining <= 0:
                continue

            bf = batch_map.get(batch_rid, {})
            batch_code = _extract_text(bf.get('库存编码', ''))

            mat_ids = _extract_linked_ids(df.get('物料', []))
            if not mat_ids:
                mat_ids = _extract_linked_ids(bf.get('物料', []))
            mat_rid = mat_ids[0] if mat_ids else ''
            mat_name = _mat_profile_name(material_map.get(mat_rid, {})) if mat_rid else ''

            # 兜底：从仓库批次的供应商 lookup 拿一个对方名（孤儿明细常用）
            if not party_name:
                party_name = _extract_text(bf.get('供应商', ''))

            out.append({
                'detail_record_id': dr['record_id'],
                'order_no': order_no,
                'master_record_id': master_rid,
                'purpose': purpose,
                'date_ms': date_ms,
                'party_name': party_name,
                'batch_record_id': batch_rid,
                'batch_code': batch_code,
                'material_record_id': mat_rid,
                'material_name': mat_name,
                'qty_out': qty_out,
                'qty_returned': returned,
                'qty_remaining': remaining,
                'is_legacy': not bool(master_rid),
            })

        # 优先显示 用途=返工 的，并按日期倒序
        out.sort(key=lambda x: (
            0 if x['purpose'] == '返工' else 1,
            -(x['date_ms'] or 0),
            x['order_no']
        ))
        return jsonify({'success': True, 'candidates': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@inbound_bp.route('/api/erp/inbound/rework-return', methods=['POST'])
@writes_tables('仓库')  # 写完把这几张表刷进副本(W2-1)
def rework_return_inbound():
    """
    创建一条 返工返回入库 仓库批次（X2）。
    Body:
      {
        "outbound_detail_id": "rec...",   // 必填：原出库 detail
        "qty": 11,                         // 必填：本次返回数量（≤ 剩余可返回）
        "receive_date_ms": 1777603200000,  // 可选：默认今天
        "receiver_name": "张三",            // 可选
        "defect_remark": "外观划痕",        // 可选
        "remark": ""                       // 可选
      }
    """
    data = request.get_json() or {}
    detail_rid = data.get('outbound_detail_id')
    try:
        qty = float(data.get('qty') or 0)
    except (ValueError, TypeError):
        qty = 0
    if not detail_rid:
        return jsonify({'success': False, 'error': '缺少 outbound_detail_id'}), 400
    if qty <= 0:
        return jsonify({'success': False, 'error': '返回数量必须大于 0'}), 400
    iqc_files, iqc_err = _require_iqc(data)
    if iqc_err:
        return iqc_err

    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        # 1. 读出库 detail
        detail = _get_record(_OUTBOUND_DETAIL_ID, detail_rid, token)
        if not detail:
            return jsonify({'success': False, 'error': '出库明细不存在'}), 404
        df = detail.get('fields', {})
        d_remark = _extract_text(df.get('备注', ''))
        if _REVOKED_PREFIX in d_remark:
            return jsonify({'success': False, 'error': '该出库明细已撤销，不能发起返工返回'}), 400

        order_no = (_extract_text(df.get('关联出库单号', ''))
                    or _extract_text(df.get('出库编号', '')))
        try:
            qty_out = _pnum(df.get('出库数量', 0))
        except Exception:
            qty_out = 0

        batch_ids = _extract_linked_ids(df.get('关联仓库批次', []))
        if not batch_ids:
            return jsonify({'success': False, 'error': '该出库明细未关联仓库批次，无法返工返回'}), 400
        x1_rid = batch_ids[0]

        # 2. 校验：累计返回 + 本次 ≤ 出库数量
        all_batches = _list_records(_WAREHOUSE_TABLE, token)
        already_returned, _ = _list_rework_returns_for_detail(all_batches, detail_rid)
        if already_returned + qty > qty_out + 1e-6:
            return jsonify({
                'success': False,
                'error': f'累计返回数量超出出库数量：本次 {qty} + 已返回 {already_returned} > 出库 {qty_out}',
                'qty_out': qty_out,
                'qty_returned': already_returned,
                'qty_remaining': qty_out - already_returned,
            }), 400

        # 3. 读 X1 仓库批次：拿到 物料 / 关联采购订单 / 服务项目 → 继承到 X2
        x1 = _get_record(_WAREHOUSE_TABLE, x1_rid, token)
        if not x1:
            return jsonify({'success': False, 'error': 'X1 仓库批次不存在'}), 404
        x1f = x1.get('fields', {})
        material_link_ids = _extract_linked_ids(x1f.get('物料', [])) or _extract_linked_ids(df.get('物料', []))
        po_ids = _extract_linked_ids(x1f.get('关联采购订单', []))
        x1_code = _extract_text(x1f.get('库存编码', ''))

        # 4. 创建 X2 仓库批次
        ts = datetime.now().strftime('%Y-%m-%d %H:%M')
        receiver = str(data.get('receiver_name', '') or '').strip()
        defect_remark = str(data.get('defect_remark', '') or '').strip()
        user_remark = str(data.get('remark', '') or '').strip()

        # 上溯链编码到 批次备注 里：
        #   [返工返回] 自 OUT-XXX detail:recYYY 来源批次 ZB-XXX 时间:2026-04-28 14:30 · 不良: ... · 收货人: ... · 原备注
        marker_parts = [
            f'{_REWORK_PREFIX} 自 {order_no}',
            f'detail:{detail_rid}',
            f'来源批次 {x1_code}' if x1_code else '',
            f'时间 {ts}',
        ]
        marker = ' '.join(p for p in marker_parts if p)
        extra = []
        if defect_remark:
            extra.append(f'不良: {defect_remark}')
        if receiver:
            extra.append(f'收货人: {receiver}')
        if user_remark:
            extra.append(user_remark)
        new_remark = f"{marker}" + (' · ' + ' · '.join(extra) if extra else '')

        _rw_remark = '返工返回入库（无采购单）'
        if iqc_files:
            _rw_remark += f' [IQC {len(iqc_files)}件] ' + ' '.join(iqc_files)
        batch_fields = {
            '入库数量': str(int(qty) if qty == int(qty) else qty),
            '在库数量': qty,
            '批次备注': new_remark,
            '备注':     _rw_remark,
        }
        if material_link_ids:
            batch_fields['物料'] = material_link_ids
        if po_ids:
            # 继承原 PO，便于追溯；但因为 入库撤销 撤销时会重算 是否到货，这里不会重复触发"全部到货"
            # （已经入库的部分已被记入；新的 X2 入库数量也算入未撤销批次合计）
            batch_fields['关联采购订单'] = po_ids
        if data.get('receive_date_ms'):
            batch_fields['入库时间'] = int(data['receive_date_ms'])
        else:
            batch_fields['入库时间'] = int(datetime.now().timestamp() * 1000)

        create_resp = _create_record(_WAREHOUSE_TABLE, batch_fields, token)
        if create_resp.get('code') != 0:
            return jsonify({
                'success': False,
                'error': f"返工返回批次创建失败: {create_resp.get('msg')}"
            }), 500
        x2_rid = create_resp['data']['record']['record_id']
        # 双写:流水影子账(返工返回入库)
        try:
            from inv_ledger_api import ledger_inbound
            ledger_inbound(x2_rid, qty,
                           happened_ms=batch_fields.get('入库时间'),
                           material_record_id=(material_link_ids[0] if material_link_ids else None),
                           remark=_rw_remark, kind='返工返回入库')
        except Exception:
            import traceback; traceback.print_exc()
        x2_code = _extract_text(create_resp['data']['record']['fields'].get('库存编码', ''))
        if not x2_code:
            import time as _t
            _t.sleep(0.3)
            fresh = _get_record(_WAREHOUSE_TABLE, x2_rid, token)
            if fresh:
                x2_code = _extract_text(fresh.get('fields', {}).get('库存编码', ''))

        # 5. 生成 PDF（返工返回单）
        pdf_warning = ''
        try:
            # 物料名 / 编号 / 规格
            mat_name = ''
            mat_no = ''
            spec = _extract_text(df.get('工厂编号', ''))  # detail.工厂编号 = 厂家型号规格
            if material_link_ids:
                mat_rec = _get_record(_MATERIAL_PROFILE, material_link_ids[0], token)
                if mat_rec:
                    mf = mat_rec.get('fields', {})
                    mat_name = _mat_profile_name(mf)
                    mat_no = _extract_text(mf.get('物料编号', ''))
            if not mat_name:
                # 退化：从 detail 拿
                mat_name = _extract_text(df.get('物料', ''))

            # 原出库主单：拿 代工厂 / 客户 名
            master_rec = None
            try:
                # detail 没直接关联 master，绕过去用 出库单号 反查
                masters = _list_records(_OUTBOUND_MASTER_ID, token)
                for r in masters:
                    if _extract_text(r.get('fields', {}).get('出库单号', '')) == order_no:
                        master_rec = r
                        break
            except Exception:
                pass
            from_party_name = ''
            if master_rec:
                mfields = master_rec.get('fields', {})
                from_party_name = (_extract_text(mfields.get('供应商', ''))
                                   or _extract_text(mfields.get('客户', '')))

            # 收货主体（我方）— 沿用入库的印章逻辑，从原 PO 取
            purchaser = ''
            if po_ids:
                po = _get_record(_PURCHASE_TABLE, po_ids[0], token)
                if po:
                    purchaser = _extract_text(po.get('fields', {}).get('采购主体', ''))
            seal_path = _pick_seal(purchaser)
            seal_url = _seal_data_url(seal_path)

            rd = (datetime.fromtimestamp(int(data['receive_date_ms']) / 1000)
                  if data.get('receive_date_ms') else datetime.now())

            ctx = {
                'batch_code':       x2_code,
                'order_no':         order_no,        # 原出库单号
                'source_batch_code': x1_code,        # 原仓库批次编码
                'receive_date':     rd.strftime('%Y-%m-%d'),
                'receiver':         receiver,
                'purchaser':        purchaser,
                'from_party_name':  from_party_name,  # 代工厂
                'seal_url':         seal_url,
                'material': {
                    'name': mat_name,
                    'no':   mat_no,
                    'spec': spec,
                },
                'qty':              qty,
                'qty_out':          qty_out,
                'qty_returned_before': already_returned,
                'qty_returned_total':  already_returned + qty,
                'qty_remaining_after': qty_out - already_returned - qty,
                'defect_remark':    defect_remark,
                'remark':           user_remark,
            }
            pdf_bytes = _render_pdf('rework_return_slip.html', ctx)
            file_name = f'返工返回单_{x2_code}_{order_no}.pdf'
            file_token = _upload_pdf(pdf_bytes, file_name, token)
            _update_record(_WAREHOUSE_TABLE, x2_rid, {
                '入库单PDF': [{'file_token': file_token}]
            }, token)
        except Exception as pe:
            import traceback; traceback.print_exc()
            pdf_warning = f'PDF 生成失败: {str(pe)}'

        return jsonify({
            'success': True,
            'batch_record_id':   x2_rid,
            'batch_code':        x2_code,
            'order_no':          order_no,
            'source_batch_code': x1_code,
            'qty_returned_total': already_returned + qty,
            'qty_remaining_after': qty_out - already_returned - qty,
            'pdf_warning':       pdf_warning,
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
