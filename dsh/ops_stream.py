# -*- coding: utf-8 -*-
"""Real-time production & supply-chain stream scanner enforcing universal process invariants."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import os

import store

_CN = timezone(timedelta(hours=8))


def _parse_ts(val):
    s = str(val or '').strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _fmt_cn(dt):
    if not dt:
        return ''
    return dt.astimezone(_CN).strftime('%m-%d %H:%M')


def _num(val):
    try:
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0


def _hash_part(items):
    raw = '|'.join(str(x) for x in items)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def scan(request):
    """Evaluate incremental production deltas and universal conservation/regression invariants."""
    if not store.ok():
        return {'ok': False, 'configured': False, 'cursors': request.get('cursors') or {}, 'impulses': []}

    now = datetime.now(timezone.utc)
    now_cn = now.astimezone(_CN)
    cursors = dict(request.get('cursors') or {})
    bootstrap_hours = int(os.getenv('SOAI_OPS_BOOTSTRAP_HOURS', '72'))
    default_since = (now - timedelta(hours=bootstrap_hours)).isoformat()

    pd_since = cursors.get('pdtest_at') or default_since
    lt_since = cursors.get('loadtest_at') or default_since
    tr_since = cursors.get('test_records_at') or (now - timedelta(hours=12)).isoformat()

    impulses = []
    changed_tables = []

    # 1. Incremental delta fetch on indexed timestamp columns
    new_pd = store.select('pdtest_runs', {
        'select': 'run_id,serial,product_code,company,line,station,started_at,judgment,pd_max_pc,demo',
        'demo': 'is.false',
        'started_at': f'gt.{pd_since}',
        'order': 'started_at.asc',
        'limit': '300',
    }) or []
    if new_pd:
        changed_tables.append('pdtest_runs')
        cursors['pdtest_at'] = max(str(r.get('started_at') or '') for r in new_pd if r.get('started_at')) or pd_since

    new_lt = store.select('loadtest_runs', {
        'select': 'id,run_key,product_code,core_number,company,line,station,started_at,status',
        'started_at': f'gt.{lt_since}',
        'order': 'started_at.asc',
        'limit': '300',
    }) or []
    if new_lt:
        changed_tables.append('loadtest_runs')
        cursors['loadtest_at'] = max(str(r.get('started_at') or '') for r in new_lt if r.get('started_at')) or lt_since

    new_tr = store.select('test_records', {
        'select': 'id,timestamp,product_code,company,line,station,overall,record_number,core_number,serial_code',
        'timestamp': f'gt.{tr_since}',
        'order': 'timestamp.asc',
        'limit': '400',
    }) or []
    if new_tr:
        changed_tables.append('test_records')
        cursors['test_records_at'] = max(str(r.get('timestamp') or '') for r in new_tr if r.get('timestamp')) or tr_since

    # -------------------------------------------------------------------------
    # Invariant 1: Single-Unit Regression (PASS -> Stress/Loadtest -> FAIL)
    #              & Intermittent Breakdown Retest Pass-Through (FAILx2 -> PASS)
    # -------------------------------------------------------------------------
    if new_pd:
        suspect_serials = sorted({
            str(r.get('serial') or '').strip()
            for r in new_pd
            if str(r.get('serial') or '').strip() and str(r.get('judgment') or '').upper() != 'PASS'
        })
        if suspect_serials:
            in_list = '(' + ','.join(f'"{s}"' for s in suspect_serials[:80]) + ')'
            history = store.select('pdtest_runs', {
                'select': 'serial,started_at,judgment,pd_max_pc,station,product_code',
                'demo': 'is.false',
                'serial': f'in.{in_list}',
                'order': 'started_at.asc',
                'limit': '1000',
            }) or []
            lt_hist = store.select('loadtest_runs', {
                'select': 'product_code,started_at,station,status',
                'product_code': f'in.{in_list}',
                'order': 'started_at.asc',
                'limit': '500',
            }) or []
            lt_by_sn = defaultdict(list)
            for lr in lt_hist:
                sn = str(lr.get('product_code') or '').strip()
                dt = _parse_ts(lr.get('started_at'))
                if sn and dt:
                    lt_by_sn[sn].append(dt)

            by_sn = defaultdict(list)
            for row in history:
                sn = str(row.get('serial') or '').strip()
                dt = _parse_ts(row.get('started_at'))
                if sn and dt:
                    by_sn[sn].append((dt, str(row.get('judgment') or '').upper(), row.get('pd_max_pc'), row.get('product_code')))

            regressions = []
            retest_passthroughs = []
            missing_product_code = 0
            for sn, seq in sorted(by_sn.items()):
                if all(not item[3] for item in seq):
                    missing_product_code += 1
                passes = [item[0] for item in seq if item[1] == 'PASS']
                fails = [item for item in seq if item[1] == 'FAIL']
                if not fails:
                    continue
                first_pass = min(passes) if passes else None
                last_fail_dt, _, _, _ = fails[-1]
                max_pc = max((_num(item[2]) for item in fails if item[2] is not None), default=None)
                final_judg = seq[-1][1]

                if first_pass and last_fail_dt > first_pass:
                    lts = [t for t in lt_by_sn.get(sn, []) if first_pass - timedelta(hours=2) <= t <= last_fail_dt + timedelta(hours=2)]
                    regressions.append({
                        'serial': sn,
                        'first_pass_at': _fmt_cn(first_pass),
                        'loadtest_at': _fmt_cn(lts[-1]) if lts else None,
                        'last_fail_at': _fmt_cn(last_fail_dt),
                        'fail_count': len(fails),
                        'max_fail_pc': round(max_pc, 2) if max_pc is not None else None,
                        'final_judgment': final_judg,
                    })
                elif len(fails) >= 2 and final_judg == 'PASS':
                    retest_passthroughs.append({
                        'serial': sn,
                        'fail_count_before_pass': len(fails),
                        'max_fail_pc': round(max_pc, 2) if max_pc is not None else None,
                        'final_pass_at': _fmt_cn(seq[-1][0]),
                    })

            if regressions or len(retest_passthroughs) >= 2:
                fp = _hash_part(
                    [f"{r['serial']}:{r['fail_count']}:{r['final_judgment']}" for r in regressions]
                    + [f"rt:{r['serial']}:{r['fail_count_before_pass']}" for r in retest_passthroughs]
                )
                with_lt = sum(1 for r in regressions if r.get('loadtest_at'))
                still_fail = sum(1 for r in regressions if r.get('final_judgment') == 'FAIL')
                impulses.append({
                    'kind': 'pd_loadtest_regression',
                    'severity': 'critical',
                    'fingerprint': f'pd-reg:{fp}',
                    'title': f'PD局放跨工序劣化告警：{len(regressions)} 颗初测PASS后复测FAIL（其中 {with_lt} 颗经拉载后失效）',
                    'summary': (
                        f'实时流检测到 {len(regressions)} 颗产品初测 PD 合格后复测 FAIL'
                        f'（{with_lt} 颗中间经过拉载老化，{still_fail} 颗末次仍为 FAIL，'
                        f'另有 {len(retest_passthroughs)} 颗多次 FAIL 后重测 PASS 存在间歇性局放放行风险）。'
                    ),
                    'evidence': {
                        'regressions': regressions[:20],
                        'retest_passthroughs': retest_passthroughs[:15],
                        'data_blindspots': [
                            'pdtest_runs 未区分「到货静态初测PD」与「烘烤/拉载后复测PD」工位标签',
                            '车间「烘烤3H」工序无任何线上进出炉扫码表，无法核对是否烘烤及炉温批次',
                            *(["pdtest_runs.product_code 字段为空，缺少产品料号绑定"] if missing_product_code else []),
                        ],
                    },
                })

    # -------------------------------------------------------------------------
    # Invariant 2: Active-Line Station Dead-Man's Switch (Stream Outage)
    # -------------------------------------------------------------------------
    latest_tr_rows = store.select('test_records', {'select': 'timestamp,company,station', 'order': 'timestamp.desc', 'limit': '1'}) or []
    latest_lt_rows = store.select('loadtest_runs', {'select': 'started_at,company,station', 'order': 'started_at.desc', 'limit': '1'}) or []
    latest_pd_rows = store.select('pdtest_runs', {'select': 'started_at,ingested_at,station', 'demo': 'is.false', 'order': 'started_at.desc', 'limit': '1'}) or []

    latest_tr_dt = _parse_ts(latest_tr_rows[0].get('timestamp')) if latest_tr_rows else None
    latest_lt_dt = _parse_ts(latest_lt_rows[0].get('started_at')) if latest_lt_rows else None
    latest_pd_dt = _parse_ts(latest_pd_rows[0].get('started_at')) if latest_pd_rows else None

    plant_latest = max([dt for dt in (latest_tr_dt, latest_lt_dt) if dt is not None], default=None)
    outage_threshold_h = float(os.getenv('SOAI_PD_OUTAGE_HOURS', '8'))
    if plant_latest and latest_pd_dt and (now - plant_latest) <= timedelta(hours=6):
        silence_h = (plant_latest - latest_pd_dt).total_seconds() / 3600.0
        if silence_h >= outage_threshold_h and 8 <= now_cn.hour <= 21:
            day_bucket = now_cn.strftime('%Y-%m-%d')
            # Count how many loadtest units ran during the PD silence window
            lt_during_silence = store.select('loadtest_runs', {
                'select': 'product_code,started_at',
                'started_at': f'gt.{latest_pd_dt.isoformat()}',
                'limit': '500',
            }) or []
            lt_units = len({str(r.get('product_code') or '').strip() for r in lt_during_silence if r.get('product_code')})
            impulses.append({
                'kind': 'station_stream_outage',
                'severity': 'high',
                'fingerprint': f"outage:pdtest_runs:{day_bucket}:{latest_pd_dt.strftime('%Y%m%d%H%M')}",
                'title': f'PD局放工位数据断流告警：产线正常生产中，但 pdtest_runs 已静默 {silence_h:.1f} 小时',
                'summary': (
                    f'产线测试（最新 {_fmt_cn(latest_tr_dt)}）与拉载台（最新 {_fmt_cn(latest_lt_dt)}）均实时在线，'
                    f'但 PD 局放表 pdtest_runs 自 {_fmt_cn(latest_pd_dt)} 起已连续 {silence_h:.1f} 小时无新数据上传；'
                    f'期间拉载台已完成 {lt_units} 颗产品拉载，全部缺失线上复测 PD 记录（疑似采集端断联或离线测试）。'
                ),
                'evidence': {
                    'latest_pdtest_cn': _fmt_cn(latest_pd_dt),
                    'latest_loadtest_cn': _fmt_cn(latest_lt_dt),
                    'latest_test_record_cn': _fmt_cn(latest_tr_dt),
                    'silence_hours': round(silence_h, 1),
                    'loadtest_units_without_online_pd': lt_units,
                },
            })

    # -------------------------------------------------------------------------
    # Invariant 3: Flow Conservation — Same-Day Inbound Clearance Backlog
    # -------------------------------------------------------------------------
    iqc_done = store.select('iqc_inspection', {
        'select': 'iqc_no,status,supplier_name,material,material_code,qty,accepted_qty,inbounded_qty,created_at',
        'status': 'eq.已完成',
        'order': 'created_at.desc',
        'limit': '120',
    }) or []
    stale_inbound = []
    for row in iqc_done:
        remain_in = _num(row.get('accepted_qty')) - _num(row.get('inbounded_qty'))
        if remain_in <= 0:
            continue
        created_dt = _parse_ts(row.get('created_at'))
        if not created_dt:
            continue
        age_h = (now - created_dt).total_seconds() / 3600.0
        if age_h >= 12:
            stale_inbound.append({
                'iqc_no': row.get('iqc_no'),
                'material_code': row.get('material_code'),
                'material': row.get('material'),
                'supplier_name': row.get('supplier_name'),
                'accepted_un_inbounded_qty': remain_in,
                'age_hours': round(age_h, 1),
            })
    if len(stale_inbound) >= 3 and 9 <= now_cn.hour <= 20:
        fp = _hash_part([f"{r['iqc_no']}:{r['accepted_un_inbounded_qty']}" for r in stale_inbound[:20]])
        impulses.append({
            'kind': 'inbound_clearance_lag',
            'severity': 'medium',
            'fingerprint': f"inbound-lag:{now_cn.strftime('%Y-%m-%d')}:{fp}",
            'title': f'检验合格未及时入库告警：{len(stale_inbound)} 批物料检验完成后超 12 小时未入库（存在现场混批风险）',
            'summary': f'检测到 {len(stale_inbound)} 笔 IQC 已合格物料超过 12 小时仍未完成入库过账，违反日清守恒，易导致多日到货在现场混放重盘。',
            'evidence': {'items': stale_inbound[:15]},
        })

    # -------------------------------------------------------------------------
    # Invariant 4: Test Station Retest / Failure Spike on Live Stream
    # -------------------------------------------------------------------------
    if new_tr:
        day_start = datetime(now_cn.year, now_cn.month, now_cn.day, tzinfo=_CN).astimezone(timezone.utc).isoformat()
        today_tr = store.select('test_records', {
            'select': 'product_code,company,station,overall,record_number,core_number,serial_code',
            'timestamp': f'gte.{day_start}',
            'order': 'timestamp.asc',
            'limit': '2500',
        }) or []
        by_station = defaultdict(lambda: defaultdict(list))
        for r in today_tr:
            ident = str(r.get('record_number') or r.get('core_number') or r.get('serial_code') or '').strip()
            if not ident:
                continue
            key = (str(r.get('company') or ''), str(r.get('station') or ''), str(r.get('product_code') or ''))
            by_station[key][ident].append(str(r.get('overall') or '').upper())

        spikes = []
        for (co, st, code), units in sorted(by_station.items()):
            total_u = len(units)
            if total_u < 10:
                continue
            retest3 = [u for u, res in units.items() if len(res) >= 3]
            unqual = [u for u, res in units.items() if 'PASS' not in res]
            if len(retest3) >= 8 or (len(unqual) >= 6 and len(unqual) / total_u >= 0.20):
                spikes.append({
                    'station': f'{co}/{st}',
                    'product_code': code,
                    'units_tested': total_u,
                    'unqualified_units': len(unqual),
                    'fail_rate_pct': round(len(unqual) * 100.0 / total_u, 1),
                    'retest_ge3_count': len(retest3),
                    'sample_retest_units': retest3[:8],
                })
        if spikes:
            fp = _hash_part([f"{s['station']}:{s['product_code']}:{s['unqualified_units']//3}:{s['retest_ge3_count']//4}" for s in spikes])
            impulses.append({
                'kind': 'station_yield_spike',
                'severity': 'high',
                'fingerprint': f"tr-spike:{now_cn.strftime('%Y-%m-%d')}:{fp}",
                'title': f"产线实时良率/重测异常：{spikes[0]['station']} {spikes[0]['product_code']} 等 {len(spikes)} 个工位触发阈值",
                'summary': '产线实时流检测到工位当日不合格率或反复重测（≥3次）数量异常升高。',
                'evidence': {'stations': spikes},
            })

    # -------------------------------------------------------------------------
    # Invariant 5: Supply-Chain & Quality — Arrived Pending IQC Backlog (>48h)
    # -------------------------------------------------------------------------
    iqc_pending = store.select('iqc_inspection', {
        'select': 'iqc_no,status,supplier_name,material,material_code,qty,created_at',
        'status': 'eq.待检',
        'order': 'created_at.asc',
        'limit': '120',
    }) or []
    stale_pending_iqc = []
    for row in iqc_pending:
        created_dt = _parse_ts(row.get('created_at'))
        if not created_dt:
            continue
        age_h = (now - created_dt).total_seconds() / 3600.0
        if age_h >= 48:
            stale_pending_iqc.append({
                'iqc_no': row.get('iqc_no'),
                'material_code': row.get('material_code'),
                'material': row.get('material'),
                'supplier_name': row.get('supplier_name'),
                'qty': _num(row.get('qty')),
                'wait_hours': round(age_h, 1),
            })
    if len(stale_pending_iqc) >= 3 and 9 <= now_cn.hour <= 20:
        fp = _hash_part([f"{r['iqc_no']}" for r in stale_pending_iqc[:20]])
        impulses.append({
            'kind': 'pending_iqc_backlog',
            'severity': 'high',
            'fingerprint': f"iqc-pending:{now_cn.strftime('%Y-%m-%d')}:{fp}",
            'title': f'到货 IQC 待检积压告警：{len(stale_pending_iqc)} 批物料到货超 48 小时仍未出检验结果',
            'summary': f'检测到 {len(stale_pending_iqc)} 笔到货检验单处于「待检」已超 48 小时，易拖慢投产备料与供应商结算闭环。',
            'evidence': {'items': stale_pending_iqc[:15]},
        })

    # -------------------------------------------------------------------------
    # Invariant 6: Procurement — Overdue Unarrived Purchase Orders (>48h past due)
    # -------------------------------------------------------------------------
    open_pos = store.select('erp_po', {
        'select': 'order_no,supplier_name,cancelled,purpose,service_project,arrival_status,due_ms,delivery_progress,created_by,requester',
        'cancelled': 'is.false',
        'arrival_status': 'eq.未到货',
        'order': 'created_at.desc',
        'limit': '150',
    }) or []
    now_ms = int(now.timestamp() * 1000)
    overdue_pos = []
    for po in open_pos:
        due_ms = _num(po.get('due_ms'))
        if due_ms <= 0:
            continue
        overdue_h = (now_ms - due_ms) / 3600000.0
        if overdue_h >= 48:
            overdue_pos.append({
                'order_no': po.get('order_no'),
                'supplier_name': po.get('supplier_name'),
                'service_project': po.get('service_project'),
                'purpose': po.get('purpose'),
                'buyer': po.get('created_by') or po.get('requester') or '',
                'overdue_days': round(overdue_h / 24.0, 1),
                'delivery_progress': str(po.get('delivery_progress') or '')[:120],
            })
    if len(overdue_pos) >= 2 and 9 <= now_cn.hour <= 20:
        fp = _hash_part([f"{r['order_no']}" for r in overdue_pos[:20]])
        impulses.append({
            'kind': 'overdue_po_delivery',
            'severity': 'high',
            'fingerprint': f"po-overdue:{now_cn.strftime('%Y-%m-%d')}:{fp}",
            'title': f'采购交期逾期告警：{len(overdue_pos)} 张自建采购单已超约定交期 48 小时仍未到货',
            'summary': f'检测到 {len(overdue_pos)} 张未取消的采购单超过约定交货日期 2 天以上仍显示「未到货」，需采购核实供应商实发状态并更新交期。',
            'evidence': {'orders': overdue_pos[:15]},
        })

    # -------------------------------------------------------------------------
    # Invariant 7: Periodic Kingdee Cloud Master Sync & Cross-System Audit (30m)
    # -------------------------------------------------------------------------
    import kingdee_patrol
    kd_scan = kingdee_patrol.periodic_scan(cursors, now=now)
    if kd_scan.get('impulses'):
        impulses.extend(kd_scan['impulses'])

    return {
        'ok': True,
        'configured': True,
        'scanned_at': now.isoformat(),
        'changed_tables': changed_tables,
        'counts': {'pdtest_runs': len(new_pd), 'loadtest_runs': len(new_lt), 'test_records': len(new_tr)},
        'kingdee_patrol': {
            'ran': bool(kd_scan.get('ran')),
            **({'synced_materials': kd_scan['synced_materials']} if kd_scan.get('synced_materials') else {}),
            **({'summary': kd_scan['summary']} if kd_scan.get('summary') else {}),
            **({'error': kd_scan['error']} if kd_scan.get('error') else {}),
        },
        'cursors': cursors,
        'impulses': impulses,
    }
