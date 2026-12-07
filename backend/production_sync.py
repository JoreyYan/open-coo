"""产线数据：从飞书测试 base 拉测试数据，同步到 Supabase test_records。
对应前端页面: /erp/production
依赖现有 infrastructure.supabase_client.SupabaseManager
"""
# ⚠️ 必须放最前面：Docker 跑 Python 3.9，本文件用了 PEP 604 的 `dict | None` 注解
# （3.10+ 语法）。加这行让所有注解变惰性字符串，避免 import 时 TypeError 崩溃。
from __future__ import annotations
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import time
import json as jsonlib
import math
from datetime import datetime, timezone, timedelta
from flask import Blueprint, jsonify, request
import requests
from infrastructure.supabase_client import SupabaseManager
from ww_order_api import parse_finished_code
from production_filters import window as date_window


production_sync_bp = Blueprint('production_sync', __name__)

FEISHU_APP_ID = os.getenv('FEISHU_APP_ID')
FEISHU_APP_SECRET = os.getenv('FEISHU_APP_SECRET')

# 变压器测试数据 base（与 ERP base 不同）
TEST_BASE_TOKEN = site_config.get('TEST_BASE_TOKEN')

_token_cache = {'token': None, 'exp': 0}


def _feishu_token() -> str:
    now = time.time()
    if _token_cache['token'] and now < _token_cache['exp']:
        return _token_cache['token']
    r = requests.post(
        'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        json={'app_id': FEISHU_APP_ID, 'app_secret': FEISHU_APP_SECRET},
        timeout=10,
    )
    d = r.json()
    if d.get('code') != 0:
        raise RuntimeError(f'feishu token failed: {d}')
    _token_cache['token'] = d['tenant_access_token']
    _token_cache['exp'] = now + d.get('expire', 7200) - 300
    return _token_cache['token']


def _feishu_api(method: str, path: str, **kw):
    headers = kw.pop('headers', {})
    headers['Authorization'] = f'Bearer {_feishu_token()}'
    r = requests.request(
        method, f'https://open.feishu.cn/open-apis{path}',
        headers=headers, timeout=20, **kw,
    )
    data = r.json()
    if data.get('code') != 0:
        raise RuntimeError(f'feishu api error {method} {path}: {data}')
    return data.get('data') or {}


def _list_product_tables():
    data = _feishu_api('GET', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables?page_size=100')
    out = []
    for t in data.get('items') or []:
        name = t.get('name', '')
        if name.startswith('_') or name == '数据表':
            continue
        out.append({'table_id': t['table_id'], 'name': name})
    return out


def _list_records(table_id: str):
    records = []
    page_token = ''
    while True:
        qs = 'page_size=500'
        if page_token:
            qs += f'&page_token={page_token}'
        data = _feishu_api('GET', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{table_id}/records?{qs}')
        records.extend(data.get('items') or [])
        if not data.get('has_more'):
            break
        page_token = data.get('page_token') or ''
        if not page_token:
            break
    return records


def _flatten_text(v) -> str:
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        out = []
        for seg in v:
            if isinstance(seg, dict):
                out.append(seg.get('text', ''))
            else:
                out.append(str(seg))
        return ''.join(out)
    return str(v)


def _to_float(v):
    """把飞书字段值尽量转成 float。
    ⚠️ 飞书测试表的 number 字段返回的是 **字符串**（如 "65.75"），
    旧代码只认 int/float 导致 items 全空——这是核心 bug。
    返回 None 表示非数字（跳过）。
    """
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    # Feishu lookup/formula 字段：[{'value': ...}] 或 [{'text': ...}]
    if isinstance(v, list) and v and isinstance(v[0], dict):
        d = v[0]
        if 'value' in d:
            return _to_float(d['value'])
        if 'text' in d:
            return _to_float(d['text'])
    return None


def _finished_ids(serial, record_number):
    """飞书测试表的 序列码/序号 → {serial_code, record_number},按 autotest 1.7.5 §2.1 归一新成品码:
    1.7.4 工位扫铝壳二维码会把整段链接当序列码、序号留空。归一后与直推行(record_number=9位码,
    serial_code=null)同形——同一件不会按两个识别号算两件,也不再进补序号。旧码原样不动。"""
    rc = parse_finished_code(record_number)
    sc = parse_finished_code(serial)
    if rc:
        return {'serial_code': None if sc == rc else serial, 'record_number': rc}
    if sc and not record_number:
        return {'serial_code': None, 'record_number': sc}
    return {'serial_code': serial, 'record_number': record_number}


@production_sync_bp.route('/api/erp/production/sync', methods=['POST'])
def sync_production_data():
    """从飞书拉所有产品表的测试数据，upsert 到 Supabase test_records"""
    if not (FEISHU_APP_ID and FEISHU_APP_SECRET):
        return jsonify({'ok': False, 'message': '飞书凭证未配置'}), 500

    sb = SupabaseManager()
    try:
        tables = _list_product_tables()
    except Exception as e:
        return jsonify({'ok': False, 'message': f'获取飞书表失败: {e}'}), 500

    total_upserted = 0
    table_stats = []

    for tbl in tables:
        tid = tbl['table_id']
        tname = tbl['name']
        try:
            records = _list_records(tid)
        except Exception as e:
            table_stats.append({'name': tname, 'error': str(e)})
            continue

        rows = []
        for r in records:
            fields = r.get('fields') or {}
            ts_ms = fields.get('测试时间')
            if not ts_ms:
                continue
            overall = _flatten_text(fields.get('产品结果')).strip().upper()
            if overall not in ('PASS', 'FAIL'):
                continue

            items = {}
            for k, v in fields.items():
                if k in ('测试时间', '序列码', '序号', '磁芯编号', '产品', '产品结果'):
                    continue
                fv = _to_float(v)
                if fv is not None:
                    items[k] = fv

            rows.append({
                'feishu_record_id': r.get('record_id'),
                'feishu_table_id': tid,
                'timestamp': datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).isoformat(),
                'product_code': tname,
                **_finished_ids(_flatten_text(fields.get('序列码')).strip() or None,
                                _flatten_text(fields.get('序号')).strip() or None),
                'core_number': _flatten_text(fields.get('磁芯编号')).strip() or None,
                'company': _flatten_text(fields.get('公司')).strip() or None,
                'line': _flatten_text(fields.get('产线')).strip() or None,
                'station': _flatten_text(fields.get('工段')).strip() or None,
                'overall': overall,
                'items': items,
            })

        if rows:
            try:
                changed = 0
                for i in range(0, len(rows), 200):
                    batch = rows[i:i + 200]
                    written = sb.client.rpc('sync_feishu_test_batch', {'p_rows': batch}).execute().data
                    total_upserted += written
                    changed += written
                table_stats.append({'name': tname, 'pulled': len(records), 'upserted': changed})
            except Exception as e:
                table_stats.append({'name': tname, 'error': f'写入失败: {e}'})
        else:
            table_stats.append({'name': tname, 'pulled': len(records), 'upserted': 0})

    # 标签库里旧版工位写的结果表(*MFGR)也进 test_records
    legacy = None
    try:
        legacy = _sync_legacy_results(sb)
        total_upserted += legacy.get('total', 0)
    except Exception as e:
        legacy = {'error': str(e)}

    # 同步产品规格到 Supabase product_specs（飞书 _产品配置 → Supabase）
    specs_result = None
    specs_error = None
    try:
        specs_result = _sync_product_specs(sb)
    except Exception as e:
        specs_error = str(e)

    return jsonify({
        'ok': True,
        'total_upserted': total_upserted,
        'tables': table_stats,
        'legacy': legacy,
        'specs_synced': specs_result,
        'specs_error': specs_error,  # 若非空，多半是 product_specs 表还没建
        'synced_at': datetime.utcnow().isoformat() + 'Z',
    })


@production_sync_bp.route('/api/erp/production/stats', methods=['GET'])
def production_stats():
    """快速统计：合格 / 异常待复测 / 未合格 / 无效 数量"""
    sb = SupabaseManager()
    try:
        q = sb.client.table('qualified_products').select('identifier', count='exact', head=True).execute()
        w = sb.client.table('warning_products').select('identifier', count='exact', head=True).execute()
        u = sb.client.table('unqualified_products').select('identifier', count='exact', head=True).execute()
        i = sb.client.table('invalid_records').select('id', count='exact', head=True).execute()
        return jsonify({
            'qualified': q.count or 0,
            'warning': w.count or 0,
            'unqualified': u.count or 0,
            'invalid': i.count or 0,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _apply_filters(query, ts_field='qualified_at'):
    """加可选 query params: product=X & from=ISO & to=ISO"""
    product = request.args.get('product')
    date_from, date_to = date_window(request.args.get('from'), request.args.get('to'))
    if product:
        query = query.eq('product_code', product)
    if date_from:
        query = query.gte(ts_field, date_from)
    if date_to:
        query = query.lte(ts_field, date_to)
    return query


def _spec_map(cfg: dict) -> dict:
    """产品配置 → {label: {mode, standard, tol_pct, lo, hi}}（含等效n）。
    数值统一转 float（飞书配置 JSON 里可能存成字符串）。"""
    m = {}
    for ti in cfg.get('test_items', []):
        m[_item_label(ti)] = {
            'mode': ti.get('tolerance_mode') or 'pm',
            'standard': _to_float(ti.get('standard_value')), 'tol_pct': _to_float(ti.get('tolerance_pct')),
            'lo': _to_float(ti.get('lower_limit')), 'hi': _to_float(ti.get('upper_limit')),
        }
    if cfg.get('enable_eq_n') and cfg.get('eq_n_vars'):
        en = cfg['eq_n_vars']
        m['等效n'] = {'mode': 'pm', 'standard': _to_float(en.get('n_standard')), 'tol_pct': _to_float(en.get('n_tolerance_pct')),
                      'lo': _to_float(en.get('n_lower')), 'hi': _to_float(en.get('n_upper'))}
    return m


_SPEC_GRACE_MS = 10 * 60 * 1000   # 工位每 5 分钟同步一次规格,改规格后 10 分钟内的记录可能还是按旧规格测的


def _ts_ms(s):
    """Supabase 时间戳 → 毫秒;线上 Python 3.9 的 fromisoformat 只认 0/3/6 位小数秒,先补齐"""
    try:
        t = str(s).strip().replace('Z', '+00:00')
        if 'T' not in t and ' ' in t:
            t = t.replace(' ', 'T', 1)
        m = re.match(r'^(.*T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$', t)
        if m:
            frac = m.group(2)
            t = m.group(1) + ('.' + (frac + '000000')[:6] if frac else '') + m.group(3)
        d = datetime.fromisoformat(t)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return int(d.timestamp() * 1000)
    except Exception:
        return None


def _eval_items(items: dict, specs: dict, spec_updated_ms=None, record_ts=None) -> dict:
    """按 ERP 规格逐项判定，只返回有问题的项 {label: '3.02% > ±2.5%' / '25.1 > 上限24.5' / '缺项'}。
    缺项 = 规格里有、记录里没有(含等效n)。只在知道工位规格更新时间、且记录是改规格 10 分钟以后测的时候判:
    改规格之前测的老记录是按旧规格测的(例如磁芯检 v5 把 Cx 从 2-6 改成 2-3),拿新规格比会误报。"""
    out = {}
    if not specs:
        return out
    items = items or {}
    if spec_updated_ms and record_ts:
        t = _ts_ms(record_ts)
        if t is not None and t >= spec_updated_ms + _SPEC_GRACE_MS:
            for lab in specs:
                if lab not in items:
                    out[lab] = '缺项'
    for lab, v in items.items():
        sp = specs.get(lab)
        if not sp:
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        mode, lo, hi = sp['mode'], sp['lo'], sp['hi']
        stdv, tol = sp['standard'], sp['tol_pct']
        if mode == 'pm' and stdv not in (None, 0) and tol is not None:
            dev = abs(fv - stdv) / abs(stdv) * 100.0
            if dev > tol:
                out[lab] = f'{dev:.2f}% > ±{tol}%'
        elif mode == 'max':
            ul = hi if hi is not None else stdv
            if ul is not None and fv > ul:
                out[lab] = f'{fv:g} > 上限{ul:g}'
        elif mode == 'min':
            ll = lo if lo is not None else stdv
            if ll is not None and fv < ll:
                out[lab] = f'{fv:g} < 下限{ll:g}'
        else:  # range 等：直接比上下限
            if hi is not None and fv > hi:
                out[lab] = f'{fv:g} > 上限{hi:g}'
            elif lo is not None and fv < lo:
                out[lab] = f'{fv:g} < 下限{lo:g}'
    return out


def _load_spec_map(sb, product_code, company=None, line=None):
    return _spec_meta(sb, product_code, company, line)[0]


def _spec_meta(sb, product_code, company=None, line=None):
    """→ (规格 map, 工位规格最后更新时间 ms)。只有工位下发规格(飞书 _产品参数)带更新时间;
    回退来的产品级规格没有(不知道测试当时用的哪一版),不做缺项判断。"""
    try:
        cfg = _get_spec_config(sb, product_code, company, line)
        if not cfg:
            return None, None
        return _spec_map(cfg), cfg.get('_spec_updated_ms')
    except Exception:
        return None, None


# ── 热机测试：FQC 在拉载刚结束、产品还热的时候测 ─────────────────────────────
# 业主 2026-10-30 定：NTC(7-8 脚)读数在 1–50 kΩ = 热机测试(约 40 ℃ 以上)，要标出来；
# 热机时 DCR 随温度升高，按 ≤70 mΩ 判，其余项照常规格。低于 1 kΩ 是 NTC 短路/接触不良，不算热机。
# 只认带单位的 Dcr_7-8(kOhm)（我方 FQC）；代工厂的 Dcr_7-8 没写单位、实为 Ω，不在这里判。
HOT_NTC_KEY = 'Dcr_7-8(kOhm)'
HOT_NTC_MIN_KOHM, HOT_NTC_MAX_KOHM = 1.0, 50.0
HOT_DCR_MAX_MOHM = 70.0


def _is_hot(items) -> bool:
    try:
        v = float((items or {}).get(HOT_NTC_KEY))
    except (TypeError, ValueError):
        return False
    return HOT_NTC_MIN_KOHM <= v < HOT_NTC_MAX_KOHM


def _is_dcr_mohm(label) -> bool:
    return str(label).startswith('Dcr_') and str(label).endswith('(mOhm)')


def _hot_specs(specs):
    """热机记录用的规格：DCR(mΩ) 各项改成上限 70，其余不变。"""
    if not specs:
        return specs
    out = dict(specs)
    for lab in specs:
        if _is_dcr_mohm(lab):
            out[lab] = {'mode': 'max', 'standard': HOT_DCR_MAX_MOHM, 'tol_pct': None,
                        'lo': None, 'hi': HOT_DCR_MAX_MOHM}
    return out


def _hot_overall(items, overall, specs):
    """热机记录的判定：工位按冷机规格判了 FAIL，而按正常规格超的只有 DCR、且都 ≤70 mΩ → PASS。
    别的项超、有缺项、拿不到规格，一律照工位原判——只放宽 DCR，不替工位放行别的问题。"""
    if str(overall or '').upper() != 'FAIL' or not specs or not _is_hot(items):
        return overall
    items = items or {}
    if any(lab not in items for lab in specs):
        return overall
    bad = _eval_items(items, specs)
    if bad and all(_is_dcr_mohm(lab) for lab in bad) and not _eval_items(items, _hot_specs(specs)):
        return 'PASS'
    return overall


HOT_ALL, HOT_COLD, HOT_ONLY = 'all', 'cold', 'only'
HOT_MODE_LABEL = {HOT_ALL: '使用', HOT_COLD: '不使用(已排除)', HOT_ONLY: '只看热机'}


def _hot_mode(args=None) -> str:
    """筛选「热机数据」三档：query hot=0 不含热机；hot=only 只看热机；不带或其它值 = 全部（默认）。"""
    v = str((args if args is not None else request.args).get('hot') or '').strip().lower()
    if v in ('0', 'false', 'no', 'off', HOT_COLD):
        return HOT_COLD
    if v in (HOT_ONLY, 'hot'):
        return HOT_ONLY
    return HOT_ALL


def _norm_hot(mode) -> str:
    """调用方传的 include_hot：True/False 是老写法，等同 'all'/'cold'。"""
    if mode is True or mode is None:
        return HOT_ALL
    if mode is False:
        return HOT_COLD
    return mode if mode in (HOT_ALL, HOT_COLD, HOT_ONLY) else HOT_ALL


def _hot_keep(mode, is_hot) -> bool:
    """这条记录在该筛选档下要不要。"""
    mode = _norm_hot(mode)
    if mode == HOT_COLD:
        return not is_hot
    if mode == HOT_ONLY:
        return bool(is_hot)
    return True


def _include_hot(args=None) -> bool:
    """老接口：是否含热机记录（hot=0 才是 False）。新代码用 _hot_mode。"""
    return _hot_mode(args) != HOT_COLD


class _HotJudge:
    """给一批测试记录标 hot，热机记录按热机规则改判（改了的留 station_overall=工位原判）。
    规格按 (产品, 公司, 产线) 缓存，只有热机 FAIL 记录才去取规格。"""

    def __init__(self, sb):
        self.sb, self.cache = sb, {}

    def specs(self, product_code, company, line):
        k = (product_code, company, line)
        if k not in self.cache:
            self.cache[k] = _load_spec_map(self.sb, product_code, company, line)
        return self.cache[k]

    def mark(self, r):
        items = r.get('items') or {}
        r['hot'] = _is_hot(items)
        if r['hot'] and str(r.get('overall') or '').upper() == 'FAIL':
            ov = _hot_overall(items, r.get('overall'),
                              self.specs(r.get('product_code'), r.get('company'), r.get('line')))
            if ov != r.get('overall'):
                r['station_overall'] = r.get('overall')
                r['overall'] = ov
        return r


def _hot_fields(rec, prefix=''):
    """列表行上的热机标记：hot / station_overall(只在改判过时给)。"""
    out = {f'{prefix}hot': bool(rec and rec.get('hot'))}
    if rec and rec.get('station_overall'):
        out[f'{prefix}station_overall'] = rec['station_overall']
    return out


def _shape_units(c, category, product_code, specs=None, spec_updated_ms=None):
    """把 _classify_product 的 units 整形成某分类的列表行。specs 提供时附带逐项超差/缺项判定。
    热机记录(hot)按热机规格判超差：DCR 上限 70 mΩ。"""
    out = []
    for uid, u in c['units'].items():
        if u['category'] != category:
            continue
        last = u['last']; lp = u['last_pass']
        base = _unit_base(uid, product_code, last)
        if category == 'qualified':
            rec = lp or last
            base['items'] = rec.get('items') or {}
            base['qualified_at'] = rec.get('timestamp')
            base.update(_hot_fields(rec))
            eval_src, eval_ts, eval_hot = base['items'], base['qualified_at'], rec.get('hot')
        elif category == 'warning':
            base['last_pass_ts'] = lp.get('timestamp') if lp else None
            base['last_test_ts'] = last.get('timestamp')
            base['last_pass_items'] = lp.get('items') if lp else None
            base['last_test_items'] = last.get('items') or {}
            base.update(_hot_fields(lp, 'last_pass_'))
            base.update(_hot_fields(last, 'last_test_'))
            eval_src, eval_ts, eval_hot = base['last_test_items'], base['last_test_ts'], last.get('hot')
        else:  # unqualified
            base['items'] = last.get('items') or {}
            base['last_test_at'] = last.get('timestamp')
            base.update(_hot_fields(last))
            eval_src, eval_ts, eval_hot = base['items'], base['last_test_at'], last.get('hot')
        if specs:
            base['item_evals'] = _eval_items(eval_src, _hot_specs(specs) if eval_hot else specs,
                                             spec_updated_ms, eval_ts)
        out.append(base)
    return out


def _classified_list(category):
    """选中产品时：从 test_records 实时算分类列表（与体检报告口径一致）。
    未选产品时：回退旧视图（全局概览）；但带工位过滤时逐产品实时算。
    """
    sb = SupabaseManager()
    product = request.args.get('product')
    date_from = request.args.get('from')
    date_to = request.args.get('to')
    company = request.args.get('company')
    line = request.args.get('line')
    station = request.args.get('station')
    hot_mode = _hot_mode()
    ts_key = {'qualified': 'qualified_at', 'warning': 'last_test_ts', 'unqualified': 'last_test_at'}[category]

    if not product:
        if company or line or station or hot_mode != HOT_ALL:
            # 工位过滤 / 热机筛选时旧视图不可用：找出有数据的产品，逐个实时算
            def _pq():
                pq = sb.client.table('test_records').select('product_code')
                if company:
                    pq = pq.eq('company', company)
                if line:
                    pq = pq.eq('line', line)
                if station:
                    pq = pq.eq('station', station)
                return pq
            codes = sorted({r.get('product_code') for r in _fetch_all(_pq)
                            if r.get('product_code')})
            out = []
            for code in codes:
                c = _classify_product(sb, code, date_from, date_to, with_items=True,
                                      company=company, line=line, station=station, include_hot=hot_mode)
                specs, spec_upd = _spec_meta(sb, code, company, line)
                out.extend(_shape_units(c, category, code, specs=specs, spec_updated_ms=spec_upd))
            out.sort(key=lambda x: x.get(ts_key) or '', reverse=True)
            return jsonify(out)
        # 全局：回退视图
        view = {'qualified': ('qualified_products', 'qualified_at'),
                'warning': ('warning_products', 'last_test_ts'),
                'unqualified': ('unqualified_products', 'last_test_at')}[category]
        q = sb.client.table(view[0]).select('*')
        q = _apply_filters(q, ts_field=view[1])
        return jsonify((q.order(view[1], desc=True).limit(1000).execute().data) or [])

    # 选中产品：实时算
    c = _classify_product(sb, product, date_from, date_to, with_items=True,
                          company=company, line=line, station=station, include_hot=hot_mode)
    specs, spec_upd = _spec_meta(sb, product, company, line)
    out = _shape_units(c, category, product, specs=specs, spec_updated_ms=spec_upd)
    out.sort(key=lambda x: x.get(ts_key) or '', reverse=True)
    return jsonify(out)


@production_sync_bp.route('/api/erp/production/qualified', methods=['GET'])
def list_qualified():
    """合格列表。选中产品时从 test_records 实时算（与体检报告一致）。"""
    try:
        return _classified_list('qualified')
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@production_sync_bp.route('/api/erp/production/warning', methods=['GET'])
def list_warning():
    try:
        return _classified_list('warning')
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@production_sync_bp.route('/api/erp/production/unqualified', methods=['GET'])
def list_unqualified():
    try:
        return _classified_list('unqualified')
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@production_sync_bp.route('/api/erp/production/invalid', methods=['GET'])
def list_invalid():
    sb = SupabaseManager()
    try:
        q = sb.client.table('invalid_records').select('*')
        q = _apply_filters(q, ts_field='timestamp')
        r = q.order('timestamp', desc=True).limit(500).execute()
        return jsonify(r.data or [])
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@production_sync_bp.route('/api/erp/production/records', methods=['GET'])
def list_test_records():
    """按工位/产品/时间查测试记录(IQC「从产线数据导入」选记录用)。
    query: station(工段,模糊) company(模糊) line(模糊) product_code(精确) days(默认7) since/until(ISO) q(序号/序列码模糊) limit(默认500)
           mode=final(默认)|raw:final 按产线数据同一条规则收敛——同一识别号多次测试只留一条:
           有 PASS 取最后一次 PASS,没有就取最后一次;没有识别号的(无效记录)不进列表。raw 给原始逐条。"""
    sb = SupabaseManager()
    a = request.args
    paged = 'offset' in a and a.get('mode') == 'raw'
    try:
        limit = min(int(a.get('limit') or 500), 2000)
    except Exception:
        limit = 500
    try:
        q = sb.client.table('test_records').select(
            'id, timestamp, product_code, company, line, station, overall, is_valid, '
            'record_number, serial_code, core_number, identifier, items', **({'count':'exact'} if paged else {}))
        if a.get('product_code'):
            q = q.eq('product_code', a['product_code'])
        for col in ('station', 'company', 'line'):
            if a.get(col):
                q = q.eq(col, a[col]) if a.get('match') == 'exact' else q.ilike(col, f"%{a[col]}%")
        since = a.get('since')
        if not since:
            try:
                days = float(a.get('days') or 7)
            except Exception:
                days = 7
            since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        since, until = date_window(since, a.get('until'))
        q = q.gte('timestamp', since)
        if until:
            q = q.lte('timestamp', until)
        kw = (a.get('q') or '').strip()
        if kw:
            q = q.or_(f'record_number.ilike.%{kw}%,serial_code.ilike.%{kw}%,core_number.ilike.%{kw}%')
        q = q.order('timestamp', desc=True).order('id', desc=True)
        if paged:
            offset = int(a.get('offset'))
            if offset < 0 or not 1 <= limit <= 1000:
                return jsonify(success=False, error='分页要求offset>=0且limit为1～1000。'),400
            result = q.range(offset, offset + limit - 1).execute()
            rows = result.data or []
            total = result.count
            if type(total) is not int or (not rows and offset < total):
                raise RuntimeError('分页返回不完整。')
        else:
            rows = q.limit(limit).execute().data or []
        judge = _HotJudge(sb)
        for r in rows:
            judge.mark(r)                        # 标 hot；热机 FAIL 按热机规则改判
            r['identifier'] = r.get('record_number') or r.get('core_number') or r.get('identifier') or r.get('serial_code')
        hot_mode = _hot_mode(a)
        if not paged and hot_mode != HOT_ALL:    # 分页模式只标不删，免得总数对不上
            rows = [r for r in rows if _hot_keep(hot_mode, r['hot'])]
        mode = (a.get('mode') or 'final').lower()
        n_raw = len(rows)
        if mode != 'raw':
            groups, order = {}, []
            for r in rows:                       # 已按时间倒序
                key = r.get('record_number') or r.get('core_number') or r.get('serial_code')
                if not key:
                    continue                     # 无识别号 = 无效记录
                g = groups.get(key)
                if g is None:
                    g = groups[key] = {'best': None, 'last': r, 'n': 0}
                    order.append(key)
                g['n'] += 1
                if g['best'] is None and str(r.get('overall') or '').upper() == 'PASS':
                    g['best'] = r                # 倒序里第一个 PASS 就是最后一次 PASS
            out = []
            for key in order:
                g = groups[key]
                pick = dict(g['best'] or g['last'])
                pick['tests'] = g['n']
                pick['final'] = True
                out.append(pick)
            rows = out
        result = {'success': True, 'items': rows, 'count': len(rows), 'raw_count': n_raw, 'mode': mode}
        if paged:
            result.update(total=total,offset=offset,next_offset=offset+len(rows) if offset+len(rows)<total else None)
        return jsonify(result)
    except ValueError as e:
        return jsonify(success=False,error=str(e)),400
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


_CAT_LABEL = {'qualified': '合格', 'warning': '警告', 'unqualified': '不合格'}


@production_sync_bp.route('/api/erp/production/units', methods=['GET'])
def list_units():
    """按物件(识别号)列出最终判定——和产线数据页同一套分类(_classify_product):
      合格=最后一次 PASS / 警告=曾 PASS 但最后 FAIL(异常待复测) / 不合格=从没 PASS / 无效=无识别号(只计数)
    query: product_code(可空=范围内所有产品) company/line/station(精确) days(默认7) since/until q(识别号模糊)
    返回每个物件的最终记录 id(final_id,给 IQC 导入用)、最终数据 items、测试次数等。"""
    sb = SupabaseManager()
    a = request.args
    company, line, station = (a.get('company') or None), (a.get('line') or None), (a.get('station') or None)
    since = a.get('since')
    if not since:
        try:
            days = float(a.get('days') or 7)
        except Exception:
            days = 7
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    until = a.get('until') or None
    kw = (a.get('q') or '').strip()
    try:
        codes = [a.get('product_code')] if a.get('product_code') else None
        if not codes:
            def _pq():
                q = sb.client.table('test_records').select('product_code').gte('timestamp', since)
                if until:
                    q = q.lte('timestamp', until)
                for col, v in (('company', company), ('line', line), ('station', station)):
                    if v:
                        q = q.eq(col, v)
                return q
            codes = sorted({r.get('product_code') for r in _fetch_all(_pq) if r.get('product_code')})
        hot_mode = _hot_mode(a)
        out, counts, no_id = [], {'qualified': 0, 'warning': 0, 'unqualified': 0}, 0
        for code in codes:
            c = _classify_product(sb, code, since, until, with_items=True,
                                  company=company, line=line, station=station, include_hot=hot_mode)
            no_id += c.get('no_id') or 0
            for uid, u in c['units'].items():
                if kw and kw.lower() not in str(uid).lower():
                    continue
                fin = u['final'] or u['last']
                counts[u['category']] += 1
                stations = sorted({f"{(x.get('company') or '')}/{(x.get('station') or '')}" for x in u['records']})
                out.append({
                    'identifier': uid, 'product_code': code,
                    'category': u['category'], 'category_label': _CAT_LABEL.get(u['category'], u['category']),
                    'tests': u['n_records'], 'retested': u['retested'], 'first_pass': u['first_pass'],
                    'first_at': (u['records'][0] or {}).get('timestamp'),
                    'last_at': (u['last'] or {}).get('timestamp'),
                    'last_overall': (u['last'] or {}).get('overall'),
                    'final_id': fin.get('id'), 'final_at': fin.get('timestamp'), 'final_overall': fin.get('overall'),
                    **_hot_fields(fin, 'final_'),
                    'hot_tests': sum(1 for x in u['records'] if x.get('hot')),
                    'items': fin.get('items') or {},
                    'stations': stations,
                })
        out.sort(key=lambda x: str(x.get('final_at') or ''), reverse=True)
        return jsonify({'success': True, 'items': out, 'count': len(out), 'counts': counts, 'no_id': no_id,
                        'products': codes, 'since': since,
                        'include_hot': hot_mode != HOT_COLD, 'hot_mode': hot_mode})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@production_sync_bp.route('/api/erp/production/stations', methods=['GET'])
def list_station_options():
    """test_records 里出现过的 公司/产线/工段 组合（软件上传时携带的工位标签）"""
    sb = SupabaseManager()
    try:
        rows = _fetch_all(lambda: sb.client.table('test_records')
                          .select('company, line, station').not_.is_('company', 'null'))
        from collections import Counter
        c = Counter((row.get('company') or '', row.get('line') or '', row.get('station') or '')
                    for row in rows if row.get('company'))
        return jsonify([{'company': k[0], 'line': k[1], 'station': k[2], 'count': v}
                        for k, v in c.most_common()])
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@production_sync_bp.route('/api/erp/production/products', methods=['GET'])
def list_products():
    """列出测试数据里出现过的所有产品料号，按总数倒序"""
    sb = SupabaseManager()
    try:
        rows = _fetch_all(lambda: sb.client.table('test_records').select('product_code'))
        from collections import Counter
        counts = Counter([row.get('product_code') for row in rows if row.get('product_code')])
        data = [{'product_code': k, 'count': v} for k, v in counts.most_common()]
        return jsonify(data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _fetch_all(build_q, page_size=1000, hard_cap=100000, require_complete=False):
    """分页拉全量。PostgREST 单次响应默认封顶1000行——.limit(20000)实际只回1000且顺序随机,
    曾导致工位下拉/统计随数据增长随机丢数据。build_q 每页重建查询,用 range 翻页。"""
    out, offset = [], 0
    while offset < hard_cap:
        r = build_q().range(offset, offset + page_size - 1).execute()
        rows = r.data or []
        out.extend(rows)
        if len(rows) < page_size:
            break
        offset += page_size
    if require_complete and offset >= hard_cap and build_q().range(hard_cap, hard_cap).execute().data:
        raise RuntimeError('查询超过完整统计上限；请按产品或时间拆分查询，不能使用部分结果。')
    return out


def _pick_id_field(rows):
    """选覆盖最全的识别字段"""
    ID_FIELDS = [('core_number', '磁芯编号'), ('record_number', '序号'), ('serial_code', '序列码')]
    cov = {f: sum(1 for r in rows if r.get(f)) for f, _ in ID_FIELDS}
    fld, lab = max(ID_FIELDS, key=lambda x: cov[x[0]])
    if cov[fld] == 0:
        return ID_FIELDS[0]
    return fld, lab


def _classify_product(sb, product_code, date_from=None, date_to=None, with_items=False,
                      company=None, line=None, station=None, include_hot=HOT_ALL):
    """从 test_records 把某产品的记录按识别号去重分类。
    返回 dict: id_field/id_label/no_id/units{uid: {records(sorted), category, ...}}
    category: 'qualified'(最后PASS) / 'warning'(曾PASS但最后FAIL) / 'unqualified'(从没PASS)
    company/line/station: 按工位过滤（数据来自软件上传时携带的 公司/产线/工段 标签）
    热机测试(见 _is_hot)：每条记录标 hot，热机 FAIL 按热机规则改判。
    include_hot：'all'(或 True) 全部；'cold'(或 False) 热机记录不参与分类；'only' 只用热机记录分类。
    """
    date_from, date_to = date_window(date_from, date_to)
    # items 总要取：认热机要看 NTC 读数；调用方没要 items 时分类完再丢掉
    sel = 'id, core_number, serial_code, record_number, overall, timestamp, company, line, station, items'

    def _q():
        q = sb.client.table('test_records').select(sel)
        q = q.is_('product_code','null') if product_code is None else q.eq('product_code', product_code)
        if company:
            q = q.eq('company', company)
        if line:
            q = q.eq('line', line)
        if station:
            q = q.eq('station', station)
        if date_from:
            q = q.gte('timestamp', date_from)
        if date_to:
            q = q.lte('timestamp', date_to)
        return q.order('timestamp').order('id')
    rows = _fetch_all(_q, require_complete=True)

    judge = _HotJudge(sb)
    for r in rows:
        r.setdefault('product_code', product_code)
        judge.mark(r)
    hot_records = sum(1 for r in rows if r['hot'])
    hot_mode = _norm_hot(include_hot)
    if hot_mode != HOT_ALL:
        rows = [r for r in rows if _hot_keep(hot_mode, r['hot'])]
    if not with_items:
        for r in rows:
            r.pop('items', None)

    id_field, id_label = _pick_id_field(rows)
    raw_pass = sum(1 for r in rows if r.get('overall') == 'PASS')
    raw_fail = sum(1 for r in rows if r.get('overall') == 'FAIL')
    from collections import defaultdict
    by_unit = defaultdict(list)
    no_id = 0
    for r in rows:
        # 识别号列按覆盖率整批选;新成品码行(直推/归一后只有序号)选中的列可能恰好为空,
        # 按序号兜底,否则老数据里「只有序列码」的行一多,新码物件会全被算成无效数据。
        # 旧码行保持原口径:选中的列为空就算无效数据,不抢救。
        uid = r.get(id_field) or parse_finished_code(r.get('record_number'))
        if not uid:
            no_id += 1
            continue
        by_unit[uid].append(r)

    units = {}
    for uid, recs in by_unit.items():
        recs.sort(key=lambda x: x.get('timestamp') or '')
        results = [x.get('overall') for x in recs]
        has_pass = 'PASS' in results
        last = recs[-1]
        if not has_pass:
            cat = 'unqualified'
        elif last.get('overall') == 'PASS':
            cat = 'qualified'
        else:
            cat = 'warning'
        last_pass = next((x for x in reversed(recs) if x.get('overall') == 'PASS'), None)
        # 最终记录(ERP 口径):合格=最后一次(PASS);警告=最后一次 PASS 的值(最终数据取最后一次 PASS);不合格=最后一次
        final = last if cat != 'warning' else (last_pass or last)
        units[uid] = {
            'records': recs, 'category': cat,
            'first_pass': results[0] == 'PASS',
            'retested': len(recs) > 1, 'n_records': len(recs),
            'last': last, 'last_pass': last_pass, 'final': final,
        }
    return {'id_field': id_field, 'id_label': id_label, 'no_id': no_id,
            'total_records': len(rows), 'raw_pass': raw_pass, 'raw_fail': raw_fail,
            'hot_records': hot_records, 'include_hot': hot_mode != HOT_COLD, 'hot_mode': hot_mode,
            'units': units}


def _unit_base(uid, product_code, rec):
    return {
        'identifier': uid,
        'product_code': product_code,
        'is_core_inspection': bool(rec.get('core_number')),
        'serial_code': rec.get('serial_code'),
        'record_number': rec.get('record_number'),
        'core_number': rec.get('core_number'),
    }


def _batch_result(c, product_code):
    """Project the same classified units used by dashboard lists and exports."""
    units = c['units']
    qualified = sum(u['category'] == 'qualified' for u in units.values())
    warning = sum(u['category'] == 'warning' for u in units.values())
    never_pass = sum(u['category'] == 'unqualified' for u in units.values())
    first_pass = sum(u['first_pass'] for u in units.values())
    total = len(units)
    return {
        'product_code': product_code, 'id_field': c['id_field'], 'id_field_label': c['id_label'],
        'raw': {'total': c['total_records'], 'pass': c['raw_pass'], 'fail': c['raw_fail']},
        'no_id_records': c['no_id'],
        'units': {'total': total, 'qualified': qualified, 'never_pass': never_pass,
                  'warning': warning, 'first_pass': first_pass,
                  'ever_pass': qualified + warning,
                  'retest_pass': sum(u['category'] in ('qualified', 'warning') and not u['first_pass'] for u in units.values())},
        'yield': {'fpy_pct': round(first_pass/total*100,1) if total else None,
                  'final_pct': round(qualified/total*100,1) if total else None},
        'retest': {'units': sum(u['retested'] for u in units.values()),
                   'extra_records': sum(u['n_records']-1 for u in units.values() if u['retested'])},
    }


@production_sync_bp.route('/api/erp/production/batch-summary', methods=['GET'])
def batch_summary():
    """Authoritative dashboard counts; an omitted product sums per-product classifications.

    Dates are inclusive China business dates or timestamps with explicit offsets.
    Distinct units retain each product's dashboard identifier selection. A PASS
    record, a currently qualified unit and a previously passing unit are separate
    metrics; a previously passing unit whose latest result fails is warning.
    """
    product = request.args.get('product')
    try:
        date_from, date_to = date_window(request.args.get('from'),request.args.get('to'))
        scope = {k:request.args.get(k) for k in ('company','line','station') if request.args.get(k)}
        sb = SupabaseManager()
        if product:
            codes = [product]
        else:
            def query():
                q = sb.client.table('test_records').select('product_code')
                for k,v in scope.items():q=q.eq(k,v)
                if date_from:q=q.gte('timestamp',date_from)
                if date_to:q=q.lte('timestamp',date_to)
                return q.order('id')
            codes = sorted({r.get('product_code') for r in _fetch_all(query,require_complete=True)},key=lambda x:x or '')
        hot_mode = _hot_mode()
        products = [_batch_result(_classify_product(sb,code,date_from,date_to,include_hot=hot_mode,**scope),code)
                    for code in codes]
        if len(products)==1:
            result = dict(products[0])
        else:
            result = {'product_code':product,'id_field':'per_product','id_field_label':'各产品看板识别号',
                      'raw':{k:sum(p['raw'][k] for p in products) for k in ('total','pass','fail')},
                      'units':{k:sum(p['units'][k] for p in products) for k in
                               ('total','qualified','never_pass','warning','first_pass','ever_pass','retest_pass')},
                      'no_id_records':sum(p['no_id_records'] for p in products),
                      'retest':{k:sum(p['retest'][k] for p in products) for k in ('units','extra_records')}}
            n=result['units']['total']
            result['yield']={k:round(result['units'][metric]/n*100,1) if n else None for k,metric in
                             (('fpy_pct','first_pass'),('final_pct','qualified'))}
        result.update(success=True,complete=True,products=products,
                      filters={**scope,'product_code':product,'since':date_from,'until':date_to,
                               'include_hot':hot_mode != HOT_COLD,'hot_mode':hot_mode},
                      timezone='Asia/Shanghai',
                      counting_rule={'pass_records':'PASS测试记录条数，包含重测',
                                     'qualified':'按产品及看板识别号去重，最后一次PASS',
                                     'warning':'曾PASS但最后一次FAIL，单列待复测',
                                     'ever_pass':'qualified + warning，不作为当前合格数量'})
        return jsonify(result)
    except ValueError as exc:
        return jsonify(success=False,error=str(exc)),400
    except Exception:
        return jsonify(success=False,error='完整统计失败，不能把部分数据当作全量结果。'),503


_CN_TZ = timezone(timedelta(hours=8))
_SAMPLE_DAYS = 5          # 同一个磁芯编号在出厂端出现超过这么多天 → 标准片/治具件，不算实物


def _cn_day(ts):
    """UTC ISO 串 → 北京日期 YYYY-MM-DD"""
    if not ts:
        return ''
    try:
        t = str(ts).replace('Z', '+00:00')
        return datetime.fromisoformat(t).astimezone(_CN_TZ).strftime('%Y-%m-%d')
    except Exception:
        return str(ts)[:10]


def _cn_time(ts):
    if not ts:
        return None
    try:
        t = str(ts).replace('Z', '+00:00')
        return datetime.fromisoformat(t).astimezone(_CN_TZ).strftime('%Y-%m-%d %H:%M')
    except Exception:
        return str(ts)[:16]


def _last_units(rows, key, new_code_fallback=False):
    """按识别号取每件最后一条记录（记录已按时间升序）。
    new_code_fallback:成品用——key 列为空的新成品码行按序号归件(同 _classify_product)"""
    out = {}
    for r in rows:
        k = (r.get(key) or '').strip()
        if not k and new_code_fallback:
            k = parse_finished_code(r.get('record_number')) or ''
        if k:
            out[k] = r
    return out


# 磁芯在途起算日：2026年8–10月早期试产/历史批次已结清，不再计入已检在途
_CORE_INFLIGHT_FROM = '2026-11-01'


def _bad_core(cid):
    """明显不是实物的磁芯编号：全 0、没有数字、纯占位"""
    c = (cid or '').strip()
    return (not c) or (not any(ch.isdigit() for ch in c)) or set(c) <= {'0'}


@production_sync_bp.route('/api/erp/production/inflight', methods=['GET'])
def production_inflight():
    """产线数据看得见、账上还看不见的两笔货：

      ① 磁芯：出厂端(磁芯厂)磁芯检 PASS，收货端(代工厂)磁芯检还没见过这个编号
              → 在路上或已到厂待检的磁芯，很快就能用（默认仅计 2026-11-01 起，剔除 8–10 月旧账）
      ② 成品：代工厂成品测试 PASS，我方 FQC 还没见过这个序号
              → 已做好测完、还没入我库的成品

    两笔都是「在途」的细化，不是新增供给：磁芯已经在材料在途(采购单)里、
    成品已经在加工单在途里，前端只作为其中一部分展示，不加进可做数量。

    Query: product=ZZ-H2500011（可给多个,逗号分隔;不给则按数据自动分组）& days=120 & core_from=2026-11-01
    """
    days = max(int(request.args.get('days') or 120), 1)
    core_from = (request.args.get('core_from') or _CORE_INFLIGHT_FROM).strip()
    want = [x.strip() for x in (request.args.get('product') or '').split(',') if x.strip()]
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    sb = SupabaseManager()
    sel = 'product_code, company, line, station, core_number, serial_code, record_number, overall, timestamp'
    try:
        rows = _fetch_all(lambda: sb.client.table('test_records').select(sel)
                          .gte('timestamp', since).order('timestamp'))
    except Exception as e:
        return jsonify({'success': False, 'error': f'Supabase 查询失败: {e}'}), 500

    codes = {(r.get('product_code') or '').strip() for r in rows}
    codes.discard('')

    def _base(code):
        """ZZ-H2500011-磁芯检 / -2910 → ZZ-H2500011（前缀本身也有数据才算变体）"""
        c = code
        while '-' in c:
            head = c.rsplit('-', 1)[0]
            if head in codes:
                c = head
            else:
                break
        return c

    by_base = {}
    for r in rows:
        b = _base((r.get('product_code') or '').strip())
        if b and (not want or b in want):
            by_base.setdefault(b, []).append(r)

    out = {}
    for base, rs in by_base.items():
        core_rs = [r for r in rs if '磁芯' in (r.get('product_code') or '') or '磁芯' in (r.get('station') or '')]
        fqc_rs = [r for r in rs if 'FQC' in (r.get('station') or '').upper()]
        _fqc_ids = {id(r) for r in fqc_rs}
        final_rs = [r for r in rs if (r.get('product_code') or '').strip() == base and id(r) not in _fqc_ids]
        # 收货端(代工厂) = 做成品测试的那家；出厂端 = 其余有磁芯检数据的公司(磁芯厂)
        recv_co = {(r.get('company') or '').strip() for r in final_rs if (r.get('company') or '').strip()}
        recv_co.discard('苏州智子')
        recv_co.discard('智子')

        core = None
        if core_rs and recv_co:
            ship_rs = [r for r in core_rs if (r.get('company') or '').strip()
                       and (r.get('company') or '').strip() not in recv_co]
            recv_in = [r for r in core_rs if (r.get('company') or '').strip() in recv_co]
            # 标准片：同一编号在出厂端跨很多天反复出现
            spread = {}
            for r in ship_rs:
                spread.setdefault((r.get('core_number') or '').strip(), set()).add(_cn_day(r.get('timestamp')))
            samples = sorted(k for k, v in spread.items() if len(v) >= _SAMPLE_DAYS and k)
            ship_u_all = _last_units(ship_rs, 'core_number')
            ship_u = {k: v for k, v in ship_u_all.items()
                      if not core_from or _cn_day(v.get('timestamp')) >= core_from}
            recv_u = _last_units(recv_in, 'core_number')
            pend = {k: v for k, v in ship_u.items()
                    if v.get('overall') == 'PASS' and k not in recv_u
                    and not _bad_core(k) and k not in samples}
            # 按出厂端检验日：当天检了几件、其中几件收货端还没见到（看得出是哪天的货在路上）
            per_day = {}
            for k, v in ship_u.items():
                if v.get('overall') != 'PASS' or _bad_core(k) or k in samples:
                    continue
                d = per_day.setdefault(_cn_day(v.get('timestamp')), [0, 0])
                d[1] += 1
                if k in pend:
                    d[0] += 1
            core = {
                'pending': len(pend),
                'core_from': core_from,
                'by_day': [[d, v[0], v[1]] for d, v in sorted(per_day.items(), reverse=True)[:14]],
                'ship_company': '/'.join(sorted({(r.get('company') or '').strip() for r in ship_rs if r.get('company')})),
                'recv_company': '/'.join(sorted(recv_co)),
                'ship_last': _cn_time(ship_rs[-1].get('timestamp')) if ship_rs else None,
                'recv_last': _cn_time(recv_in[-1].get('timestamp')) if recv_in else None,
                'ship_passed': sum(1 for k, v in ship_u.items()
                                   if v.get('overall') == 'PASS' and not _bad_core(k) and k not in samples),
                'recv_seen': len(recv_u),
                'excluded_samples': samples[:10],
                'serials': sorted(pend)[:400],
            }

        finished = None
        if final_rs and fqc_rs:
            line_rs = [r for r in final_rs if (r.get('company') or '').strip() in recv_co] or final_rs
            _n_rec = sum(1 for r in line_rs if r.get('record_number'))
            _n_ser = sum(1 for r in line_rs if r.get('serial_code'))
            key = 'record_number' if _n_rec >= _n_ser else 'serial_code'   # 成品用序号,老数据只有序列码
            line_u = _last_units(line_rs, key, new_code_fallback=True)
            fqc_u = _last_units(fqc_rs, key, new_code_fallback=True)
            fqc_from = _cn_day(fqc_rs[0].get('timestamp')) if fqc_rs else ''
            pend = {k: v for k, v in line_u.items() if v.get('overall') == 'PASS' and k not in fqc_u}
            per_day = {}
            for k, v in line_u.items():
                if v.get('overall') != 'PASS':
                    continue
                d = per_day.setdefault(_cn_day(v.get('timestamp')), [0, 0])
                d[1] += 1
                if k in pend:
                    d[0] += 1
            finished = {
                # FQC 工位上线前测的那批，货早就入库了，只是没扫过 FQC，单独放一列免得吓人
                'pending': sum(v[0] for d, v in per_day.items() if d >= fqc_from),
                'before_fqc': sum(v[0] for d, v in per_day.items() if d < fqc_from),
                'fqc_from': fqc_from,
                'by_day': [[d, v[0], v[1]] for d, v in sorted(per_day.items(), reverse=True)[:14]],
                'line_company': '/'.join(sorted(recv_co)),
                'line_last': _cn_time(line_rs[-1].get('timestamp')) if line_rs else None,
                'fqc_last': _cn_time(fqc_rs[-1].get('timestamp')) if fqc_rs else None,
                'line_passed': sum(1 for v in line_u.values() if v.get('overall') == 'PASS'),
                'fqc_seen': len(fqc_u),
                'serials': sorted(k for k, v in pend.items() if _cn_day(v.get('timestamp')) >= fqc_from)[:400],
            }
        if core or finished:
            out[base] = {'core': core, 'finished': finished}

    return jsonify({'success': True, 'days': days, 'products': out})


# 飞书 _产品配置 表的位置（测试 base 自己的）
_CONFIG_TABLE_CACHE = {'table_id': None, 'exp': 0}


def _config_table_id() -> str:
    now = time.time()
    if _CONFIG_TABLE_CACHE['table_id'] and now < _CONFIG_TABLE_CACHE['exp']:
        return _CONFIG_TABLE_CACHE['table_id']
    data = _feishu_api('GET', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables?page_size=100')
    for t in data.get('items') or []:
        if t.get('name') == '_产品配置':
            _CONFIG_TABLE_CACHE['table_id'] = t['table_id']
            _CONFIG_TABLE_CACHE['exp'] = now + 3600
            return t['table_id']
    raise RuntimeError('_产品配置 表不存在，需先在测试系统点击"上传到云端"')


def _fetch_product_spec(product_code: str) -> dict | None:
    """从飞书 _产品配置 表读取产品的完整配置 JSON"""
    tid = _config_table_id()
    # 查全部然后过滤（每个产品的 JSON 很小，反正每次几十行）
    records = []
    page_token = ''
    while True:
        qs = 'page_size=500'
        if page_token:
            qs += f'&page_token={page_token}'
        data = _feishu_api('GET', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{tid}/records?{qs}')
        records.extend(data.get('items') or [])
        if not data.get('has_more'):
            break
        page_token = data.get('page_token') or ''
        if not page_token:
            break
    for r in records:
        fields = r.get('fields') or {}
        code = fields.get('产品编号')
        if isinstance(code, list):
            code = ''.join(c.get('text', '') if isinstance(c, dict) else str(c) for c in code)
        if code == product_code:
            cfg_text = fields.get('配置JSON')
            if isinstance(cfg_text, list):
                cfg_text = ''.join(c.get('text', '') if isinstance(c, dict) else str(c) for c in cfg_text)
            try:
                return jsonlib.loads(cfg_text)
            except Exception:
                return None
    return None


def _item_label(item: dict) -> str:
    """重现测试系统的字段命名规则"""
    t = item.get('test_type', '')
    pins = item.get('pins', '')
    unit = item.get('unit')
    base = f'{t}_{pins}'
    return f'{base}({unit})' if unit else base


def _fetch_all_specs() -> list:
    """从飞书 _产品配置 拉所有产品的配置 JSON（一次拉全部）"""
    tid = _config_table_id()
    records = []
    page_token = ''
    while True:
        qs = 'page_size=500'
        if page_token:
            qs += f'&page_token={page_token}'
        data = _feishu_api('GET', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{tid}/records?{qs}')
        records.extend(data.get('items') or [])
        if not data.get('has_more'):
            break
        page_token = data.get('page_token') or ''
        if not page_token:
            break
    out = []
    for r in records:
        fields = r.get('fields') or {}
        code = _flatten_text(fields.get('产品编号')).strip()
        if not code:
            continue
        cfg_text = _flatten_text(fields.get('配置JSON'))
        try:
            cfg = jsonlib.loads(cfg_text)
        except Exception:
            continue
        out.append((code, cfg))
    return out


def _sync_product_specs(sb) -> dict:
    """把飞书 _产品配置 同步到 Supabase product_specs。
    若表不存在会抛错，调用方应捕获并提示先建表。
    """
    specs = _fetch_all_specs()
    rows = []
    for code, cfg in specs:
        rows.append({
            'product_code': code,
            'product_name': cfg.get('product_name'),
            'test_items': cfg.get('test_items') or [],
            'eq_n_vars': cfg.get('eq_n_vars') or {},
            'enable_eq_n': bool(cfg.get('enable_eq_n')),
            'require_record_number': bool(cfg.get('require_record_number')),
            'require_core_number': bool(cfg.get('require_core_number')),
            'raw_config': cfg,
        })
    if rows:
        sb.client.table('product_specs').upsert(rows, on_conflict='product_code').execute()
    return {'count': len(rows), 'codes': [c for c, _ in specs]}


PARAM_TABLE_ID = site_config.get('PARAM_TABLE_ID')  # 飞书 _产品参数（工位下发规格的权威源）


def _fetch_station_spec_feishu(product_code: str, company: str, line: str | None = None) -> dict | None:
    """从飞书 _产品参数 表取某公司/产线（任意工段）下发的该产品配置，多行取更新时间最新的。"""
    try:
        prefix = f'{company}-{line}-' if line else f'{company}-'
        best = None
        for r in _list_records(PARAM_TABLE_ID):
            f = r.get('fields') or {}
            dep = _flatten_text(f.get('工位ID'))
            if not dep.startswith(prefix):
                continue
            if _flatten_text(f.get('产品编号')) != product_code:
                continue
            upd = _to_float(f.get('更新时间')) or 0
            if best is None or upd > best[0]:
                import json as _json
                cfg = _json.loads(_flatten_text(f.get('配置JSON')) or '{}')
                if cfg.get('test_items'):
                    cfg['_spec_source'] = dep
                    cfg['_spec_updated_ms'] = int(upd) if upd else None
                    best = (upd, cfg)
        return best[1] if best else None
    except Exception:
        return None


def _get_spec_config(sb, product_code: str, company: str | None = None,
                     line: str | None = None) -> dict | None:
    """从 Supabase product_specs 读规格，失败则回退飞书实时拉。
    - 指定 company/line：优先从飞书 _产品参数 取该工位下发的规格（权威源）
    - 未指定：Supabase 取该产品最近更新的一行
    返回与飞书配置 JSON 同构的 dict（含 test_items / enable_eq_n / eq_n_vars）。
    """
    if company:
        cfg = _fetch_station_spec_feishu(product_code, company, line)
        if cfg:
            return cfg
    try:
        q = sb.client.table('product_specs').select(
            'test_items, enable_eq_n, eq_n_vars, deployment_id, updated_at'
        ).eq('product_code', product_code)
        if company and line:
            q = q.like('deployment_id', f'{company}-{line}-%')
        elif company:
            q = q.like('deployment_id', f'{company}-%')
        r = q.order('updated_at', desc=True).limit(1).execute()
        if r.data:
            row = r.data[0]
            return {
                'test_items': row.get('test_items') or [],
                'enable_eq_n': row.get('enable_eq_n'),
                'eq_n_vars': row.get('eq_n_vars') or {},
                '_spec_source': row.get('deployment_id') or '',
            }
        if company or line:
            # 该工位没查到 → 回退不带工位过滤
            return _get_spec_config(sb, product_code)
    except Exception:
        pass
    # 飞书实时回退
    return _fetch_product_spec(product_code)


@production_sync_bp.route('/api/erp/production/spec/<path:product_code>', methods=['GET'])
def get_product_spec(product_code):
    """返回某产品的规格"""
    try:
        cfg = _fetch_product_spec(product_code)
        if not cfg:
            return jsonify({'error': f'未找到 {product_code} 的配置（请先在测试系统点上传到云端）'}), 404
        return jsonify(cfg)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@production_sync_bp.route('/api/erp/production/quality-stats', methods=['GET'])
def quality_stats():
    """统计某产品的所有 PASS 记录，每个测试项的中心值/规格容差/实际偏差。
    Query params:
      product=ZZ-H2500011 (必填)
      from=ISO  (可选)
      to=ISO    (可选)
    """
    product_code = request.args.get('product')
    if not product_code:
        return jsonify({'error': '缺 product 参数'}), 400

    sb = SupabaseManager()
    # 1) 拉规格：优先当前选中工位的下发规格；未选工位时取最近更新的下发规格
    try:
        cfg = _get_spec_config(sb, product_code,
                               request.args.get('company'), request.args.get('line'))
    except Exception as e:
        return jsonify({'error': f'规格获取失败: {e}'}), 500
    if not cfg:
        return jsonify({'error': f'未找到 {product_code} 的配置'}), 404
    spec_source = cfg.get('_spec_source') or '产品模板'

    # 构造 label -> spec 字典
    specs = {}  # label -> {standard, tol_pct, lo, hi}
    for ti in cfg.get('test_items', []):
        lab = _item_label(ti)
        specs[lab] = {
            'standard': _to_float(ti.get('standard_value')),
            'tol_pct': _to_float(ti.get('tolerance_pct')),
            'tolerance_mode': ti.get('tolerance_mode'),
            'lo': _to_float(ti.get('lower_limit')),
            'hi': _to_float(ti.get('upper_limit')),
            'unit': ti.get('unit') or '',
        }
    # EqN
    if cfg.get('enable_eq_n') and cfg.get('eq_n_vars'):
        en = cfg['eq_n_vars']
        specs['等效n'] = {
            'standard': _to_float(en.get('n_standard')),
            'tol_pct': _to_float(en.get('n_tolerance_pct')),
            'tolerance_mode': 'pm',
            'lo': _to_float(en.get('n_lower')),
            'hi': _to_float(en.get('n_upper')),
            'unit': '',
        }

    # 2) 拉合格记录（选了工位 → 从 test_records 按工位取 PASS 记录；否则用全局视图）
    company = request.args.get('company')
    line = request.args.get('line')
    date_from = request.args.get('from')
    date_to = request.args.get('to')
    hot_mode = _hot_mode()
    try:
        if company or line or hot_mode != HOT_ALL:
            # 与批次体检完全同口径:分类后只取"合格"(最后一次PASS)物件,每颗用其最后一次PASS记录。
            # 样本数 = 批次体检的合格物件数(异常待复测虽曾PASS也不计入)
            # 热机筛选时全局视图分不出热机,也走这条
            c2 = _classify_product(sb, product_code, date_from, date_to, with_items=True,
                                   company=company, line=line, include_hot=hot_mode)
            rows = []
            for u in c2['units'].values():
                if u['category'] != 'qualified':
                    continue
                lp = u['last_pass'] or u['last']
                rows.append({'items': lp.get('items') or {}})

            class _R:
                data = rows
            recs = _R()
        else:
            def _gq():
                q = sb.client.table('qualified_products').select('items, qualified_at').eq('product_code', product_code)
                if date_from: q = q.gte('qualified_at', date_from)
                if date_to: q = q.lte('qualified_at', date_to)
                return q.order('qualified_at')

            class _R:
                data = _fetch_all(_gq)
            recs = _R()
    except Exception as e:
        return jsonify({'error': f'Supabase 查询失败: {e}'}), 500

    # 3) 每个测试项聚合
    by_label = {}  # label -> list of float values
    for r in (recs.data or []):
        items = r.get('items') or {}
        for lab, v in items.items():
            try:
                fv = float(v)
                if math.isnan(fv) or math.isinf(fv):
                    continue
                by_label.setdefault(lab, []).append(fv)
            except (TypeError, ValueError):
                continue

    # 4) 算每个 spec 的统计（三种 tolerance_mode 统一处理）
    #   pm  : 双边 ±%   判定 实际±% ≤ 规格±%      余量 = 规格% − 实际%
    #   max : 上限      判定 实测max ≤ 上限         余量% = (上限 − 实测max)/上限 ×100
    #   min : 下限      判定 实测min ≥ 下限         余量% = (实测min − 下限)/下限 ×100
    stats = []
    for lab, spec in specs.items():
        values = by_label.get(lab, [])
        n = len(values)
        mode = spec.get('tolerance_mode') or 'pm'
        base = {
            'label': lab, 'unit': spec['unit'],
            'spec_standard': spec['standard'], 'spec_tol_pct': spec['tol_pct'],
            'spec_lo': spec['lo'], 'spec_hi': spec['hi'],
            'tolerance_mode': mode,
        }
        if n == 0:
            stats.append({**base, 'n': 0, 'mean': None, 'min': None, 'max': None,
                          'max_dev': None, 'max_dev_pct': None, 'over_spec': None,
                          'worst': None, 'limit_value': None, 'margin_pct': None,
                          'std': None, 'cpk': None,
                          'dev_min_pct': None, 'dev_max_pct': None,
                          'allowed_neg_pct': None, 'allowed_pos_pct': None})
            continue

        mn = min(values); mx = max(values); mean = sum(values) / n
        dev_min_pct = dev_max_pct = allowed_neg_pct = allowed_pos_pct = None
        # σ 与 Cpk（双边取两侧较近者；单边只算对应一侧）
        std_dev = None; cpk = None
        if n >= 2:
            var = sum((v - mean) ** 2 for v in values) / (n - 1)
            std_dev = math.sqrt(var)
        if std_dev and std_dev > 0:
            lo_l, hi_l = spec['lo'], spec['hi']
            if mode == 'max':
                ul = hi_l if hi_l is not None else spec['standard']
                if ul is not None:
                    cpk = (ul - mean) / (3 * std_dev)
            elif mode == 'min':
                ll = lo_l if lo_l is not None else spec['standard']
                if ll is not None:
                    cpk = (mean - ll) / (3 * std_dev)
            elif lo_l is not None and hi_l is not None:
                cpk = min(hi_l - mean, mean - lo_l) / (3 * std_dev)
        max_dev = None; max_dev_pct = None; over_spec = None
        worst = None; limit_value = None; margin_pct = None

        if mode == 'max':
            # 上限型：越小越好，最差是最大值
            limit_value = spec['hi'] if spec['hi'] is not None else spec['standard']
            worst = mx
            if limit_value not in (None, 0):
                over_spec = worst > limit_value
                margin_pct = (limit_value - worst) / abs(limit_value) * 100.0  # 正=安全余量
        elif mode == 'min':
            # 下限型：越大越好，最差是最小值
            limit_value = spec['lo'] if spec['lo'] is not None else spec['standard']
            worst = mn
            if limit_value not in (None, 0):
                over_spec = worst < limit_value
                margin_pct = (worst - limit_value) / abs(limit_value) * 100.0  # 正=安全余量
        else:
            # 双边（±% 或非对称区间）：正负偏差分开统计
            std_val = spec['standard']
            lo_l, hi_l = spec['lo'], spec['hi']
            if std_val is not None and std_val != 0:
                devs_pct = [(v - std_val) / abs(std_val) * 100.0 for v in values]
                dev_min_pct = min(devs_pct)   # 最负偏差（可能为正，表示全部偏高）
                dev_max_pct = max(devs_pct)   # 最正偏差
                max_dev = max((v - std_val for v in values), key=abs)
                max_dev_pct = max(abs(dev_min_pct), abs(dev_max_pct))
                if lo_l is not None and hi_l is not None:
                    # 用绝对上下限换算允许的正负偏差%（支持非对称区间）
                    allowed_neg_pct = (lo_l - std_val) / abs(std_val) * 100.0
                    allowed_pos_pct = (hi_l - std_val) / abs(std_val) * 100.0
                    over_spec = (dev_min_pct < allowed_neg_pct) or (dev_max_pct > allowed_pos_pct)
                    margin_pct = min(dev_min_pct - allowed_neg_pct, allowed_pos_pct - dev_max_pct)
                elif spec['tol_pct'] is not None:
                    allowed_neg_pct = -spec['tol_pct']
                    allowed_pos_pct = spec['tol_pct']
                    over_spec = max_dev_pct > spec['tol_pct']
                    margin_pct = spec['tol_pct'] - max_dev_pct  # 正=余量

        stats.append({
            **base,
            'n': n, 'mean': mean, 'min': mn, 'max': mx,
            'max_dev': max_dev, 'max_dev_pct': max_dev_pct, 'over_spec': over_spec,
            'worst': worst, 'limit_value': limit_value, 'margin_pct': margin_pct,
            'std': std_dev, 'cpk': cpk,
            'dev_min_pct': dev_min_pct, 'dev_max_pct': dev_max_pct,
            'allowed_neg_pct': allowed_neg_pct, 'allowed_pos_pct': allowed_pos_pct,
        })

    return jsonify({
        'product_code': product_code,
        'sample_count': len(recs.data or []),
        'spec_source': spec_source,
        'stats': stats,
    })


def _cpk_of(values: list, spec: dict):
    """按 tolerance_mode 算 Cpk(与 quality_stats 同一套公式)。n<2 或 σ=0 返回 None。"""
    n = len(values)
    if n < 2:
        return None
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    std_dev = math.sqrt(var)
    if not std_dev or std_dev <= 0:
        return None
    mode = spec.get('tolerance_mode') or 'pm'
    lo_l, hi_l = spec.get('lo'), spec.get('hi')
    if mode == 'max':
        ul = hi_l if hi_l is not None else spec.get('standard')
        return (ul - mean) / (3 * std_dev) if ul is not None else None
    if mode == 'min':
        ll = lo_l if lo_l is not None else spec.get('standard')
        return (mean - ll) / (3 * std_dev) if ll is not None else None
    if lo_l is not None and hi_l is not None:
        return min(hi_l - mean, mean - lo_l) / (3 * std_dev)
    return None


@production_sync_bp.route('/api/erp/production/cpk-trend', methods=['GET'])
def cpk_trend():
    """按天算每个测试项的 Cpk 趋势(样本口径与质量分析一致:每物件每天取最后一次PASS)。
    Query: product(必填), company, line, from, to"""
    product_code = request.args.get('product')
    if not product_code:
        return jsonify({'error': '缺 product 参数'}), 400
    sb = SupabaseManager()
    try:
        cfg = _get_spec_config(sb, product_code,
                               request.args.get('company'), request.args.get('line'))
    except Exception as e:
        return jsonify({'error': f'规格获取失败: {e}'}), 500
    if not cfg:
        return jsonify({'error': f'未找到 {product_code} 的配置'}), 404

    specs = {}
    for ti in cfg.get('test_items', []):
        specs[_item_label(ti)] = {
            'standard': _to_float(ti.get('standard_value')),
            'tolerance_mode': ti.get('tolerance_mode'),
            'lo': _to_float(ti.get('lower_limit')),
            'hi': _to_float(ti.get('upper_limit')),
        }
    if cfg.get('enable_eq_n') and cfg.get('eq_n_vars'):
        en = cfg['eq_n_vars']
        specs['等效n'] = {
            'standard': _to_float(en.get('n_standard')), 'tolerance_mode': 'pm',
            'lo': _to_float(en.get('n_lower')), 'hi': _to_float(en.get('n_upper')),
        }

    company = request.args.get('company')
    line = request.args.get('line')
    date_from = request.args.get('from')
    date_to = request.args.get('to')
    hot_mode = _hot_mode()
    try:
        # 不先按 overall=PASS 过滤：热机记录工位判 FAIL、按热机规则可能改判 PASS
        def _tq():
            q = sb.client.table('test_records') \
                .select('items, timestamp, core_number, record_number, serial_code, overall, company, line') \
                .eq('product_code', product_code)
            if company: q = q.eq('company', company)
            if line: q = q.eq('line', line)
            if date_from: q = q.gte('timestamp', date_from)
            if date_to: q = q.lte('timestamp', date_to)
            return q.order('timestamp')
        judge = _HotJudge(sb)
        trend_rows = []
        for r in _fetch_all(_tq):
            r['product_code'] = product_code
            judge.mark(r)
            if r.get('overall') == 'PASS' and _hot_keep(hot_mode, r['hot']):
                trend_rows.append(r)
    except Exception as e:
        return jsonify({'error': f'Supabase 查询失败: {e}'}), 500

    # 按天分组;天内按识别号去重取最后一次PASS
    by_day = {}   # date -> {id_key: record}
    for r in trend_rows:
        ts = (r.get('timestamp') or '')[:10]
        if not ts:
            continue
        key = (r.get('core_number') or r.get('record_number') or r.get('serial_code') or '').strip()
        day = by_day.setdefault(ts, {})
        if not key:
            day[f'__noid_{len(day)}'] = r
        elif key not in day or (r.get('timestamp') or '') > (day[key].get('timestamp') or ''):
            day[key] = r

    days = sorted(by_day.keys())
    series = {lab: [] for lab in specs}
    for d in days:
        vals_by_label = {}
        for r in by_day[d].values():
            for lab, v in (r.get('items') or {}).items():
                if lab not in specs:
                    continue
                try:
                    fv = float(v)
                    if not (math.isnan(fv) or math.isinf(fv)):
                        vals_by_label.setdefault(lab, []).append(fv)
                except (TypeError, ValueError):
                    continue
        for lab, spec in specs.items():
            vals = vals_by_label.get(lab, [])
            cpk = _cpk_of(vals, spec)
            series[lab].append({
                'date': d, 'n': len(vals),
                'cpk': round(cpk, 3) if cpk is not None else None,
                'mean': round(sum(vals) / len(vals), 6) if vals else None,
            })

    return jsonify({'ok': True, 'product_code': product_code, 'days': days,
                    'labels': list(specs.keys()), 'series': series})


# ── 标签库(分享token → 序号)──────────────────────────────────
# 标签二维码 = 标签库某条记录的分享链接 https://<FEISHU_DOC_HOST>/record/<token>。
# 分享页现在要登录,匿名爬不到;但 batch_get(with_shared_url) 能用应用身份拿到每条记录的
# 分享链接,于是 token→序号 可以纯 API 建表,不再依赖网页。
LABEL_BASE_TOKEN = site_config.get('LABEL_BASE_TOKEN')   # 谐振电源半成品测试
_label_cache = {'at': 0.0, 'map': {}, 'tables': []}
LABEL_CACHE_TTL = 3600


def _list_records_in(app_token: str, table_id: str, automatic=False):
    """任意 base 的全量记录。automatic=True 走 search 接口,带 created_time/last_modified_time。"""
    out, pt = [], None
    while True:
        if automatic:
            qs = 'page_size=500' + (f'&page_token={pt}' if pt else '')
            data = _feishu_api('POST', f'/bitable/v1/apps/{app_token}/tables/{table_id}/records/search?{qs}',
                               json={'automatic_fields': True})
        else:
            qs = 'page_size=500' + (f'&page_token={pt}' if pt else '')
            data = _feishu_api('GET', f'/bitable/v1/apps/{app_token}/tables/{table_id}/records?{qs}')
        out.extend(data.get('items') or [])
        if not data.get('has_more'):
            break
        pt = data.get('page_token')
        if not pt:
            break
    return out


def _label_tables():
    data = _feishu_api('GET', f'/bitable/v1/apps/{LABEL_BASE_TOKEN}/tables?page_size=100')
    return [{'table_id': t['table_id'], 'name': t.get('name', '')} for t in (data.get('items') or [])]


def _label_map(force=False) -> dict:
    """{分享token: {'number': 序号, 'table': 表名, 'table_id':, 'record_id':}} 只含有「序号」字段的表。"""
    if not force and _label_cache['map'] and time.time() - _label_cache['at'] < LABEL_CACHE_TTL:
        return _label_cache['map']
    mp = {}
    tables = _label_tables()
    for t in tables:
        tid = t['table_id']
        try:
            recs = _list_records_in(LABEL_BASE_TOKEN, tid)
        except Exception:
            continue
        numbers = {}
        for r in recs:
            num = _flatten_text((r.get('fields') or {}).get('序号')).strip()
            if num:
                numbers[r['record_id']] = num
        if not numbers:
            continue
        ids = list(numbers.keys())
        for i in range(0, len(ids), 100):
            try:
                data = _feishu_api('POST', f'/bitable/v1/apps/{LABEL_BASE_TOKEN}/tables/{tid}/records/batch_get',
                                   json={'record_ids': ids[i:i + 100], 'with_shared_url': True})
            except Exception:
                continue
            for rec in data.get('records') or []:
                url = rec.get('shared_url') or ''
                tok = url.rsplit('/', 1)[-1].split('?')[0] if '/record/' in url else ''
                if tok and rec.get('record_id') in numbers:
                    mp[tok] = {'number': numbers[rec['record_id']], 'table': t['name'],
                               'table_id': tid, 'record_id': rec['record_id']}
    _label_cache.update({'at': time.time(), 'map': mp, 'tables': tables})
    return mp


@production_sync_bp.route('/api/erp/production/label-map', methods=['GET'])
def label_map_status():
    """标签库映射概况(排查用)。?refresh=1 强制重建;?token=xxx 查单个"""
    try:
        mp = _label_map(force=request.args.get('refresh') == '1')
        tok = request.args.get('token')
        by_table = {}
        for v in mp.values():
            by_table[v['table']] = by_table.get(v['table'], 0) + 1
        return jsonify({'ok': True, 'count': len(mp), 'by_table': by_table,
                        'built_at': datetime.fromtimestamp(_label_cache['at'], tz=timezone.utc).isoformat() if _label_cache['at'] else None,
                        'hit': mp.get(tok) if tok else None})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


def _sync_legacy_results(sb) -> dict:
    """标签库里旧版工位直接写进标签记录的结果(表名 *MFGR,有「产品结果」列)→ test_records。
    这些记录没有测试时间字段,用记录的最后修改时间;工段标成「旧版工位」,序列码=该标签的分享token,
    这样磁芯追溯/产线数据按序号或序列码都能找到它。"""
    mp = _label_map()
    tok_by_rid = {v['record_id']: k for k, v in mp.items()}
    stats, total = [], 0
    for t in _label_cache['tables'] or _label_tables():
        if not t['name'].endswith('MFGR'):
            continue
        try:
            recs = _list_records_in(LABEL_BASE_TOKEN, t['table_id'], automatic=True)
        except Exception as e:
            stats.append({'name': t['name'], 'error': str(e)}); continue
        rows = []
        for r in recs:
            f = r.get('fields') or {}
            overall = _flatten_text(f.get('产品结果')).strip().upper()
            if overall not in ('PASS', 'FAIL'):
                continue
            ts_ms = r.get('last_modified_time') or r.get('created_time')
            if not ts_ms:
                continue
            items = {}
            for k, v in f.items():
                if k in ('序号', '产品结果', '生产年月'):
                    continue
                fv = _to_float(v)
                if fv is not None:
                    items['等效n' if k == 'EqN_-' else k] = fv
            rows.append({
                'feishu_record_id': r.get('record_id'), 'feishu_table_id': t['table_id'],
                'timestamp': datetime.fromtimestamp(int(ts_ms) / 1000, tz=timezone.utc).isoformat(),
                'product_code': 'ZZ-H2500011',
                'serial_code': tok_by_rid.get(r.get('record_id')),
                'record_number': _flatten_text(f.get('序号')).strip() or None,
                'core_number': None, 'company': None, 'line': None,
                'station': f'旧版工位({t["name"]})',
                'overall': overall, 'items': items,
            })
        changed = 0
        for i in range(0, len(rows), 200):
            changed += sb.client.rpc('sync_feishu_test_batch', {'p_rows': rows[i:i + 200]}).execute().data
        total += changed
        stats.append({'name': t['name'], 'pulled': len(recs), 'upserted': changed})
    return {'total': total, 'tables': stats}


# ── 序列码解析(给工位软件用) ──────────────────────────────
# 飞书记录分享页现在要登录,工位扫码后没法再靠爬分享页拿序号;改由 ERP 用标签库映射直接答。
_label_map_cache = {'at': 0.0, 'map': None}


def _label_map_cached(max_age=600):
    now = time.time()
    if _label_map_cache['map'] is None or now - _label_map_cache['at'] > max_age:
        _label_map_cache['map'] = _label_map()
        _label_map_cache['at'] = now
    return _label_map_cache['map']


@production_sync_bp.route('/api/erp/production/resolve-serial', methods=['GET'])
def resolve_serial():
    """?token=<扫码得到的分享token或整段URL> → {ok, number, table, record_id}
    找不到时 ok=false(可能是新批次标签还没同步进映射,?refresh=1 强制重建映射)"""
    raw = (request.args.get('token') or '').strip()
    m = re.search(r'/record/([A-Za-z0-9]{20,})', raw)
    tok = m.group(1) if m else raw
    if not tok:
        return jsonify({'ok': False, 'error': '缺 token'}), 400
    try:
        mp = _label_map_cached(0 if request.args.get('refresh') == '1' else 600)
        info = mp.get(tok)
        if not info:
            # 扫码枪常把 URL 整段带进来或大小写漂了,再宽松找一次
            tail = re.search(r'([A-Za-z0-9]{27})$', tok)
            info = mp.get(tail.group(1)) if tail else None
        if not info:
            return jsonify({'ok': False, 'number': None, 'error': '标签库里没有这个序列码'})
        return jsonify({'ok': True, 'number': info['number'], 'table': info['table'], 'record_id': info['record_id']})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── 标签回填:最终判定写回标签记录 ────────────────────────────
# 不重新算判定:直接用 ERP 已算好的 qualified/warning/unqualified_products
# (有任一 PASS 即合格,取最后一次 PASS;warning=曾 PASS 后又 FAIL,按合格取其最后一次 PASS 值)。
_LABEL_FIELD_ALIAS = {'等效n': 'EqN_-'}      # 标签表沿用旧版列名
_label_fields_cache = {}


def _label_table_fields(tid):
    """{字段名: 类型} 1=文本 2=数字"""
    if tid in _label_fields_cache:
        return _label_fields_cache[tid]
    data = _feishu_api('GET', f'/bitable/v1/apps/{LABEL_BASE_TOKEN}/tables/{tid}/fields?page_size=100')
    out = {f['field_name']: f.get('type') for f in (data.get('items') or [])}
    _label_fields_cache[tid] = out
    return out


def _tok_candidates(sn):
    sn = str(sn or '')
    m_tok = re.match(r'^([A-Za-z0-9]{27})(?:https?.*)?$', sn)
    m_tail = re.search(r'([A-Za-z0-9]{27})$', sn)
    return [c for c in (sn, m_tok.group(1) if m_tok else None, m_tail.group(1) if m_tail else None) if c]


def _writeback_labels(sb, product_code='ZZ-H2500011') -> dict:
    """把最终判定写回标签记录。只写有变化的记录;返回统计。"""
    mp = {t: i for t, i in _label_map().items()
          if i['table'].endswith('MFG') or i['table'].endswith('MFGR')}   # 只回填标签表,别碰实验记录表
    by_num = {}                       # 序号 → (token, info);只认 2602N0147 这种标签号,纯数字序号不参与匹配
    _lbl_pat = re.compile(r'^\d{3}[A-Z0-9]N\d{3,}$')
    for tok, info in mp.items():
        if _lbl_pat.match(info['number'] or ''):
            by_num.setdefault(info['number'], (tok, info))

    final = {}
    after = None
    while mp:
        page = sb.client.rpc('production_label_page', {
            'p_product': product_code, 'p_after': after, 'p_size': 500,
        }).execute().data
        if not page:
            break
        for entry in page:
            for result in entry['outcomes']:
                if not result['items']:
                    continue
                tok = next((c for c in _tok_candidates(result['serial_code']) if c in mp), None)
                if not tok and result['record_number'] in by_num:
                    tok = by_num[result['record_number']][0]
                priority = result['priority']
                if tok and (tok not in final or priority < final[tok]['priority']):
                    final[tok] = {'overall': 'FAIL' if priority == 3 else 'PASS',
                                  'priority': priority, 'items': result['items']}
        after = page[-1]['identifier']

    # 按表分组,读当前值只写有变化的
    by_table = {}
    for tok, fin in final.items():
        info = mp[tok]
        by_table.setdefault(info['table_id'], {})[info['record_id']] = fin
    stats = {'matched': len(final), 'updated': 0, 'unchanged': 0, 'tables': []}
    for tid, recs in by_table.items():
        try:
            fields = _label_table_fields(tid)
            current = {r['record_id']: (r.get('fields') or {}) for r in _list_records_in(LABEL_BASE_TOKEN, tid)}
        except Exception as e:
            stats['tables'].append({'table_id': tid, 'error': str(e)})
            continue
        updates = []
        for rid, fin in recs.items():
            cur = current.get(rid, {})
            new_fields = {}
            for k, v in fin['items'].items():
                col = _LABEL_FIELD_ALIAS.get(k, k)
                if col not in fields:
                    continue
                val = round(float(v), 6)
                new_fields[col] = str(val) if fields[col] == 1 else val
            if '产品结果' in fields:
                new_fields['产品结果'] = fin['overall']
            changed = {}
            for col, val in new_fields.items():
                old = cur.get(col)
                # 飞书数字列可能把 1.0 读成字符串 "1"；文本列保持原文比较。
                if fields[col] == 2:
                    same = _to_float(old) == val
                else:
                    same = _flatten_text(old).strip() == str(val)
                if not same:
                    changed[col] = val
            if changed:
                updates.append({'record_id': rid, 'fields': changed})
        stats['unchanged'] += len(recs) - len(updates)
        done = 0
        for i in range(0, len(updates), 100):
            try:
                _feishu_api('POST', f'/bitable/v1/apps/{LABEL_BASE_TOKEN}/tables/{tid}/records/batch_update',
                            json={'records': updates[i:i + 100]})
                done += len(updates[i:i + 100])
            except Exception as e:
                stats['tables'].append({'table_id': tid, 'error': f'写入失败: {e}'})
                break
        stats['updated'] += done
        stats['tables'].append({'table_id': tid, 'matched': len(recs), 'updated': done})
    return stats


@production_sync_bp.route('/api/erp/production/writeback-labels', methods=['POST'])
def writeback_labels():
    """手动触发标签回填(平时由每小时同步自动做)"""
    try:
        return jsonify({'ok': True, **_writeback_labels(SupabaseManager())})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── 序号补全 ────────────────────────────────────────────────
LOGIN_REQUIRED = '__LOGIN_REQUIRED__'
LOGIN_HINT = ('飞书分享页现在要求登录,无法匿名反查序号。请把标签所在 base 的「记录分享」权限改回'
              '「获得链接的任何人可查看」,或让工位端在扫码时就把序号带上(新版工位软件已支持)。')


def _fetch_record_number(serial_id: str) -> str | None:
    """用 serial_code(=飞书 record_id) 反查飞书分享页，解析出序号。
    不需要 token，直接 GET 分享页解析 window.SERVER_DATA.shareRecord。"""
    url = f'https://{site_config.get("FEISHU_DOC_HOST")}/record/{serial_id}'
    try:
        r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=12, allow_redirects=False)
        # 2026-09 起分享页被跳到登录页(记录分享权限收紧):匿名爬不到主字段。
        # 返回哨兵让调用方一眼看出是权限问题,而不是把它记成"无效记录"。
        if r.status_code in (301, 302, 303, 307, 308) and 'accounts.feishu.cn' in (r.headers.get('Location') or ''):
            return LOGIN_REQUIRED
        m = re.search(
            r'window\.SERVER_DATA\.shareRecord\s*=\s*Object\((\{.*?\})\);',
            r.text, re.DOTALL,
        )
        if not m:
            return None
        data = jsonlib.loads(m.group(1))
        record_share = jsonlib.loads(data.get('RecordShare', '{}'))
        pk = record_share.get('primaryKey')
        value = record_share.get('recordData', {}).get(pk, {}).get('value')
        if isinstance(value, list) and value and isinstance(value[0], dict):
            v = value[0]
            return v.get('text') or v.get('number') or v.get('sequence')
        return str(value) if value is not None else None
    except Exception:
        return None


def _feishu_write_number(table_id: str, record_id: str, num: str) -> bool:
    """把序号回写飞书测试数据表的某条记录的'序号'字段。"""
    try:
        _feishu_api(
            'PUT',
            f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{table_id}/records/{record_id}',
            json={'fields': {'序号': num}},
        )
        return True
    except Exception:
        return False


@production_sync_bp.route('/api/erp/production/backfill-numbers', methods=['POST'])
def backfill_numbers():
    """补全序号（Supabase）+ 回写飞书测试数据表。

    只处理「序号为空」的记录(record_number is null)——已补过的一律不碰。
    (原实现遍历全部有序列码的记录、每条都无脑回写飞书,628条里只有191条
     真的缺序号,其余全是重复写同值;数据量上去后不可接受。)

    不用 offset / id 游标：
      - id 是 uuid,不能比较大小做游标;
      - 过滤集会随着补全而缩小,offset 会漏行。
    改为每轮都取「当前仍为空」的最早若干条,补好的自然离开结果集;
    反查不到序号的 serial 由前端累积进 skip 排除,保证收敛不死循环。

    同一序列码往往对应多条记录,而慢操作(GET飞书分享页反查序号 2-3s)
    只跟序列码有关 → 按 serial 分组,一个 serial 只查一次。

    自校正：同步时 record_number 取自飞书「序号」字段(空则 None)。
      - 回写飞书成功 → 下次同步读回序号 → 不再进入本任务
      - 回写飞书失败 → 下次同步仍读到空 → 回到 null → 下次自动重试
    """
    try:
        limit = int(request.args.get('limit') or 200)
    except Exception:
        limit = 200
    skip = {s for s in (request.args.get('skip') or '').split(',') if s}

    sb = SupabaseManager()
    try:
        res = sb.client.table('test_records').select(
            'id, serial_code, record_number, feishu_record_id, feishu_table_id'
        ).neq('serial_code', '').not_.is_('serial_code', 'null')          .is_('record_number', 'null').order('timestamp').limit(limit).execute()
    except Exception as e:
        return jsonify({'ok': False, 'error': f'查询失败: {e}'}), 500

    rows = res.data or []
    # 按序列码分组(保持时间顺序),排除已知查不到的
    from collections import OrderedDict
    by_serial = OrderedDict()
    for r in rows:
        sn = (r.get('serial_code') or '').strip()
        if not sn or sn in skip:
            continue
        by_serial.setdefault(sn, []).append(r)

    sb_filled = 0
    feishu_updated = 0
    failed = 0
    failed_serials = []
    fail_samples = []
    serials_done = 0

    # 时间预算：单次请求 ~10s 内返回，避免网关超时；剩下的下一轮
    TIME_BUDGET = 7.0
    start_ts = time.time()

    _num_pat = re.compile(r'^\d{3}[A-Z]N\d{3,}$')
    login_required = False
    try:
        label = _label_map()          # 首选:标签库 API 映射(应用身份,不受分享页登录限制)
    except Exception:
        label = {}
    for sn, recs in by_serial.items():
        if serials_done > 0 and (time.time() - start_ts) > TIME_BUDGET:
            break
        # 早期扫码把序号本身存进了serial_code(如260XN0054):直接搬,不用爬
        # 扫码偶发把 "https" 粘在 token 后面(如 xxx27位https):按 27 位 token 再查一次
        # 也有扫码枪按错键盘布局把整条 URL 打成大写乱码(…RECORD?IACfrbXuOeukC7cYpdOcRUG9ncg):token 在最后 27 位
        m_tok = re.match(r'^([A-Za-z0-9]{27})(?:https?.*)?$', sn)
        m_tail = re.search(r'([A-Za-z0-9]{27})$', sn)
        cands = [c for c in (sn, m_tok.group(1) if m_tok else None, m_tail.group(1) if m_tail else None) if c]
        hit = next((c for c in cands if c in label), None)
        if _num_pat.match(sn):
            num = sn
        elif hit:
            num = label[hit]['number']
        elif label:
            # 标签库映射已建好但没有这个 token:标签不在标签库里(或不是标签二维码),
            # 爬分享页也不会有(且现在要登录),直接记失败,别把整轮卡在登录墙上
            num = ''
        else:
            num = _fetch_record_number(sn) or ''
            if num == LOGIN_REQUIRED:
                # 权限问题是全局的,再爬其它序列码也一样;停下来把原因说清楚
                login_required = True
                break
        serials_done += 1
        if not num:
            failed += len(recs)
            failed_serials.append(sn)
            if len(fail_samples) < 5:
                fail_samples.append(f'{sn[:12]}: 标签库里没有这个分享链接')
            continue
        for r in recs:
            try:
                sb.client.table('test_records').update(
                    {'record_number': num}
                ).eq('id', r['id']).execute()
                sb_filled += 1
            except Exception:
                failed += 1
                if len(fail_samples) < 5:
                    fail_samples.append(f'{sn[:12]}: Supabase写入失败')
                continue
            ftid = r.get('feishu_table_id')
            frid = r.get('feishu_record_id')
            if ftid and frid:
                if _feishu_write_number(ftid, frid, num):
                    feishu_updated += 1
                else:
                    failed += 1
                    if len(fail_samples) < 5:
                        fail_samples.append(f'{sn[:12]}: 飞书回写失败')

    return jsonify({
        'ok': True,
        'login_required': login_required,
        'hint': LOGIN_HINT if login_required else '',
        'pending': len(by_serial),        # 本轮可处理的序列码数
        'serials_done': serials_done,
        'sb_filled': sb_filled,
        'feishu_updated': feishu_updated,
        'failed': failed,
        'failed_serials': failed_serials,  # 前端累积进 skip
        'done': len(by_serial) == 0,       # 没有待补的了
        'fail_samples': fail_samples,
    })
