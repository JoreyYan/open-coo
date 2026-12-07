"""供应商门户 · 产线测试数据（production 角色）。

路径与返回结构刻意与 ERP /api/erp/production/* 完全一致——前端共用同一个组件，
只换 base path。差别只有一个：公司范围由登录态推导，前端传 company 无效。
"""
from __future__ import annotations
import time
from urllib.parse import urlencode
from flask import Blueprint, jsonify, request, current_app

from supplier_portal_api import _auth_supplier, require_role
from production_sync import _fetch_all
from infrastructure.supabase_client import SupabaseManager

supplier_prod_bp = Blueprint('supplier_production', __name__)

# 供应商名 → 工位company 的显式映射（自动匹配不准时在这里兜底）
COMPANY_OVERRIDE = {}

_cache = {'ts': 0, 'companies': []}


def _all_companies():
    if time.time() - _cache['ts'] < 300 and _cache['companies']:
        return _cache['companies']
    sb = SupabaseManager()
    rows = _fetch_all(lambda: sb.client.table('test_records')
                      .select('company').not_.is_('company', 'null'))
    names = sorted({(r.get('company') or '').strip() for r in rows if r.get('company')})
    _cache.update({'ts': time.time(), 'companies': names})
    return names


def _my_companies(supplier_name: str):
    """简称是全称的子串即匹配(如 '某某' 与 '某省某某电子有限公司')"""
    if not supplier_name:
        return []
    if supplier_name in COMPANY_OVERRIDE:
        return [COMPANY_OVERRIDE[supplier_name]]
    return [c for c in _all_companies() if c and c in supplier_name]


def _guard():
    ident = _auth_supplier()
    if not ident:
        return None, (jsonify({'success': False, 'error': '请先登录'}), 401)
    deny = require_role(ident, 'production')
    if deny:
        return None, deny
    comps = _my_companies(ident.get('name') or '')
    if not comps:
        return None, (jsonify({'success': False, 'error': '该账号没有关联的产线工位'}), 403)
    return comps, None


def _scoped(fn, extra_fixed=None):
    """在受控请求上下文里调用 ERP 同款函数。
    company 强制为本账号公司；只透传白名单参数，其余(含前端伪造的company)一律丢弃。"""
    comps, err = _guard()
    if err:
        return err
    q = {'company': comps[0]}
    for k in ('product', 'from', 'to', 'line', 'station', 'limit', 'hot'):
        v = request.args.get(k)
        if v:
            q[k] = v
    q.update(extra_fixed or {})
    with current_app.test_request_context(f'/scoped?{urlencode(q)}'):
        return fn()


# ── 与 ERP 同名同结构的接口 ────────────────────────────────
@supplier_prod_bp.route('/api/supplier/production/stations', methods=['GET'])
def sp_stations():
    comps, err = _guard()
    if err:
        return err
    sb = SupabaseManager()
    out = []
    for comp in comps:
        rows = _fetch_all(lambda comp=comp: sb.client.table('test_records')
                          .select('line,station').eq('company', comp))
        agg = {}
        for r in rows:
            k = (r.get('line') or '', r.get('station') or '')
            agg[k] = agg.get(k, 0) + 1
        out += [{'company': comp, 'line': ln, 'station': st, 'count': n}
                for (ln, st), n in sorted(agg.items(), key=lambda x: -x[1])]
    return jsonify(out)


@supplier_prod_bp.route('/api/supplier/production/products', methods=['GET'])
def sp_products():
    comps, err = _guard()
    if err:
        return err
    sb = SupabaseManager()
    agg = {}
    for comp in comps:
        rows = _fetch_all(lambda comp=comp: sb.client.table('test_records')
                          .select('product_code').eq('company', comp))
        for r in rows:
            pc = r.get('product_code')
            if pc:
                agg[pc] = agg.get(pc, 0) + 1
    return jsonify([{'product_code': k, 'count': v}
                    for k, v in sorted(agg.items(), key=lambda x: -x[1])])


@supplier_prod_bp.route('/api/supplier/production/stats', methods=['GET'])
def sp_stats():
    """本厂四类计数(按当前筛选)。ERP版读全局视图,这里按公司实时算。"""
    comps, err = _guard()
    if err:
        return err
    product = request.args.get('product')
    if not product or product == 'all':
        return jsonify({'qualified': 0, 'warning': 0, 'unqualified': 0, 'invalid': 0})
    from production_sync import _classify_product, _hot_mode
    sb = SupabaseManager()
    c = _classify_product(sb, product, request.args.get('from'), request.args.get('to'),
                          company=comps[0], line=request.args.get('line'),
                          station=request.args.get('station'), include_hot=_hot_mode())
    u = c['units'].values()
    return jsonify({
        'qualified': sum(1 for x in u if x['category'] == 'qualified'),
        'warning': sum(1 for x in u if x['category'] == 'warning'),
        'unqualified': sum(1 for x in u if x['category'] == 'unqualified'),
        'invalid': c['no_id'],
    })


@supplier_prod_bp.route('/api/supplier/production/qualified', methods=['GET'])
def sp_qualified():
    from production_sync import list_qualified
    return _scoped(list_qualified)


@supplier_prod_bp.route('/api/supplier/production/warning', methods=['GET'])
def sp_warning():
    from production_sync import list_warning
    return _scoped(list_warning)


@supplier_prod_bp.route('/api/supplier/production/unqualified', methods=['GET'])
def sp_unqualified():
    from production_sync import list_unqualified
    return _scoped(list_unqualified)


@supplier_prod_bp.route('/api/supplier/production/invalid', methods=['GET'])
def sp_invalid():
    comps, err = _guard()
    if err:
        return err
    return jsonify([])       # 无识别号记录不按公司归属,不开放给代工方


@supplier_prod_bp.route('/api/supplier/production/batch-summary', methods=['GET'])
def sp_batch_summary():
    from production_sync import batch_summary
    return _scoped(batch_summary)


@supplier_prod_bp.route('/api/supplier/production/quality-stats', methods=['GET'])
def sp_quality():
    from production_sync import quality_stats
    return _scoped(quality_stats)


@supplier_prod_bp.route('/api/supplier/production/cpk-trend', methods=['GET'])
def sp_cpk():
    from production_sync import cpk_trend
    return _scoped(cpk_trend)


@supplier_prod_bp.route('/api/supplier/production/export-xlsx', methods=['GET'])
def sp_export():
    from production_export import export_xlsx
    return _scoped(export_xlsx)


# ── 磁芯追溯(production 角色) ────────────────────────────────
# 边界:只能查"经过自己工厂的磁芯";两站对比至少有一侧是自己公司,
# 不允许拿别家两个工位互比(那等于批量导别人的数据)
@supplier_prod_bp.route('/api/supplier/core-trace/journey', methods=['GET'])
def sp_trace_journey():
    """单颗档案。该编号必须在本厂测过,否则403;通过后返回完整跨工位轨迹
    (同一颗芯上下游都碰过,漂移分析要的就是对照)"""
    comps, err = _guard()
    if err:
        return err
    from core_trace_api import journey
    with current_app.test_request_context(
            f"/scoped?number={request.args.get('number', '')}"):
        resp = journey()
    data = resp.get_json() if hasattr(resp, 'get_json') else (resp[0].get_json() if isinstance(resp, tuple) else {})
    if not data or not data.get('ok'):
        return jsonify(data or {'ok': False, 'error': '查询失败'}), 400
    mine = [r for r in (data.get('records') or []) if (r.get('company') or '') in comps]
    if not mine:
        return jsonify({'ok': False, 'error': '该编号没有在贵司工位的测试记录'}), 403
    return jsonify(data)


@supplier_prod_bp.route('/api/supplier/core-trace/compare', methods=['GET'])
def sp_trace_compare():
    """两站对比:A/B 至少一侧是本厂工位"""
    comps, err = _guard()
    if err:
        return err
    a_c = request.args.get('a_company') or ''
    b_c = request.args.get('b_company') or ''
    if a_c not in comps and b_c not in comps:
        return jsonify({'ok': False, 'error': '两站对比至少有一侧须为贵司工位'}), 403
    from core_trace_api import compare
    from urllib.parse import urlencode
    q = {k: v for k, v in request.args.items()
         if k in ('a_company', 'a_line', 'a_station', 'b_company', 'b_line', 'b_station',
                  'product', 'from', 'to')}
    with current_app.test_request_context('/scoped?' + urlencode(q)):
        return compare()
