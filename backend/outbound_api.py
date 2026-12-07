"""出库申请 API

支持：
- 拉取客户/供应商列表
- 拉取仓库批次（已 JOIN 子件建档的厂家型号/料号/物料编号）
- 提交出库申请：在主表创建一条记录 + 在明细表创建 N 条记录
- 列表 / 详情 / 撤销 / 生成PDF
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
from batch_number import read_number, receipt_number, with_number, check_outbound
import os
import io
import json
import requests
from datetime import datetime
from pathlib import Path
from flask import Blueprint, request, jsonify, send_file
from jinja2 import Environment, FileSystemLoader
from master_data import reads_record, writes_tables

try:
    from weasyprint import HTML as WeasyHTML
    _WEASY_OK = True
except Exception:
    _WEASY_OK = False


outbound_bp = Blueprint('outbound', __name__)

# ---- 表 ID 配置（与 api.py 保持一致） ----
_ERP_APP_TOKEN       = site_config.get('ERP_APP_TOKEN')
_CUSTOMER_TABLE      = site_config.get('CUSTOMER_TABLE_ID')
_SUPPLIER_TABLE      = site_config.get('SUPPLIER_TABLE_ID')
_WAREHOUSE_TABLE     = site_config.get('WAREHOUSE_TABLE_ID')
_MATERIAL_PROFILE    = site_config.get('MATERIAL_PROFILE_ID')  # 子件建档
_OUTBOUND_MASTER     = site_config.get('OUTBOUND_MASTER_ID')  # 出库单主表
_OUTBOUND_DETAIL     = site_config.get('OUTBOUND_DETAIL_ID')  # 出库记录

# 撤销软删除标记（写入 备注 字段）
_REVOKED_PREFIX = '[已撤销]'


# =========================================================
# 共用辅助函数
# =========================================================

def _get_token():
    """获取 tenant_access_token"""
    app_id = os.getenv('FEISHU_APP_ID')
    app_secret = os.getenv('FEISHU_APP_SECRET')
    if not app_id or not app_secret:
        return None
    r = requests.post(
        'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        json={'app_id': app_id, 'app_secret': app_secret}
    )
    d = r.json()
    if d.get('code') != 0:
        return None
    return d.get('tenant_access_token')


def _list_records(table_id: str, token: str, page_size: int = 500) -> list:
    """拉取 Bitable 表的所有记录（自动翻页）"""
    from feishu_record_reader import list_records
    return list_records(_ERP_APP_TOKEN, table_id, token, page_size)


def _create_record(table_id: str, fields: dict, token: str) -> dict:
    """在 Bitable 表中新建一条记录"""
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records"
    r = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"fields": fields}
    )
    return r.json()


@reads_record('table_id', 'record_id')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _get_record(table_id: str, record_id: str, token: str):
    """读取 Bitable 单条记录（找不到时返回 None）"""
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records/{record_id}"
    r = requests.get(url, headers={"Authorization": f"Bearer {token}"})
    d = r.json()
    if d.get('code') == 0:
        return d.get('data', {}).get('record')
    return None


def _update_record(table_id: str, record_id: str, fields: dict, token: str) -> dict:
    """更新 Bitable 记录字段"""
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records/{record_id}"
    r = requests.put(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
        json={"fields": fields},
        timeout=15,
    )
    return r.json()


def _delete_record(table_id: str, record_id: str, token: str) -> dict:
    """删除 Bitable 记录"""
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records/{record_id}"
    r = requests.delete(
        url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=15,
    )
    return r.json()


def _upload_pdf_to_feishu(pdf_bytes: bytes, file_name: str, token: str) -> str:
    """上传 PDF 到飞书 Bitable 附件存储，返回 file_token"""
    url = "https://open.feishu.cn/open-apis/drive/v1/medias/upload_all"
    headers = {"Authorization": f"Bearer {token}"}
    files = {'file': (file_name, io.BytesIO(pdf_bytes), 'application/pdf')}
    data = {
        'file_name': file_name,
        'parent_type': 'bitable_file',
        'parent_node': _ERP_APP_TOKEN,
        'size': str(len(pdf_bytes)),
        'extra': json.dumps({"drive_route_token": _ERP_APP_TOKEN})
    }
    r = requests.post(url, headers=headers, files=files, data=data, timeout=60)
    result = r.json()
    if result.get('code') == 0:
        return result.get('data', {}).get('file_token', '')
    raise RuntimeError(f"PDF 上传飞书失败: {result.get('msg')}")


def _render_outbound_pdf(context: dict) -> bytes:
    """Jinja2 + WeasyPrint 渲染出库单 PDF"""
    if not _WEASY_OK:
        raise RuntimeError("WeasyPrint 未安装，无法生成 PDF")
    backend_path = Path(__file__).parent
    template_dir = backend_path / 'templates'
    env = Environment(loader=FileSystemLoader(str(template_dir)))
    env.globals.update(site_config.template_globals())
    template = env.get_template('outbound_slip.html')
    html_str = template.render(**context)
    base_url = f"file://{backend_path / 'fonts'}/"
    return WeasyHTML(string=html_str, base_url=base_url).write_pdf()


def _extract_text(val):
    """从飞书数组字段提取文本"""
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


def _extract_linked_ids(val) -> list:
    """从 SingleLink 字段取出 record_ids 列表"""
    if not isinstance(val, list):
        return []
    out = []
    for item in val:
        if isinstance(item, dict):
            out.extend(item.get('record_ids') or [])
    return out


def _erp_batches():
    """ERP 自有批次(只在 Supabase 记账、不建飞书记录)伪装成仓库表记录;失败返回空,绝不影响主流程"""
    try:
        from inv_ledger_api import erp_virtual_batches
        return erp_virtual_batches()
    except Exception:
        return []


# =========================================================
# 客户列表
# =========================================================

@outbound_bp.route('/api/erp/outbound/customers', methods=['GET'])
def list_outbound_customers():
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        records = _list_records(_CUSTOMER_TABLE, token)
        from master_data import disabled_ids, CUSTOMER
        off = disabled_ids(CUSTOMER)        # ERP 里停用的客户:开新单选不到
        customers = []
        for r in records:
            if r['record_id'] in off:
                continue
            f = r.get('fields', {})
            short_name = _extract_text(f.get('简称', ''))
            full_name  = _extract_text(f.get('全称', ''))
            contact    = _extract_text(f.get('人员', ''))
            display    = short_name or full_name or r['record_id']
            customers.append({
                'record_id': r['record_id'],
                'name':      display,
                'full_name': full_name or display,
                'contact':   contact,
            })
        customers.sort(key=lambda x: x['name'])
        return jsonify({'success': True, 'customers': customers})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# =========================================================
# 供应商列表
# =========================================================

@outbound_bp.route('/api/erp/outbound/suppliers', methods=['GET'])
def list_outbound_suppliers():
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        records = _list_records(_SUPPLIER_TABLE, token)
        suppliers = []
        for r in records:
            f = r.get('fields', {})
            name      = _extract_text(f.get('供应商厂家', '')).strip()
            full_name = _extract_text(f.get('供应商厂家名称', '')).strip()
            contact   = _extract_text(f.get('联系人', '')).strip()
            phone     = _extract_text(f.get('电话', '')).strip()
            email     = _extract_text(f.get('邮箱', '')).strip()
            category  = _extract_text(f.get('供应商类别', '')).strip()
            business  = _extract_text(f.get('主营业务范围', '')).strip()
            display   = name or full_name or r['record_id']
            suppliers.append({
                'record_id': r['record_id'],
                'name':      display,
                'full_name': full_name or display,
                'contact':   contact,
                'phone':     phone,
                'email':     email,
                'category':  category,
                'business':  business,
            })
        suppliers.sort(key=lambda x: x['name'])
        return jsonify({'success': True, 'suppliers': suppliers})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# =========================================================
# 仓库批次（JOIN 子件建档）
# =========================================================

_FACNO_CACHE = {'ts': 0, 'map': {}}


def _factory_no_map(token):
    """ZB物料编号 → 代工厂流转料号。

    出库明细里只存了「我们的料号」(ZB)，流转料号在子件建档表上。
    首次生成 PDF 时是前端把它带过来的，重新生成时前端不参与，
    所以必须在后端反查——否则重新生成的出库单这一列会变成「—」，
    代工厂拿到就没法按自己的编码入料。
    """
    import time
    if _FACNO_CACHE['map'] and time.time() - _FACNO_CACHE['ts'] < 300:
        return _FACNO_CACHE['map']
    m = {}
    try:
        for r in _list_records(_MATERIAL_PROFILE, token):
            f = r.get('fields', {})
            zb = _extract_text(f.get('物料编号', '')).strip()
            fno = _extract_text(f.get('代工厂流转料号', '')).strip()
            if zb and fno:
                m[zb] = fno
    except Exception:
        import traceback; traceback.print_exc()
        return _FACNO_CACHE['map']          # 查不到就用旧的,别让整张单生不出来
    _FACNO_CACHE.update(ts=time.time(), map=m)
    return m


@outbound_bp.route('/api/erp/outbound/warehouse-batches', methods=['GET'])
def list_warehouse_batches():
    """返回所有仓库批次，连同物料详情（厂家规格/料号/物料编号/服务项目/在库数量）"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    only_available = request.args.get('only_available', '1') == '1'

    try:
        # 子件建档表 → 建 record_id 索引
        material_records = _list_records(_MATERIAL_PROFILE, token)
        material_map = {}
        for m in material_records:
            mf = m.get('fields', {})
            material_map[m['record_id']] = {
                'record_id': m['record_id'],
                'material_name':    _extract_text(mf.get('物料名称', '')),
                'material_no':      _extract_text(mf.get('物料编号', '')),
                'manufacturer_spec': _extract_text(mf.get('生产厂家型号规格', '')),
                'factory_material_no': _extract_text(mf.get('代工厂流转料号', '')),
                'manufacturer_part_no': _extract_text(mf.get('生产厂家料号', '')),
            }

        # 仓库批次
        records = _list_records(_WAREHOUSE_TABLE, token) + _erp_batches()
        batches = []
        for r in records:
            f = r.get('fields', {})

            # 已撤销的入库批次：备注里有 [已撤销] 前缀，统一跳过
            # （撤销逻辑只改备注，不改在库数量，因此必须在这里过滤）
            if _REVOKED_PREFIX in _extract_text(f.get('批次备注', '')):
                continue

            material_link = f.get('物料', [])
            material_ids = _extract_linked_ids(material_link)
            material_rid = material_ids[0] if material_ids else ''

            in_stock_raw = f.get('在库数量', 0)
            try:
                in_stock = float(in_stock_raw) if in_stock_raw not in (None, '') else 0.0
            except (ValueError, TypeError):
                in_stock = 0.0

            if only_available and in_stock <= 0:
                continue

            m_info = material_map.get(material_rid, {})

            # 服务项目：仓库表中「关联产品」是 Lookup 类型，值是 [{'text': 'xxx'}]
            # 需要从「子件建档」的「关联产品」SingleLink 字段取 record_id
            # 或者从 仓库.关联产品 lookup 取名称显示
            service_project_text = _extract_text(f.get('关联产品', ''))
            # 从子件建档取服务项目 record_id（因为 仓库.关联产品 是 Lookup，没有 record_id）
            # 先查子件建档原始记录
            service_project_rid = ''
            if material_rid:
                m_raw = next((x for x in material_records if x['record_id'] == material_rid), None)
                if m_raw:
                    sp_link = m_raw.get('fields', {}).get('关联产品', [])
                    sp_ids = _extract_linked_ids(sp_link)
                    if sp_ids:
                        service_project_rid = sp_ids[0]

            batches.append({
                'batch_record_id':     r['record_id'],
                'batch_code':          _extract_text(f.get('库存编码', '')),
                'batch_number': receipt_number(_extract_text(f.get('库存编码')), _extract_text(f.get('批次备注')), _extract_text(f.get('备注'))),
                'material_record_id':  material_rid,
                'material_name':       m_info.get('material_name') or _extract_text(material_link),
                'material_no':         m_info.get('material_no', ''),
                'manufacturer_spec':   m_info.get('manufacturer_spec', ''),
                'factory_material_no': m_info.get('factory_material_no', ''),
                'service_project':     service_project_text,
                'service_project_record_id': service_project_rid,
                'in_stock':            in_stock,
                'supplier':            _extract_text(f.get('供应商', '')),
                'remark':              _extract_text(f.get('备注', '')),
                'erp_batch':           bool(f.get('_erp_batch')),   # ERP 自有批次(飞书无记录)
            })

        # 按在库数量倒序
        batches.sort(key=lambda x: (-x['in_stock'], x['batch_code']))
        return jsonify({'success': True, 'batches': batches})

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# =========================================================
# 生成出库单号
# =========================================================

def _generate_outbound_no(token: str) -> str:
    """生成 OUT-YYYYMMDD-NNN（当日流水自增）"""
    today_str = datetime.now().strftime('%Y%m%d')
    prefix = f"OUT-{today_str}-"
    try:
        records = _list_records(_OUTBOUND_MASTER, token)
    except Exception:
        records = []
    seqs = []
    for r in records:
        no = _extract_text(r.get('fields', {}).get('出库单号', ''))
        if no.startswith(prefix):
            tail = no[len(prefix):]
            try:
                seqs.append(int(tail))
            except ValueError:
                pass
    next_seq = (max(seqs) + 1) if seqs else 1
    return f"{prefix}{next_seq:03d}"


# =========================================================
# 提交出库申请
# =========================================================

@outbound_bp.route('/api/erp/outbound/submit', methods=['POST'])
@writes_tables('出库单头表', '出库记录', '仓库', 'INV出货单主表', 'INV出货明细')  # 写完把这几张表刷进副本(W2-1)
def submit_outbound():
    """
    Body:
    {
      "date_ms": 1775606400000,
      "purpose": "生产" | "出货" | ...,
      "customer_record_id": "rec...",   // 用途=出货 必填
      "supplier_record_id": "rec...",   // 用途≠出货 必填
      "receiver": "张三",
      "tracking_no": "...",
      "related_order": "...",
      "remark": "...",
      "items": [
        {
          "batch_record_id": "rec...",
          "material_record_id": "rec...",
          "service_project_record_id": "rec...",  // 可选
          "material_no": "ZB-000001",             // 用于填入「我们的料号」
          "manufacturer_spec": "ZZ-T250014A",     // 用于填入「工厂编号」
          "qty": 100
        },
        ...
      ]
    }
    """
    data = request.get_json() or {}
    data.pop('_ww_issue_lock', None)  # Only server-acquired leases may be released.
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    purpose = str(data.get('purpose', '')).strip()
    date_ms = data.get('date_ms')
    receiver = str(data.get('receiver', '')).strip()
    customer_rid = data.get('customer_record_id')
    supplier_rid = data.get('supplier_record_id')
    items = data.get('items') or []

    # 校验
    if not purpose:
        return jsonify({'success': False, 'error': '缺少用途分类'}), 400
    if not date_ms:
        return jsonify({'success': False, 'error': '缺少出库日期'}), 400
    if purpose == '出货' and not customer_rid:
        return jsonify({'success': False, 'error': '出货必须选择客户'}), 400
    # 报废没有真实收货方,不强制挂供应商(选了也照写,便于追责到来料厂商)
    if purpose not in ('出货', '报废') and not supplier_rid:
        return jsonify({'success': False, 'error': '非出货用途必须选择供应商'}), 400
    if not items:
        return jsonify({'success': False, 'error': '请至少添加一条出库明细'}), 400

    try:
        # 0) 查一次出库明细表 用途分类 字段的合法 SingleSelect 选项
        #    （明细表往往只配了几个选项，前端 PURPOSES 是 8 个；不在合法集就跳过写这个字段，
        #    避免飞书返回神秘的 Permission denied）
        def _purpose_options(table_id):
            opts = set()
            fr = requests.get(
                f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/fields",
                headers={"Authorization": f"Bearer {token}"}, timeout=15,
            ).json()
            for f in fr.get('data', {}).get('items') or [] or []:
                if f.get('field_name') == '用途分类' and f.get('type') == 3:
                    for opt in (f.get('property') or {}).get('options', []) or []:
                        n = opt.get('name')
                        if n:
                            opts.add(n)
                    break
            return opts

        detail_purpose_options = set()
        try:
            detail_purpose_options = _purpose_options(_OUTBOUND_DETAIL)
        except Exception:
            pass  # 取选项失败就保守处理：detail 不写 用途分类

        # 主表写用途没有跳过的余地（那是整张单的定性）：选项不存在时飞书会因
        # 自动新建选项被权限拒绝而整单失败,这里提前拦下并给出能操作的报错
        try:
            master_purpose_options = _purpose_options(_OUTBOUND_MASTER)
        except Exception:
            master_purpose_options = set()
        if master_purpose_options and purpose not in master_purpose_options:
            return jsonify({
                'success': False,
                'error': (f'用途「{purpose}」还不在飞书「出库单主表」的用途分类选项里。'
                          '请在飞书表格中给该单选字段添加此选项（主表和出库记录表都要加）后重试。'),
            }), 400

        # 1) 预检：扫一遍所有 item 对应的仓库批次
        #    要求每个批次：① 存在 ② 未撤销 ③ 在库数量 ≥ 出库数量
        #    同时从批次自身反查 物料 record_id（不信任前端发的 material_record_id，
        #    避免前端缓存旧批次时把错误的物料 ID 链上来导致 Permission denied）
        preflight_errors = []
        batch_cache = {}  # batch_rid -> {'stock', 'material_rid'}
        _erp_numbers = None
        _erp_bal = None   # ERP 自有批次余额,用到再查
        for idx, it in enumerate(items):
            batch_rid = it.get('batch_record_id')
            try:
                qty_num = float(it.get('qty') or 0)
            except (ValueError, TypeError):
                qty_num = 0
            if not batch_rid:
                if purpose != '出货' or str(it.get('material_no') or '').upper().startswith('ZB'):
                    preflight_errors.append({'index': idx, 'error': '原材料出库请选择库存批次'})
                else:
                    try:
                        check_outbound(it, '', False)
                    except ValueError as e:
                        preflight_errors.append({'index': idx, 'error': str(e)})
                # 保留非原材料出货的历史无批次调用。
                continue
            if qty_num <= 0:
                preflight_errors.append({'index': idx, 'error': '出库数量必须大于 0'})
                continue
            if str(batch_rid).startswith('erp:'):
                # ERP 自有批次(返修回货等):飞书没有这条记录,按 Supabase 流水余额校验
                if _erp_bal is None:
                    try:
                        from inv_ledger_api import erp_batch_balances
                        _erp_bal = erp_batch_balances()
                    except Exception:
                        _erp_bal = {}
                eb = _erp_bal.get(batch_rid)
                if not eb:
                    preflight_errors.append({'index': idx, 'error': f'ERP批次 {batch_rid} 不存在'})
                    continue
                if _erp_numbers is None:
                    _erp_numbers = {b['record_id']: receipt_number(_extract_text(b.get('fields', {}).get('库存编码')), _extract_text(b.get('fields', {}).get('批次备注')), _extract_text(b.get('fields', {}).get('备注'))) for b in _erp_batches()}
                if batch_rid not in _erp_numbers:
                    preflight_errors.append({'index': idx, 'error': '无法读取入库批号，请刷新后重试'})
                    continue
                try:
                    check_outbound(it, _erp_numbers[batch_rid], purpose != '出货' or str(eb.get('material_code') or '').upper().startswith('ZB'))
                except ValueError as e:
                    preflight_errors.append({'index': idx, 'error': str(e)})
                    continue
                cur = float(eb.get('qty_stock') or 0)
                if cur - qty_num < 0:
                    preflight_errors.append({'index': idx, 'batch_code': eb.get('batch_code'),
                                             'error': f'在库不足：当前 {cur},本次需出 {qty_num}'})
                    continue
                batch_cache[batch_rid] = {'stock': cur, 'outbound': float(eb.get('qty_out') or 0),
                                          'material_rid': eb.get('material_record_id') or '',
                                          'erp': True, 'batch_code': eb.get('batch_code')}
                continue
            batch = _get_record(_WAREHOUSE_TABLE, batch_rid, token)
            if not batch:
                preflight_errors.append({'index': idx, 'error': f'批次 {batch_rid} 不存在'})
                continue
            bf = batch.get('fields', {})
            if _REVOKED_PREFIX in _extract_text(bf.get('批次备注', '')):
                preflight_errors.append({
                    'index': idx,
                    'batch_code': _extract_text(bf.get('库存编码', '')),
                    'error': '该批次已撤销入库，不可出库',
                })
                continue
            try:
                check_outbound(it, receipt_number(_extract_text(bf.get('库存编码')), _extract_text(bf.get('批次备注')), _extract_text(bf.get('备注'))),
                               purpose != '出货' or str(it.get('material_no') or '').upper().startswith('ZB'))
            except ValueError as e:
                preflight_errors.append({'index': idx, 'error': str(e)})
                continue
            current_stock = 0.0
            try:
                raw = bf.get('在库数量', 0)
                current_stock = float(raw) if raw not in (None, '') else 0.0
            except (ValueError, TypeError):
                current_stock = 0.0
            if current_stock - qty_num < 0:
                preflight_errors.append({
                    'index': idx,
                    'batch_code': _extract_text(bf.get('库存编码', '')),
                    'error': f'在库不足：当前 {current_stock}，本次需出 {qty_num}',
                })
                continue
            # 从批次反查 物料 record_id（权威来源）
            mat_link_ids = _extract_linked_ids(bf.get('物料', []))
            mat_rid_from_batch = mat_link_ids[0] if mat_link_ids else ''
            # 当前 出库数量（用于累加）
            try:
                raw_out = bf.get('出库数量', 0)
                current_outbound = float(raw_out) if raw_out not in (None, '') else 0.0
            except (ValueError, TypeError):
                current_outbound = 0.0
            batch_cache[batch_rid] = {
                'stock': current_stock,
                'outbound': current_outbound,
                'material_rid': mat_rid_from_batch,
            }

        if preflight_errors:
            return jsonify({
                'success': False,
                'error': '提交前校验失败：存在不可出库的批次',
                'preflight_errors': preflight_errors,
            }), 400

        # 2) 生成出库单号
        if data.get('ww_order_id'):
            from ww_kitting_api import validate_issue
            try:
                validate_issue(data, batch_cache, token)
            except PermissionError as e:
                return jsonify(success=False, error=str(e)), 401
            except ValueError as e:
                return jsonify(success=False, error=str(e)), 400
        order_no = _generate_outbound_no(token)

        # 3) 构建并创建主记录
        master_fields = {
            '出库单号': order_no,
            '出库日期': int(date_ms),
            '用途分类': purpose,
            '收货人/对接人': receiver,
            '物流单号': str(data.get('tracking_no', '') or ''),
            '关联订单': str(data.get('related_order', '') or ''),
            '备注':    str(data.get('remark', '') or ''),
        }
        if purpose == '出货':
            master_fields['客户'] = [customer_rid]
        elif supplier_rid:
            master_fields['供应商'] = [supplier_rid]

        if data.get('ww_order_id'):
            master_fields['备注'] = '[WW发料待核对] ' + master_fields['备注']
        master_resp = _create_record(_OUTBOUND_MASTER, master_fields, token)
        if master_resp.get('code') != 0:
            return jsonify({
                'success': False,
                'error': f"主记录创建失败: {master_resp.get('msg')}"
            }), 500

        master_record_id = master_resp.get('data', {}).get('record', {}).get('record_id', '')

        # 4) 逐条创建明细 + 扣减仓库在库数量
        detail_results = []
        detail_errors = []
        stock_warnings = []  # 库存扣减失败但 detail 已创建的情况（理论上极少）
        for idx, it in enumerate(items):
            qty = it.get('qty')
            try:
                qty_num = float(qty) if qty is not None else 0
            except (ValueError, TypeError):
                qty_num = 0

            batch_rid = it.get('batch_record_id')
            cached = batch_cache.get(batch_rid) if batch_rid else None
            # 物料 record_id 优先从批次反查（权威来源），前端的 material_record_id 仅作 fallback
            mat_rid_canonical = (cached or {}).get('material_rid') or it.get('material_record_id')

            detail_fields = {
                '出库编号':  order_no,
                '出库数量':  qty_num,
                '出库日期':  int(date_ms),
                '备注':      with_number(data.get('remark'), it.get('batch_number'), allow_stored=True),
                '关联出库单号': order_no,
                '我们的料号': str(it.get('material_no', '') or ''),
                '工厂编号':   str(it.get('manufacturer_spec', '') or ''),
            }
            # 仅当明细表的 用途分类 SingleSelect 包含该值时才写入；否则跳过
            # （飞书对非法 SingleSelect 选项返回 Permission denied，迷之错误码）
            if purpose and (not detail_purpose_options or purpose in detail_purpose_options):
                detail_fields['用途分类'] = purpose
            if mat_rid_canonical:
                detail_fields['物料'] = [mat_rid_canonical]
            if it.get('service_project_record_id'):
                detail_fields['服务项目'] = [it['service_project_record_id']]
            if batch_rid and not str(batch_rid).startswith('erp:'):
                detail_fields['关联仓库批次'] = [batch_rid]
            elif batch_rid:
                # ERP 自有批次在飞书里没有记录可 link,批次号写进备注;扣库存靠流水(ledger_outbound 带 erp: 键)
                detail_fields['备注'] = (detail_fields.get('备注', '') +
                                       f" [ERP自有批次 {(cached or {}).get('batch_code') or batch_rid}]").strip()

            resp = _create_record(_OUTBOUND_DETAIL, detail_fields, token)
            if resp.get('code') != 0:
                detail_errors.append({
                    'index': idx,
                    'error': resp.get('msg'),
                    'batch_record_id': batch_rid,
                    'material_record_id_used': mat_rid_canonical,
                    'material_record_id_from_frontend': it.get('material_record_id'),
                })
                continue

            detail_results.append(resp.get('data', {}).get('record', {}).get('record_id', ''))

            # 双写:进销存流水影子账(失败不影响主流程,sync会兜底补齐)
            try:
                from inv_ledger_api import ledger_outbound, out_party
                _d_rid = resp.get('data', {}).get('record', {}).get('record_id', '')
                if _d_rid:
                    ledger_outbound(_d_rid, qty_num, outbound_no=order_no,
                                    happened_ms=int(date_ms),
                                    batch_record_id=batch_rid,
                                    material_record_id=mat_rid_canonical,
                                    remark=with_number(data.get('remark'), it.get('batch_number'), allow_stored=True),
                                    order_no=master_fields.get('关联订单', ''),
                                    counterparty=out_party(data.get('customer_name') if purpose == '出货' else '',
                                                           data.get('supplier_name') if purpose != '出货' else ''))
            except Exception:
                import traceback; traceback.print_exc()

            # detail 创建成功 → 同时维护 在库数量(-) 和 出库数量(+)
            if batch_rid and cached and not cached.get('erp'):
                new_stock = cached['stock'] - qty_num
                new_outbound = cached['outbound'] + qty_num
                upd = _update_record(
                    _WAREHOUSE_TABLE, batch_rid,
                    {'在库数量': new_stock, '出库数量': new_outbound},
                    token,
                )
                if upd.get('code') == 0:
                    cached['stock'] = new_stock
                    cached['outbound'] = new_outbound
                else:
                    stock_warnings.append({
                        'batch_record_id': batch_rid,
                        'attempted_decrement': qty_num,
                        'msg': upd.get('msg'),
                    })

        # 提交成功后，立刻生成 PDF 并上传飞书主记录的「PDF文件」字段
        pdf_warning = ''
        try:
            pdf_items = []
            for it in items:
                try:
                    qty_v = float(it.get('qty') or 0)
                    qty_disp = int(qty_v) if qty_v == int(qty_v) else qty_v
                except (ValueError, TypeError):
                    qty_disp = 0
                pdf_items.append({
                    'material_name':       it.get('material_name_text', '') or '',
                    'batch_code':          it.get('batch_code', '') or '',
                    'batch_number': it.get('batch_number') or '',
                    'material_no':         it.get('material_no', '') or '',
                    'manufacturer_spec':   it.get('manufacturer_spec', '') or '',
                    'factory_material_no': it.get('factory_material_no', '') or '',
                    'service_project':     it.get('service_project_text', '') or '',
                    'qty':                 qty_disp,
                })

            from datetime import datetime as _dt
            if date_ms:
                date_str_pdf = _dt.fromtimestamp(int(date_ms) / 1000).strftime('%Y-%m-%d')
            else:
                date_str_pdf = ''
            is_shipping = purpose == '出货'
            party_name = ''
            if is_shipping and customer_rid:
                # 简单处理：无法在此拿到客户名，前端可以传过来（不必须）
                party_name = str(data.get('customer_name', '') or '')
            elif not is_shipping and supplier_rid:
                party_name = str(data.get('supplier_name', '') or '')

            ctx = {
                'order_no': order_no,
                'date_str': date_str_pdf,
                'purpose': purpose,
                'is_shipping': is_shipping,
                'party_name': party_name,
                'receiver': receiver,
                'tracking_no': str(data.get('tracking_no', '') or ''),
                'related_order': str(data.get('related_order', '') or ''),
                'remark': str(data.get('remark', '') or ''),
                'items': pdf_items,
                'generated_at': _dt.now().strftime('%Y-%m-%d %H:%M'),
            }
            pdf_bytes = _render_outbound_pdf(ctx)
            file_name = f"出库单_{order_no}.pdf"
            file_token = _upload_pdf_to_feishu(pdf_bytes, file_name, token)
            if master_record_id and file_token:
                _update_record(
                    _OUTBOUND_MASTER,
                    master_record_id,
                    {'PDF文件': [{'file_token': file_token}]},
                    token,
                )
        except Exception as pe:
            import traceback; traceback.print_exc()
            pdf_warning = f'PDF 生成或上传失败: {str(pe)}'

        if data.get('ww_order_id') and not detail_errors and not stock_warnings:
            cleared = _update_record(_OUTBOUND_MASTER, master_record_id,
                                     {'备注': str(data.get('remark') or '')}, token)
            if cleared.get('code') != 0:
                stock_warnings.append({'msg': '发料已写入，关联确认状态更新失败，请核对出库记录，勿重复提交'})
        return jsonify({
            'success': True,
            'order_no': order_no,
            'master_record_id': master_record_id,
            'detail_record_ids': detail_results,
            'detail_errors': detail_errors,
            'stock_warnings': stock_warnings,
            'pdf_warning': pdf_warning,
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


    finally:
        if data.get('_ww_issue_lock'):
            try:
                from ww_kitting_api import release_issue
                release_issue(data)
            except Exception:
                # Fail closed: an administrator must reconcile before unlocking.
                import logging
                logging.getLogger(__name__).error('WW issue lock release failed; reconciliation required')


# =========================================================
# 出库单列表
# =========================================================

@outbound_bp.route('/api/erp/outbound/list', methods=['GET'])
def list_outbound():
    """返回所有出库单主记录，附带明细条数/总数量/PDF 状态"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        masters = _list_records(_OUTBOUND_MASTER, token)
        details = _list_records(_OUTBOUND_DETAIL, token)

        # 每条出库明细已被开票多少 + 被哪几张 INV 开的
        # （由未撤销 INV 明细的「关联出库记录」反查，不存冗余字段）
        invoiced = {}
        inv_by_detail = {}     # 出库明细 record_id -> [{invoice_no, qty, pdf...}]
        invoice_links_complete = True
        try:
            _INV_M = site_config.get('INVOICE_MASTER_ID')
            _INV_D = site_config.get('INVOICE_DETAIL_ID')
            def _ftok(v):
                return v[0].get('file_token', '') if isinstance(v, list) and v and isinstance(v[0], dict) else ''
            _mf = {}
            for m in _list_records(_INV_M, token):
                f = m.get('fields', {})
                if _REVOKED_PREFIX in _extract_text(f.get('备注', '')):
                    continue
                _mf[m['record_id']] = {
                    'invoice_no': _extract_text(f.get('INVOICE号', '')),
                    'date_ms':    f.get('出货日期'),
                    'inv_pdf':    _ftok(f.get('INVOICE_PDF')),
                    'pl_pdf':     _ftok(f.get('PL_PDF')),
                }
            for d in _list_records(_INV_D, token):
                df = d.get('fields', {})
                if _REVOKED_PREFIX in _extract_text(df.get('备注', '')):
                    continue
                mids = _extract_linked_ids(df.get('关联出货单', []))
                if not mids or mids[0] not in _mf:
                    continue
                info = _mf[mids[0]]
                try:
                    q = float(df.get('数量', 0) or 0)
                except (ValueError, TypeError):
                    q = 0
                for od in _extract_linked_ids(df.get('关联出库记录', [])):
                    invoiced[od] = invoiced.get(od, 0) + q
                    lst = inv_by_detail.setdefault(od, [])
                    hit = next((x for x in lst if x['invoice_no'] == info['invoice_no']), None)
                    if hit:
                        hit['qty'] += q
                    else:
                        lst.append({**info, 'qty': q})
        except Exception:
            invoice_links_complete = False
            import traceback; traceback.print_exc()

        # 预索引：按出库单号分组明细
        detail_by_no: dict = {}
        for d in details:
            df = d.get('fields', {})
            no = _extract_text(df.get('关联出库单号', '')) or _extract_text(df.get('出库编号', ''))
            if not no:
                continue
            detail_by_no.setdefault(no, []).append(d)

        result = []
        for r in masters:
            f = r.get('fields', {})
            order_no = _extract_text(f.get('出库单号', ''))
            date_ms = f.get('出库日期')
            purpose = _extract_text(f.get('用途分类', ''))

            customer_name = _extract_text(f.get('客户', ''))
            supplier_name = _extract_text(f.get('供应商', ''))
            receiver = _extract_text(f.get('收货人/对接人', ''))
            tracking_no = _extract_text(f.get('物流单号', ''))
            related_order = _extract_text(f.get('关联订单', ''))
            remark = _extract_text(f.get('备注', ''))

            pdf_list = f.get('PDF文件', [])
            has_pdf = isinstance(pdf_list, list) and len(pdf_list) > 0
            pdf_file_token = ''
            if has_pdf and isinstance(pdf_list[0], dict):
                pdf_file_token = pdf_list[0].get('file_token', '')

            related_details = detail_by_no.get(order_no, [])
            total_qty = 0
            inv_qty = 0
            items_brief = []
            invoices = []          # 这张出库单被哪几张 INV 开掉了
            for d in related_details:
                for iv in inv_by_detail.get(d['record_id'], []):
                    hit = next((x for x in invoices if x['invoice_no'] == iv['invoice_no']), None)
                    if hit:
                        hit['qty'] += iv['qty']
                    else:
                        invoices.append(dict(iv))
            for d in related_details:
                df = d.get('fields', {})
                try:
                    q = float(df.get('出库数量', 0) or 0)
                except (ValueError, TypeError):
                    q = 0
                total_qty += q
                inv_qty += invoiced.get(d['record_id'], 0)
                items_brief.append({
                    'name':        _extract_text(df.get('物料', '')),
                    'material_no': _extract_text(df.get('我们的料号', '')),
                    'batch_code':  _extract_text(df.get('关联仓库批次', '')),
                    'batch_number': read_number(_extract_text(df.get('备注'))),
                    'service':     _extract_text(df.get('服务项目', '')),
                    'qty':         q,
                })

            is_revoked = _REVOKED_PREFIX in (remark or '')
            result.append({
                'master_record_id': r['record_id'],
                'order_no':         order_no,
                'date_ms':          date_ms,
                'purpose':          purpose,
                'customer':         customer_name,
                'supplier':         supplier_name,
                'party':            customer_name or supplier_name,
                'receiver':         receiver,
                'tracking_no':      tracking_no,
                'related_order':    related_order,
                'remark':           remark,
                'detail_count':     len(related_details),
                'total_qty':        total_qty,
                # 开票情况（仅出货类有意义）
                'invoiced_qty':     round(inv_qty, 3),
                'uninvoiced_qty':   round(max(total_qty - inv_qty, 0), 3),
                'invoice_status':   ('已开票' if total_qty > 0 and inv_qty >= total_qty - 1e-6
                                     else ('部分开票' if inv_qty > 0 else '未开票')),
                'invoices':         sorted(invoices, key=lambda x: x['invoice_no']),
                'items':            items_brief,
                'has_pdf':          has_pdf,
                'pdf_file_token':   pdf_file_token,
                'is_revoked':       is_revoked,
            })

        result.sort(key=lambda x: x['order_no'], reverse=True)
        return jsonify({'success': True, 'orders': result, 'invoice_links_complete': invoice_links_complete})

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# =========================================================
# 出库单详情
# =========================================================

@outbound_bp.route('/api/erp/outbound/detail', methods=['GET'])
def get_outbound_detail():
    master_rid = request.args.get('master_record_id')
    if not master_rid:
        return jsonify({'success': False, 'error': '缺少 master_record_id'}), 400
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_OUTBOUND_MASTER}/records/{master_rid}"
        r = requests.get(url, headers={"Authorization": f"Bearer {token}"})
        d = r.json()
        if d.get('code') != 0:
            return jsonify({'success': False, 'error': f"读取主记录失败: {d.get('msg')}"}), 404
        master_record = d.get('data', {}).get('record', {})
        master_fields = master_record.get('fields', {})
        order_no = _extract_text(master_fields.get('出库单号', ''))

        all_details = _list_records(_OUTBOUND_DETAIL, token)
        _facno = _factory_no_map(token)
        items = []
        for dr in all_details:
            df = dr.get('fields', {})
            no = _extract_text(df.get('关联出库单号', '')) or _extract_text(df.get('出库编号', ''))
            if no != order_no:
                continue
            try:
                qty = float(df.get('出库数量', 0) or 0)
            except (ValueError, TypeError):
                qty = 0
            items.append({
                'detail_record_id':    dr['record_id'],
                'material_name':       _extract_text(df.get('物料', '')),
                'batch_code':          _extract_text(df.get('关联仓库批次', '')),
                'batch_number': read_number(_extract_text(df.get('备注'))),
                'material_no':         _extract_text(df.get('我们的料号', '')),
                'manufacturer_spec':   _extract_text(df.get('工厂编号', '')),
                'factory_material_no': _facno.get(
                    _extract_text(df.get('我们的料号', '')).strip(), ''),
                'service_project':     _extract_text(df.get('服务项目', '')),
                'qty':                 qty,
                'remark':              _extract_text(df.get('备注', '')),
            })

        return jsonify({
            'success': True,
            'master': {
                'master_record_id': master_rid,
                'order_no':         order_no,
                'date_ms':          master_fields.get('出库日期'),
                'purpose':          _extract_text(master_fields.get('用途分类', '')),
                'customer':         _extract_text(master_fields.get('客户', '')),
                'supplier':         _extract_text(master_fields.get('供应商', '')),
                'receiver':         _extract_text(master_fields.get('收货人/对接人', '')),
                'tracking_no':      _extract_text(master_fields.get('物流单号', '')),
                'related_order':    _extract_text(master_fields.get('关联订单', '')),
                'remark':           _extract_text(master_fields.get('备注', '')),
                'has_pdf':          bool(master_fields.get('PDF文件')),
            },
            'items': items,
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# =========================================================
# 撤销（软删除：在 备注 字段打 [已撤销] 标记）
# =========================================================

@outbound_bp.route('/api/erp/outbound/revoke', methods=['POST'])
@writes_tables('出库单头表', '出库记录', '仓库', 'INV出货单主表', 'INV出货明细')  # 写完把这几张表刷进副本(W2-1)
def revoke_outbound():
    data = request.get_json() or {}
    master_rid = data.get('master_record_id')
    if not master_rid:
        return jsonify({'success': False, 'error': '缺少 master_record_id'}), 400
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 读主记录
        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_OUTBOUND_MASTER}/records/{master_rid}"
        r = requests.get(url, headers={"Authorization": f"Bearer {token}"})
        master_data = r.json()
        if master_data.get('code') != 0:
            return jsonify({'success': False, 'error': '主记录不存在'}), 404
        master_fields = master_data.get('data', {}).get('record', {}).get('fields', {})
        order_no = _extract_text(master_fields.get('出库单号', ''))
        original_remark = _extract_text(master_fields.get('备注', ''))

        if _REVOKED_PREFIX in original_remark:
            return jsonify({
                'success': False,
                'error': '该出库单已撤销，无法再次撤销',
            }), 400

        ts = datetime.now().strftime('%Y-%m-%d %H:%M')
        new_remark = f"{_REVOKED_PREFIX} 撤销于 {ts} · {original_remark}".strip(' ·')

        # 更新主记录（打已撤销标记）
        upd = _update_record(
            _OUTBOUND_MASTER,
            master_rid,
            {'备注': new_remark},
            token,
        )
        if upd.get('code') != 0:
            return jsonify({
                'success': False,
                'error': f"主记录标记撤销失败: {upd.get('msg')}",
            }), 500

        # 明细也打标记 + 把扣掉的库存加回到对应仓库批次
        all_details = _list_records(_OUTBOUND_DETAIL, token)
        detail_errors = []
        marked_details = 0
        restock_results = []  # [{batch_rid, added}]
        restock_errors = []
        for dr in all_details:
            df = dr.get('fields', {})
            no = _extract_text(df.get('关联出库单号', '')) or _extract_text(df.get('出库编号', ''))
            if no != order_no:
                continue
            d_remark = _extract_text(df.get('备注', ''))
            already_revoked = _REVOKED_PREFIX in d_remark

            # 先标记 detail 已撤销（幂等）
            if already_revoked:
                marked_details += 1
            else:
                new_d_remark = f"{_REVOKED_PREFIX} 撤销于 {ts} · {d_remark}".strip(' ·')
                d_resp = _update_record(
                    _OUTBOUND_DETAIL, dr['record_id'], {'备注': new_d_remark}, token
                )
                if d_resp.get('code') == 0:
                    marked_details += 1
                else:
                    detail_errors.append({'record_id': dr['record_id'], 'msg': d_resp.get('msg')})
                    continue  # 没标成功就别加库存了，避免重复加

            # 加回库存（仅对原本未撤销的明细生效，幂等保护）
            if already_revoked:
                continue
            batch_ids = _extract_linked_ids(df.get('关联仓库批次', []))
            if not batch_ids:
                continue
            batch_rid = batch_ids[0]
            try:
                qty_back = float(df.get('出库数量', 0) or 0)
            except (ValueError, TypeError):
                qty_back = 0
            if qty_back <= 0:
                continue

            batch = _get_record(_WAREHOUSE_TABLE, batch_rid, token)
            if not batch:
                restock_errors.append({'batch_rid': batch_rid, 'error': '批次不存在'})
                continue
            bf = batch.get('fields', {})
            try:
                cur_stock = float(bf.get('在库数量', 0) or 0)
            except (ValueError, TypeError):
                cur_stock = 0
            try:
                cur_outbound = float(bf.get('出库数量', 0) or 0)
            except (ValueError, TypeError):
                cur_outbound = 0
            new_stock = cur_stock + qty_back
            new_outbound = max(0.0, cur_outbound - qty_back)  # 防御：不允许负
            upd = _update_record(
                _WAREHOUSE_TABLE, batch_rid,
                {'在库数量': new_stock, '出库数量': new_outbound},
                token,
            )
            if upd.get('code') == 0:
                restock_results.append({
                    'batch_record_id': batch_rid,
                    'batch_code': _extract_text(bf.get('库存编码', '')),
                    'added': qty_back,
                    'new_stock': new_stock,
                    'new_outbound': new_outbound,
                })
            else:
                restock_errors.append({
                    'batch_rid': batch_rid,
                    'attempted_add': qty_back,
                    'msg': upd.get('msg'),
                })

        # 双写:流水影子账同步冲销该出库单全部明细(顺带补上关联订单/领料方)
        try:
            from inv_ledger_api import ledger_revoke_outbound, out_party
            ledger_revoke_outbound(outbound_no=order_no,  # 这里的 order_no 是出库单号
                                   order_no=_extract_text(master_fields.get('关联订单', '')),
                                   counterparty=out_party(_extract_text(master_fields.get('客户', '')),
                                                          _extract_text(master_fields.get('供应商', ''))))
        except Exception:
            import traceback; traceback.print_exc()

        return jsonify({
            'success': True,
            'order_no': order_no,
            'marked_details': marked_details,
            'detail_errors': detail_errors,
            'restock_results': restock_results,
            'restock_errors': restock_errors,
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# =========================================================
# 生成 PDF + 上传飞书 + 回写「PDF文件」字段
# =========================================================

@outbound_bp.route('/api/erp/outbound/generate-pdf', methods=['POST'])
@writes_tables('出库单头表')  # 写完把这几张表刷进副本(W2-1)
def generate_outbound_pdf():
    body = request.get_json() or {}
    master_rid = body.get('master_record_id')
    if not master_rid:
        return jsonify({'success': False, 'error': '缺少 master_record_id'}), 400

    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        # 读主记录
        mr = requests.get(
            f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_OUTBOUND_MASTER}/records/{master_rid}",
            headers={"Authorization": f"Bearer {token}"}
        ).json()
        if mr.get('code') != 0:
            return jsonify({'success': False, 'error': '主记录不存在'}), 404
        master_fields = mr.get('data', {}).get('record', {}).get('fields', {})
        order_no = _extract_text(master_fields.get('出库单号', ''))
        purpose = _extract_text(master_fields.get('用途分类', ''))
        is_shipping = purpose == '出货'

        date_ms = master_fields.get('出库日期')
        try:
            date_str = datetime.fromtimestamp(int(date_ms) / 1000).strftime('%Y-%m-%d') if date_ms else ''
        except Exception:
            date_str = ''

        customer = _extract_text(master_fields.get('客户', ''))
        supplier = _extract_text(master_fields.get('供应商', ''))

        all_details = _list_records(_OUTBOUND_DETAIL, token)
        _facno = _factory_no_map(token)
        items = []
        for dr in all_details:
            df = dr.get('fields', {})
            no = _extract_text(df.get('关联出库单号', '')) or _extract_text(df.get('出库编号', ''))
            if no != order_no:
                continue
            try:
                qty = float(df.get('出库数量', 0) or 0)
                qty_disp = int(qty) if qty == int(qty) else qty
            except (ValueError, TypeError):
                qty_disp = 0
            items.append({
                'material_name':       _extract_text(df.get('物料', '')),
                'batch_code':          _extract_text(df.get('关联仓库批次', '')),
                'batch_number': read_number(_extract_text(df.get('备注'))),
                'material_no':         _extract_text(df.get('我们的料号', '')),
                'manufacturer_spec':   _extract_text(df.get('工厂编号', '')),
                'factory_material_no': _facno.get(
                    _extract_text(df.get('我们的料号', '')).strip(), ''),
                'service_project':     _extract_text(df.get('服务项目', '')),
                'qty':                 qty_disp,
            })

        if not items:
            return jsonify({'success': False, 'error': '该出库单暂无明细，无法生成 PDF'}), 400

        context = {
            'order_no': order_no,
            'date_str': date_str,
            'purpose':  purpose,
            'is_shipping': is_shipping,
            'party_name':  customer if is_shipping else supplier,
            'receiver':    _extract_text(master_fields.get('收货人/对接人', '')),
            'tracking_no': _extract_text(master_fields.get('物流单号', '')),
            'related_order': _extract_text(master_fields.get('关联订单', '')),
            'remark':      _extract_text(master_fields.get('备注', '')),
            'items':       items,
            'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        }
        pdf_bytes = _render_outbound_pdf(context)

        file_name = f"出库单_{order_no}.pdf"
        file_token = _upload_pdf_to_feishu(pdf_bytes, file_name, token)

        upd = _update_record(
            _OUTBOUND_MASTER,
            master_rid,
            {'PDF文件': [{'file_token': file_token}]},
            token,
        )
        if upd.get('code') != 0:
            return jsonify({
                'success': False,
                'error': f"PDF 已生成但回写飞书失败: {upd.get('msg')}",
                'file_token': file_token,
            }), 500

        return jsonify({
            'success': True,
            'order_no': order_no,
            'file_token': file_token,
            'file_name': file_name,
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# =========================================================
# PDF 下载（透传）
# =========================================================

@outbound_bp.route('/api/erp/outbound/download-pdf', methods=['GET'])
def download_outbound_pdf():
    """
    下载飞书 Bitable 附件 PDF。
    飞书要求对 bitable 附件使用 batch_get_tmp_download_url + extra 参数
    获取临时下载链接后再下载。
    """
    file_token = request.args.get('file_token')
    if not file_token:
        return jsonify({'success': False, 'error': '缺少 file_token'}), 400
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 方式1：用 batch_get_tmp_download_url + extra 拿临时 URL
        extra = json.dumps({'bitablePerm': {'tableId': _OUTBOUND_MASTER, 'rev': 0}})
        tmp_resp = requests.get(
            'https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
            headers={'Authorization': f'Bearer {token}'},
            params={'file_tokens': file_token, 'extra': extra},
            timeout=30,
        )
        tmp_data = tmp_resp.json()
        tmp_url = ''
        if tmp_data.get('code') == 0:
            urls = tmp_data.get('data', {}).get('tmp_download_urls', [])
            if urls:
                tmp_url = urls[0].get('tmp_download_url', '')

        if tmp_url:
            dl = requests.get(tmp_url, timeout=60)
            if dl.status_code == 200:
                return send_file(
                    io.BytesIO(dl.content),
                    mimetype='application/pdf',
                    as_attachment=False,
                    download_name=f'outbound_{file_token}.pdf',
                )

        # 方式2（兜底）：直接 download + extra header
        r = requests.get(
            f'https://open.feishu.cn/open-apis/drive/v1/medias/{file_token}/download',
            headers={'Authorization': f'Bearer {token}'},
            params={'extra': extra},
            stream=True,
            timeout=60,
        )
        if r.status_code != 200:
            return jsonify({
                'success': False,
                'error': f'下载失败: {r.status_code} · {r.text[:200]}',
                'tmp_api_resp': tmp_data,
            }), 500
        return send_file(
            io.BytesIO(r.content),
            mimetype='application/pdf',
            as_attachment=False,
            download_name=f'outbound_{file_token}.pdf',
        )
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
