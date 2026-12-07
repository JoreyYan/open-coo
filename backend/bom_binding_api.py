"""BOM 位置绑定 API（P1：产品 → BOM位置 → 子件编码）

- 产品列表：读飞书「产品型号」(PRODUCT_TABLE_ID)
- 子件选择器：读飞书「子件建档」(SUBITEM_TABLE_ID)，编码 ZB-xxx
- 绑定关系：存 Supabase bom_position / bom_position_subitem
  位置 = 一个核心料槽位(磁芯位/绕组PCB位)；位置下挂的多个子件=替代/多源(库存取合计)。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import math
import re
import requests
from flask import Blueprint, request, jsonify
from infrastructure.supabase_client import SupabaseManager
from master_data import reads_table

bom_bp = Blueprint('bom_binding', __name__)

_ERP = site_config.get('ERP_APP_TOKEN')
_PRODUCT = site_config.get('PRODUCT_TABLE_ID')   # 产品型号
_SUBITEM = site_config.get('SUBITEM_TABLE_ID')   # 子件建档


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


def _txt(v):
    if v is None: return ''
    if isinstance(v, str): return v
    if isinstance(v, (int, float)): return str(v)
    if isinstance(v, list):
        return ','.join((it.get('text') or it.get('name') or '') if isinstance(it, dict) else str(it) for it in v)
    if isinstance(v, dict): return v.get('text') or v.get('name') or ''
    return str(v)


class BomTargetError(ValueError):
    """A BOM target cannot be selected uniquely from the current master records."""

    def __init__(self, message, status=409, **details):
        super().__init__(message)
        self.status, self.details = status, details


def _target_error(error):
    return jsonify(success=False, error=str(error), effect_state='not_started', **error.details), error.status


def _master_rows(table):
    from master_data import authority, native_records
    if authority() == 'md':
        return native_records(table)
    token = _token()
    if not token:
        raise BomTargetError('主数据档案暂不可读，未修改BOM', 503)
    return _list_records(table, token)


def _product_catalog():
    from master_data import disabled_ids
    disabled = disabled_ids(_PRODUCT)
    return [{'id': row['record_id'], 'name': _txt(row.get('fields', {}).get('产品名称')).strip(),
             'code': (_txt(row.get('fields', {}).get('产品料号'))
                      or _txt(row.get('fields', {}).get('手动料号'))).strip()}
            for row in _master_rows(_PRODUCT) if row.get('record_id') not in disabled]


def _product_identity(values):
    """Resolve exact record ID, code or unique name; never infer a product from a similar name."""
    rid = values.get('product_id') or values.get('product_feishu_id')
    if values.get('product_id') and values.get('product_feishu_id') and values['product_id'] != values['product_feishu_id']:
        raise BomTargetError('product_id与product_feishu_id不一致')
    name = values.get('product_name')
    code = values.get('product_code')
    if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in (rid, name, code)):
        raise BomTargetError('产品ID、料号和名称须为非空文本', 400)
    if not any((rid, code, name)):
        raise BomTargetError('请提供准确product_id、product_code或产品名称', 400)
    rows = [row for row in _product_catalog() if row['name'] and row['id']]
    candidates = [row for row in rows if (row['id'] == rid if rid else row['code'] == code if code else row['name'] == name)]
    if len(candidates) != 1:
        raise BomTargetError('产品记录不唯一或已停用，请核对后明确product_id',
                             product_candidates=candidates, requires_product_selection=True)
    product = candidates[0]
    if (code and product['code'] != code) or (name and product['name'] != name):
        raise BomTargetError('产品ID、料号或名称不属于同一记录，未修改BOM', product_candidates=candidates)
    return product


def _positive_quantity(value, field='unit_qty', zero=False):
    if isinstance(value, bool) or value is None or value == '':
        raise BomTargetError(f'{field}须为明确数值，不能把空值或文字用量默认成1', 400)
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise BomTargetError(f'{field}须为明确数值；长度、重量及其单位应先核对', 400) from None
    if not math.isfinite(number) or number < 0 or (not zero and number == 0):
        raise BomTargetError(f'{field}须为有限的{"非负" if zero else "正"}数', 400)
    return number


def _position(sb, pos_id, values=None):
    rows = sb.table('bom_position').select('*').eq('id', pos_id).execute().data or []
    if len(rows) != 1:
        raise BomTargetError('BOM位置不存在或不唯一', 404)
    row = rows[0]
    values = values or {}
    selectors = {key: values[key] for key in ('product_id', 'product_feishu_id', 'product_code', 'product_name') if key in values}
    if selectors:
        product = _product_identity(selectors)
        if row.get('product_feishu_id') != product['id']:
            raise BomTargetError('位置未绑定到所选产品ID；历史名称候选不能自动改归属',
                                 position_id=pos_id, current_product_id=row.get('product_feishu_id'), requested_product=product)
    return row


def _material(code, name=None, record_id=None):
    if not isinstance(code, str) or not re.fullmatch(r'ZB-\d{6}', code):
        raise BomTargetError('须提供正式ZB子件编码，不能将ZBR请购编号挂入BOM', 400)
    from master_data import disabled_ids
    disabled = disabled_ids(_SUBITEM)
    matches = [row for row in _master_rows(_SUBITEM) if row.get('record_id') not in disabled
               and _txt(row.get('fields', {}).get('物料编号')).strip() == code]
    if record_id:
        matches = [row for row in matches if row.get('record_id') == record_id]
    if len(matches) != 1:
        raise BomTargetError('子件编码不存在、已停用或有多个档案，请核对实际子件记录',
                             subitem_candidates=[{'id': r['record_id'], 'name': _txt(r.get('fields', {}).get('产品名称'))} for r in matches])
    actual = _txt(matches[0].get('fields', {}).get('产品名称')).strip()
    if not actual:
        raise BomTargetError('子件档案名称缺失，请先核对正式档案')
    if name is not None and name != actual:
        raise BomTargetError('子件名称与正式ZB档案不一致，不能按相似名称替换', subitem_code=code, subitem_name=actual)
    return actual


# ==================== 飞书侧：产品 / 子件 ====================

@bom_bp.route('/api/erp/products', methods=['GET'])
def list_products():
    """产品列表（飞书 产品型号）。标注每个产品已绑定几个位置。
    ERP 里停用的产品默认不返回(新建报价/请购/立项/品质异常的下拉用);
    浏览已有资料的页面(BOM 绑定、技术文档)传 include_disabled=1,停用的也返回并带 disabled: true。"""
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        from master_data import disabled_ids
        off = disabled_ids(_PRODUCT)
        keep_off = request.args.get('include_disabled') in ('1', 'true')
        rows = _list_records(_PRODUCT, token)
        products = []
        for r in rows:
            f = r.get('fields', {})
            name = _txt(f.get('产品名称', ''))
            if not name:
                continue
            if r['record_id'] in off and not keep_off:
                continue
            products.append({
                **({'disabled': True} if r['record_id'] in off else {}),
                'record_id': r['record_id'],
                'name': name,
                'form': _txt(f.get('产品形态', '')),      # 变压器/电感/磁芯/电源半成品
                'status': _txt(f.get('状态', '')),        # 小批量/量产/结束
                'customer': _txt(f.get('客户', '')),
                'part_no': _txt(f.get('产品料号', '')) or _txt(f.get('手动料号', '')),
            })
        # 已绑定位置数
        try:
            mgr = SupabaseManager()
            pos = mgr.client.table('bom_position').select('product_name').execute()
            cnt = {}
            for p in (pos.data or []):
                cnt[p['product_name']] = cnt.get(p['product_name'], 0) + 1
            for p in products:
                p['position_count'] = cnt.get(p['name'], 0)
        except Exception:
            for p in products:
                p['position_count'] = None  # Supabase 表未建时
        products.sort(key=lambda x: (-(x.get('position_count') or 0), x['name']))
        return jsonify({'success': True, 'products': products})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@bom_bp.route('/api/erp/subitems', methods=['GET'])
def list_subitems():
    """子件选择器（飞书 子件建档，编码 ZB-xxx）。
    product=产品名 → 只返回该产品关联的子件（绑定时默认用这个，挑得快）。
    q=关键字 → 跨编码/名称/关联产品过滤。
    """
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    q = (request.args.get('q') or '').strip().lower()
    product = (request.args.get('product') or '').strip()
    try:
        from master_data import disabled_ids
        off = disabled_ids(_SUBITEM)        # ERP 里停用的子件:选不到
        rows = [r for r in _list_records(_SUBITEM, token) if r.get('record_id') not in off]
        # 档案(厂牌/業界通稱/等级) + 审批状态(申请已批准 或 BOM已承认 = 可采)
        profiles, ok_app, ok_bom = {}, set(), set()
        try:
            mgr = SupabaseManager()
            for p in mgr.client.table('subitem_profile').select(
                    'zb_code,maker,maker_part_no,industry_name,category,grade').execute().data or []:
                profiles[p['zb_code']] = p
            ok_app = {r['zb_code'] for r in mgr.client.table('subitem_application')
                      .select('zb_code').eq('status', '已批准').not_.is_('zb_code', 'null')
                      .execute().data or [] if r.get('zb_code')}
            ok_bom = {r['subitem_code'] for r in mgr.client.table('bom_position_subitem')
                      .select('subitem_code').eq('approval_status', '已承认').execute().data or []}
        except Exception:
            pass
        items = []
        for r in rows:
            f = r.get('fields', {})
            code = _txt(f.get('物料编号', ''))
            name = _txt(f.get('产品名称', ''))
            if not code and not name:
                continue
            typ = _txt(f.get('类型', ''))
            product_link = _txt(f.get('关联产品', ''))
            if product and product not in product_link and product_link not in product:
                continue
            prof = profiles.get(code, {})
            maker = prof.get('maker') or ''
            ind = prof.get('industry_name') or ''
            if q and not (q in code.lower() or q in name.lower() or q in product_link.lower()
                          or q in maker.lower() or q in ind.lower()):
                continue
            items.append({
                'code': code, 'name': name, 'type': typ, 'product': product_link,
                'maker_part_no': prof.get('maker_part_no') or _txt(f.get('生产厂家料号', '')),
                'maker': maker,                        # 原材厂牌
                'industry_name': ind,                  # 業界通稱
                'grade': prof.get('grade') or '',      # 研发/量产
                'approved': code in ok_app or code in ok_bom,   # 已过承认审批=可采
            })
        items.sort(key=lambda x: x['code'])
        return jsonify({'success': True, 'items': items[:300]})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== Supabase 侧：BOM 位置绑定 ====================

@bom_bp.route('/api/erp/bom/positions', methods=['GET'])
def get_positions():
    """Read BOM by exact product_id/product_code; product=name retains legacy name-only browsing.

    Exact identity reads return legacy_candidates separately, never merged into confirmed positions.
    """
    product = (request.args.get('product') or '').strip()
    explicit = {key: request.args[key] for key in ('product_id', 'product_feishu_id', 'product_code') if key in request.args}
    if not product and not explicit:
        return jsonify({'success': False, 'error': '缺少 product'}), 400
    try:
        mgr = SupabaseManager()
        metadata = {'match_basis': 'legacy_exact_name', 'product_identity_verified': False}
        if explicit:
            target = _product_identity({**explicit, **({'product_name': product} if product else {})})
            all_positions = []
            while True:
                page = mgr.client.table('bom_position').select('*').order('sort_order').order('id')\
                    .range(len(all_positions), len(all_positions) + 499).execute().data or []
                all_positions.extend(page)
                if len(page) < 500:
                    break
                if len(all_positions) >= 20000:
                    raise BomTargetError('BOM位置超过完整读取上限，请缩小查询', 503)
            pos = [row for row in all_positions if row.get('product_feishu_id') == target['id']]
            legacy_names = {row.get('product_name') for row in all_positions if not row.get('product_feishu_id')
                            and target['code'] and (row.get('position_code') or '').startswith(target['code'] + '-')}
            candidates = [{**row, 'match_basis': 'unbound_exact_name' if row.get('product_name') == target['name'] else 'legacy_position_code_group',
                           'product_identity_verified': False}
                          for row in all_positions if not row.get('product_feishu_id')
                          and (row.get('product_name') == target['name'] or row.get('product_name') in legacy_names)]
            metadata = {'product': target, 'match_basis': 'product_record_id', 'product_identity_verified': True,
                        'legacy_candidates': candidates, 'legacy_candidates_bound': False}
        else:
            pos = mgr.client.table('bom_position').select('*').eq('product_name', product)\
                .order('sort_order').order('id').execute().data or []
        pids = [p['id'] for p in pos]
        subs = []
        if pids:
            subs = mgr.client.table('bom_position_subitem').select('*').in_('position_id', pids).execute().data or []
        by_pos = {}
        for s in subs:
            by_pos.setdefault(s['position_id'], []).append(s)
        for p in pos:
            p['subitems'] = by_pos.get(p['id'], [])
        return jsonify({'success': True, 'positions': pos, **metadata})
    except BomTargetError as e:
        return _target_error(e)
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@bom_bp.route('/api/erp/bom/position', methods=['POST'])
def create_position():
    """Create position with exact product_id/product_feishu_id or unique product_code/name.

    Body: {product_id?, product_code?, product_name?, position_name, position_code?, category?, unit_qty?}.
    SOAI delegated requests require unit_qty explicitly; blank or text units are rejected.
    """
    d = request.get_json() or {}
    if not isinstance(d.get('position_name'), str) or not d['position_name'].strip():
        return jsonify({'success': False, 'error': '缺少 position_name'}), 400
    try:
        product = _product_identity(d)
        from erp_write_context import delegated_actor
        if delegated_actor() and 'unit_qty' not in d:
            raise BomTargetError('SOAI新建BOM位置须明确unit_qty；未知用量不能默认为1', 400)
        quantity = _positive_quantity(d['unit_qty']) if 'unit_qty' in d else 1
        mgr = SupabaseManager()
        row = {
            'product_name': product['name'],
            'product_feishu_id': product['id'],
            'position_name': d['position_name'].strip(),
            'position_code': d.get('position_code'),
            'category': d.get('category'),
            'unit_qty': quantity,
            'sort_order': d.get('sort_order') or 0,
        }
        res = mgr.client.table('bom_position').insert(row).execute()
        return jsonify({'success': True, 'position': (res.data or [{}])[0]})
    except BomTargetError as e:
        return _target_error(e)
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@bom_bp.route('/api/erp/bom/position/<int:pos_id>', methods=['GET'])
def get_position(pos_id):
    """Read an authenticated exact position and its bindings for write preconditions."""
    try:
        from procurement_identity import procurement_actor
        procurement_actor()
        mgr = SupabaseManager()
        row = _position(mgr.client, pos_id)
        row['subitems'] = mgr.client.table('bom_position_subitem').select('*').eq('position_id', pos_id).order('id').execute().data or []
        return jsonify(success=True, position=row)
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 401
    except BomTargetError as e:
        return _target_error(e)
    except Exception:
        return jsonify(success=False, error='BOM位置读取失败，请核对后重试'), 503


@bom_bp.route('/api/erp/bom/position/<int:pos_id>', methods=['PUT'])
def update_position(pos_id):
    """改位置：position_name / position_code / category / unit_qty / loss_rate(损耗) / self_procured(是否自采)"""
    d = request.get_json() or {}
    fields = {k: d[k] for k in ('position_name', 'position_code', 'category', 'unit_qty',
                                'sort_order', 'loss_rate', 'self_procured') if k in d}
    if not fields:
        return jsonify({'success': False, 'error': '没有要更新的字段'}), 400
    try:
        mgr = SupabaseManager()
        _position(mgr.client, pos_id, d)
        if 'unit_qty' in fields:
            fields['unit_qty'] = _positive_quantity(fields['unit_qty'])
        if 'loss_rate' in fields:
            fields['loss_rate'] = _positive_quantity(fields['loss_rate'], 'loss_rate', zero=True)
        if 'self_procured' in fields and type(fields['self_procured']) is not bool:
            raise BomTargetError('self_procured须为布尔值', 400)
        mgr.client.table('bom_position').update(fields).eq('id', pos_id).execute()
        return jsonify({'success': True})
    except BomTargetError as e:
        return _target_error(e)
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@bom_bp.route('/api/erp/bom/product-approval', methods=['GET', 'POST'])
def product_approval():
    """产品级承认书。GET ?product= 查历史(最新在前);POST 新增一版:
    {product_name, rev, status(已承认/未承认/送审中), doc_url, note}
    BOM版本与承认书REV对齐:最新一条即当前版本。"""
    mgr = SupabaseManager()
    if request.method == 'GET':
        product = (request.args.get('product') or '').strip()
        try:
            q = mgr.client.table('product_approval').select('*')
            if product:
                q = q.eq('product_name', product)
            rows = q.order('created_at', desc=True).limit(50).execute().data or []
            return jsonify({'success': True, 'rows': rows})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
    d = request.get_json() or {}
    if not d.get('product_name'):
        return jsonify({'success': False, 'error': '缺少 product_name'}), 400
    try:
        row = {k: d.get(k) for k in ('product_name', 'rev', 'status', 'doc_url', 'note', 'approved_at')}
        row = {k: v for k, v in row.items() if v not in (None, '')}
        res = mgr.client.table('product_approval').insert(row).execute()
        return jsonify({'success': True, 'row': (res.data or [{}])[0]})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bom_bp.route('/api/erp/bom/position/<int:pos_id>', methods=['DELETE'])
def delete_position(pos_id):
    try:
        mgr = SupabaseManager()
        mgr.client.table('bom_position').delete().eq('id', pos_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bom_bp.route('/api/erp/bom/position/<int:pos_id>/subitem', methods=['POST'])
def add_subitem(pos_id):
    """Bind an exact formal ZB with pending product approval, preserving the position's product ID.

    Body: {subitem_code, subitem_name?, subitem_record_id?, product_id?, product_code?}.
    Adding a material never changes its qualification or sets approval_status to 已承认.
    """
    d = request.get_json() or {}
    if not d.get('subitem_code'):
        return jsonify({'success': False, 'error': '缺少 subitem_code'}), 400
    try:
        mgr = SupabaseManager()
        position = _position(mgr.client, pos_id, d)
        if d.get('approval_status', '未送审') != '未送审':
            raise BomTargetError('挂料不等于本产品承认，新增绑定保持未送审', 400)
        actual_name = _material(d['subitem_code'], d.get('subitem_name'), d.get('subitem_record_id'))
        existing = mgr.client.table('bom_position_subitem').select('*').eq('position_id', pos_id)\
            .eq('subitem_code', d['subitem_code']).execute().data or []
        if len(existing) > 1:
            raise BomTargetError('该位置已有重复子件绑定，请先核对原记录')
        if existing:
            return jsonify(success=True, subitem=existing[0], reused=True, approval_changed=False,
                           product_id=position.get('product_feishu_id'))
        row = {'position_id': pos_id, 'subitem_code': d['subitem_code'], 'subitem_name': actual_name,
               'approval_status': '未送审'}
        res = mgr.client.table('bom_position_subitem').insert(row).execute()
        return jsonify({'success': True, 'subitem': (res.data or [{}])[0], 'approval_changed': False,
                        'product_id': position.get('product_feishu_id')})
    except BomTargetError as e:
        return _target_error(e)
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@bom_bp.route('/api/erp/bom/subitem/<int:sub_id>', methods=['PUT'])
def update_subitem(sub_id):
    """改子件属性:承认状态/启用/版本。Body 任选: {approval_status, is_active, version, subitem_name}"""
    d = request.get_json() or {}
    patch = {k: d[k] for k in ('approval_status', 'is_active', 'version', 'subitem_name') if k in d}
    if not patch:
        return jsonify({'success': False, 'error': '没有要更新的字段'}), 400
    try:
        mgr = SupabaseManager()
        current = _binding(mgr.client, sub_id)
        _position(mgr.client, current['position_id'], d)
        if 'subitem_name' in patch:
            patch['subitem_name'] = _material(current['subitem_code'], patch['subitem_name'])
        if 'approval_status' in patch and patch['approval_status'] not in ('未送审', '送审中', '已承认', '未承认'):
            raise BomTargetError('无效的本产品子件承认状态', 400)
        if 'is_active' in patch and type(patch['is_active']) is not bool:
            raise BomTargetError('is_active须为布尔值', 400)
        res = mgr.client.table('bom_position_subitem').update(patch).eq('id', sub_id).execute()
        return jsonify({'success': True, 'subitem': (res.data or [{}])[0]})
    except BomTargetError as e:
        return _target_error(e)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _binding(sb, sub_id):
    rows = sb.table('bom_position_subitem').select('*').eq('id', sub_id).execute().data or []
    if len(rows) != 1:
        raise BomTargetError('BOM子件绑定不存在或不唯一', 404)
    return rows[0]


@bom_bp.route('/api/erp/bom/subitem/<int:sub_id>', methods=['GET'])
def get_subitem_binding(sub_id):
    """Read an authenticated exact binding with its parent product before a mutation."""
    try:
        from procurement_identity import procurement_actor
        procurement_actor()
        mgr = SupabaseManager()
        row = _binding(mgr.client, sub_id)
        return jsonify(success=True, subitem=row, position=_position(mgr.client, row['position_id']))
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 401
    except BomTargetError as e:
        return _target_error(e)
    except Exception:
        return jsonify(success=False, error='BOM子件绑定读取失败，请核对后重试'), 503


@bom_bp.route('/api/erp/bom/subitem/<int:sub_id>', methods=['DELETE'])
def delete_subitem(sub_id):
    try:
        mgr = SupabaseManager()
        mgr.client.table('bom_position_subitem').delete().eq('id', sub_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bom_bp.route('/api/erp/material/list', methods=['GET'])
def material_list():
    """系统物料列表:合并子件(原材料)+产品(成品),统一结构,供前端本地筛选/分页。

    子件与产品经master_data适配器读取；MASTER_AUTHORITY=md时分别来自md_subitem/md_product，保留原内部编号。
    subitem_profile提供厂牌等扩展，md_material/md_material_zb提供material_codes新旧号对照。
    正式料号、新料号或厂家型号反查优先GET /api/erp/materials/lookup?q=实值；此接口仅供合并显示列表。
    一次返回全量(上限 2000 兜底),搜索/筛选/分页由前端本地完成,避免反复打飞书限流。
    """
    token = _token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        # 子件档案:厂牌 / 业界通称 / 等级(研发/量产)
        profiles = {}
        try:
            mgr = SupabaseManager()
            for p in mgr.client.table('subitem_profile').select(
                    'zb_code,maker,maker_part_no,industry_name,category,grade').execute().data or []:
                profiles[p['zb_code']] = p
        except Exception:
            pass

        items = []
        # 新料号(8 位):ZB → [{code, name, confidence, disabled}],读不到时为空,照旧只显示 ZB
        from material_codes import codes_by_zb
        new_codes = codes_by_zb()

        # ── 子件(原材料) ──
        try:
            sub_rows = _list_records(_SUBITEM, token)
        except Exception:
            sub_rows = []
        for r in sub_rows:
            f = r.get('fields', {})
            code = _txt(f.get('物料编号', ''))
            name = _txt(f.get('产品名称', ''))
            if not code and not name:
                continue
            prof = profiles.get(code, {})
            items.append({
                'kind': '子件',
                'code': code,
                'material_codes': new_codes.get(code, []),
                'name': name,
                'stage': prof.get('grade') or '',                 # 研发/量产
                'category': prof.get('category') or _txt(f.get('类型', '')),
                'maker': prof.get('maker') or '',
                'maker_part_no': prof.get('maker_part_no') or _txt(f.get('生产厂家料号', '')),
                'industry_name': prof.get('industry_name') or '',
                'related': _txt(f.get('关联产品', '')),
            })

        # ── 产品(成品) ──
        try:
            prod_rows = _list_records(_PRODUCT, token)
        except Exception:
            prod_rows = []
        for r in prod_rows:
            f = r.get('fields', {})
            name = _txt(f.get('产品名称', ''))
            if not name:
                continue
            items.append({
                'kind': '产品',
                'code': _txt(f.get('产品料号', '')) or _txt(f.get('手动料号', '')),
                'name': name,
                'stage': _txt(f.get('状态', '')),                # 小批量/量产/结束
                'category': _txt(f.get('产品形态', '')),         # 变压器/电感/磁芯...
                'maker': '',
                'maker_part_no': '',
                'industry_name': '',
                'related': _txt(f.get('客户', '')),
            })

        total = len(items)
        # 子件在前,各按料号排序
        items.sort(key=lambda x: (x['kind'] != '子件', x['code']))
        items = items[:2000]
        return jsonify({'success': True, 'total': total, 'items': items})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
