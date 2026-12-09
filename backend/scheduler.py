# -*- coding: utf-8 -*-
"""后台定时任务（进程内调度，不需要额外的 Railway 服务）

  每 10 分钟   飞书测试数据 → Supabase，并自动补全序号、标签回填
  每天 08:00   生成当天 AI 日报（进 Dashboard 缓存）

注意：启动命令是 `python api.py`（单进程 Flask，use_reloader=False），
所以调度器只会有一份，不会重复触发。
"""
import os
import traceback
from datetime import datetime, timedelta, timezone

CN = timezone(timedelta(hours=8))
_scheduler = None
_last = {}   # job -> {'at','ok','detail'}


def _mark(job, ok, detail=''):
    _last[job] = {'at': datetime.now(CN).isoformat(), 'ok': ok, 'detail': str(detail)[:500]}
    print(f'[scheduler] {job} ok={ok} {str(detail)[:200]}', flush=True)


def job_sync_production():
    """同步飞书测试数据 → Supabase，然后把缺的序号补上（只补空的）。"""
    try:
        from production_sync import sync_production_data, backfill_numbers
        from flask import current_app
        # 两个都是 flask view，直接调需要 request 上下文 → 用 test_request_context
        app = current_app._get_current_object()
        with app.test_request_context('/'):
            r = sync_production_data()
            body = r[0].get_json() if isinstance(r, tuple) else r.get_json()
        upserted = (body or {}).get('total_upserted', 0)

        # 自动补序号：循环到没有待补的（每轮内部有 7s 预算），查不到的记进 skip 避免死循环
        skip, filled, pushed, rounds, hint, b = set(), 0, 0, 0, '', {}
        while rounds < 40:
            rounds += 1
            qs = '?limit=200' + (('&skip=' + ','.join(skip)) if skip else '')
            with app.test_request_context('/' + qs):
                rb = backfill_numbers()
                b = rb[0].get_json() if isinstance(rb, tuple) else rb.get_json()
            if not b or not b.get('ok'):
                break
            filled += b.get('sb_filled', 0)
            pushed += b.get('feishu_updated', 0)
            for s in (b.get('failed_serials') or []):
                skip.add(s)
            if b.get('login_required'):
                hint = b.get('hint') or '飞书分享页需登录,序号无法反查'
                break
            if b.get('done') or not b.get('serials_done'):
                break
        # 标签回填:最终判定写回标签库 MFG 记录(扫码即见结果)
        wb = ''
        try:
            from production_sync import _writeback_labels
            from infrastructure.supabase_client import SupabaseManager
            w = _writeback_labels(SupabaseManager())
            wb = f"; 标签回填 匹配 {w.get('matched')} 更新 {w.get('updated')}"
        except Exception as e:
            wb = f'; 标签回填失败 {e}'
        _mark('sync_production', True,
              f'upsert {upserted} 条; 补序号 {filled}, 回写飞书 {pushed}, 跳过 {len(skip)}' + wb
              + (f'; 待补 {b.get("pending", 0)} 个序列码卡在权限: {hint}' if hint else ''))
    except Exception as e:
        traceback.print_exc()
        _mark('sync_production', False, e)


def job_quality_patrol():
    """数据巡航:生成前一天的巡航报告(品质当天签核)"""
    try:
        from quality_patrol_api import run_patrol
        from datetime import timedelta as _td
        day = datetime.now(CN).date() - _td(days=1)
        row = run_patrol(day, generated_by='scheduler')
        if row.get('skipped'):
            _mark('quality_patrol', True, f'{day} 已签核,跳过')
        else:
            _mark('quality_patrol', True, f"{day} 警报 {row.get('alert_count')} 提醒 {row.get('warn_count')}")
    except Exception as e:
        traceback.print_exc()
        _mark('quality_patrol', False, e)


def job_quality_plan():
    """品质部工作计划表(飞书电子表格):把未关闭议题/派给品质的任务同步到「ERP联动」页"""
    try:
        from quality_plan_sheet import sync_plan_sheet
        r = sync_plan_sheet()
        _mark('quality_plan', True, f"新增 {r.get('added')} 更新 {r.get('updated')} 结案 {r.get('closed_marked')}")
    except Exception as e:
        traceback.print_exc()
        _mark('quality_plan', False, e)


def job_po_sync():
    try:
        from po_sync import run_sync
        ok, detail = run_sync('scheduler')
        _mark('po_sync', ok, detail)
    except Exception as e:
        traceback.print_exc()
        _mark('po_sync', False, e)


def job_kingdee_so_sync():
    """金蝶销售订单 → SOAI 订单(开关 KINGDEE_SO_SYNC:off / preview / apply,默认 off)。"""
    try:
        from kingdee_so_sync import run
        msg = run()
        if msg != 'off':
            _mark('kingdee_so_sync', '中断' not in msg, msg)
    except Exception as e:
        traceback.print_exc()
        _mark('kingdee_so_sync', False, e)


def job_ai_report():
    try:
        from dashboard_api import generate_ai_report
        rec = generate_ai_report(force=True)
        _mark('ai_report', True, f"已生成 {rec.get('date')} 日报")
    except Exception as e:
        traceback.print_exc()
        _mark('ai_report', False, e)


def job_daily_tasks():
    """08:30 把今天该采购/品质做的事发到主群(@ 到人)。HARNESS_POST=0 关掉。"""
    # 早派工默认交给独立的 COO 服务(coo/)发;ERP 自己发要显式 HARNESS_POST=1,免得两边各发一份
    if os.getenv('HARNESS_POST', '0') != '1':
        _mark('daily_tasks', True, '未启用(交由 COO 服务发;ERP 自发需 HARNESS_POST=1)')
        return
    try:
        from harness_api import post_daily
        res = post_daily()
        _mark('daily_tasks', True, f"已发群 {res.get('message_id')} 采购{len(res['tasks']['purchase'])}条 品质{len(res['tasks']['quality'])}条")
    except Exception as e:
        traceback.print_exc()
        _mark('daily_tasks', False, e)


def job_evening_reminder():
    """17:30 收工提醒:只提逾期/今天到期的登记任务和待采纳的 AI 建议,没有就不发。"""
    if os.getenv('HARNESS_POST', '0') != '1':
        return
    try:
        from harness_api import post_evening
        res = post_evening()
        _mark('evening_reminder', True, '已发' if res else '无需提醒')
    except Exception as e:
        traceback.print_exc()
        _mark('evening_reminder', False, e)


def start(app):
    """在 Flask app 上启动调度器。SCHEDULER_ENABLED=0 可关闭。"""
    global _scheduler
    if _scheduler:
        return _scheduler
    if os.getenv('SCHEDULER_ENABLED', '1') != '1':
        print('[scheduler] 已通过 SCHEDULER_ENABLED=0 关闭', flush=True)
        return None
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        print('[scheduler] 未安装 APScheduler，定时任务不启动', flush=True)
        return None

    sch = BackgroundScheduler(timezone=CN, job_defaults={
        'coalesce': True,          # 错过的任务合并成一次
        'max_instances': 1,        # 同一任务不并发
        'misfire_grace_time': 600,
    })

    def _wrap(fn):
        def run():
            with app.app_context():
                fn()
        return run

    sch.add_job(_wrap(job_sync_production), 'cron', minute='*/10', id='sync_production', max_instances=1, coalesce=True)   # 每 10 分钟(2026-09-08 起)
    sch.add_job(_wrap(job_ai_report), 'cron', hour=8, minute=0, id='ai_report')
    sch.add_job(_wrap(job_po_sync), 'cron', minute='18,48', id='po_sync')
    sch.add_job(_wrap(job_kingdee_so_sync), 'cron', minute='25,55', id='kingdee_so_sync')   # 金蝶销售订单,开关默认关
    sch.add_job(_wrap(job_quality_patrol), 'cron', hour=8, minute=10, id='quality_patrol')
    sch.add_job(_wrap(job_quality_plan), 'cron', hour=8, minute=20, id='quality_plan')
    sch.add_job(_wrap(job_daily_tasks), 'cron', hour=8, minute=30, id='daily_tasks')
    sch.add_job(_wrap(job_evening_reminder), 'cron', hour=17, minute=30, id='evening_reminder')
    sch.start()
    _scheduler = sch

    # 部署重启常发生在08:00之后,cron会把ai_report推到明天 → 当天日报缺失。
    # 启动时补一次:今天还没生成过就立刻补跑(generate_ai_report 内部有当天缓存,不会重复花钱)
    def _catch_up():
        try:
            with app.app_context():
                from dashboard_api import _ai_cache_get, generate_ai_report
                from datetime import datetime as _dt
                day = _dt.now(CN).date().isoformat()
                if not _ai_cache_get(day):
                    print('[scheduler] 今日AI日报缺失,启动补跑', flush=True)
                    generate_ai_report()
        except Exception as e:
            print('[scheduler] AI日报补跑失败: %s' % e, flush=True)
    import threading as _th
    _th.Timer(90, _catch_up).start()   # 等应用完全起来再补
    print('[scheduler] 已启动: 每小时:05 同步产线数据+补序号, 每天08:00 生成AI日报', flush=True)
    return sch


def status():
    jobs = []
    if _scheduler:
        for j in _scheduler.get_jobs():
            jobs.append({'id': j.id, 'next_run': str(j.next_run_time) if j.next_run_time else None})
    return {'running': bool(_scheduler), 'jobs': jobs, 'last': _last}
