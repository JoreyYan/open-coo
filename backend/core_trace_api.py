"""磁芯追溯：同一识别号(磁芯编号/序号/序列码)跨工位的测量档案 + 两站对比。
对应前端页面: /erp/core-trace
"""
from __future__ import annotations
import math
from flask import Blueprint, jsonify, request

from production_sync import _fetch_all, _load_spec_map, _spec_meta, _eval_items
from infrastructure.supabase_client import SupabaseManager

core_trace_bp = Blueprint('core_trace', __name__)

_lib_spec_cache: dict = {}   # product_code -> (ts, spec_map)


def _load_product_lib_spec(product_code):
    """偏中心的基准:产品规格库(飞书 _产品配置 表)的中心值/上下限。5分钟缓存。"""
    import time
    hit = _lib_spec_cache.get(product_code)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    try:
        from production_sync import _config_table_id, _list_records, _flatten_text, _spec_map
        import json as jsonlib
        tid = _config_table_id()
        for r in _list_records(tid):
            f = r.get('fields') or {}
            if _flatten_text(f.get('产品编号')) == product_code:
                cfg = jsonlib.loads(_flatten_text(f.get('配置JSON')) or '{}')
                m = _spec_map(cfg)
                _lib_spec_cache[product_code] = (time.time(), m)
                return m
    except Exception:
        pass
    return None


def _num_items(items):
    out = {}
    for k, v in (items or {}).items():
        try:
            fv = float(v)
            if not (math.isnan(fv) or math.isinf(fv)):
                out[k] = fv
        except (TypeError, ValueError):
            continue
    return out


@core_trace_bp.route('/api/erp/core-trace/journey', methods=['GET'])
def journey():
    """单颗档案：?number=2002 → 该识别号在所有工位的全部测试记录(按时间),
    并附每个数值项相对上一条记录的漂移%。"""
    number = (request.args.get('number') or '').strip()
    if not number:
        return jsonify({'error': '缺 number 参数'}), 400
    sb = SupabaseManager()
    try:
        rows = _fetch_all(lambda: sb.client.table('test_records')
                          .select('product_code, company, line, station, overall, timestamp, '
                                  'core_number, record_number, serial_code, items')
                          .or_(f'core_number.eq.{number},record_number.eq.{number},serial_code.eq.{number}')
                          .order('timestamp'))
    except Exception as e:
        return jsonify({'error': f'查询失败: {e}'}), 500

    labels = []
    seen = set()
    out = []
    prev_vals = {}
    for r in rows:
        vals = _num_items(r.get('items'))
        for k in vals:
            if k not in seen:
                seen.add(k)
                labels.append(k)
        deltas = {}
        for k, v in vals.items():
            pv = prev_vals.get(k)
            if pv not in (None, 0):
                deltas[k] = round((v - pv) / abs(pv) * 100, 3)
        out.append({
            'timestamp': r.get('timestamp'),
            'product_code': r.get('product_code'),
            'company': r.get('company'), 'line': r.get('line'), 'station': r.get('station'),
            'overall': r.get('overall'),
            'values': vals, 'delta_pct': deltas,
        })
        prev_vals.update(vals)
    # 逐条标出超差项:每个工位的规格可能不同(出厂端/收货端容差曾不一致),
    # 所以按"该记录自己工位的下发规格"判,不能一套规格套全程
    spec_cache = {}
    try:
        sb2 = SupabaseManager()
        for rec, raw in zip(out, rows):
            key = (raw.get('product_code'), raw.get('company'), raw.get('line'))
            if key not in spec_cache:
                m, upd = _spec_meta(sb2, key[0] or '', key[1], key[2])
                spec_cache[key] = (m or {}, upd)
            specs, spec_upd = spec_cache[key]
            # 缺项(规格有、记录没有)只对改规格 10 分钟后测的记录判,见 production_sync._eval_items
            rec['evals'] = _eval_items(rec.get('values') or {}, specs, spec_upd, rec.get('timestamp'))
            rec['spec'] = {k: {'lo': v.get('lo'), 'hi': v.get('hi'), 'std': v.get('standard')}
                           for k, v in specs.items()}
    except Exception:
        import traceback; traceback.print_exc()
    return jsonify({'ok': True, 'number': number, 'labels': labels,
                    'count': len(out), 'records': out})


@core_trace_bp.route('/api/erp/core-trace/compare', methods=['GET'])
def compare():
    """两站对比：两边都测过的识别号,各取该站最后一次记录,算共同数值项的漂移%。
    Query: a_company,a_line,a_station, b_company,b_line,b_station, product?, from?, to?"""
    def _station_args(prefix):
        return (request.args.get(f'{prefix}_company'), request.args.get(f'{prefix}_line'),
                request.args.get(f'{prefix}_station'))
    a = _station_args('a')
    b = _station_args('b')
    if not (a[0] and b[0]):
        return jsonify({'error': '缺 a/b 工位参数'}), 400
    product = request.args.get('product')
    date_from = request.args.get('from')
    date_to = request.args.get('to')
    sb = SupabaseManager()

    def _fetch(st):
        def _q():
            q = sb.client.table('test_records') \
                .select('core_number, record_number, serial_code, overall, timestamp, items, product_code') \
                .eq('company', st[0])
            if st[1]:
                q = q.eq('line', st[1])
            if st[2]:
                q = q.eq('station', st[2])
            if product:
                q = q.eq('product_code', product)
            if date_from:
                q = q.gte('timestamp', date_from)
            if date_to:
                q = q.lte('timestamp', date_to)
            return q.order('timestamp')
        return _fetch_all(_q)

    def _latest_by_id(rows):
        m = {}
        for r in rows:
            key = (r.get('core_number') or r.get('record_number') or r.get('serial_code') or '').strip()
            if not key:
                continue
            prev = m.get(key)
            if prev is None or (r.get('timestamp') or '') > (prev.get('timestamp') or ''):
                m[key] = r
        return m

    try:
        ma = _latest_by_id(_fetch(a))
        mb = _latest_by_id(_fetch(b))
    except Exception as e:
        return jsonify({'error': f'查询失败: {e}'}), 500

    common_ids = set(ma) & set(mb)

    # 标准中心值:基准=产品规格库(_产品配置表);库里没有才退B站下发配置。
    # 产品取共同记录里出现最多的
    specs = {}
    try:
        from collections import Counter
        pcs = Counter(mb[u].get('product_code') for u in common_ids if mb[u].get('product_code'))
        spec_product = product or (pcs.most_common(1)[0][0] if pcs else None)
        if spec_product:
            specs = _load_product_lib_spec(spec_product) or \
                    _load_spec_map(sb, spec_product, b[0], b[1]) or \
                    _load_spec_map(sb, spec_product) or {}
    except Exception:
        specs = {}
    standards = {k: {'standard': v.get('standard'), 'lo': v.get('lo'), 'hi': v.get('hi')}
                 for k, v in specs.items() if v.get('standard') is not None}

    def _dev(vals):
        out = {}
        for k, v in vals.items():
            s = standards.get(k, {}).get('standard')
            if s not in (None, 0):
                out[k] = round((v - s) / abs(s) * 100, 3)
        return out

    labels = []
    seen = set()
    rows_out = []
    for uid in common_ids:
        va = _num_items(ma[uid].get('items'))
        vb = _num_items(mb[uid].get('items'))
        common_keys = [k for k in va if k in vb]
        for k in common_keys:
            if k not in seen:
                seen.add(k)
                labels.append(k)
        deltas = {}
        max_abs = 0.0
        for k in common_keys:
            if va[k] != 0:
                d = round((vb[k] - va[k]) / abs(va[k]) * 100, 3)
                deltas[k] = d
                max_abs = max(max_abs, abs(d))
        rows_out.append({
            'identifier': uid,
            'a_time': ma[uid].get('timestamp'), 'a_overall': ma[uid].get('overall'), 'a_values': va,
            'b_time': mb[uid].get('timestamp'), 'b_overall': mb[uid].get('overall'), 'b_values': vb,
            'delta_pct': deltas, 'max_abs_delta': round(max_abs, 3),
            'dev_a_pct': _dev(va), 'dev_b_pct': _dev(vb),
        })
    rows_out.sort(key=lambda x: x['max_abs_delta'], reverse=True)
    return jsonify({'ok': True, 'labels': labels, 'standards': standards,
                    'a_total': len(ma), 'b_total': len(mb), 'both': len(rows_out),
                    'rows': rows_out[:500]})
