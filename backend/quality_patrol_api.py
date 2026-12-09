# -*- coding: utf-8 -*-
"""数据巡航:每天把产线测试数据过一遍,生成一份巡航报告,品质人员签核核对。

来源:2026-09-04 品质议题 QI-20260905-001——代工厂收货端磁芯检 26 颗不合格逐颗追溯到磁芯厂,
发现 17 颗是出厂端贴限值的边缘件被两站测量偏置推出、3 颗出厂端末次 FAIL 仍放行、6 颗磁芯真的变了。
这些都能从数据里天天看出来,不该等一个月后人工翻。

一份报告 = 覆盖一个自然日(北京时间)的:
  ① 各产品/各工位:记录数、PASS/FAIL、物件数、合格/警告/不合格/无效、重测次数
  ② 收货端磁芯检(代工厂) ↔ 出厂端(磁芯厂,CORE_VENDOR)追溯:两站偏置、不合格件归因(边缘件+偏置 / 出厂端末次FAIL放行 / 真实漂移)
  ③ 发现(findings):alert(要处理) / warn(要看) / info
状态:待签核 → 已签核(签核人+备注)。每天 08:10 自动生成前一天的;工作提示 harness 派给品质签核。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
_ASSEMBLY_VENDOR = site_config.get('ASSEMBLY_VENDOR')   # 收货端(组合加工的代工厂)
_CORE_VENDOR = site_config.get('CORE_VENDOR')   # 磁芯出厂端那家(公司名里含这几个字)
import collections
import statistics
from datetime import datetime, timedelta, timezone, date

from flask import Blueprint, request, jsonify

from infrastructure.supabase_client import SupabaseManager
from production_sync import _fetch_all

patrol_bp = Blueprint('quality_patrol', __name__)
_CN = timezone(timedelta(hours=8))

# 参与判定/追溯的项(与工位配置同名)
KEYS = ['Lx_2-3(uH)', 'Lx_6-5(uH)', 'Lk_2-3(uH)', 'Lk_6-5(uH)', '等效n',
        'Cx_2-6(nF)', 'Cx_3-5(nF)', 'Dcr_2-3(mOhm)', 'Dcr_6-5(mOhm)', 'Turn_6-5']
TRACE_KEYS = ['Lx_2-3(uH)', 'Lx_6-5(uH)', 'Lk_2-3(uH)', 'Lk_6-5(uH)', '等效n']
REAL_DRIFT_PCT = 1.0        # 扣掉站间偏置后仍超过这个漂移 → 判"真实漂移"
EDGE_MARGIN_PCT = 0.5       # 出厂端离收货端限值不到这个裕度 → "边缘件"


def _sb():
    return SupabaseManager().client


def _num(v, d=0.0):
    try:
        return float(v) if v not in (None, '') else d
    except (TypeError, ValueError):
        return d


def _day_window(day: date):
    s = datetime(day.year, day.month, day.day, tzinfo=_CN)
    return s.isoformat(), (s + timedelta(days=1)).isoformat()


def _limits(sb, deployment_id, product_code):
    """收货端工位下发的限值 {测试项名: (lo, hi)};读 product_specs 镜像(ERP 下发时同步写)"""
    try:
        rows = (sb.table('product_specs').select('*').eq('deployment_id', deployment_id)
                .eq('product_code', product_code).limit(1).execute().data or [])
    except Exception:
        rows = []
    if rows:
        r = rows[0]
        cfg = r.get('raw_config') if isinstance(r.get('raw_config'), dict) else {}
    else:
        # 镜像表按产品码只留一行(deployment_id=LEGACY),按工位取不到 → 直接读飞书 _产品参数 表
        try:
            import json as _json
            from deployment_config import _find_param_record, _flatten_text
            rec = _find_param_record(deployment_id, product_code)
            cfg = _json.loads(_flatten_text((rec or {}).get('fields', {}).get('配置JSON')) or '{}') if rec else {}
        except Exception:
            cfg = {}
        if not cfg:
            return {}
        r = {}
    items = r.get('test_items') or cfg.get('test_items') or []
    out = {}
    for it in items:
        k = f"{it.get('test_type')}_{it.get('pins')}" + (f"({it['unit']})" if it.get('unit') else '')
        out[k] = (it.get('lower_limit'), it.get('upper_limit'))
    eq = r.get('eq_n_vars') or cfg.get('eq_n_vars') or {}
    if isinstance(eq, dict) and eq.get('n_lower') is not None:
        out['等效n'] = (_num(eq.get('n_lower')), _num(eq.get('n_upper')))
    return out


def _fails(items, limits):
    out = []
    for k, (lo, hi) in (limits or {}).items():
        v = (items or {}).get(k)
        if v is None:
            continue
        v = _num(v)
        if (lo is not None and v < _num(lo)) or (hi is not None and v > _num(hi)):
            out.append({'key': k, 'value': round(v, 5), 'lo': lo, 'hi': hi})
    return out


def _ident(r):
    return r.get('record_number') or r.get('core_number') or r.get('serial_code') or ''


def _classify(recs):
    res = [x.get('overall') for x in recs]
    if 'PASS' not in res:
        return 'unqualified'
    return 'qualified' if res[-1] == 'PASS' else 'warning'


def build_patrol(day: date, scope='all'):
    """生成某天的巡航报告(不落库)。返回 dict: metrics / findings / alert_count / warn_count"""
    sb = _sb()
    since, until = _day_window(day)

    def _q():
        return (sb.client if hasattr(sb, 'client') else sb).table('test_records').select(
            'id,timestamp,product_code,company,line,station,overall,record_number,core_number,serial_code,items'
        ).gte('timestamp', since).lt('timestamp', until).order('timestamp')
    rows = _fetch_all(_q)

    findings = []

    def F(level, text, ref=''):
        findings.append({'level': level, 'text': text, 'ref': ref})

    # ① 各产品/工位
    groups = collections.defaultdict(list)
    for r in rows:
        groups[(r.get('product_code') or '', r.get('company') or '', r.get('line') or '', r.get('station') or '')].append(r)
    stations = []
    for (code, co, ln, st), recs in sorted(groups.items()):
        by_unit = collections.defaultdict(list)
        no_id = 0
        for r in recs:
            u = _ident(r)
            if not u:
                no_id += 1
                continue
            by_unit[u].append(r)
        cats = {u: _classify(v) for u, v in by_unit.items()}
        cnt = collections.Counter(cats.values())
        retests = sorted(((len(v), u) for u, v in by_unit.items()), reverse=True)
        gt3 = [u for n, u in retests if n >= 3]
        meas_anom = 0
        for r in recs:
            if r.get('overall') != 'FAIL':
                continue
            items = r.get('items')
            if isinstance(items, str):
                try:
                    items = __import__('json').loads(items)
                except (ValueError, TypeError):
                    items = {}
            for k, v in (items or {}).items():
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if fv < 0 or (('Dcr' in str(k)) and '7-8' in str(k) and fv > 500):
                    meas_anom += 1
                    break
        row = {
            'product_code': code, 'company': co, 'line': ln, 'station': st,
            'records': len(recs),
            'pass': sum(1 for r in recs if r.get('overall') == 'PASS'),
            'fail': sum(1 for r in recs if r.get('overall') == 'FAIL'),
            'units': len(by_unit), 'qualified': cnt.get('qualified', 0), 'warning': cnt.get('warning', 0),
            'unqualified': cnt.get('unqualified', 0), 'no_id': no_id,
            'retest_max': retests[0][0] if retests else 0, 'retest_gt3': gt3[:20],
            'meas_anom': meas_anom,
            'unqualified_ids': [u for u, c in cats.items() if c == 'unqualified'][:60],
            'warning_ids': [u for u, c in cats.items() if c == 'warning'][:60],
        }
        stations.append(row)
        label = f"{co or '-'}/{st or '-'} {code}"
        if row['units'] and row['unqualified'] / row['units'] >= 0.10:
            F('warn', f"{label}:当日 {row['units']} 颗中 {row['unqualified']} 颗不合格({row['unqualified'] / row['units']:.0%})", label)
        if no_id:
            F('warn', f"{label}:{no_id} 条记录没有序号/序列码/磁芯编号,归无效,追不到是哪颗——检查工位是否扫标签", label)
        if gt3:
            F('warn', f"{label}:{len(gt3)} 颗当天重测≥3 次({'、'.join(gt3[:6])}{'…' if len(gt3) > 6 else ''}),疑似测到过为止", label)
        if meas_anom:
            F('warn', f"{label}:{meas_anom} 条 FAIL 含负值/NTC开路等测量异常值,疑似探针/夹具接触不良,建议复测并排查夹具,勿直接判废", label)

    # ② 收货端磁芯检 ↔ 出厂端追溯(产品码含"磁芯检",收货端=公司名不含 CORE_VENDOR 的)
    traces = []
    core_codes = sorted({k[0] for k in groups if '磁芯检' in (k[0] or '')})
    for code in core_codes:
        recv = [(k, v) for k, v in groups.items() if k[0] == code and k[1] and _CORE_VENDOR not in k[1]]
        for (c_, co, ln, st), recs in recv:
            by_core = collections.defaultdict(list)
            for r in recs:
                if r.get('core_number'):
                    by_core[r['core_number']].append(r)
            if not by_core:
                continue
            ids = list(by_core.keys())
            dm = []
            sbc = sb.client if hasattr(sb, 'client') else sb
            for i in range(0, len(ids), 200):
                dm += (sbc.table('test_records').select('id,timestamp,company,station,core_number,overall,items')
                       .eq('product_code', code).ilike('company', f'%{_CORE_VENDOR}%').in_('core_number', ids[i:i + 200])
                       .order('timestamp').execute().data or [])
            by_dm = collections.defaultdict(list)
            for r in dm:
                by_dm[r['core_number']].append(r)
            dep = f'{co}-{ln}-{st}'
            LH = _limits(sb, dep, code)
            cats = {u: _classify(v) for u, v in by_core.items()}
            # 两站偏置(用当天收货端合格的磁芯)
            deltas = collections.defaultdict(list)
            for u, cat in cats.items():
                if cat != 'qualified' or u not in by_dm:
                    continue
                h = next((r for r in reversed(by_core[u]) if r.get('overall') == 'PASS'), None)
                d = next((r for r in reversed(by_dm[u]) if r.get('overall') == 'PASS'), None) or by_dm[u][-1]
                for k in KEYS:
                    a, b = _num((d.get('items') or {}).get(k)), _num((h.get('items') or {}).get(k))
                    if a and b:
                        deltas[k].append((b - a) / abs(a) * 100)
            bias = {k: {'median': round(statistics.median(v), 3), 'sigma': round(statistics.pstdev(v), 3), 'n': len(v)}
                    for k, v in deltas.items() if v}
            # 不合格件归因
            marginal, shipped_fail, real, no_dm = [], [], [], []
            for u, cat in cats.items():
                if cat != 'unqualified':
                    continue
                h = by_core[u][-1]
                fl = _fails(h.get('items'), LH) if LH else []
                dr = by_dm.get(u) or []
                if not dr:
                    no_dm.append({'core': u, 'fails': fl})
                    continue
                d_last = dr[-1]
                d_pass = next((r for r in reversed(dr) if r.get('overall') == 'PASS'), None)
                if d_last.get('overall') != 'PASS':
                    shipped_fail.append({'core': u, 'dm_tests': len(dr), 'dm_last': d_last.get('timestamp'),
                                         'dm_fails': [x['key'] for x in _fails(d_last.get('items'), LH)] if LH else [],
                                         'fails': fl})
                    continue
                det, is_real = [], False
                for f in fl:
                    a = _num((d_pass.get('items') or {}).get(f['key']))
                    if not a:
                        continue
                    delta = (f['value'] - a) / abs(a) * 100
                    excess = delta - (bias.get(f['key']) or {}).get('median', 0)
                    det.append({'key': f['key'], 'dm': round(a, 5), 'recv': f['value'], 'delta_pct': round(delta, 2),
                                'excess_pct': round(excess, 2), 'lo': f['lo'], 'hi': f['hi']})
                    if abs(excess) > REAL_DRIFT_PCT:
                        is_real = True
                rec = {'core': u, 'recv_tests': len(by_core[u]), 'dm_tests': len(dr), 'dm_at': d_pass.get('timestamp'), 'detail': det}
                (real if is_real else marginal).append(rec)
            # 出厂端边缘件(当天收货的、出厂端值离收货端限值不到 0.5% 的)
            edge = []
            if LH:
                for u in by_core:
                    dr = by_dm.get(u) or []
                    d_pass = next((r for r in reversed(dr) if r.get('overall') == 'PASS'), None)
                    if not d_pass:
                        continue
                    for k in TRACE_KEYS:
                        lo, hi = LH.get(k, (None, None))
                        a = _num((d_pass.get('items') or {}).get(k))
                        if not a or lo is None or hi is None:
                            continue
                        m = min((a - _num(lo)) / a * 100, (_num(hi) - a) / a * 100)
                        if m < EDGE_MARGIN_PCT:
                            edge.append({'core': u, 'key': k, 'dm': round(a, 5), 'margin_pct': round(m, 2), 'recv': cats.get(u)})
            dm_retest_gt3 = [u for u in by_core if len(by_dm.get(u) or []) >= 3]
            tr = {
                'product_code': code, 'recv_station': f'{co}/{ln}/{st}', 'limits_version_dep': dep,
                'cores': len(by_core), 'with_dm': sum(1 for u in by_core if u in by_dm),
                'qualified': sum(1 for c in cats.values() if c == 'qualified'),
                'warning': sum(1 for c in cats.values() if c == 'warning'),
                'unqualified': sum(1 for c in cats.values() if c == 'unqualified'),
                'bias': bias, 'marginal': marginal, 'shipped_fail': shipped_fail, 'real_drift': real, 'no_dm': no_dm,
                'edge_from_dm': edge[:80], 'dm_retest_gt3': dm_retest_gt3[:40], 'limits_found': bool(LH),
            }
            traces.append(tr)
            lab = f"{co}/{st} {code}"
            if shipped_fail:
                F('alert', f"{lab}:{len(shipped_fail)} 颗{_CORE_VENDOR}最后一次测试是 FAIL 仍发到{_ASSEMBLY_VENDOR}——磁芯 {'、'.join(x['core'] for x in shipped_fail[:8])}"
                           f"{'…' if len(shipped_fail) > 8 else ''}({_CORE_VENDOR}出厂放行规则要求最后一次必须 PASS)", lab)
            if real:
                desc = '；'.join(f"{x['core']}:" + ','.join(f"{d['key'].split('(')[0]}{d['excess_pct']:+.1f}%" for d in x['detail'] if abs(d['excess_pct']) > REAL_DRIFT_PCT) for x in real[:6])
                F('alert', f"{lab}:{len(real)} 颗扣掉站间偏置后仍漂移>{REAL_DRIFT_PCT:g}%(磁芯本身变化或治具就位)——{desc}{'…' if len(real) > 6 else ''}", lab)
            if marginal:
                F('warn', f"{lab}:{len(marginal)} 颗为{_CORE_VENDOR}端贴限值的边缘件被站间偏置推出(扣偏置后漂移≤{REAL_DRIFT_PCT:g}%)——"
                          f"{'、'.join(x['core'] for x in marginal[:10])}{'…' if len(marginal) > 10 else ''}", lab)
            for k, b in bias.items():
                if k in TRACE_KEYS and abs(b['median']) >= 0.3 and b['n'] >= 5:
                    F('warn', f"{lab}:{k} 收货端读数比{_CORE_VENDOR} {b['median']:+.2f}%(n={b['n']},σ{b['sigma']:.2f})——偏置持续存在,需金样扣偏或出厂保护带", lab)
            if no_dm:
                F('warn', f"{lab}:{len(no_dm)} 颗不合格磁芯在{_CORE_VENDOR}没有测试记录({'、'.join(x['core'] for x in no_dm[:6])})", lab)
            if dm_retest_gt3:
                F('info', f"{lab}:当天收到的磁芯里 {len(dm_retest_gt3)} 颗在{_CORE_VENDOR}测过≥3 次", lab)
            if not LH:
                F('info', f"{lab}:没读到收货端下发限值(product_specs 无 {dep}),不合格项按工位判定,未逐项归因", lab)

    # ③ PD局放与拉载跨站追溯(初测PASS后拉载/复测FAIL劣化、重测放行、工位断流)
    pd_metrics = {}
    try:
        raw_sb = sb.client if hasattr(sb, 'client') else sb
        pd_rows = (raw_sb.table('pdtest_runs')
                   .select('serial,started_at,judgment,pd_max_pc,station,product_code')
                   .eq('demo', False).gte('started_at', since).lt('started_at', until)
                   .order('started_at').limit(3000).execute().data or [])
        lt_rows = (raw_sb.table('loadtest_runs')
                   .select('product_code,started_at,ended_at,station,status')
                   .gte('started_at', since).lt('started_at', until)
                   .order('started_at').limit(2000).execute().data or [])
        pd_metrics = {'pd_records': len(pd_rows), 'loadtest_records': len(lt_rows)}

        def _pdt(v):
            if not v:
                return None
            try:
                return datetime.fromisoformat(str(v).replace('Z', '+00:00'))
            except Exception:
                return None

        _grace_dt = datetime.fromisoformat(until) - timedelta(hours=2)
        retest_missing = []
        for lr in lt_rows:
            if str(lr.get('status') or '').lower() != 'complete':
                continue
            sn = str(lr.get('product_code') or '').strip()
            end_dt = _pdt(lr.get('ended_at'))
            if not sn or not end_dt:
                continue
            if end_dt >= _grace_dt:
                continue
            has_after = False
            for r in pd_rows:
                if r.get('serial') != sn:
                    continue
                st = _pdt(r.get('started_at'))
                if st and st >= end_dt:
                    has_after = True
                    break
            if not has_after:
                retest_missing.append(sn)
        pd_metrics['loadtest_completed'] = sum(1 for lr in lt_rows if str(lr.get('status') or '').lower() == 'complete')
        pd_metrics['retest_missing'] = len(retest_missing)
        if retest_missing:
            F('alert', f"PD局放拉载后复测缺失：{day.isoformat()} 有 {len(retest_missing)} 台拉载已完成但拉载结束至今无线上复测PD(初测有、复测黑盒)——{'、'.join(retest_missing[:8])}{'…' if len(retest_missing) > 8 else ''}", 'PD局放')
        if pd_rows and not any(r.get('product_code') for r in pd_rows):
            F('warn', f"PD局放 {len(pd_rows)} 条记录均无产品料号(pdtest_runs.product_code 空)，跨工序追溯无法落到产品", 'PD局放')
        if rows and lt_rows and not pd_rows:
            F('alert', f"PD局放工位断流：{day.isoformat()} 产线与拉载有 {len(lt_rows)} 条记录，但 pdtest_runs 当日为 0 条(疑似采集离线或漏测)", 'PD局放')
        elif rows and lt_rows and pd_rows:
            def _ts_local(v):
                if not v:
                    return None
                try:
                    d = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
                    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    return None
            _last_pd = max(filter(None, (_ts_local(r.get('started_at')) for r in pd_rows)), default=None)
            _last_lt = max(filter(None, (_ts_local(r.get('started_at')) for r in lt_rows)), default=None)
            if _last_pd and _last_lt and (_last_lt - _last_pd) > timedelta(hours=6):
                F('alert', f"PD局放工位局部断流：{day.isoformat()} 拉载台最后一条 {_last_lt:%H:%M}，PD 最后一条 {_last_pd:%H:%M}，静默超 6 小时（拉载后复测 PD 未上线，疑似采集离线或漏测）", 'PD局放')
        if pd_rows:
            fail_sns = sorted({str(r.get('serial') or '').strip() for r in pd_rows
                               if r.get('serial') and str(r.get('judgment') or '').upper() != 'PASS'})
            if fail_sns:
                hist_pd = (raw_sb.table('pdtest_runs')
                           .select('serial,started_at,judgment,pd_max_pc')
                           .eq('demo', False).in_('serial', fail_sns[:100]).lt('started_at', until)
                           .order('started_at').limit(1500).execute().data or [])
                hist_lt = (raw_sb.table('loadtest_runs')
                           .select('product_code,started_at')
                           .in_('product_code', fail_sns[:100]).lt('started_at', until)
                           .order('started_at').limit(500).execute().data or [])
                lt_map = collections.defaultdict(list)
                for lr in hist_lt:
                    if lr.get('product_code') and lr.get('started_at'):
                        lt_map[lr['product_code']].append(lr['started_at'])
                by_sn = collections.defaultdict(list)
                for pr in hist_pd:
                    if pr.get('serial'):
                        by_sn[pr['serial']].append(pr)
                regressed, passthrough = [], []
                for sn, seq in sorted(by_sn.items()):
                    passes = [x['started_at'] for x in seq if str(x.get('judgment') or '').upper() == 'PASS']
                    fails = [x for x in seq if str(x.get('judgment') or '').upper() == 'FAIL']
                    if not fails:
                        continue
                    max_pc = max((_num(x.get('pd_max_pc')) for x in fails if x.get('pd_max_pc') is not None), default=0.0)
                    final_j = str(seq[-1].get('judgment') or '').upper()
                    if passes and fails[-1]['started_at'] > min(passes):
                        has_lt = any(min(passes) <= t <= fails[-1]['started_at'] for t in lt_map.get(sn, []))
                        regressed.append(f"{sn}({'拉载后' if has_lt else '复测'}{max_pc:g}pC→{final_j})")
                    elif len(fails) >= 2 and final_j == 'PASS':
                        passthrough.append(f"{sn}(FAIL×{len(fails)}后PASS)")
                if regressed:
                    F('alert', f"PD局放跨工序劣化：{len(regressed)} 颗初测PASS后复测FAIL——{'、'.join(regressed[:8])}{'…' if len(regressed) > 8 else ''}", 'PD局放')
                if passthrough:
                    F('warn', f"PD局放多次FAIL后重测PASS：{len(passthrough)} 颗({'、'.join(passthrough[:8])}{'…' if len(passthrough) > 8 else ''})，警惕间歇性局放放行", 'PD局放')
                # 复测守恒：拉载已完成的单元，必须有拉载结束后的复测PD记录
                lt_ended_rows = (raw_sb.table('loadtest_runs')
                                 .select('product_code,started_at,ended_at')
                                 .gte('started_at', since).lt('started_at', until)
                                 .order('started_at').limit(2000).execute().data or [])
                pd_start_map = collections.defaultdict(list)
                for pr in pd_rows:
                    if pr.get('serial') and pr.get('started_at'):
                        pd_start_map[pr['serial']].append(pr['started_at'])
                missing_retest = []
                for lr in lt_ended_rows:
                    code = lr.get('product_code')
                    ended = lr.get('ended_at') or lr.get('started_at')
                    if not code or not ended:
                        continue
                    times = pd_start_map.get(code, [])
                    if not any(t > ended for t in times):
                        missing_retest.append(code)
                if missing_retest:
                    F('warn', f"PD局放复测缺失：{len(missing_retest)} 颗完成拉载但线上无拉载后复测PD记录({'、'.join(missing_retest[:8])}{'…' if len(missing_retest) > 8 else ''})，疑似采集离线/漏传", 'PD局放')
    except Exception as e:
        pd_metrics = {'error': str(e)}

    if not rows and not pd_metrics.get('pd_records'):
        F('info', f"{day.isoformat()} 没有任何测试记录", '')
    alert_count = sum(1 for f in findings if f['level'] == 'alert')
    warn_count = sum(1 for f in findings if f['level'] == 'warn')
    return {'patrol_date': day.isoformat(), 'scope': scope,
            'metrics': {'records': len(rows), 'stations': stations, 'traces': traces, 'pdtest': pd_metrics},
            'findings': findings, 'alert_count': alert_count, 'warn_count': warn_count}


def run_patrol(day: date, generated_by='scheduler', scope='all'):
    """生成并落库(同日同范围覆盖;已签核的不覆盖,除非 force)"""
    sb = _sb()
    rep = build_patrol(day, scope)
    ex = (sb.table('quality_patrol').select('id,status').eq('patrol_date', day.isoformat())
          .eq('scope', scope).limit(1).execute().data or [])
    row = {**rep, 'generated_by': generated_by, 'updated_at': datetime.now(_CN).isoformat()}
    if ex:
        if ex[0].get('status') == '已签核' and not generated_by.startswith('force'):
            return {'skipped': True, 'reason': '已签核,不覆盖', 'id': ex[0]['id']}
        sb.table('quality_patrol').update(row).eq('id', ex[0]['id']).execute()
        row['id'] = ex[0]['id']
    else:
        res = sb.table('quality_patrol').insert(row).execute().data
        row['id'] = (res or [{}])[0].get('id')
    return row


@patrol_bp.route('/api/erp/quality-patrol/list', methods=['GET'])
def patrol_list():
    try:
        limit = min(int(request.args.get('limit') or 60), 365)
        rows = (_sb().table('quality_patrol')
                .select('id,patrol_date,scope,status,alert_count,warn_count,signed_by,signed_at,sign_note,generated_by,created_at,updated_at')
                .order('patrol_date', desc=True).limit(limit).execute().data or [])
        return jsonify({'success': True, 'items': rows,
                        'pending': sum(1 for r in rows if r.get('status') == '待签核')})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@patrol_bp.route('/api/erp/quality-patrol/pending-count', methods=['GET'])
def patrol_pending_count():
    try:
        rows = _sb().table('quality_patrol').select('id,alert_count').eq('status', '待签核').execute().data or []
        return jsonify({'success': True, 'count': len(rows), 'alerts': sum(int(r.get('alert_count') or 0) for r in rows)})
    except Exception as e:
        return jsonify({'success': False, 'count': 0, 'alerts': 0, 'error': str(e)}), 200


@patrol_bp.route('/api/erp/quality-patrol/<pid>', methods=['GET'])
def patrol_get(pid):
    try:
        rows = _sb().table('quality_patrol').select('*').eq('id', pid).limit(1).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '报告不存在'}), 404
        return jsonify({'success': True, 'item': rows[0]})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@patrol_bp.route('/api/erp/quality-patrol/run', methods=['POST'])
def patrol_run():
    """手动生成/重算某天。body: {date: YYYY-MM-DD(默认昨天), by, force}"""
    d = request.get_json() or {}
    try:
        day = datetime.strptime(d['date'], '%Y-%m-%d').date() if d.get('date') else (datetime.now(_CN).date() - timedelta(days=1))
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': '日期格式 YYYY-MM-DD'}), 400
    try:
        who = str(d.get('by') or '')
        row = run_patrol(day, generated_by=('force:' if d.get('force') else 'manual:') + who)
        return jsonify({'success': True, 'item': row})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@patrol_bp.route('/api/erp/quality-patrol/<pid>/sign', methods=['POST'])
def patrol_sign(pid):
    """品质签核。body: {signed_by*, note}"""
    d = request.get_json() or {}
    who = str(d.get('signed_by') or '').strip()
    if not who:
        return jsonify({'success': False, 'error': '缺签核人'}), 400
    try:
        sb = _sb()
        sb.table('quality_patrol').update({
            'status': '已签核', 'signed_by': who, 'signed_at': datetime.now(_CN).isoformat(),
            'sign_note': str(d.get('note') or '')[:2000], 'updated_at': datetime.now(_CN).isoformat(),
        }).eq('id', pid).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
