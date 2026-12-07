# -*- coding: utf-8 -*-
"""拉载测试(module-test)数据接收端。

产线软件 → <PUBLIC_SITE_URL>/api/loadtest/*  (Vercel 域名，产线无VPN可达)
          → Vercel rewrite → 本服务(Railway) → Supabase

设计要点
  · 幂等：run_key 唯一；samples/events 按 (run_id, seq) upsert，重传不产生重复
  · 分批：采样点按批上传（建议 500 条/批），网络差时可断点续传
  · 只收校正后的关键数据：原始全量留在产线本地 CSV，服务端不再做任何换算
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from infrastructure.supabase_client import SupabaseManager

loadtest_bp = Blueprint('loadtest', __name__)

INGEST_TOKEN = os.getenv('LOADTEST_INGEST_TOKEN', '')
MAX_BATCH = 1000

# 云端只存校正后的关键数据；原始全量留在产线本地 CSV
SAMPLE_COLS = (
    # 功率计：本身是校准基准，直接存
    'meter_input_v', 'meter_input_a', 'meter_input_w',
    'meter_output_v', 'meter_output_a', 'meter_output_w',
    # DSP：校正后（超出标定范围由产线端写 null，服务端不外推）
    'vbus_v', 'ibus_a', 'vbat_v', 'ibat_a',
    'input_w', 'output_w', 'efficiency',
    # NTC2：换算电阻(kΩ)与温度(℃)；NTC1 无校正，如实存原始值
    'ntc2_r_kohm', 'ntc2_temp_c', 'ntc1_raw',
)


def _auth_ok() -> bool:
    """拉载工位令牌 LOADTEST_INGEST_TOKEN,或员工登录 / 助手。口径见 station_auth。"""
    from station_auth import allowed
    return allowed('LOADTEST_INGEST_TOKEN')


def _denied():
    return jsonify({'ok': False, 'error': 'unauthorized'}), 401


def _num(v):
    if v is None or v == '':
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _int(v):
    n = _num(v)
    return None if n is None else int(n)


def _ts(v):
    """epoch 秒 或 ISO 字符串 → ISO8601(UTC)。"""
    if v is None or v == '':
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(float(v), tz=timezone.utc).isoformat()
    s = str(v)
    try:
        return datetime.fromtimestamp(float(s), tz=timezone.utc).isoformat()
    except ValueError:
        return s


@loadtest_bp.route('/api/loadtest/ping', methods=['GET'])
def ping():
    """产线软件开机自检：确认这条链路通。"""
    return jsonify({'ok': True, 'service': 'loadtest-ingest',
                    'auth_required': bool(INGEST_TOKEN)})


@loadtest_bp.route('/api/loadtest/run', methods=['POST'])
def upsert_run():
    """创建/更新一次测试轮次。Body 至少含 run_key, product_code, started_at。
    可多次调用：开始时建，结束时补 ended_at/status/summary。"""
    if not _auth_ok():
        return jsonify({'ok': False, 'error': '鉴权失败'}), 401
    d = request.get_json(silent=True) or {}
    run_key = (d.get('run_key') or '').strip()
    if not run_key:
        return jsonify({'ok': False, 'error': '缺 run_key'}), 400
    if not (d.get('product_code') or '').strip():
        return jsonify({'ok': False, 'error': '缺 product_code'}), 400

    row = {
        'run_key': run_key,
        'product_code': d['product_code'].strip(),
        'core_number': (d.get('core_number') or '').strip() or None,
        'company': d.get('company'), 'line': d.get('line'), 'station': d.get('station'),
        'deployment_id': d.get('deployment_id'),
        'started_at': _ts(d.get('started_at')),
        'ended_at': _ts(d.get('ended_at')),
        'status': d.get('status') or 'running',
        'failure': d.get('failure'),
        'cycles': _int(d.get('cycles')),
        'minutes': _num(d.get('minutes')),
        'voltage': _num(d.get('voltage')),
        'current': _num(d.get('current')),
        'config': d.get('config'),
        'summary': d.get('summary'),
        'calibration_id': d.get('calibration_id'),
        'ntc2_profile_id': d.get('ntc2_profile_id'),
        'app_version': d.get('app_version'),
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }
    # 只写客户端本次真正提交的字段：避免收尾调用(不带 core_number 等)把已有值冲成 null
    always = {'run_key', 'product_code', 'status', 'updated_at'}
    row = {k: v for k, v in row.items()
           if k in always or k in d or (k == 'started_at' and v is not None)}
    try:
        sb = SupabaseManager()
        # 注意：PostgREST 的 upsert 是 INSERT..ON CONFLICT，部分更新会先撞 NOT NULL；
        # 因此已存在的轮次走 UPDATE，只有首次创建才 INSERT。
        q = sb.client.table('loadtest_runs').select('id').eq('run_key', run_key).limit(1).execute()
        if q.data:
            rid = q.data[0]['id']
            sb.client.table('loadtest_runs').update(row).eq('id', rid).execute()
        else:
            if not row.get('started_at'):
                return jsonify({'ok': False, 'error': '首次创建轮次必须带 started_at'}), 400
            r = sb.client.table('loadtest_runs').insert(row).execute()
            rid = (r.data or [{}])[0].get('id')
        if row.get('status') == 'complete' and 'summary' in d and rid:
            # 产线收尾：算好 ERP 页面要用的指标（结局/稳态效率/温升曲线/NTC），失败不影响上传
            try:
                cur = sb.client.table('loadtest_runs').select('*').eq('id', rid).limit(1).execute().data
                if cur:
                    _compute_erp(sb, cur[0])
                    _fleet_cache.clear()
                from coo_impulse import emit_ops_event
                emit_ops_event('loadtest_runs', 'complete', {
                    'run_key': run_key,
                    'product_code': row.get('product_code'),
                }, min_interval_sec=3.0)
            except Exception:
                import traceback
                traceback.print_exc()
        return jsonify({'ok': True, 'run_id': rid, 'run_key': run_key})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


def _resolve_run(sb, d):
    rid = d.get('run_id')
    if rid:
        return rid
    rk = (d.get('run_key') or '').strip()
    if not rk:
        return None
    q = sb.client.table('loadtest_runs').select('id').eq('run_key', rk).limit(1).execute()
    return (q.data or [{}])[0].get('id')


@loadtest_bp.route('/api/loadtest/samples', methods=['POST'])
def push_samples():
    """上传一批采样点。Body: {run_key|run_id, samples:[{seq, ts, ...}]}"""
    if not _auth_ok():
        return jsonify({'ok': False, 'error': '鉴权失败'}), 401
    d = request.get_json(silent=True) or {}
    samples = d.get('samples') or []
    if not isinstance(samples, list) or not samples:
        return jsonify({'ok': False, 'error': 'samples 为空'}), 400
    if len(samples) > MAX_BATCH:
        return jsonify({'ok': False, 'error': f'单批最多 {MAX_BATCH} 条'}), 400
    try:
        sb = SupabaseManager()
        rid = _resolve_run(sb, d)
        if not rid:
            return jsonify({'ok': False, 'error': '找不到对应轮次(先调 /api/loadtest/run)'}), 404
        rows = []
        for s in samples:
            seq, ts = _int(s.get('seq')), _ts(s.get('ts'))
            if seq is None or ts is None:
                continue
            row = {'run_id': rid, 'seq': seq, 'ts': ts,
                   'elapsed_s': _num(s.get('elapsed_s')), 'cycle': _int(s.get('cycle')),
                   'stage': s.get('stage')}
            for c in SAMPLE_COLS:
                row[c] = _num(s.get(c))
            row['ntc2_fault'] = s.get('ntc2_fault') or None   # 文本：正常为 null
            rows.append(row)
        if not rows:
            return jsonify({'ok': False, 'error': '无有效采样(缺 seq 或 ts)'}), 400
        total = sb.client.rpc('loadtest_write_samples', {'p_run_id': rid, 'p_rows': rows}).execute().data
        return jsonify({'ok': True, 'written': len(rows), 'total': total})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@loadtest_bp.route('/api/loadtest/events', methods=['POST'])
def push_events():
    """上传阶段事件。Body: {run_key|run_id, events:[{seq, ts, phase, message, cycle}]}"""
    if not _auth_ok():
        return jsonify({'ok': False, 'error': '鉴权失败'}), 401
    d = request.get_json(silent=True) or {}
    events = d.get('events') or []
    if not isinstance(events, list) or not events:
        return jsonify({'ok': False, 'error': 'events 为空'}), 400
    try:
        sb = SupabaseManager()
        rid = _resolve_run(sb, d)
        if not rid:
            return jsonify({'ok': False, 'error': '找不到对应轮次'}), 404
        rows = []
        for e in events:
            seq, ts = _int(e.get('seq')), _ts(e.get('ts') or e.get('time'))
            if seq is None or ts is None:
                continue
            rows.append({'run_id': rid, 'seq': seq, 'ts': ts, 'cycle': _int(e.get('cycle')),
                         'phase': e.get('phase'), 'message': e.get('message')})
        if not rows:
            return jsonify({'ok': False, 'error': '无有效事件'}), 400
        sb.client.table('loadtest_events').upsert(rows, on_conflict='run_id,seq').execute()
        sb.client.table('loadtest_runs').update({'event_count': len(rows)}).eq('id', rid).execute()
        return jsonify({'ok': True, 'written': len(rows)})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@loadtest_bp.route('/api/loadtest/run/<run_key>/status', methods=['GET'])
def run_status(run_key):
    """产线端断点续传用：查这轮已上传到第几条。"""
    if not _auth_ok():
        return _denied()
    try:
        sb = SupabaseManager()
        q = sb.client.table('loadtest_runs').select(
            'id, run_key, status, sample_count, event_count, started_at, ended_at'
        ).eq('run_key', run_key).limit(1).execute()
        if not q.data:
            return jsonify({'ok': True, 'exists': False, 'max_seq': -1})
        run = q.data[0]
        s = sb.client.table('loadtest_samples').select('seq').eq('run_id', run['id']) \
            .order('seq', desc=True).limit(1).execute()
        max_seq = s.data[0]['seq'] if s.data else -1
        return jsonify({'ok': True, 'exists': True, 'run': run, 'max_seq': max_seq})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@loadtest_bp.route('/api/loadtest/runs', methods=['GET'])
def list_runs():
    """ERP 侧列表。query: product / core / company / line / station / limit"""
    if not _auth_ok():
        return _denied()
    try:
        sb = SupabaseManager()
        q = sb.client.table('loadtest_runs').select('*')
        for arg, col in (('product', 'product_code'), ('core', 'core_number'),
                         ('company', 'company'), ('line', 'line'), ('station', 'station')):
            v = request.args.get(arg)
            if v:
                q = q.eq(col, v)
        limit = min(int(request.args.get('limit', 200)), 1000)
        r = q.order('started_at', desc=True).limit(limit).execute()
        return jsonify({'ok': True, 'runs': r.data or []})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@loadtest_bp.route('/api/loadtest/run/<run_key>/samples', methods=['GET'])
def get_samples(run_key):
    """取某轮曲线数据（画图用）。"""
    if not _auth_ok():
        return _denied()
    try:
        sb = SupabaseManager()
        q = sb.client.table('loadtest_runs').select('id').eq('run_key', run_key).limit(1).execute()
        if not q.data:
            return jsonify({'ok': False, 'error': '轮次不存在'}), 404
        rid = q.data[0]['id']
        rows = _paged(lambda: sb.client.table('loadtest_samples').select('*').eq('run_id', rid).order('seq'))
        return jsonify({'ok': True, 'samples': rows})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@loadtest_bp.route('/api/loadtest/diagnostics', methods=['POST'])
def push_diagnostics():
    """产线端一键上传的诊断包 —— 不到现场也能看产线软件出了什么问题。"""
    if not _auth_ok():
        return _denied()
    d = request.get_json(silent=True) or {}
    dep = d.get('deployment') or {}
    row = {
        'software': d.get('software'), 'version': d.get('version'),
        'deployment_id': dep.get('deployment_id'), 'company': dep.get('company'),
        'line': dep.get('line'), 'station': dep.get('station'),
        'log_counts': d.get('log_counts'), 'log_text': (d.get('log_text') or '')[:200000],
        'upload_status': d.get('upload_status'), 'settings': d.get('settings'),
        'calibration_id': d.get('calibration_id'), 'ports': d.get('ports'),
    }
    try:
        sb = SupabaseManager()
        r = sb.client.table('loadtest_diagnostics').insert(row).execute()
        return jsonify({'ok': True, 'id': (r.data or [{}])[0].get('id')})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@loadtest_bp.route('/api/loadtest/diagnostics', methods=['GET'])
def list_diagnostics():
    """ERP 侧查看产线上报的诊断（最新在前）。"""
    if not _auth_ok():
        return _denied()
    try:
        sb = SupabaseManager()
        q = sb.client.table('loadtest_diagnostics').select('*')
        for arg, col in (('company', 'company'), ('line', 'line'), ('station', 'station')):
            v = request.args.get(arg)
            if v:
                q = q.eq(col, v)
        limit = min(int(request.args.get('limit', 50)), 200)
        r = q.order('created_at', desc=True).limit(limit).execute()
        return jsonify({'ok': True, 'items': r.data or []})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500



# ══════════════════════════ ERP 查看：产线管理 → 拉载测试 ══════════════════════════
# 展示口径（前端 /erp/loadtest）
#   · 结局看阶段事件，不看轮次 status：产线软件收尾一律写 complete，中止/故障也是
#   · 有效拉载 = 事件里有 complete 且实际时长 ≥ 计划 − 0.6 分钟；一台产品只认最近一次有效拉载
#   · 稳态效率 = 第 1 分钟之后 Σ输出 / Σ输入（DSP 校正值；功率计大多没接）
#   · 温度按 30 秒分桶成曲线，温升 = 当前 − 第一个桶；和近 30 天同设定的有效拉载比
#   · 指标算一次存进 summary.erp（v + n 对不上就重算），不用每次翻几千个采样点
import math as _math
import re as _re
import time as _time
import traceback as _tb
from collections import Counter as _Counter, defaultdict as _dd
from datetime import timedelta as _td

_CN = timezone(_td(hours=8))
METRICS_VER = 2                    # 2：NTC 只在带载且出过有效读数后判断，加温度突变与曲线偏移
_BUCKET = 0.5                      # 分钟
_CHECKPOINTS = (5, 10, 15, 18, 20, 25)
_MIN_VALID_MIN = 5                 # 有效拉载最短时长（分钟）
_COMPUTE_CAP = 20                  # 单次请求最多补算几轮，避免首次打开超时
_FLEET_TTL = 300
_fleet_cache: dict = {}
_OUTCOME_LABEL = {
    'complete': '完成', 'stopped': '中止', 'fault': '设备故障', 'comm': '通信中断',
    'interrupted': '运行中断', 'error': '异常结束', 'not_started': '未启动',
    'running': '上传中', 'unknown': '未知',
}
_FAULT_LABEL = {'open': '开路', 'short': '短路', 'out_of_range': '超范围', 'disconnected': '断线'}


def _paged(make, size=1000, cap=200000):
    """PostgREST 单次最多返回 1000 行：按 range 翻页取全。make() 每次新建查询。"""
    out, off = [], 0
    while off < cap:
        b = make().range(off, off + size - 1).execute().data or []
        out += b
        if len(b) < size:
            break
        off += size
    return out


def _dt(s):
    """解析 Supabase 时间戳。线上 Python 的 fromisoformat 只认 0/3/6 位小数秒，
    PostgREST 会去掉微秒末尾的 0（如 .71502），这里补齐或截到 6 位再解析。"""
    t = str(s).strip().replace('Z', '+00:00')
    if 'T' not in t and ' ' in t:
        t = t.replace(' ', 'T', 1)
    m = _re.match(r'^(.*T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$', t)
    if m:
        frac = m.group(2)
        t = m.group(1) + ('.' + (frac + '000000')[:6] if frac else '') + m.group(3)
    return datetime.fromisoformat(t)


def _pct(vals, p):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    k = (len(vals) - 1) * p
    f = int(k)
    c = min(f + 1, len(vals) - 1)
    return vals[f] + (vals[c] - vals[f]) * (k - f)


def _robust(vals):
    med = _pct(vals, 0.5)
    mad = _pct([abs(v - med) for v in vals], 0.5)
    return med, 1.4826 * (mad or 0.0)


def _planned_min(run):
    cfg = run.get('config') or {}
    m = _num(cfg.get('minutes')) if cfg.get('minutes') is not None else _num(run.get('minutes'))
    if m is None:
        return None
    cyc = _int(cfg.get('cycles')) or _int(run.get('cycles')) or 1
    return m * max(1, cyc)


def _setkey(run):
    return (int(round(_num(run.get('voltage')) or 0)), round(_num(run.get('current')) or 0, 1))


def _classify(events, n_samples, status):
    """结局：complete 完成 / stopped 中止 / fault 设备故障 / comm 通信中断 / interrupted 运行中断 /
    error 异常结束 / not_started 未启动 / running 上传中 / unknown"""
    evs = sorted(events or [], key=lambda e: e.get('seq') or 0)
    phases = [e.get('phase') for e in evs]
    unconfirmed = any('停机未确认' in (e.get('message') or '') for e in evs)
    if status == 'running':
        return 'running', '', unconfirmed
    if 'complete' in phases:
        return 'complete', '', unconfirmed
    bad = next((e for e in reversed(evs) if e.get('phase') in ('error', 'cancelled')), None)
    if bad:
        m = bad.get('message') or ''
        if bad.get('phase') == 'cancelled' or '操作员要求结束' in m:
            code = 'stopped'
        elif '设备报告故障' in m:
            code = 'fault'
        elif '通信' in m or 'Transmit' in m or '应答超时' in m:
            code = 'comm'
        elif '运行状态改变' in m:
            code = 'interrupted'
        else:
            code = 'error'
        return code, m, unconfirmed
    if not n_samples:
        m = next((e.get('message') for e in reversed(evs) if e.get('phase') == 'await_power'), '') or ''
        return 'not_started', m, unconfirmed
    return 'unknown', '', unconfirmed


_NTC_CODES = {'ntc_open', 'ntc_short', 'ntc_jump', 'ntc_open_all'}
_JUMP_C = 5.0                      # 相邻有效读数（≤5.5 秒）跳 ≥5 ℃ 判温度突变
_OLD_CEILING = (64.0, 68.6)        # 旧版产线软件把 >67.2 ℃ 判短路：前一读数落在这段的「短路」按超上限处理


def _ntc_masks(rows, mins):
    """带载掩码（输入功率 ≥ 稳态中位的一半）、有效温度掩码、第一个有效读数下标。"""
    steady = [r.get('input_w') for r, m in zip(rows, mins)
              if m >= 1.0 and r.get('stage') != 'transition' and (r.get('input_w') or 0) > 0]
    ref = _pct(steady, 0.5) if steady else None
    thr = 0.5 * ref if ref else 2000.0
    loaded = [(r.get('input_w') or 0) >= thr for r in rows]
    valid = [r.get('ntc2_temp_c') is not None and not r.get('ntc2_fault') for r in rows]
    first_valid = next((i for i, v in enumerate(valid) if v), None)
    return loaded, valid, first_valid


def _ntc_mid_mask(rows, loaded, first_valid):
    """真正带载、且 NTC 已经出过有效读数之后的故障点，才算运行中异常。"""
    if first_valid is None:
        return [False] * len(rows)
    return [i > first_valid and loaded[i] and bool(r.get('ntc2_fault')) for i, r in enumerate(rows)]


_VBAT_WIN = 0.5                    # 分钟：Vbat 开始/末尾各取 30 秒的中位数
_VBAT_FULL = 0.9                   # 输入功率到稳态中位的 90% 才算满载


def _vbat_ends(rows, mins=None):
    """电池侧电压 Vbat：刚到满载后 30 秒、满载最后 30 秒，各取中位数。

    刚上电那几秒功率还在爬、电压偏高几伏，不算「开始」；末尾也只看满载的点，
    停机降功率的点不算。DSP 读数按约 1 V 一档跳，取中位数比取单点稳。"""
    none = {'vbat_start': None, 'vbat_end': None}
    if not rows:
        return none
    if mins is None:
        t0 = _dt(rows[0]['ts'])
        mins = [(_dt(r['ts']) - t0).total_seconds() / 60 for r in rows]
    steady = [r.get('input_w') for r, m in zip(rows, mins)
              if m >= 1.0 and r.get('stage') != 'transition' and (r.get('input_w') or 0) > 0]
    ref = _pct(steady, 0.5) if steady else max((r.get('input_w') or 0) for r in rows)
    if not ref or ref <= 0:
        return none
    full = [i for i, r in enumerate(rows)
            if (r.get('input_w') or 0) >= _VBAT_FULL * ref and r.get('vbat_v') is not None]
    if not full:
        return none
    a, b = mins[full[0]], mins[full[-1]]
    head = [rows[i]['vbat_v'] for i in full if mins[i] <= a + _VBAT_WIN]
    tail = [rows[i]['vbat_v'] for i in full if mins[i] >= b - _VBAT_WIN]
    return {'vbat_start': round(_pct(head, 0.5), 1), 'vbat_end': round(_pct(tail, 0.5), 1)}


def _metrics_from_samples(rows):
    out = {}
    if not rows:
        return out
    t0 = _dt(rows[0]['ts'])
    mins = [(_dt(r['ts']) - t0).total_seconds() / 60 for r in rows]
    dur = mins[-1]
    out['dur_min'] = round(dur, 2)
    out.update(_vbat_ends(rows, mins))
    # 稳态效率：跳过前 1 分钟与过渡段，用 Σ输出/Σ输入（DSP 单点量化噪声大，求和更稳）
    si = so = 0.0
    k = 0
    for r, m in zip(rows, mins):
        if m < 1.0 or r.get('stage') == 'transition':
            continue
        i, o = r.get('input_w'), r.get('output_w')
        if i is None or o is None or i <= 0:
            continue
        si += i
        so += o
        k += 1
    if k >= 30:
        out['eff'] = round(so / si, 5)
        out['in_w'] = round(si / k, 1)
        out['out_w'] = round(so / k, 1)

    loaded, valid, first_valid = _ntc_masks(rows, mins)
    li = next((i for i, v in enumerate(loaded) if v), None)
    out['loaded_from_min'] = round(mins[li], 2) if li is not None else None
    mid = _ntc_mid_mask(rows, loaded, first_valid)
    valid_after = [False] * len(rows)
    seen = False
    for i in range(len(rows) - 1, -1, -1):
        valid_after[i] = seen
        seen = seen or valid[i]

    types = _Counter(r.get('ntc2_fault') for r in rows if r.get('ntc2_fault'))
    nf = sum(types.values())
    ntc = {'faults': nf, 'types': dict(types), 'all': nf >= 0.95 * len(rows),
           'lead_sec': round(mins[first_valid] * 60) if first_valid else 0}
    events, cur, last_t = [], None, None
    for i, r in enumerate(rows):
        if valid[i]:
            last_t = r.get('ntc2_temp_c')
            continue
        if not mid[i]:
            continue
        kind = r.get('ntc2_fault')
        if cur and cur['kind'] == kind and cur['_i'] == i - 1:
            cur['n'] += 1
            cur['_i'] = i
            cur['end_min'] = round(mins[i], 2)
        else:
            cur = {'kind': kind, 'start_min': round(mins[i], 2), 'end_min': round(mins[i], 2), 'n': 1,
                   'prev_t': round(last_t, 1) if last_t is not None else None, '_i': i}
            events.append(cur)
    for ev in events:
        ev['recovered'] = valid_after[ev.pop('_i')]
    ntc['mid'] = sum(ev['n'] for ev in events)
    ntc['events'] = events[:20]
    out['ntc'] = ntc

    jumps, prev = [], None
    for i, r in enumerate(rows):
        if not valid[i]:
            continue
        if prev is not None and loaded[i] and (mins[i] - mins[prev]) * 60 <= 5.5:
            d = r['ntc2_temp_c'] - rows[prev]['ntc2_temp_c']
            if abs(d) >= _JUMP_C:
                jumps.append({'min': round(mins[i], 2), 'from': round(rows[prev]['ntc2_temp_c'], 1),
                              'to': round(r['ntc2_temp_c'], 1)})
        prev = i
    out['jump_n'] = len(jumps)
    out['jumps'] = jumps[:10]

    # 温度曲线（30 秒一桶，只用有效读数）
    bk = _dd(list)
    for i, (r, m) in enumerate(zip(rows, mins)):
        if valid[i]:
            bk[int(m // _BUCKET)].append(r['ntc2_temp_c'])
    if len(bk) >= 2:
        curve = [[round((b + 0.5) * _BUCKET, 2), round(sum(v) / len(v), 2)] for b, v in sorted(bk.items())]
        t_start = curve[0][1]
        out.update({'curve': curve, 't_start': t_start, 't_end': curve[-1][1],
                    't_max': round(max(t for _, t in curve), 2)})

        def at(minute):
            v = bk.get(int((minute - 1e-6) // _BUCKET))
            return sum(v) / len(v) if v else None

        dT = {}
        for c in _CHECKPOINTS:
            if c <= dur + 0.05:
                v = at(c)
                if v is not None:
                    dT[str(c)] = round(v - t_start, 2)
        out['dT'] = dT
        if dur >= 5:
            a, b = at(dur - 3), curve[-1][1]
            if a is not None:
                out['rate_end'] = round((b - a) / 3, 3)
    return out


def _run_events(sb, rid):
    return _paged(lambda: sb.client.table('loadtest_events').select('seq,ts,phase,message,cycle')
                  .eq('run_id', rid).order('seq'))


def _erp_fresh(run):
    e = (run.get('summary') or {}).get('erp') or {}
    return e.get('v') == METRICS_VER and e.get('n') == (run.get('sample_count') or 0)


def _compute_erp(sb, run, persist=True):
    rid = run['id']
    events = _run_events(sb, rid)
    rows = []
    if (run.get('sample_count') or 0) > 0:
        rows = _paged(lambda: sb.client.table('loadtest_samples')
                      .select('ts,stage,input_w,output_w,ntc2_temp_c,ntc2_fault,vbat_v').eq('run_id', rid).order('seq'))
    m = _metrics_from_samples(rows)
    code, reason, unconf = _classify(events, len(rows), run.get('status'))
    m.update({'v': METRICS_VER, 'n': run.get('sample_count') or 0, 'outcome': code,
              'reason': (reason or '')[:300], 'stop_unconfirmed': unconf})
    if persist and run.get('status') == 'complete':
        summ = dict(run.get('summary') or {})
        summ['erp'] = m
        sb.client.table('loadtest_runs').update({'summary': summ}).eq('id', rid).execute()
        run['summary'] = summ
    return m


def _needs_vbat(run):
    """已缓存的指标是加 Vbat 之前算的：只补 Vbat 这一项。
    不升 METRICS_VER，免得近 30 天的参考数据全部作废重算。"""
    return _erp_fresh(run) and 'vbat_start' not in run['summary']['erp']


def _fill_vbat(sb, run):
    rid = run['id']
    rows = _paged(lambda: sb.client.table('loadtest_samples')
                  .select('ts,stage,input_w,vbat_v').eq('run_id', rid).order('seq'))
    summ = dict(run.get('summary') or {})
    summ['erp'] = {**summ['erp'], **_vbat_ends(rows)}
    sb.client.table('loadtest_runs').update({'summary': summ}).eq('id', rid).execute()
    run['summary'] = summ


def _valid(run, e):
    """有效拉载：事件里有 complete，跑满计划时长（容差 0.6 分钟），且不短于 5 分钟（排除调试用的短轮次）。"""
    if not e or e.get('outcome') != 'complete':
        return False
    p, d = _planned_min(run), e.get('dur_min')
    if d is None or d < _MIN_VALID_MIN:
        return False
    return p is None or d >= p - 0.6


def _fleet(sb, key):
    """近 30 天同设定（电压/限流）的有效拉载：稳态效率、各检查点温升、温升包络。"""
    hit = _fleet_cache.get(key)
    if hit and _time.time() - hit[0] < _FLEET_TTL:
        return hit[1]
    since = (datetime.now(timezone.utc) - _td(days=30)).isoformat()
    runs = _paged(lambda: sb.client.table('loadtest_runs')
                  .select('id,voltage,current,config,minutes,cycles,summary,sample_count,status')
                  .gte('started_at', since).eq('status', 'complete'), cap=20000)
    effs, dts, env, n = [], _dd(list), _dd(list), 0
    for r in runs:
        if _setkey(r) != key or not _erp_fresh(r):
            continue
        e = r['summary']['erp']
        if not _valid(r, e):
            continue
        n += 1
        if e.get('eff'):
            effs.append(e['eff'])
        if e.get('curve') and not (e.get('ntc') or {}).get('all'):
            for c, v in (e.get('dT') or {}).items():
                dts[c].append(v)
            for m, t in e['curve']:
                env[m].append(t - e['t_start'])
    data = {'n': n, 'setpoint': f'{key[0]} V / {key[1]:g} A', 'voltage': key[0], 'current': key[1]}
    if len(effs) >= 5:
        med, sg = _robust(effs)
        data['eff'] = {'median': med, 'sigma': sg, 'n': len(effs)}
    data['dT'] = {}
    for c, v in dts.items():
        if len(v) >= 5:
            med, sg = _robust(v)
            data['dT'][c] = {'median': round(med, 2), 'sigma': round(sg, 2), 'n': len(v)}
    data['envelope'] = [[m, round(_pct(v, 0.1), 2), round(_pct(v, 0.5), 2), round(_pct(v, 0.9), 2)]
                        for m, v in sorted(env.items()) if len(v) >= 5]
    _fleet_cache[key] = (_time.time(), data)
    return data


def _curve_deviation(e, fleet):
    """带载段逐 30 秒和同条件温升带比；连续 1 分钟以上超出 max(3 ℃, 1.2×(P90−P10)) 才算偏移。"""
    env = {round(m, 2): (p10, p50, p90) for m, p10, p50, p90 in fleet.get('envelope') or []}
    lf = max(1.0, (e.get('loaded_from_min') or 0) + 0.5)
    seq = []
    for m, t in e.get('curve') or []:
        ref = env.get(round(m, 2))
        if m < lf or not ref:
            seq.append((m, 0, 0.0))
            continue
        p10, p50, p90 = ref
        dev = (t - e['t_start']) - p50
        thr = max(3.0, 1.2 * (p90 - p10))
        seq.append((m, 1 if dev > thr else (-1 if dev < -thr else 0), dev))
    best, i = {}, 0
    while i < len(seq):
        sgn = seq[i][1]
        if sgn == 0:
            i += 1
            continue
        j = i
        while j + 1 < len(seq) and seq[j + 1][1] == sgn:
            j += 1
        length = j - i + 1
        peak = max(abs(x[2]) for x in seq[i:j + 1])
        if length >= 2 and (sgn not in best or length > best[sgn][0]):
            best[sgn] = (length, seq[i][0] - _BUCKET / 2, seq[j][0] + _BUCKET / 2, peak)
        i = j + 1
    return best


def _flags(run, e, fleet, dup_map, neighbors_ok=None):
    out = []
    if not e:
        return out
    ntc = e.get('ntc') or {}
    if (run.get('sample_count') or 0) > 0 and ntc:
        if ntc.get('all'):
            if neighbors_ok is True:
                out.append({'code': 'ntc_open_all', 'level': 'alert',
                            'text': '全程 NTC2 断路：同工位前后两台都有温度，疑本机 NTC 开路'})
            else:
                why = {False: '同工位前后也没有温度，多为工位 NTC 线没接',
                       'mixed': '同工位前后一台有温度一台没有，可能是工位在这前后断线，请现场确认'}.get(
                    neighbors_ok, '同工位前后没有可对比的记录')
                out.append({'code': 'ntc_missing', 'level': 'warn', 'text': f'全程 NTC2 断路：{why}'})
        else:
            groups = {}
            for ev in ntc.get('events') or []:
                kind, prev_t = ev.get('kind'), ev.get('prev_t')
                if kind == 'open' and prev_t is not None and prev_t < 26.5:
                    continue      # 旧版软件把低于 25 ℃ 的读数也标开路：刚过 25 ℃ 时在边界上跳一下不算断路
                if kind in ('disconnected', 'open'):
                    code = 'ntc_open'
                elif kind == 'short':
                    old = prev_t is not None and _OLD_CEILING[0] <= prev_t <= _OLD_CEILING[1]
                    code = 'over_range' if old else 'ntc_short'
                else:
                    code = 'ntc_invalid'
                g = groups.setdefault(code, {'n': 0, 'times': 0, 'first': ev, 'recovered': True})
                g['n'] += ev.get('n') or 0
                g['times'] += 1
                g['recovered'] = g['recovered'] and bool(ev.get('recovered'))
            for code, g in groups.items():
                ev = g['first']
                at = f"第 {ev['start_min']:.1f} 分钟起"
                times = f"{g['times']} 次、" if g['times'] > 1 else ''
                before = f"，前一读数 {ev['prev_t']:.1f} ℃" if ev.get('prev_t') is not None else ''
                rec = '，之后恢复读数' if g['recovered'] else '，之后没有恢复'
                if code == 'ntc_open':
                    out.append({'code': code, 'level': 'alert',
                                'text': f"NTC2 带载中断路：{at}{times}共 {g['n']} 点{before}{rec}"})
                elif code == 'ntc_short':
                    out.append({'code': code, 'level': 'alert',
                                'text': f"NTC2 带载中短路，电阻低于 1 kΩ：{at}{times}共 {g['n']} 点{before}{rec}"})
                elif code == 'over_range':
                    out.append({'code': code, 'level': 'warn',
                                'text': f"温度超过旧版拉载软件 67 ℃ 上限，读数缺失：{at}共 {g['n']} 点"})
                else:
                    out.append({'code': code, 'level': 'warn', 'text': f"NTC2 读数无法换算：{at}共 {g['n']} 点"})
        if e.get('jump_n'):
            j = (e.get('jumps') or [{}])[0]
            out.append({'code': 'ntc_jump', 'level': 'alert',
                        'text': f"温度突变 {e['jump_n']} 次：第 {j.get('min', 0):.1f} 分钟 {j.get('from', 0):.1f} → {j.get('to', 0):.1f} ℃"})
        if fleet and fleet.get('n', 0) >= 5 and not ntc.get('all') and e.get('t_start') is not None:
            best = _curve_deviation(e, fleet)
            if 1 in best:
                _, a_, b_, pk = best[1]
                out.append({'code': 'curve_hot', 'level': 'alert',
                            'text': f"温度曲线偏高：第 {a_:.1f}–{b_:.1f} 分钟，最多比同条件中位高 {pk:.1f} ℃"})
            if -1 in best:
                _, a_, b_, pk = best[-1]
                out.append({'code': 'curve_cool', 'level': 'warn',
                            'text': f"温度曲线偏低：第 {a_:.1f}–{b_:.1f} 分钟，最多比同条件中位低 {pk:.1f} ℃，NTC 可能没贴紧"})
    valid = _valid(run, e)
    if valid and fleet and fleet.get('n', 0) >= 5 and e.get('eff') and fleet.get('eff'):
        ref = fleet['eff']
        if ref['median'] - e['eff'] > max(0.003, 3 * ref['sigma']):
            out.append({'code': 'eff_low', 'level': 'alert',
                        'text': f"效率偏低：{e['eff'] * 100:.2f}%，同条件中位 {ref['median'] * 100:.2f}%"})
    if e.get('stop_unconfirmed'):
        out.append({'code': 'stop_unconfirmed', 'level': 'warn', 'text': '停机未确认，需现场确认设备已停止输出'})
    core = (run.get('core_number') or '').strip()
    if core:
        others = sorted(x for x in dup_map.get(core, set()) if x and x != run.get('product_code'))
        if others:
            out.append({'code': 'core_dup', 'level': 'alert', 'text': f"磁芯号 {core} 也录在 {'、'.join(others)}"})
    elif valid:
        out.append({'code': 'no_core', 'level': 'warn', 'text': '没录磁芯号'})
    return out


def _neighbor_map(sb, targets):
    """全程断路的轮次：看同工位紧挨着的前后各一轮有没有温度。True=前后有温度，False=前后也没有，None=没得比。"""
    out = {}
    by_dep = _dd(list)
    for r in targets:
        by_dep[r.get('deployment_id')].append(r)
    for dep, rs in by_dep.items():
        lo = min(_dt(r['started_at']) for r in rs) - _td(days=2)
        hi = max(_dt(r['started_at']) for r in rs) + _td(days=2)

        def make(dep=dep, lo=lo, hi=hi):
            q = sb.client.table('loadtest_runs').select('id,started_at,sample_count,status,summary')
            q = q.eq('deployment_id', dep) if dep else q.is_('deployment_id', 'null')
            return q.gte('started_at', lo.isoformat()).lte('started_at', hi.isoformat()).order('started_at')
        seq = [x for x in _paged(make, cap=20000) if (x.get('sample_count') or 0) > 0]
        idx = {x['id']: i for i, x in enumerate(seq)}

        def has_temp(x):
            if not _erp_fresh(x):
                return None
            n = (x['summary']['erp'].get('ntc') or {})
            return bool(x['summary']['erp'].get('curve')) and not n.get('all')
        for r in rs:
            i = idx.get(r['id'])
            if i is None:
                out[r['id']] = None
                continue
            near = [has_temp(seq[i - 1])] if i > 0 else []
            near += [has_temp(seq[i + 1])] if i + 1 < len(seq) else []
            near = [v for v in near if v is not None]
            if near and not any(near):
                out[r['id']] = False
            elif len(near) == 2 and all(near):
                out[r['id']] = True
            else:
                out[r['id']] = 'mixed' if len(near) == 2 else None
    return out


def _slot(run):
    """这一轮在哪一套设备上跑（多工位软件 v1.1.0 起才记，之前的轮次为空）。

    工位名是现场在软件里配的，同一套设备叫过「工位 C」也叫过「工位 3」；
    认设备以 USB-CAN 序列号为准。COM 口和 USB 位置拔插后会变，不用来认设备。"""
    c = run.get('config') or {}
    db = c.get('device_binding') or {}
    sid = str(c.get('station_id') or '').strip() or None
    name = str(c.get('station_name') or '').strip() or sid
    can = str(db.get('can_serial') or '').strip() or None
    return {'slot': name, 'slot_id': sid, 'can_serial': can}


def _view(run, e, fleet, dup_map, neighbors_ok=None):
    e = e or {}
    code = 'running' if run.get('status') == 'running' else (e.get('outcome') or 'unknown')
    ntc = e.get('ntc')
    return {
        'run_key': run.get('run_key'), 'product_code': run.get('product_code'),
        'core_number': run.get('core_number'), 'deployment_id': run.get('deployment_id'),
        **_slot(run),
        'company': run.get('company'), 'line': run.get('line'), 'station': run.get('station'),
        'started_at': run.get('started_at'), 'ended_at': run.get('ended_at'),
        'voltage': run.get('voltage'), 'current': run.get('current'),
        'planned_min': _planned_min(run), 'dur_min': e.get('dur_min'),
        'outcome': code, 'outcome_label': _OUTCOME_LABEL.get(code, code),
        'reason': e.get('reason') or '', 'stop_unconfirmed': bool(e.get('stop_unconfirmed')),
        'valid': _valid(run, e),
        'eff': e.get('eff'), 'in_w': e.get('in_w'), 'out_w': e.get('out_w'),
        't_start': e.get('t_start'), 't_end': e.get('t_end'), 't_max': e.get('t_max'),
        'dT': e.get('dT') or {}, 'rate_end': e.get('rate_end'),
        'vbat_start': e.get('vbat_start'), 'vbat_end': e.get('vbat_end'),
        'ntc': ({'faults': ntc.get('faults') or 0, 'types': ntc.get('types') or {}, 'all': bool(ntc.get('all')),
                 'mid': ntc.get('mid') or 0, 'lead_sec': ntc.get('lead_sec') or 0} if ntc else None),
        'flags': _flags(run, e, fleet, dup_map, neighbors_ok) if e else [],
        'metrics_pending': not e and run.get('status') != 'running',
        'samples': run.get('sample_count') or 0,
    }


def _dup_map(sb, days=90, core=None):
    since = (datetime.now(timezone.utc) - _td(days=days)).isoformat()

    def make():
        q = sb.client.table('loadtest_runs').select('product_code,core_number').gte('started_at', since)
        return q.eq('core_number', core) if core else q.not_.is_('core_number', 'null')
    m = _dd(set)
    for r in _paged(make, cap=50000):
        c = (r.get('core_number') or '').strip()
        if c:
            m[c].add(r.get('product_code'))
    return m


def _tests_summary(sb, serials):
    """这些序列号在产线测试库里的记录：每个工位测了几次、最后一次结果。"""
    out = _dd(dict)
    serials = [x for x in serials if x]
    for i in range(0, len(serials), 80):
        chunk = serials[i:i + 80]
        rows = _paged(lambda: sb.client.table('test_records').select('record_number,station,overall,timestamp')
                      .in_('record_number', chunk).order('timestamp'), cap=50000)
        for t in rows:
            st = t.get('station') or '未标工位'
            d = out[t['record_number']].setdefault(st, {'n': 0})
            d['n'] += 1
            d['last_overall'] = t.get('overall')
            d['last_at'] = t.get('timestamp')
    return out


def _since(days_arg):
    now = datetime.now(timezone.utc)
    if days_arg in ('0', 'today'):
        return datetime.now(_CN).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    if days_arg == 'all':
        return None
    try:
        return now - _td(days=float(days_arg))
    except (TypeError, ValueError):
        return now - _td(days=7)


@loadtest_bp.route('/api/erp/loadtest/overview', methods=['GET'])
def erp_overview():
    """拉载测试总览。query: days(0=今天/7/30/all) deployment q(序列号或磁芯号)"""
    try:
        sb = SupabaseManager()
        since = _since(request.args.get('days', '7'))
        dep = (request.args.get('deployment') or '').strip()
        kw = (request.args.get('q') or '').strip()
        for ch in ',%()':
            kw = kw.replace(ch, '')

        def make():
            q = sb.client.table('loadtest_runs').select('*')
            if since:
                q = q.gte('started_at', since.isoformat())
            if dep:
                q = q.eq('deployment_id', dep)
            if kw:
                q = q.or_(f'product_code.ilike.%{kw}%,core_number.ilike.%{kw}%')
            return q.order('started_at', desc=True)
        runs = _paged(make, cap=5000)

        budget, pending = _COMPUTE_CAP, 0
        for r in runs:
            if r.get('status') == 'running':
                continue
            if _erp_fresh(r):
                if _needs_vbat(r) and budget > 0:        # 补 Vbat 只查一列，便宜；没预算就下次再补
                    try:
                        _fill_vbat(sb, r)
                    except Exception:
                        _tb.print_exc()
                    budget -= 1
                continue
            if budget <= 0:
                pending += 1
                continue
            try:
                _compute_erp(sb, r)
            except Exception:
                _tb.print_exc()
                pending += 1
            budget -= 1
        if budget < _COMPUTE_CAP:
            _fleet_cache.clear()

        dup = _dup_map(sb)
        need = [r for r in runs if _erp_fresh(r) and (r['summary']['erp'].get('ntc') or {}).get('all')]
        nb = _neighbor_map(sb, need) if need else {}
        fleets, views = {}, []
        for r in runs:
            key = _setkey(r)
            if key not in fleets:
                fleets[key] = _fleet(sb, key)
            e = r['summary']['erp'] if _erp_fresh(r) else None
            views.append(_view(r, e, fleets[key], dup, nb.get(r['id'])))

        groups = {}
        for v in views:                                  # views 已按开始时间倒序
            groups.setdefault(v['product_code'], []).append(v)
        tests = _tests_summary(sb, list(groups))
        products = []
        for pc, rs in groups.items():
            valid = next((x for x in rs if x['valid']), None)
            disp = valid or rs[0]
            verdict = 'done' if valid else ('running' if rs[0]['outcome'] == 'running' else 'incomplete')
            flags, seen = [], set()
            extra = [f for x in rs if x is not disp for f in x['flags'] if f['code'] in _NTC_CODES]
            for f in disp['flags'] + extra:
                if f['code'] not in seen:
                    seen.add(f['code'])
                    flags.append(f)
            products.append({
                'product_code': pc, 'verdict': verdict, 'attempts': len(rs), 'run': disp,
                'last_started_at': rs[0]['started_at'],
                'core_numbers': sorted({x['core_number'] for x in rs if x.get('core_number')}),
                'flags': flags, 'tests': tests.get(pc, {}),
            })

        valid_runs = [v for v in views if v['valid']]
        kpi = {
            'runs': len(views), 'units': len(products),
            'units_done': sum(1 for p in products if p['verdict'] == 'done'),
            'outcomes': dict(_Counter(v['outcome'] for v in views)),
            'ntc_fault_units': len({v['product_code'] for v in views
                                    if any(f['code'] in _NTC_CODES for f in v['flags'])}),
            'ntc_missing_runs': sum(1 for v in views if any(f['code'] == 'ntc_missing' for f in v['flags'])),
            'alert_units': sum(1 for p in products if any(f['level'] == 'alert' for f in p['flags'])),
            'eff_median': _pct([v['eff'] for v in valid_runs if v.get('eff')], 0.5),
            'dT10_median': _pct([(v['dT'] or {}).get('10') for v in valid_runs], 0.5),
        }
        main_key = _Counter(_setkey(r) for r in runs).most_common(1)[0][0] if runs else (810, 25.0)
        fleet = fleets.get(main_key) or _fleet(sb, main_key)
        since90 = (datetime.now(timezone.utc) - _td(days=90)).isoformat()
        stations = sorted({r.get('deployment_id') for r in _paged(
            lambda: sb.client.table('loadtest_runs').select('deployment_id').gte('started_at', since90), cap=50000)
            if r.get('deployment_id')})
        return jsonify({'success': True, 'kpi': kpi, 'products': products, 'runs': views,
                        'stations': stations, 'pending_metrics': pending,
                        'fleet': {k: v for k, v in fleet.items() if k != 'envelope'}})
    except Exception as e:
        _tb.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _rolling(vals, w):
    out, acc, q = [], 0.0, []
    for v in vals:
        if v is None:
            out.append(None)
            continue
        q.append(v)
        acc += v
        if len(q) > w:
            acc -= q.pop(0)
        out.append(acc / len(q))
    return out


@loadtest_bp.route('/api/erp/loadtest/run/<run_key>', methods=['GET'])
def erp_run_detail(run_key):
    """单轮详情：曲线（降采样）、同条件温升包络、阶段事件、同产品其它轮次、前序测试。"""
    try:
        sb = SupabaseManager()
        q = sb.client.table('loadtest_runs').select('*').eq('run_key', run_key).limit(1).execute()
        if not q.data:
            return jsonify({'success': False, 'error': '轮次不存在'}), 404
        run = q.data[0]
        if run.get('status') != 'running' and not _erp_fresh(run):
            _compute_erp(sb, run)
            _fleet_cache.clear()
        elif _needs_vbat(run):
            _fill_vbat(sb, run)
        e = run['summary']['erp'] if _erp_fresh(run) else None
        fleet = _fleet(sb, _setkey(run))
        dup = _dup_map(sb, core=(run.get('core_number') or '').strip()) if run.get('core_number') else {}
        nbv = None
        if e and (e.get('ntc') or {}).get('all'):
            nbv = _neighbor_map(sb, [run]).get(run['id'])
        view = _view(run, e, fleet, dup, nbv)

        rows = _paged(lambda: sb.client.table('loadtest_samples')
                      .select('ts,stage,input_w,output_w,ntc2_temp_c,ntc2_r_kohm,ntc2_fault,vbus_v,ibus_a,vbat_v,ibat_a')
                      .eq('run_id', run['id']).order('seq'))
        series = {k: [] for k in ('m', 'T', 'R', 'in', 'out', 'eff', 'vbus', 'ibus', 'vbat', 'ibat', 'fault')}
        if rows:
            t0 = _dt(rows[0]['ts'])
            mins_all = [(_dt(r['ts']) - t0).total_seconds() / 60 for r in rows]
            loaded_m, _valid_m, first_valid_m = _ntc_masks(rows, mins_all)
            midm = _ntc_mid_mask(rows, loaded_m, first_valid_m)
            ins = _rolling([r.get('input_w') for r in rows], 30)
            outs = _rolling([r.get('output_w') for r in rows], 30)
            n = len(rows)
            step = max(1, _math.ceil(n / 900))
            for idx, r in enumerate(rows):
                if idx % step and not midm[idx] and idx != n - 1:
                    continue
                sec = mins_all[idx] * 60
                series['m'].append(round(sec / 60, 3))
                bad = r.get('ntc2_fault')
                series['T'].append(None if bad else r.get('ntc2_temp_c'))
                series['R'].append(r.get('ntc2_r_kohm'))
                series['in'].append(ins[idx])
                series['out'].append(outs[idx])
                i_, o_ = ins[idx], outs[idx]
                series['eff'].append((o_ / i_) if (sec >= 60 and o_ is not None and i_) else None)
                series['vbus'].append(r.get('vbus_v'))
                series['ibus'].append(r.get('ibus_a'))
                series['vbat'].append(r.get('vbat_v'))
                series['ibat'].append(abs(r['ibat_a']) if r.get('ibat_a') is not None else None)
                series['fault'].append(bad if midm[idx] else None)

        events = [{'seq': x.get('seq'), 'ts': x.get('ts'), 'phase': x.get('phase'), 'message': x.get('message'),
                   'cycle': x.get('cycle')} for x in _run_events(sb, run['id'])]
        sib = sb.client.table('loadtest_runs').select('*').eq('product_code', run.get('product_code')) \
            .order('started_at', desc=True).limit(50).execute().data or []
        siblings = []
        for s_ in sib:
            se = s_['summary']['erp'] if _erp_fresh(s_) else None
            sv = _view(s_, se, fleet, {})
            siblings.append({k: sv[k] for k in ('run_key', 'started_at', 'deployment_id', 'slot', 'can_serial',
                                                 'outcome', 'outcome_label',
                                                 'dur_min', 'planned_min', 'valid', 'eff', 't_end')})
        pc = run.get('product_code')
        return jsonify({
            'success': True, 'run': view, 'config': run.get('config') or {},
            'calibration_id': run.get('calibration_id'), 'ntc2_profile_id': run.get('ntc2_profile_id'),
            'client_summary': {k: v for k, v in (run.get('summary') or {}).items() if k != 'erp'},
            'events': events, 'series': series, 'envelope': fleet.get('envelope') or [],
            'fleet': {k: v for k, v in fleet.items() if k != 'envelope'},
            'siblings': siblings, 'tests': _tests_summary(sb, [pc]).get(pc, {}),
        })
    except Exception as e:
        _tb.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@loadtest_bp.route('/api/erp/loadtest/stations', methods=['GET'])
def erp_stations():
    """各拉载工位：轮次结局分布、最近一轮、最近一次诊断包。"""
    try:
        sb = SupabaseManager()
        since = _since(request.args.get('days', '30'))

        def make():
            q = sb.client.table('loadtest_runs').select(
                'deployment_id,company,line,station,product_code,started_at,status,sample_count,summary')
            return q.gte('started_at', since.isoformat()) if since else q
        runs = _paged(make, cap=50000)

        def blank(k, src):
            return {'deployment_id': k, 'company': src.get('company'), 'line': src.get('line'),
                    'station': src.get('station'), 'runs': 0, 'units': set(), 'outcomes': _Counter(),
                    'last_run_at': None, 'diag': None, 'diag_count': 0}
        g = {}
        for r in runs:
            k = r.get('deployment_id') or '（未注册工位）'
            x = g.setdefault(k, blank(k, r))
            x['runs'] += 1
            x['units'].add(r.get('product_code'))
            code = 'running' if r.get('status') == 'running' else \
                (((r.get('summary') or {}).get('erp') or {}).get('outcome') or 'pending')
            x['outcomes'][code] += 1
            if not x['last_run_at'] or (r.get('started_at') or '') > x['last_run_at']:
                x['last_run_at'] = r.get('started_at')
        diags = sb.client.table('loadtest_diagnostics').select(
            'id,created_at,software,version,deployment_id,company,line,station,log_counts,upload_status') \
            .order('created_at', desc=True).limit(300).execute().data or []
        for d in diags:
            k = d.get('deployment_id') or '（未注册工位）'
            x = g.setdefault(k, blank(k, d))
            x['diag_count'] += 1
            if x['diag'] is None:
                lc = d.get('log_counts') or {}
                x['diag'] = {'id': d.get('id'), 'created_at': d.get('created_at'), 'version': d.get('version'),
                             'errors': lc.get('error'), 'warns': lc.get('warn'),
                             'pending_uploads': len((d.get('upload_status') or {}).get('pending') or [])}
        items = []
        for x in g.values():
            x['units'] = len(x['units'])
            x['outcomes'] = dict(x['outcomes'])
            items.append(x)
        items.sort(key=lambda x: max(x['last_run_at'] or '', (x['diag'] or {}).get('created_at') or ''), reverse=True)
        return jsonify({'success': True, 'items': items})
    except Exception as e:
        _tb.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@loadtest_bp.route('/api/erp/loadtest/diagnostics/<int:diag_id>', methods=['GET'])
def erp_diagnostic(diag_id):
    try:
        sb = SupabaseManager()
        r = sb.client.table('loadtest_diagnostics').select('*').eq('id', diag_id).limit(1).execute().data
        if not r:
            return jsonify({'success': False, 'error': '诊断包不存在'}), 404
        return jsonify({'success': True, 'item': r[0]})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
