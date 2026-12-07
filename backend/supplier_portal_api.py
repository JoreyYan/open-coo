# -*- coding: utf-8 -*-
"""
供应商门户（代工厂、原厂……）
  - 每家供应商一个账号密码(存 Supabase supplier_accounts,密码 PBKDF2)
  - 登录后能看自己的未完结采购单(飞书采购表,按供应商 link 过滤)
  - 选订单申报发货(ASN):总数量/箱数/每箱几包/每包几pcs
  - 生成每箱一张的 70×50mm 外箱标签(QR含 料号:数量:日期,可打印)
  - 我方在 /erp/asn 看到申报,发货后安排收货、通知 IQC
账号/ASN 存 Supabase(无飞书表结构权限问题);采购单数据实时读飞书。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import json
import hashlib
import secrets
import base64
import io
from datetime import datetime, timezone, timedelta
from flask import Blueprint, request, jsonify, Response
import requests as _rq
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

from asn_reservation import capacity, snapshot, read_rows, request_uuid, amount
from po_qty import po_lines, po_line_rows   # 采购表一行多物料的拆行口径
from supplier_ww import supplier_work_orders, supplier_batch_orders, asn_remark, asn_with_ww, is_combination_line
from master_data import reads_table


def _erp_pos():
    """ERP 自建采购单(伪装成飞书采购表记录);失败返回空,绝不影响门户"""
    try:
        from rd_purchase_api import erp_virtual_pos
        return erp_virtual_pos()
    except Exception:
        return []

supplier_bp = Blueprint('supplier_portal', __name__)

_ERP_APP_TOKEN  = site_config.get('ERP_APP_TOKEN')
_PURCHASE_TABLE = site_config.get('PURCHASE_TABLE_ID')
_WAREHOUSE      = site_config.get('WAREHOUSE_TABLE_ID')
_SUPPLIER_TABLE = site_config.get('SUPPLIER_TABLE_ID')
_MATERIAL_T     = site_config.get('MATERIAL_PROFILE_ID')
_REVOKED = '[已撤销]'
_TOKEN_MAX_AGE = 7 * 24 * 3600     # 7天

_CN_TZ = timezone(timedelta(hours=8))


def _serializer():
    secret = os.getenv('SUPPLIER_PORTAL_SECRET') or os.getenv('FEISHU_APP_SECRET') or 'soai-supplier'
    return URLSafeTimedSerializer(secret, salt='supplier-portal')


# ---------- 飞书辅助(与其他模块同款) ----------

def _feishu_token():
    r = _rq.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                 json={'app_id': os.getenv('FEISHU_APP_ID'),
                       'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15).json()
    return r.get('tenant_access_token')


@reads_table('table_id')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _list_records(table_id, token, page_size=500):
    out, page_token = [], None
    while True:
        params = {'page_size': page_size}
        if page_token:
            params['page_token'] = page_token
        r = _rq.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records',
                    headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30).json()
        if r.get('code') != 0:
            raise RuntimeError('Feishu read failed; ASN capacity cannot be verified')
        data = r.get('data') or {}
        out += data.get('items') or []
        page_token = data.get('page_token')
        if not data.get('has_more'):
            break
    return out


def _txt(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    if isinstance(v, list):
        return ''.join(_txt(x) for x in v)
    return str(v)


def _linked(v):
    if isinstance(v, list) and v and isinstance(v[0], dict):
        return v[0].get('record_ids') or []
    return []


def _num(v):
    try:
        return float(str(_txt(v)).replace(',', '') or 0)
    except (ValueError, TypeError):
        return 0.0


# ---------- 密码 ----------

def _hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac('sha256', pw.encode('utf-8'), bytes.fromhex(salt), 120_000)
    return f'{salt}${dk.hex()}'


def _check_pw(pw, stored):
    try:
        salt, _ = stored.split('$', 1)
        return secrets.compare_digest(_hash_pw(pw, salt), stored)
    except Exception:
        return False


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


# ---------- 角色 ----------
# orders=订单/发货/标签  finance=对账/金额  production=本厂工位产线测试数据
ALL_ROLES = ('orders', 'finance', 'production')
DEFAULT_ROLES = ['orders', 'finance']


def _acc_roles(acc: dict) -> list:
    """账号可见模块。roles 列不存在(DDL未跑)或为空 → 沿用老行为(订单+对账)。"""
    v = acc.get('roles')
    if isinstance(v, str):
        v = [x.strip() for x in v.split(',') if x.strip()]
    if not v:
        return list(DEFAULT_ROLES)
    return [x for x in v if x in ALL_ROLES]


def _has_role(ident, role) -> bool:
    roles = (ident or {}).get('roles')
    if not roles:          # 老token(签发时还没有roles)按老行为
        roles = DEFAULT_ROLES
    return role in roles


def require_role(ident, role):
    """无权限返回 (resp, code);有权限返回 None"""
    if not _has_role(ident, role):
        return jsonify({'success': False, 'error': '该账号无此模块权限'}), 403
    return None


# ---------- 供应商鉴权 ----------

def _auth_supplier():
    """从 Authorization: Bearer / ?token= 里取供应商身份;失败返回 None"""
    tok = ''
    h = request.headers.get('Authorization', '')
    if h.startswith('Bearer '):
        tok = h[7:]
    if not tok:
        tok = request.args.get('token', '')
    if not tok:
        return None
    try:
        return _serializer().loads(tok, max_age=_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None


@supplier_bp.route('/api/supplier/login', methods=['POST'])
def supplier_login():
    d = request.get_json() or {}
    username = str(d.get('username') or '').strip()
    password = str(d.get('password') or '')
    if not username or not password:
        return jsonify({'success': False, 'error': '请输入账号和密码'}), 400
    try:
        rows = _sb().table('supplier_accounts').select('*') \
            .eq('username', username).eq('active', True).execute().data or []
        acc = rows[0] if rows else None
        if not acc or not _check_pw(password, acc['password_hash']):
            return jsonify({'success': False, 'error': '账号或密码不正确'}), 401
        roles = _acc_roles(acc)
        token = _serializer().dumps({
            'sid': acc['supplier_record_id'],
            'name': acc['supplier_name'],
            'uid': acc['id'],
            'roles': roles,
        })
        return jsonify({'success': True, 'token': token,
                        'supplier_name': acc['supplier_name'], 'roles': roles})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/supplier/orders', methods=['GET'])
def supplier_orders():
    """该供应商的未完结采购单(订购/已收/未交)"""
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'orders')
    if _deny:
        return _deny
    try:
        from po_references import reference_fields
        token = _feishu_token()
        # 已入库量按采购单归集(只认 link)
        received = {}
        received_mat = {}           # 采购单 → 物料 record_id → 已入库(一单多物料时分物料)
        warehouse_batches = _list_records(_WAREHOUSE, token)
        for b in warehouse_batches:
            f = b.get('fields', {})
            if _REVOKED in _txt(f.get('批次备注', '')):
                continue
            _bm = _linked(f.get('物料', []))
            for pid in _linked(f.get('关联采购订单', [])):
                received[pid] = received.get(pid, 0) + _num(f.get('入库数量'))
                if _bm:
                    _d = received_mat.setdefault(pid, {})
                    _d[_bm[0]] = _d.get(_bm[0], 0) + _num(f.get('入库数量'))

        mats = {m['record_id']: m.get('fields', {}) for m in _list_records(_MATERIAL_T, token)}
        # 服务项目→产品(名称+料号);项目管理→客户料号。代工厂看的是"为哪个产品干活"
        prods = {}
        try:
            for r in _list_records(site_config.get('PRODUCT_TABLE_ID'), token):
                pf = r.get('fields', {})
                prods[r['record_id']] = {
                    'name': _txt(pf.get('产品名称', '')),
                    'part_no': _txt(pf.get('产品料号', '')) or _txt(pf.get('手动料号', '')),
                }
        except Exception:
            pass
        cust_part = {}
        try:
            for r in _sb().table('product_project').select('product_name,part_no,customer_part_no') \
                    .execute().data or []:
                if r.get('customer_part_no'):
                    cust_part[r.get('product_name') or ''] = r['customer_part_no']
                    if r.get('part_no'):
                        cust_part[r['part_no']] = r['customer_part_no']
        except Exception:
            pass
        out = []
        # 自建采购单(ERP 侧)并进来:它的供应商是纯文本没有 link,按落单时存的 supplier_rid 判归属
        from ww_order_api import _combo_zbs
        combination_codes=set(_combo_zbs(_sb()))
        for p in _list_records(_PURCHASE_TABLE, token) + _erp_pos():
            f = p.get('fields', {})
            if f.get('_erp_po'):
                if (f.get('_supplier_rid') or '') != ident['sid']:
                    continue
            else:
                sids = _linked(f.get('供应商', []))
                if not sids or sids[0] != ident['sid']:
                    continue
            order_no = _txt(f.get('订单号', '')).strip()
            if not order_no:
                continue
            if _txt(f.get('是否到货', '')) == '全部到货':
                continue
            if '[已取消' in _txt(f.get('备注', '')):
                continue
            # 该单服务的产品
            prod_name = prod_part = ''
            pids_ = _linked(f.get('服务项目', []))
            if pids_ and pids_[0] in prods:
                prod_name = prods[pids_[0]]['name']
                prod_part = prods[pids_[0]]['part_no']
            else:
                prod_name = _txt(f.get('服务项目', ''))
            # 一张采购单可能挂多个物料(数量是逗号串,见 po_qty):每个物料一行,各算已收/在途/未交。
            # 以前整单一行,数量 "135000,90000" 会显示成 13500090000
            erp_lines = erp_receipts = None
            if f.get('_erp_po'):
                from rd_purchase_api import get_erp_po
                _, erp_lines = get_erp_po(p['record_id'])
                erp_receipts = read_rows(_sb().table('inv_movement').select('id,qty,material_code').eq('order_no',order_no).eq('source','erp').eq('direction','in').eq('status','有效'))
                display_lines = [dict(line_no=int(x.get('line_no') or 1),line_count=len(erp_lines),material_record_id='',name=x.get('item_name') or '',spec=x.get('model_spec') or '') for x in erp_lines]
            else:
                display_lines = po_line_rows(f, received.get(p['record_id'], 0), received_mat.get(p['record_id']))
            for ln in display_lines:
                mid = ln['material_record_id']
                mat_name = mat_code = ''
                if mid and mid in mats:
                    mat_name = _txt(mats[mid].get('物料名称', '')) or _txt(mats[mid].get('产品名称', ''))
                    mat_code = _txt(mats[mid].get('物料编号', ''))
                if not mat_name:
                    mat_name = ln['name'] or _txt(f.get('型号规格', ''))
                snap = snapshot(p['record_id'],f,warehouse_batches,mid,ln['line_no'],erp_lines,erp_receipts)
                mat_code = snap.get('code') or mat_code
                c = capacity(_sb(),p['record_id'],snap['line'],mat_code,snap['ordered'],snap['received'],snap['stock'])
                out.append({
                    'po_record_id': p['record_id'],
                    'line_key':     f"{p['record_id']}:{ln['line_no']}",
                    'po_line_no': ln['line_no'],
                    'can_select_ww': is_combination_line(mat_name,mat_code,combination_codes),
                    'material_record_id': mid,
                    'po_no':        order_no,
                    'kingdee_order_nos': reference_fields(f),
                    'material':     mat_name,
                    'material_code': mat_code,
                    'product':      prod_name,                       # 服务的产品
                    'product_part_no': prod_part,                    # 我们的产品料号
                    'customer_part_no': cust_part.get(prod_name) or cust_part.get(prod_part) or '',
                    'spec':         ln['spec'],
                    'qty_ordered':  snap['ordered'],
                    'qty_received': snap['received'],
                    'qty_intransit': c['reserved'],
                    'qty_remain':   c['available'],
                    'order_date_ms': f.get('下单日期') or f.get('创建日期'),
                    'due_ms':       f.get('交货日期'),
                })
        from po_replan import get_active_replans
        from po_replan_views import read_projection, execution_rows
        _plans = [plan for plan in get_active_replans() if plan['supplier_rid'] == ident['sid']]
        _projection = read_projection(warehouse_batches, _erp_pos(), _plans)
        _source_nos = set(_projection['covered_order_nos'])
        for order in out:
            if order['po_no'] in _source_nos and (
                    (order['po_record_id'], order['material_record_id']) in _projection['covered_keys']
                    or (order['po_record_id'], order['material_code']) in _projection['covered_zb_keys']):
                order['superseded_by_replan'] = True
                order['replan_order_nos'] = list(dict.fromkeys(number for line in _projection['lines']
                    if line['mapping_status'] in ('matched', 'inferred') and order['po_no'] in line['original_order_nos']
                    for number in line['kingdee_order_nos']))
        out.sort(key=lambda x: (x['due_ms'] or 9e15))
        return jsonify({'success': True, 'orders': out, 'supplier': ident['name'],
                        'replans': execution_rows(_projection), 'replan_adjustments': _projection['adjustments']})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/supplier/ww-options', methods=['GET'])
def supplier_ww_options():
    ident=_auth_supplier()
    if not ident: return jsonify(success=False,error='请先登录'),401
    denied=require_role(ident,'orders')
    if denied: return denied
    try:
        rows=supplier_work_orders(ident,request.args.get('po_record_id'),request.args.get('po_line_no'))
        return jsonify(success=True,items=rows)
    except PermissionError as e: return jsonify(success=False,error=str(e)),403
    except ValueError as e: return jsonify(success=False,error=str(e)),400
    except Exception: return jsonify(success=False,error='工单读取失败，请重试'),503


@supplier_bp.route('/api/supplier/batch-codes', methods=['GET'])
def supplier_batch_codes():
    """本供应商自己的有效委外单及序号号段,只读;下载文件由门户按号段生成,不能开单"""
    ident=_auth_supplier()
    if not ident: return jsonify(success=False,error='请先登录'),401
    denied=require_role(ident,'orders')
    if denied: return denied
    try: return jsonify(success=True,items=supplier_batch_orders(ident))
    except Exception:
        import traceback; traceback.print_exc()
        return jsonify(success=False,error='委外单读取失败，请重试'),503


def _gen_asn_no(sb):
    today = datetime.now(_CN_TZ).strftime('%Y%m%d')
    prefix = f'ASN-{today}-'
    rows = sb.table('supplier_asn').select('asn_no').like('asn_no', prefix + '%').execute().data or []
    seq = 0
    for r in rows:
        m = re.search(r'-(\d+)$', r['asn_no'])
        if m:
            seq = max(seq, int(m.group(1)))
    return f'{prefix}{seq + 1:03d}'


@supplier_bp.route('/api/supplier/asn/create', methods=['POST'])
def supplier_asn_create():
    """发货申报:总数量 + 箱数 + 每箱几包 + 每包几pcs(尾箱自动算余数)"""
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'orders')
    if _deny:
        return _deny
    d = request.get_json() or {}
    po_rid = d.get('po_record_id')
    try:
        total = amount(d.get('total_pcs'))
        request_id = request_uuid(d.get('request_id'))
        boxes = int(d.get('boxes') or 0)
        ppb = int(d.get('packs_per_box') or 0)
        ppp = amount(d.get('pcs_per_pack'))
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': '数量格式不正确'}), 400
    if not po_rid:
        return jsonify({'success': False, 'error': '请选择采购单'}), 400
    if total <= 0 or boxes <= 0 or ppb <= 0 or ppp <= 0:
        return jsonify({'success': False, 'error': '数量/箱数/包数必须大于0'}), 400
    full = ppb * ppp
    if full * boxes < total:
        return jsonify({'success': False,
                        'error': f'{boxes}箱×每箱{ppb}包×每包{ppp:g}pcs={full*boxes:g},装不下{total:g}pcs'}), 400
    if full * (boxes - 1) >= total:
        return jsonify({'success': False,
                        'error': f'{boxes-1}箱就装得下{total:g}pcs,箱数请填实际用的'}), 400
    last_box = total - full * (boxes - 1)

    try:
        # 校验采购单归属 + 取信息。erp: 开头的是 ERP 自建采购单,从 Supabase 读
        token = _feishu_token()
        _erp_po = _erp_lines = None
        if str(po_rid or '').startswith('erp:'):
            from rd_purchase_api import get_erp_po, _po_fields
            _erp_po, _erp_lines = get_erp_po(po_rid)
            if not _erp_po:
                return jsonify({'success': False, 'error': '采购单不存在'}), 404
            if (_erp_po.get('supplier_rid') or '') != ident['sid']:
                return jsonify({'success': False, 'error': '该采购单不属于当前账号'}), 403
            pf = _po_fields(_erp_po, _erp_lines)
        else:
            r = _rq.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_PURCHASE_TABLE}/records/{po_rid}',
                        headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
            pf = ((r.get('data') or {}).get('record') or {}).get('fields') or {}
        if not _erp_po:
            sids = _linked(pf.get('供应商', []))
            if not sids or sids[0] != ident['sid']:
                return jsonify({'success': False, 'error': '该采购单不属于当前账号'}), 403
        po_no = _txt(pf.get('订单号', ''))
        mat_name = _txt(pf.get('采购标的', '')) or _txt(pf.get('型号规格', ''))
        mat_code = ''
        mids = _linked(pf.get('采购标的', []))
        # 一单多物料:门户按物料行申报,要带上是哪个物料;单物料单不传就是唯一那个
        _want = str(d.get('material_record_id') or '').strip()
        if _want and _want not in mids:
            return jsonify({'success': False, 'error': '所选物料不在这张采购单上'}), 400
        if not _erp_po and len(po_lines(pf)) > 1 and not _want:
            return jsonify({'success': False, 'error': '这张采购单有多个物料,请从订单列表里对应物料那一行发起申报'}), 400
        _mid = _want or (mids[0] if mids else '')
        if _erp_po:      # 自建单:物料名和 ZB 码就在行上,不用查飞书物料表
            try: selected_line_no=int(d.get('po_line_no') or 1)
            except (ValueError,TypeError): return jsonify(success=False,error='采购单行号无效'),400
            _ln=next((ln for ln in (_erp_lines or []) if int(ln.get('line_no') or 1)==selected_line_no),None)
            if not _ln: return jsonify(success=False,error='采购单行不存在'),400
            mat_name = _ln.get('item_name') or mat_name
            mat_code = _ln.get('zb_code') or _ln.get('rd_code') or ''
            _mid = ''
        if _mid:
            mr = _rq.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_MATERIAL_T}/records/{_mid}',
                         headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
            mf = ((mr.get('data') or {}).get('record') or {}).get('fields') or {}
            mat_name = _txt(mf.get('物料名称', '')) or _txt(mf.get('产品名称', '')) or mat_name
            mat_code = _txt(mf.get('物料编号', ''))

        selected_ww = None
        if d.get('ww_order_id'):
            try:
                options=supplier_work_orders(ident,po_rid,d.get('po_line_no'))
                selected_ww=next((w for w in options if w['id']==d['ww_order_id']),None)
                if not selected_ww: raise ValueError('所选工单不属于此采购单行，或已作废，请重新选择')
                # Material selection and work-order purchase line must agree.
                chosen_line=next((ln for ln in po_line_rows(pf) if ln['line_no']==selected_ww['po_line_no']),None)
                if (not _erp_po and (not chosen_line or (chosen_line['material_record_id'] or '') != (_want or _mid or ''))):
                    raise ValueError('所选工单与本次申报物料不一致')
            except PermissionError as e: return jsonify(success=False,error=str(e)),403
            except ValueError as e: return jsonify(success=False,error=str(e)),400
        sb = _sb()
        erp_receipts = None
        if _erp_po:
            erp_receipts = read_rows(sb.table('inv_movement').select('id,qty,material_code').eq('order_no',po_no).eq('source','erp').eq('direction','in').eq('status','有效'))
        snap = snapshot(po_rid,pf,_list_records(_WAREHOUSE,token),_mid,int(d.get('po_line_no') or 1),_erp_lines if _erp_po else None,erp_receipts)
        row = capacity(sb,po_rid,snap['line'],mat_code,snap['ordered'],snap['received'],snap['stock'],{
            'id': request_id,
            'supplier_record_id': ident['sid'],
            'supplier_name': ident['name'],
            'po_record_id': po_rid,
            'po_no': po_no,
            'material': mat_name,
            'material_code': mat_code,
            'total_pcs': total,
            'boxes': boxes,
            'packs_per_box': ppb,
            'pcs_per_pack': ppp,
            'last_box_pcs': last_box,
            'status': '已申报',
            'remark': asn_remark(d.get('remark'),selected_ww),
        })
        return jsonify({'success': True, 'asn_no': row['asn_no'], 'id': row['id']})
    except ValueError as e:
        return jsonify(success=False,error=str(e)),400
    except Exception as e:
        message = str(e)
        if 'P0001' in message:
            return jsonify(success=False,error=getattr(e,'message','申报余量已变化，请刷新重试')),409
        return jsonify(success=False,error='申报占用校验失败，请联系管理员确认已执行 asn_reservation.sql；请勿重复申报'),503


def _rework_sources_for(name):
    """退给该原厂的不良(退回预告 return_to=该厂,已入不良仓),附已回货/欠回货。"""
    sb = _sb()
    rows = (sb.table('subcontract_return').select('*').eq('status', '已入不良仓')
            .order('return_date').execute().data or [])
    nm = (name or '').strip()

    def _match(to):
        to = (to or '').strip()
        return bool(nm) and to not in ('', '智子') and (to == nm or to in nm or nm in to)

    rows = [r for r in rows if _match(r.get('return_to'))]
    back = {}
    if rows:
        try:
            asns = (sb.table('supplier_asn').select('return_id,total_pcs,status')
                    .eq('kind', '返修回货').neq('status', '已取消').execute().data or [])
        except Exception:
            asns = []
        for a in asns:
            if a.get('return_id'):
                back[a['return_id']] = back.get(a['return_id'], 0.0) + float(a.get('total_pcs') or 0)
    out = []
    for r in rows:
        q = float(r.get('received_qty') or r.get('declared_qty') or 0)
        b = round(back.get(r['id'], 0.0), 3)
        out.append({**r, 'back_qty': b, 'owed_qty': round(max(q - b, 0), 3)})
    return out


@supplier_bp.route('/api/supplier/rework/sources', methods=['GET'])
def supplier_rework_sources():
    """门户(原厂,如磁芯厂):我方退给贵司的不良料——修好后从这里申报「返修回货」"""
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'orders')
    if _deny:
        return _deny
    try:
        items = _rework_sources_for(ident.get('name'))
        return jsonify({'success': True, 'items': items,
                        'owed_total': round(sum(x['owed_qty'] for x in items), 3)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/supplier/asn/create-rework', methods=['POST'])
def supplier_asn_create_rework():
    """返修回货申报:退给原厂的不良修好后发回智子仓。**不挂采购单、不算钱。**

    body: {return_id, total_pcs, boxes, packs_per_box, pcs_per_pack, remark}
    之后和采购发货走同一条路(传报告→打标签→发货→到货转IQC→从IQC入库),
    只是入库批次不连采购单:采购单已到货不动,结算单也不会把它算成应付。
    """
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'orders')
    if _deny:
        return _deny
    d = request.get_json() or {}
    rid = str(d.get('return_id') or '').strip()
    try:
        total = float(d.get('total_pcs') or 0)
        boxes = int(d.get('boxes') or 0)
        ppb = int(d.get('packs_per_box') or 0)
        ppp = float(d.get('pcs_per_pack') or 0)
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': '数量格式不正确'}), 400
    if not rid:
        return jsonify({'success': False, 'error': '请选择要回货的退回单'}), 400
    if total <= 0 or boxes <= 0 or ppb <= 0 or ppp <= 0:
        return jsonify({'success': False, 'error': '数量/箱数/包数必须大于0'}), 400
    full = ppb * ppp
    if full * boxes < total:
        return jsonify({'success': False,
                        'error': f'{boxes}箱×每箱{ppb}包×每包{ppp:g}pcs={full*boxes:g},装不下{total:g}pcs'}), 400
    if full * (boxes - 1) >= total:
        return jsonify({'success': False,
                        'error': f'{boxes-1}箱就装得下{total:g}pcs,箱数请填实际用的'}), 400
    last_box = total - full * (boxes - 1)
    try:
        src = next((x for x in _rework_sources_for(ident.get('name')) if x['id'] == rid), None)
        if not src:
            return jsonify({'success': False, 'error': '该退回单不是退给贵司的,或尚未入智子不良仓'}), 403
        if total > src['owed_qty'] + 1e-9:
            return jsonify({'success': False,
                            'error': '该退回单退给贵司 %g,已回货 %g,最多还能回 %g'
                                     % (float(src.get('received_qty') or src.get('declared_qty') or 0),
                                        src['back_qty'], src['owed_qty'])}), 400
        sb = _sb()
        asn_no = _gen_asn_no(sb)
        row = sb.table('supplier_asn').insert({
            'asn_no': asn_no,
            'supplier_record_id': ident['sid'], 'supplier_name': ident['name'],
            'po_record_id': None, 'po_no': '返修回货 ' + str(src['return_no']),
            'kind': '返修回货', 'return_id': src['id'], 'return_no': src['return_no'],
            'material': src.get('material'), 'material_code': src.get('zb_code') or '',
            'total_pcs': total, 'boxes': boxes, 'packs_per_box': ppb, 'pcs_per_pack': ppp,
            'last_box_pcs': last_box, 'status': '已申报',
            'remark': str(d.get('remark') or ''),
        }).execute().data
        return jsonify({'success': True, 'asn_no': asn_no, 'id': row[0]['id'] if row else ''})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/supplier/asn/<asn_id>/cancel', methods=['POST'])
def supplier_asn_cancel(asn_id):
    """供应商撤销自己的ASN:仅限我方未确认到货前(已申报/已发货)"""
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'orders')
    if _deny:
        return _deny
    try:
        sb = _sb()
        rows = sb.table('supplier_asn').select('supplier_record_id,status').eq('id', asn_id).execute().data or []
        if not rows or rows[0]['supplier_record_id'] != ident['sid']:
            return jsonify({'success': False, 'error': '无权访问'}), 403
        if rows[0]['status'] not in ('已申报', '已发货'):
            return jsonify({'success': False, 'error': f"状态[{rows[0]['status']}]已进入我方流程,不能撤销,请联系我方处理"}), 400
        sb.table('supplier_asn').update({'status': '已取消'}).eq('id', asn_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/supplier/asn/<asn_id>/upload-report', methods=['POST'])
def supplier_asn_upload_report(asn_id):
    """供应商上传出厂检验报告(multipart 'file')"""
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'orders')
    if _deny:
        return _deny
    fl = request.files.get('file')
    if not fl:
        return jsonify({'success': False, 'error': '缺少文件'}), 400
    try:
        import uuid as _uuid
        import mimetypes as _mt
        sb = _sb()
        rows = sb.table('supplier_asn').select('supplier_record_id').eq('id', asn_id).execute().data or []
        if not rows or rows[0]['supplier_record_id'] != ident['sid']:
            return jsonify({'success': False, 'error': '无权访问'}), 403
        ext = (fl.filename or '')[-8:] if '.' in (fl.filename or '') else '.pdf'
        ext = '.' + ext.split('.')[-1]
        path = f"asn-reports/{asn_id}/{_uuid.uuid4().hex[:8]}{ext}"
        mime = fl.mimetype or _mt.guess_type(fl.filename or '')[0] or 'application/octet-stream'
        sb.storage.from_('tech-docs').upload(path, fl.read(), {'content-type': mime})
        url = sb.storage.from_('tech-docs').get_public_url(path)
        sb.table('supplier_asn').update({'report_url': url}).eq('id', asn_id).execute()
        return jsonify({'success': True, 'report_url': url})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/supplier/asn/list', methods=['GET'])
def supplier_asn_list():
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'orders')
    if _deny:
        return _deny
    try:
        q = _sb().table('supplier_asn').select('*').eq('supplier_record_id', ident['sid']) \
            .order('created_at', desc=True).order('id', desc=True)
        rows = []
        while True:
            batch = q.range(len(rows), len(rows) + 499).execute().data or []
            if not batch:
                break
            rows.extend(batch)
        return jsonify({'success': True, 'items': [asn_with_ww(row) for row in rows]})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/supplier/asn/<asn_id>/ship', methods=['POST'])
def supplier_asn_ship(asn_id):
    from asn_logistics import save_supplier
    return save_supplier(asn_id,ship=True)


# ---------- 标签打印(70×50mm,每箱一张) ----------

def _qr_svg(text, size_mm=9):
    try:
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage,
                          box_size=10, border=0)
        buf = io.BytesIO()
        img.save(buf)
        svg = buf.getvalue().decode('utf-8')
        svg = re.sub(r'<\?xml[^>]*\?>', '', svg)
        svg = re.sub(r'(width|height)="[^"]*"', '', svg, count=2)
        return svg.replace('<svg', f'<svg style="width:{size_mm}mm;height:{size_mm}mm"', 1)
    except Exception:
        return f'<div style="width:{size_mm}mm;height:{size_mm}mm;border:1px solid #000;font-size:4px;overflow:hidden">{text}</div>'


@supplier_bp.route('/api/supplier/asn/<asn_id>/labels', methods=['GET'])
def supplier_asn_labels(asn_id):
    """外箱标签打印页:?token=供应商token(内部人员从 /erp/asn 打开时用 internal=1 免token)"""
    internal = request.args.get('internal') == '1'
    ident = None if internal else _auth_supplier()
    if not internal and not ident:
        return Response('<h3>登录已过期,请回门户重新登录后再打印</h3>', mimetype='text/html')
    try:
        sb = _sb()
        rows = sb.table('supplier_asn').select('*').eq('id', asn_id).execute().data or []
        if not rows:
            return Response('<h3>ASN 不存在</h3>', mimetype='text/html')
        a = rows[0]
        if ident and a['supplier_record_id'] != ident['sid']:
            return Response('<h3>无权访问</h3>', mimetype='text/html')

        date_str = datetime.now(_CN_TZ).strftime('%Y-%m-%d')
        dc = datetime.now(_CN_TZ).strftime('%Y%m%d')
        # 该单服务的产品(产品料号)+客户料号:标签主标识给产品,加工件ZB并入物料行
        prod_name = prod_part = cust_part = ''
        try:
            token = _feishu_token()
            if str(a.get('po_record_id') or '').startswith('erp:'):
                from rd_purchase_api import get_erp_po
                _p, _ = get_erp_po(a['po_record_id'])
                pf = {'服务项目': (_p or {}).get('service_project') or ''}
            else:
                pr = _rq.get(
                    f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_PURCHASE_TABLE}/records/{a["po_record_id"]}',
                    headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
                pf = ((pr.get('data') or {}).get('record') or {}).get('fields', {})
            pids_ = _linked(pf.get('服务项目', []))
            if pids_:
                g = _rq.get(
                    f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/'
                    f'{site_config.get("PRODUCT_TABLE_ID")}/records/{pids_[0]}',
                    headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
                gf = ((g.get('data') or {}).get('record') or {}).get('fields', {})
                prod_name = _txt(gf.get('产品名称', ''))
                prod_part = _txt(gf.get('产品料号', '')) or _txt(gf.get('手动料号', ''))
            if prod_name or prod_part:
                for r2 in _sb().table('product_project').select('product_name,part_no,customer_part_no') \
                        .execute().data or []:
                    if r2.get('customer_part_no') and (
                            r2.get('product_name') == prod_name or
                            (prod_part and r2.get('part_no') == prod_part)):
                        cust_part = r2['customer_part_no']
                        break
        except Exception:
            pass
        full = a['packs_per_box'] * a['pcs_per_pack']
        labels = []
        for i in range(1, a['boxes'] + 1):
            qty = full if i < a['boxes'] else a['last_box_pcs']
            box_sn = f"{a['asn_no']}-{i:03d}"
            qr1 = _qr_svg(box_sn)
            code = a.get('material_code') or a.get('material') or ''
            qr2 = _qr_svg(f'{code}:{qty:g}:{dc}')
            packs = a['packs_per_box'] if i < a['boxes'] else (
                int(qty // a['pcs_per_pack']) + (1 if qty % a['pcs_per_pack'] else 0))
            labels.append(f'''
<div class="label">
  <div class="hd">
    <div class="hd-l">外箱标签<br/>RoHS</div>
    <div class="hd-m"><div class="sn">{box_sn}</div><div class="co">{site_config.get("COMPANY_LEGAL_NAME")} 收</div></div>
    <div class="hd-r">{qr1}</div>
  </div>
  <table class="tb">
    <tr><td class="k">供应商</td><td class="v">{a['supplier_name']}</td><td class="k">采购订单</td><td class="v b">{a['po_no']}</td></tr>
    <tr><td class="k">产品料号</td><td class="v big">{prod_part or a.get('material_code') or '—'}</td>
        <td class="k">客户料号</td><td class="v b">{cust_part or '—'}</td></tr>
    <tr><td class="k">物料</td><td class="v" colspan="3">{a.get('material') or ''}{(' (' + a['material_code'] + ')') if a.get('material_code') else ''}</td></tr>
    <tr><td class="k">数量</td><td class="v b">{qty:g} PCS ({packs}包×{a['pcs_per_pack']:g})</td>
        <td class="k">箱号</td><td class="v">{i} / {a['boxes']}</td></tr>
    <tr><td class="k">D/C</td><td class="v">{dc}</td><td class="k">日期</td><td class="v">{date_str}</td></tr>
  </table>
  <div class="ft">{qr2}<span class="asn">ASN {a['asn_no']} · 合计 {a['total_pcs']:g} PCS</span></div>
</div>''')

        html = f'''<!doctype html><html><head><meta charset="utf-8"><title>外箱标签 {a['asn_no']}</title>
<style>
@page {{ size: 70mm 50mm; margin: 0; }}
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ font-family: SimSun, "宋体", sans-serif; }}
.label {{ width:70mm; height:50mm; padding:1.5mm; page-break-after:always; overflow:hidden; }}
.hd {{ display:flex; align-items:center; gap:1mm; border-bottom:0.3mm solid #000; padding-bottom:0.8mm; }}
.hd-l {{ font-size:8pt; font-weight:bold; width:14mm; text-align:center; }}
.hd-m {{ flex:1; text-align:center; }}
.sn {{ font-size:8pt; font-weight:bold; font-family:monospace; }}
.co {{ font-size:6pt; }}
.hd-r svg {{ display:block; }}
.tb {{ width:100%; border-collapse:collapse; margin-top:0.6mm; }}
.tb td {{ font-size:6.5pt; padding:0.45mm 0.6mm; border-bottom:0.15mm solid #999; vertical-align:middle; }}
.k {{ color:#000; width:11mm; white-space:nowrap; }}
.v {{ font-weight:bold; }}
.big {{ font-size:11pt; }}
.b {{ font-size:7.5pt; }}
.ft {{ display:flex; align-items:center; gap:2mm; margin-top:0.8mm; }}
.asn {{ font-size:6pt; color:#000; }}
@media screen {{ body {{ background:#eee; }} .label {{ background:#fff; margin:4mm auto; box-shadow:0 1px 4px rgba(0,0,0,.2); }} }}
</style></head><body>
{''.join(labels)}
<script>window.onload=()=>setTimeout(()=>window.print(),300)</script>
</body></html>'''
        return Response(html, mimetype='text/html')
    except Exception as e:
        import traceback; traceback.print_exc()
        return Response(f'<h3>生成失败: {e}</h3>', mimetype='text/html')


def _quantity_snapshot(a, sb):
    """Resolve the stored material code against the PO; never trust browser PO data."""
    po = a['po_record_id']; code = a['material_code']; token = _feishu_token()
    batches = _list_records(_WAREHOUSE, token)
    if po.startswith('erp:'):
        from rd_purchase_api import get_erp_po, _po_fields
        header, lines = get_erp_po(po)
        if not header or header.get('supplier_rid') != a['supplier_record_id']:
            raise ValueError('采购单供应商与申报不一致')
        matches = [x for x in lines if (x.get('zb_code') or x.get('rd_code')) == code]
        if len(matches) != 1: raise ValueError('采购物料行无法唯一确认')
        line = int(matches[0].get('line_no') or 1)
        receipts = read_rows(sb.table('inv_movement').select('id,qty,material_code')
            .eq('order_no', a['po_no']).eq('source','erp').eq('direction','in').eq('status','有效'))
        return snapshot(po, _po_fields(header,lines), batches, '', line, lines, receipts)
    data = _rq.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_PURCHASE_TABLE}/records/{po}',
        headers={'Authorization':'Bearer '+token},timeout=15).json()
    if data.get('code') != 0: raise RuntimeError('采购单读取失败')
    fields = data['data']['record']['fields']
    if a['supplier_record_id'] not in _linked(fields.get('供应商', [])):
        raise ValueError('采购单供应商与申报不一致')
    materials = _list_records(_MATERIAL_T, token)
    mids = [x['record_id'] for x in materials if _txt(x['fields'].get('物料编号')) == code]
    selected = [x for x in po_line_rows(fields) if x['material_record_id'] in mids]
    if len(selected) != 1: raise ValueError('采购物料行无法唯一确认')
    return snapshot(po, fields, batches, selected[0]['material_record_id'], selected[0]['line_no'])


@supplier_bp.route('/api/supplier/asn/<asn_id>/quantity', methods=['POST'])
@supplier_bp.route('/api/erp/asn/<asn_id>/quantity', methods=['POST'])
def edit_asn_quantity(asn_id):
    from asn_quantity import packing, editable
    try:
        ident = None
        if request.path.startswith('/api/supplier/'):
            ident = _auth_supplier()
            if not ident: return jsonify(success=False,error='请先登录'),401
            denial = require_role(ident, 'orders')
            if denial: return denial
            by = '供应商:' + str(ident['sid'])
        else:
            from ww_kitting_api import actor
            by = actor()
        asn_id = request_uuid(asn_id)
        d = request.get_json(silent=True) or {}
        if not isinstance(d,dict): raise ValueError('请求格式不正确')
        patch = packing(d)
        reason = str(d.get('reason') or '').strip()
        if not reason or len(reason)>500: raise ValueError('请填写修改原因（最多500字）')
        revision = d.get('quantity_revision')
        if type(revision) is not int or revision<0: raise ValueError('请刷新申报后重新编辑')
        sb = _sb()
        rows = sb.table('supplier_asn').select('*').eq('id',asn_id).execute().data or []
        if not rows: return jsonify(success=False,error='申报不存在'),404
        a = rows[0]
        if ident and a['supplier_record_id'] != ident['sid']:
            return jsonify(success=False,error='无权修改其他供应商的申报'),403
        editable(a)
        if sb.table('iqc_inspection').select('id').eq('asn_id',asn_id).limit(1).execute().data:
            raise ValueError('该申报已转IQC，不能直接修改数量')
        snap = _quantity_snapshot(a,sb)
        result = sb.rpc('edit_supplier_asn_quantity', {
            'p_id':asn_id,'p_supplier':a['supplier_record_id'],'p_po':a['po_record_id'],
            'p_line':snap['line'],'p_code':a['material_code'],'p_ordered':snap['ordered'],
            'p_received':snap['received'],'p_stock_by_asn':snap['stock'],
            'p_revision':revision,'p_patch':patch,'p_actor':by,'p_reason':reason,
        }).execute().data
        return jsonify(success=True,item=result)
    except PermissionError as e:
        return jsonify(success=False,error=str(e)),401
    except ValueError as e:
        return jsonify(success=False,error=str(e)),400
    except Exception as e:
        if getattr(e,'code',None)=='P0001':
            return jsonify(success=False,error=getattr(e,'message','数量或状态已变化，请刷新重试')),409
        if getattr(e,'code',None) in ('PGRST202','42703'):
            return jsonify(success=False,error='数量编辑尚未启用，请由负责人执行 asn_quantity_edit.sql 后重试'),503
        return jsonify(success=False,error='数量保存失败，请刷新核对后重试'),503


# ---------- 内部端(ERP) ----------

@supplier_bp.route('/api/erp/asn/pending-count', methods=['GET'])
def erp_asn_pending_count():
    """待处理到货预告数(已申报+已发货,未收货)——导航红色角标用"""
    try:
        rows = _sb().table('supplier_asn').select('id,status') \
            .in_('status', ['已申报', '已发货']).execute().data or []
        n = len(rows)
        try:    # 代工厂退回预告(未接收)也算待处理
            n += len(_sb().table('subcontract_return').select('id')
                     .eq('status', '已申报').execute().data or [])
        except Exception:
            pass
        return jsonify({'success': True, 'count': n})
    except Exception as e:
        return jsonify({'success': False, 'count': 0, 'error': str(e)}), 200


@supplier_bp.route('/api/erp/asn/list', methods=['GET'])
def erp_asn_list():
    try:
        q = _sb().table('supplier_asn').select('*').order('created_at', desc=True).order('id', desc=True)
        rows = []
        while True:
            batch = q.range(len(rows), len(rows) + 499).execute().data or []
            if not batch:
                break
            rows.extend(batch)
        return jsonify({'success': True, 'items': [asn_with_ww(row) for row in rows]})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/erp/asn/<asn_id>/status', methods=['POST'])
def erp_asn_status(asn_id):
    d = request.get_json() or {}
    status = d.get('status')
    if status not in ('已收货', '已取消', '已申报', '已发货'):
        return jsonify({'success': False, 'error': '非法状态'}), 400
    try:
        patch = {'status': status}
        if status == '已收货':
            patch['received_at'] = datetime.now(_CN_TZ).isoformat()
        _sb().table('supplier_asn').update(patch).eq('id', asn_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/erp/supplier-accounts/list', methods=['GET'])
def erp_supplier_accounts():
    try:
        rows = _sb().table('supplier_accounts') \
            .select('id,username,supplier_record_id,supplier_name,active,created_at') \
            .order('created_at', desc=True).execute().data or []
        return jsonify({'success': True, 'items': rows})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/erp/supplier-accounts/create', methods=['POST'])
def erp_supplier_account_create():
    d = request.get_json() or {}
    username = str(d.get('username') or '').strip()
    password = str(d.get('password') or '')
    sid = str(d.get('supplier_record_id') or '').strip()
    sname = str(d.get('supplier_name') or '').strip()
    if not username or not password or not sid or not sname:
        return jsonify({'success': False, 'error': '账号/密码/供应商都必填'}), 400
    if len(password) < 6:
        return jsonify({'success': False, 'error': '密码至少6位'}), 400
    try:
        sb = _sb()
        exist = sb.table('supplier_accounts').select('id').eq('username', username).execute().data
        if exist:
            return jsonify({'success': False, 'error': '该账号名已存在'}), 400
        roles = [x for x in (d.get('roles') or DEFAULT_ROLES) if x in ALL_ROLES] or list(DEFAULT_ROLES)
        row = {
            'username': username,
            'password_hash': _hash_pw(password),
            'supplier_record_id': sid,
            'supplier_name': sname,
            'active': True,
            'roles': roles,
        }
        try:
            sb.table('supplier_accounts').insert(row).execute()
        except Exception:      # roles 列还没建 → 去掉重试
            row.pop('roles', None)
            sb.table('supplier_accounts').insert(row).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/erp/supplier-accounts/<acc_id>/reset', methods=['POST'])
def erp_supplier_account_reset(acc_id):
    d = request.get_json() or {}
    password = str(d.get('password') or '')
    if len(password) < 6:
        return jsonify({'success': False, 'error': '密码至少6位'}), 400
    try:
        _sb().table('supplier_accounts').update(
            {'password_hash': _hash_pw(password)}).eq('id', acc_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/erp/supplier-accounts/<acc_id>/toggle', methods=['POST'])
def erp_supplier_account_toggle(acc_id):
    try:
        sb = _sb()
        rows = sb.table('supplier_accounts').select('active').eq('id', acc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '账号不存在'}), 404
        sb.table('supplier_accounts').update({'active': not rows[0]['active']}).eq('id', acc_id).execute()
        return jsonify({'success': True, 'active': not rows[0]['active']})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/erp/supplier-accounts/<acc_id>/roles', methods=['POST'])
def erp_supplier_account_roles(acc_id):
    """改账号可见模块。body:{roles:[orders,finance,production]}"""
    d = request.get_json() or {}
    roles = [x for x in (d.get('roles') or []) if x in ALL_ROLES]
    if not roles:
        return jsonify({'success': False, 'error': '至少勾选一个模块'}), 400
    try:
        _sb().table('supplier_accounts').update({'roles': roles}).eq('id', acc_id).execute()
        return jsonify({'success': True, 'roles': roles})
    except Exception as e:
        msg = str(e)
        if 'roles' in msg and ('column' in msg.lower() or 'PGRST204' in msg):
            return jsonify({'success': False,
                            'error': '数据库还没有 roles 列,请先执行迁移SQL'}), 400
        return jsonify({'success': False, 'error': msg}), 500


@supplier_bp.route('/api/erp/supplier-accounts/<acc_id>/rename', methods=['POST'])
def erp_supplier_account_rename(acc_id):
    """改登录账号名(密码不变)。body:{username}"""
    d = request.get_json() or {}
    username = str(d.get('username') or '').strip()
    if not username:
        return jsonify({'success': False, 'error': '账号名不能为空'}), 400
    try:
        sb = _sb()
        dup = sb.table('supplier_accounts').select('id').eq('username', username).execute().data or []
        if any(x['id'] != acc_id for x in dup):
            return jsonify({'success': False, 'error': '该账号名已存在'}), 400
        sb.table('supplier_accounts').update({'username': username}).eq('id', acc_id).execute()
        return jsonify({'success': True, 'username': username})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supplier_bp.route('/api/supplier/iqc/<iqc_id>/export', methods=['GET'])
def supplier_iqc_export(iqc_id):
    """供应商下载自己那批货的IQC检验报告(只能下自己的单)"""
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'orders')
    if _deny:
        return _deny
    try:
        rows = _sb().table('iqc_inspection').select('asn_id').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        asn = _sb().table('supplier_asn').select('supplier_record_id')             .eq('id', rows[0].get('asn_id')).execute().data or []
        if not asn or asn[0].get('supplier_record_id') != ident['sid']:
            return jsonify({'success': False, 'error': '无权查看该检验单'}), 403
        from iqc_api import iqc_export
        return iqc_export(iqc_id)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


from asn_logistics import register_routes as register_logistics_routes
register_logistics_routes(supplier_bp)
