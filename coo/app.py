# -*- coding: utf-8 -*-
"""AI COO 服务(独立部署在 Railway 同项目的第二个服务,ERP 后端不动)。

  GET  /                 健康 + 定时状态(唯一不需要 X-COO-Key 的接口)
  GET  /preview          今天的派工稿(不发)
  POST /post             现在发早派工到主群 {chat_id?}
  GET  /remind           每人一条私聊的**预览**(不发);POST 才真发,POST /remind?dry=1 也只看
  POST /evening          逐人私聊催办(?dry=1 只预览)
  GET  /receipt          私聊回执的**预览**(不发);POST 才真发,POST /receipt?dry=1 也只看
  POST /watch            巡检一次(新议题提醒)
  POST /chat             调试对话 {text, actor…} —— 不发飞书,只返回回复
  POST /chat/stream      侧边栏用:SSE 流式对话 {text, history, session_id}
  POST /feishu/event     飞书事件订阅回调(url_verification + im.message.receive_v1)
定时(北京时间):08:30 每人一条私聊 / 17:30 回执+逐人催办 / 每小时 :15 巡检 / 每 6h 群消息入库 / 每分钟领延时任务。
**08:30 和 17:30 都不再发主群** —— 主群只剩每小时那条巡检(新品质议题,全员该知道)。
COO_MAIN_POST=1 可以把 08:30 那条主群广播放回来(代码留着,默认关)。
COO_SCHED=0 只关"会往外发消息"的那几个,COO_INGEST=0 关群消息入库(默认都开)。
**入库和派工是两个开关**:入库只读飞书、只写自己的台账,不发任何消息、幂等、重复跑无害 ——
除非就是不想让它看见群消息,否则不用关(关掉它,AI 对"群里说过什么"就只能凭空编)。

**除 / 和 /feishu/event 外,所有路由强制 X-COO-Key**(见 identity.require_key)。
/feishu/event 不可能带我们的 key —— 飞书发不了 —— 那条路用 FEISHU_VERIFICATION_TOKEN 认证。
这两条豁免都必须留着,否则要么侧边栏进不来,要么线上机器人哑掉。
"""
import os
import re
import json
import time
import hashlib
import threading
import traceback
from datetime import datetime, timezone, timedelta

from flask import Flask, request, jsonify, Response, stream_with_context

import erp
import feishu
import identity
import llm
import store
import agent
import ingest
import items
import remind
import receipt

app = Flask(__name__)
_CN = timezone(timedelta(hours=8))
_state = {'started': datetime.now(_CN).isoformat(), 'last': {}}
_seen_events = {}

# 这两个路由**故意**不校验 X-COO-Key,理由见文件头。
OPEN_ROUTES = {'health', 'feishu_event'}


@app.before_request
def _gate():
    # 每个请求**先重置**成 system 身份。gunicorn 的 gthread 会复用线程池里的线程,
    # ContextVar 会带着上一个请求的身份 —— 不重置的话,一个运维口会以"上一个人"的名义取数。
    identity.set_current(identity.system_actor(f'{request.method} {request.path}'))
    if request.endpoint in OPEN_ROUTES:
        return None
    err = identity.require_key(request.headers)
    if err:
        return jsonify({'success': False, 'error': err}), 403
    return None


def _roles_of(email):
    """邮箱 → 角色。走 ERP(角色唯一权威出口,表空时它有环境变量兜底)。"""
    return erp.roles_of(email)


def _actor_from_headers(default_system=True):
    """入站身份。**只认请求头**,请求体里写的 surface/email/roles 一律不看。

    以前这里允许 body 覆盖(为了方便调试口直传身份)。那是个坑:body 是**调用方和模型
    都能碰到的数据**,身份一旦可以被 body 改写,`{"surface":"system"}` 就能把
    policy 里那条 `surface=='system' → 全放行` 的分支打开。头是 ERP 后端从零构造的,
    body 不是,所以身份只从头来。

    default_system:给 /preview、/post 这类运维口用(key 已过闸,没有"谁"这一说,
    按 system 处理 —— 它能跑定时那套工具,但没有角色,天然进不了受限档)。
    对话类的口必须传 False:对话一定要有具体的人,否则就是"谁都能借 system 的身份用工具"。
    """
    surface = (request.headers.get('X-Actor-Surface') or '').strip()
    if not surface:
        if not default_system:
            raise ValueError('缺少身份:请求头要带 X-Actor-Surface / X-Actor-Email')
        return identity.system_actor(f'{request.method} {request.path}')
    return identity.Actor.from_headers({k: v for k, v in request.headers.items()})


def _mark(job, ok, detail=''):
    _state['last'][job] = {'at': datetime.now(_CN).isoformat(), 'ok': ok, 'detail': str(detail)[:300]}
    print(f'[coo] {job} ok={ok} {str(detail)[:200]}', flush=True)


# ---------------- 定时 ----------------

def _as_system(what):
    """定时任务里也要有身份 —— erp.py 取数时会把这份身份带给 ERP。
    system 身份没有角色,所以它天然进不了金额档。"""
    identity.set_current(identity.system_actor(what))


def job_morning():
    """08:30:**每人一条私聊**。不再发主群(要放回来设 COO_MAIN_POST=1)。

    以前这里调 agent.morning_post() 往主群发一条部门级派工 —— 规则项里只有单号没有"人",
    最后整条广播只点到采购和品质两个人。现在改成按人算、按人发(见 remind.py)。
    """
    # 幂等:Railway 换容器时旧容器可能还在跑,misfire 也可能补发。同一份稿子一天只发一次。
    today = datetime.now(_CN).date().isoformat()
    if os.getenv('COO_MORNING_ONCE', '1') != '0':
        try:
            if store.get_flag(f'remind_{today}'):
                _mark('morning', True, f'{today} 已发过,跳过')
                return
        except Exception:
            pass
    try:
        _as_system('morning')
        if os.getenv('COO_MAIN_POST', '0') == '1':
            r = agent.morning_post()          # 老路子:主群一条(建议由它自己入表)
            _mark('morning', True, f"主群已发 {r.get('message_id')}(COO_MAIN_POST=1)")
        else:
            # 事实只拉一遍:agent 那边写建议要用,remind 那边分人也要用。
            facts = erp.daily_facts()
            # 建议生成放 try 里:**它挂了绝不许拖垮每人私聊** —— 建议是锦上添花,
            # 私聊里那批"你名下还没交付的事"才是这条定时存在的理由。
            try:
                added = agent.morning_suggest(facts) if os.getenv('COO_SUGGEST', '1') != '0' else []
            except Exception as e:
                print(f'[coo] 建议生成失败(继续发私聊): {e}', flush=True)
                added = []
            r = remind.remind_all(facts=facts)
            # 事项台账:同一趟事实,顺手把闭环判了、把催促节奏算出来。
            # **必须排在派工之后** —— 今天的条目是 _deliver 里 sync 出来的,
            # 早于它跑就只会看到昨天那本账。
            led = step_ledger(r)
            nudged = step_nudge(r)
            _mark('morning', True,
                  f"私聊 {r.get('sent')} 人 / 有内容 {len(r.get('people') or [])} 人"
                  f" / 没送达 {len(r.get('failed') or [])} / 新建议 {len(added)}"
                  f" / 台账在册 {led.get('open', '?')} 件 闭环 {led.get('closed', 0)}"
                  + (f" / 补催 {len(nudged)} 人" if nudged else ''))
        try:
            store.set_flag(f'remind_{today}', {'sent': r.get('sent'), 'people': len(r.get('people') or [])})
        except Exception:
            pass
    except Exception as e:
        traceback.print_exc(); _mark('morning', False, e)


def step_ledger(r):
    """把这一趟派工的结果推进事项台账:机械闭环 + 每日一扫。

    闭环**只在这次取数完整时才跑**(`r['verified']`)—— `refs` 是从这一趟 ERP 事实里攒的,
    议题那条路挂了它就少了所有议题号,照着它关会把每一件品质议题都关掉。
    见 items.py 文件头第 3 条。

    这一步挂了不许影响已经发出去的私聊:台账是"记一笔",不是发送的前置条件。
    """
    if not items.enabled():
        return {}
    try:
        rec = items.reconcile(r.get('refs'), verified=bool(r.get('verified')))
        s = items.scan()
        return {'closed': rec['closed'], 'reopened': rec['reopened'], 'skipped': rec['skipped'],
                'open': s['open'], 'due': len(s['due']), 'escalate': len(s['escalate']),
                'stale': len(s['stale'])}
    except Exception as e:
        print(f'[coo] 事项台账这一步失败(不影响已发出去的私聊): {e}', flush=True)
        traceback.print_exc()
        return {}


def step_nudge(r):
    """补催那些今天稿子里没排上的旧事项。**默认关**(`COO_NUDGE=0`)。

    为什么默认关、以及为什么它只发"今天没排上的",见 remind.nudge_missed 的说明 ——
    简短版:今天的事项全部来自 ERP 事实,而 ERP 事实每天已经全量推给本人了,
    对刚发过的那条再催一遍是同件事发两遍,人只会觉得这机器人在刷屏。
    """
    if os.getenv('COO_NUDGE', '0') != '1' or not items.enabled():
        return []
    try:
        s = items.scan()
        if not s['due']:
            return []
        rows = remind.nudge_missed(r.get('people') or [], r.get('date'), set(r['eligible_keys']))
        _mark('nudge', True, f"补催 {len(rows)} 人 / 当时该催 {len(s['due'])} 件")
        return rows
    except Exception as e:
        print(f'[coo] 补催失败(不影响早派工): {e}', flush=True)
        traceback.print_exc()
        return []


def job_evening():
    """17:30:先给老板发私聊回执,再逐人私聊催办。

    `erp.evening_post()` 留着不删(ERP 那边那个口还在),但 coo 不再调它 ——
    催办是"提醒当事人",不是给全公司广播谁逾期了。
    """
    # 幂等,和 job_morning 完全对称。**这里以前没有这个 flag** —— 于是重跑一次就重发一遍
    # (2026-10-15 实测过:连着调两次 /evening,同一批人收到两条一模一样的催办)。
    today = datetime.now(_CN).date().isoformat()
    if os.getenv('COO_EVENING_ONCE', '1') != '0':
        try:
            if store.get_flag(f'evening_{today}'):
                _mark('evening', True, f'{today} 已发过,跳过')
                return
        except Exception:
            pass
    try:
        _as_system('evening')
        job_receipt()                        # 回执先发:它看的是"已经过完的这一天",
        r = remind.evening_all()             # 不能把刚发出去的催办列成"已发、零回复"
        _mark('evening', True,
              f"私聊催办 {r.get('sent')} 人 / 有到期内容 {len(r.get('people') or [])} 人"
              f" / 没送达 {len(r.get('failed') or [])}")
        try:
            store.set_flag(f'evening_{today}', {'sent': r.get('sent')})
        except Exception:
            pass
    except Exception as e:
        traceback.print_exc(); _mark('evening', False, e)


def job_receipt():
    """"我私下跟你说了什么、你回了没有、做了没有"——每天 17:30 私聊给老板一份。

    挂在 job_evening 里、**在 evening_all 之前**:回执要反映的是已经过完的这一天,
    晚于催办发的话,刚发出去那批会被列成"已发、零回复",读起来像没人理。
    """
    if os.getenv('COO_RECEIPT_ON', '1') == '0':
        return
    today = datetime.now(_CN).date().isoformat()
    try:
        if store.get_flag(f'receipt_{today}'):
            return
    except Exception:
        pass
    try:
        r = receipt.send_digest(dry=False)
        _mark('receipt', True, f"回执 {'已发' if r.get('message_id') else (r.get('error') or '没发出去')}"
                               f" / 覆盖 {len(r.get('people') or [])} 人")
        if r.get('message_id'):
            try:
                store.set_flag(f'receipt_{today}', {'people': len(r.get('people') or [])})
            except Exception:
                pass
    except Exception as e:
        # 回执挂了绝不许拖垮催办 —— 催办才是这条定时存在的理由。
        print(f'[coo] 回执生成失败(继续催办): {e}', flush=True)
        traceback.print_exc()


def job_watch():
    if os.getenv('COO_WATCH', '1') == '0':
        return
    try:
        _as_system('watch')
        r = agent.watch()
        _mark('watch', True, r)
    except Exception as e:
        traceback.print_exc(); _mark('watch', False, e)


def job_schedule():
    """每分钟领到期的延时任务来跑。

    为什么用表而不是纯 APScheduler 内存:部署/重启会换容器,内存里的定时就没了 ——
    而"2 小时后拉今天的测试数据"正好跨过部署窗口。表里的行重启后还在,接着跑。

    为什么要开**独立线程**:这一步可能调 ERP 取数、发飞书,几十秒起步。
    占着 gthread 池的线程会让并发的侧边栏对话排不上队(见 README 的并发一节)。
    """
    if os.getenv('COO_SCHEDULE_TICK', '1') == '0':
        return
    try:
        # 先把"上次执行到一半进程就没了"、卡在 running 的行放回 pending 再领到期的。
        # 少了这一步,那些行永远不会被 tick 看到 —— tick 只查 pending,于是静默地再也不跑。
        store.schedule_reap()
        for row in store.schedule_due(5):
            threading.Thread(target=_run_schedule_row, args=(row,), daemon=True).start()
    except Exception as e:
        print(f'[coo] 延时任务领取失败: {e}', flush=True)


def _run_schedule_row(row):
    _as_system('schedule')
    try:
        ok, text = agent.schedule_text(row)
    except Exception as e:
        ok, text = False, f'没跑成:{e}'
    try:
        store.schedule_finish(row.get('id'), 'done' if ok else 'failed', text)
    except Exception as e:
        print(f'[coo] 延时任务回写失败: {e}', flush=True)
    # Delayed results are proactive messages and go only to the verified owner privately.
    try:
        oid = remind.open_id_for(row.get('owner_email'))
        if not oid:
            raise ValueError('延时结果无法核实私聊收件人，结果已保留，不发群')
        body = text[:4000]
        feishu.send_dm(oid, body)
        store.log_dm('schedule', body, to_open_id=oid,
                     to_email=row.get('owner_email') or '')
    except Exception as e:
        print(f'[coo] 延时任务送达失败(结果已存表,侧边栏能看到): {e}', flush=True)
    _mark('schedule', ok, f"{row.get('action')} → {text[:120]}")


def job_poll():
    """每 6 小时把各群的新消息收进 feishu_msg 台账(只读飞书 + 只写自己的表)。

    两道开关是"总闸 / 别名"的关系:`COO_INGEST=0` 在 `start_scheduler` 里就不注册这个
    任务(见那里的说明),`COO_POLL=0` 是老名字,留着让已配的人不用改。
    """
    if os.getenv('COO_INGEST', '1') == '0' or os.getenv('COO_POLL', '1') == '0':
        return
    try:
        r = ingest.poll()
        detail = f"群 {r.get('chats')} 新入库 {r.get('added')} 条" + (f" · {r.get('error')}" if r.get('error') else '')
        _mark('poll', bool(r.get('ok')), detail)
    except Exception as e:
        traceback.print_exc(); _mark('poll', False, e)


_sched = None


def start_scheduler():
    """两个开关,不是一个:

    - `COO_INGEST`(默认 1)—— **群消息入库**。只读飞书、只写 coo 自己的台账表,
      不发任何消息、幂等、重复跑无害。它是「群里说过什么」这条能力的唯一来源:
      关掉它,search_messages / list_group_files 对**所有群**永远返回空,
      AI 就只能凭空编 —— 这是实测踩过的坑。
    - `COO_SCHED`(默认 1)—— 会**往外发东西**的那几个:派工、催办、巡检、延时任务。
      它是为了防"coo 和 ERP 各发一份派工"才关的。

    这两件事原来绑在同一个开关上,于是"为了不双发派工而关掉 COO_SCHED",顺带把
    入库也关了 —— 而且入库代码里还藏着一个 NameError(见 ingest.py),
    所以它**从来没有成功跑过一次**,台账一直是空的。现在拆开:防双发只需要关后者。
    """
    global _sched
    if _sched:
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        print('[coo] 未安装 APScheduler,定时不启动', flush=True); return
    s = BackgroundScheduler(timezone='Asia/Shanghai', job_defaults={
        'max_instances': 1,        # 上一次还没跑完就不再起一次
        'coalesce': True,          # 错过的多次合并成一次,不补跑一堆
        'misfire_grace_time': 300,
    })
    on = []
    if os.getenv('COO_INGEST', '1') != '0':
        # 群消息入库:每 6 小时。:07 而不是 :00,避开整点和 ERP 那边 08:00 的报表。
        s.add_job(job_poll, 'cron', hour='*/6', minute=7, id='poll')
        on.append('每 6h:07 群消息入库')
    if os.getenv('COO_SCHED', '1') != '0':
        s.add_job(job_morning, 'cron', hour=8, minute=30, id='morning')
        s.add_job(job_evening, 'cron', hour=17, minute=30, id='evening')
        s.add_job(job_watch, 'cron', minute=15, id='watch')
        # 延时任务:每分钟领一次。**跑起来是独立线程**,不占 gthread 池。
        s.add_job(job_schedule, 'cron', minute='*', id='schedule')
        on.append('08:30 早派工 / 17:30 收工提醒 / 每小时:15 巡检 / 每分钟领延时任务')
    if not on:
        print('[coo] 定时全关(COO_INGEST=0 且 COO_SCHED=0)', flush=True)
        return
    s.start()
    _sched = s
    print('[coo] 定时已启动: ' + ' / '.join(on), flush=True)


# ---------------- HTTP ----------------

@app.route('/')
def health():
    jobs = []
    if _sched:
        jobs = [{'id': j.id, 'next': str(j.next_run_time)} for j in _sched.get_jobs()]
    return jsonify({'ok': True, 'service': 'soai-coo', 'started': _state['started'], 'jobs': jobs, 'last': _state['last'],
                    'erp': erp.BASE, 'chat': feishu.MAIN_CHAT_ID,
                    'model': agent.MODEL, 'fast_model': agent.FAST_MODEL,
                    'llm': llm.ok(), 'llm_base': llm.BASE,
                    'memory': store.ok()})


@app.route('/preview')
def preview():
    try:
        return jsonify({'success': True, **agent.morning_post(dry=True)})
    except Exception as e:
        traceback.print_exc(); return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/post', methods=['POST'])
def post_now():
    try:
        b = request.get_json(silent=True) or {}
        return jsonify({'success': True, **agent.morning_post(b.get('chat_id'))})
    except Exception as e:
        traceback.print_exc(); return jsonify({'success': False, 'error': str(e)}), 500


def _dry():
    return str(request.args.get('dry') or '') == '1'


@app.route('/remind', methods=['GET', 'POST'])
def remind_now():
    """每人一条私聊。**GET 或 ?dry=1 只看不发** —— 没有测试环境,这是唯一的验证手段。

    预览里 `people[].text` 就是会原样发出去的那段话;`people[].reachable` 是
    "这个人真发得出去吗"(通讯录里没 open_id,多半是没进飞书应用可用范围,要人去后台加);
    `unrouted` 是"内容有、但落不到人"的条目及原因。真发之后发不出去的进 `failed[]`。
    """
    try:
        dry = _dry() or request.method == 'GET'
        return jsonify({'success': True, **remind.remind_all(dry=dry)})
    except Exception as e:
        traceback.print_exc(); return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/evening', methods=['POST'])
def evening_now():
    try:
        return jsonify({'success': True, **remind.evening_all(dry=_dry())})
    except Exception as e:
        traceback.print_exc(); return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/receipt', methods=['GET', 'POST'])
def receipt_now():
    """私聊回执:**GET 或 ?dry=1 只看不发**(和 /remind 同一套约定)。

    预览里 `text` 就是会原样发给收件人的那一段;`people[].dms[].objective` 是左栏
    (ERP 登记状态),`people[].judge` 是右栏(模型读回复,**待核实**);
    `p2p_map` 是已建立私聊映射的人数 —— 它是 0 就说明还没有人回过私聊,
    这时"私聊"那一栏结构性为空,不是"没人理"。

    `?judge=0` = **右栏只认缓存、不调模型**(不花模型钱),`?force=1` 无视缓存重读一遍。

    **注意 dry 只认 query string。** 把 {"dry":1} 放进 JSON body 是不生效的
    (见 _dry),那会真的发出去 —— 2026-10-15 就这么误发过两条催办。
    """
    try:
        dry = _dry() or request.method == 'GET'
        return jsonify({'success': True, **receipt.send_digest(
            dry=dry, judge=request.args.get('judge', '1') != '0',
            force_judge=request.args.get('force') == '1')})
    except Exception as e:
        traceback.print_exc(); return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/items')
def items_now():
    """事项台账的只读视图。**纯读,不写、不发** —— 它是"这账现在挂在什么状态"的唯一入口。

    `?filter=due|escalate|stale|closed|all`(默认 all)。`due` 是"现在该催的",
    `escalate` 是催到第 N 次还没下文的,`stale` 是挂了超过 N 天一点动静都没有的。

    没有测试环境,这一页就是改完之后唯一能立刻看结果的地方 —— 不必等到 17:30 的回执。
    """
    want = str(request.args.get('filter') or 'all')
    try:
        if not items.enabled():
            return jsonify({'success': False, 'error': '事项台账已关(COO_ITEMS=0)'}), 503
        rows = items.all_items()
        s = items.scan()
        picks = {'due': s['due'], 'escalate': s['escalate'], 'stale': s['stale'],
                 'open': [r for r in rows if items.is_open(r)],
                 'closed': [r for r in rows if not items.is_open(r)]}.get(want)
        if picks is None:
            picks = rows
        return jsonify({'success': True, 'filter': want, 'counts': {
            'open': s['open'], 'due': len(s['due']), 'escalate': len(s['escalate']),
            'stale': len(s['stale']), 'closed_recent': s['closed_recent'],
            'total': len(rows)},
            'items': [_item_brief(r) for r in picks]})
    except Exception as e:
        traceback.print_exc(); return jsonify({'success': False, 'error': str(e)}), 500


def _item_brief(r):
    """给人看的一行。**不返回整行** —— history 会随年份长,一次拉几百行它是最重的那部分。"""
    return {'key': r.get('item_key'), 'owner': r.get('owner_name') or r.get('owner_email') or '',
            'source': r.get('source'), 'ref': r.get('ref'), 'title': r.get('title'),
            'state': r.get('state'), 'nudged': int(r.get('nudge_count') or 0),
            'days': items.age_days(r),
            'next_nudge': store.fmt_cn(r.get('next_nudge_at')),
            'last_nudge': store.fmt_cn(r.get('last_nudge_at')),
            'close_reason': r.get('close_reason')}


@app.route('/watch', methods=['POST'])
def watch_now():
    try:
        return jsonify({'success': True, **agent.watch()})
    except Exception as e:
        traceback.print_exc(); return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/poll', methods=['POST'])
def poll_now():
    """手动跑一轮群消息入库。body 可带 {"chat_id": "oc_..."} 只跑一个群。"""
    try:
        b = request.get_json(silent=True) or {}
        return jsonify(ingest.poll(b.get('chat_id'), b.get('chat_name')))
    except Exception as e:
        traceback.print_exc(); return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/msgs')
def msgs_debug():
    """看台账里有什么:?keyword=8D&days=30&limit=20"""
    try:
        return jsonify({'success': True,
                        'found': store.search_msgs(request.args.get('keyword') or '',
                                                   days=int(request.args.get('days') or 30),
                                                   limit=int(request.args.get('limit') or 20))})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/chat', methods=['POST'])
def chat_debug():
    """调试:body {text, history?} + **头部**身份 → 回复文本(不发飞书)。

    身份走请求头(X-Actor-Surface / X-Actor-Email / X-Actor-Name / X-Actor-Roles),
    body 里的 surface/email/roles **不再被采纳** —— 见 _actor_from_headers 的说明。
    例:
      curl -XPOST localhost:8090/chat -H 'X-COO-Key: …' -H 'X-Actor-Surface: erp' \\
           -H 'X-Actor-Email: a@b.com' -d '{"text":"今天交期怎么样"}'
    """
    b = request.get_json(silent=True) or {}
    try:
        actor = _actor_from_headers(default_system=False)
        reply = agent.chat(b.get('text') or '', actor, surface=actor.surface,
                           history=b.get('history') or None, session_id=b.get('session_id'),
                           chat_id=b.get('chat_id'), allow_send=False)
        return jsonify({'success': True, 'reply': reply, 'actor': actor.as_scope()})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        traceback.print_exc(); return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/chat/stream', methods=['POST'])
def chat_stream():
    """侧边栏:SSE 流式对话。ERP 后端把浏览器请求转发到这里,再把帧原样吐回去。

    事件:delta(正文片段)/ tool(开始调工具)/ tool_done / done / error。
    为什么不用 EventSource:它不能带 Authorization 头,只能把 token 塞 query string ——
    那会进 Vercel 和 Railway 的访问日志。所以前端是 fetch + getReader 手工解帧。
    """
    b = request.get_json(silent=True) or {}
    try:
        actor = _actor_from_headers(default_system=False)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    text = (b.get('text') or '').strip()
    if not text:
        return jsonify({'success': False, 'error': 'text 不能为空'}), 400
    history = b.get('history') or None
    if history and not isinstance(history, list):
        return jsonify({'success': False, 'error': 'history 必须是消息数组'}), 400
    surface = actor.surface if actor.surface != 'system' else 'erp'

    def gen():
        """边跑边吐。**不能先跑完再吐** —— yield 的时机就是客户端看到字的时机。

        工具循环跑在独立线程里(它可能要几分钟),事件经队列回到这个生成器;
        生成器只负责拼 SSE 帧。用队列而不是把 llm 改成生成器,是因为工具循环是
        "调用—回填—再调用"的递归结构,改成生成器要把 conv 状态也一起生成器化,得不偿失。
        """
        import queue
        q = queue.Queue()
        box = {}
        used_tools = []      # 从 tool 事件攒,和 ERP 侧 card_data 用的是同一份来源

        def worker():
            try:
                # agent.chat 返回的是**单个字符串**(不是 (文本, 工具) 元组)。
                # 别写成元组解包 —— 那样会把回复按字符劈成两半,而且不报错。
                box['final'] = agent.chat(text, actor, surface=surface, history=history,
                                          session_id=b.get('session_id'), allow_send=False,
                                          on_event=lambda k, d: q.put((k, d)))
            except Exception as e:
                traceback.print_exc()
                box['error'] = str(e)[:500]
            finally:
                q.put(('__end__', None))

        def emit(kind, data):
            return f'event: {kind}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n'

        yield emit('start', {'actor': actor.as_scope()})
        threading.Thread(target=worker, daemon=True).start()
        deadline = time.time() + agent.TURN_BUDGET + 120
        while True:
            try:
                kind, data = q.get(timeout=max(0.1, min(10, deadline - time.time())))
            except queue.Empty:
                if time.time() >= deadline:
                    box['error'] = box.get('error') or '连接等待超时，工作可能仍在执行；请先查看问询或工作记录，避免重复发送'
                    break
                yield ': keep-alive\n\n'
                continue
            if kind == '__end__':
                break
            if kind == 'delta':
                yield emit('delta', data)
            elif kind == 'tool':
                used_tools.append(data.get('name'))
                yield emit('tool', {'name': data.get('name')})
            elif kind == 'tool_done':
                yield emit('tool_done', data)
        if box.get('error'):
            yield emit('error', {'message': box['error']})
        else:
            # used 一起给:ERP 侧主要靠 tool 帧攒轨迹,但帧万一丢一个,
            # 这个兜底能让 card_data 里的工具列表还完整。
            yield emit('done', {'reply': box.get('final') or '', 'used': used_tools})

    return Response(stream_with_context(gen()), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache, no-transform',
                             'X-Accel-Buffering': 'no',        # 防 Vercel/反代把流缓冲成一坨
                             'Connection': 'keep-alive'})


# ---------------- 飞书事件 ----------------

def _decrypt(enc):
    key = os.getenv('FEISHU_ENCRYPT_KEY', '')
    if not key:
        raise RuntimeError('收到加密事件但未配置 FEISHU_ENCRYPT_KEY(建议飞书后台 Encrypt Key 留空)')
    import base64
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    raw = base64.b64decode(enc)
    k = hashlib.sha256(key.encode()).digest()
    dec = Cipher(algorithms.AES(k), modes.CBC(raw[:16])).decryptor()
    pt = dec.update(raw[16:]) + dec.finalize()
    return json.loads(pt[:-pt[-1]].decode('utf-8'))


def _handle_message(eid, ev):
    msg = ev.get('message') or {}
    chat_id = msg.get('chat_id') or feishu.MAIN_CHAT_ID
    mid = msg.get('message_id')
    try:
        text = json.loads(msg.get('content') or '{}').get('text', '') if msg.get('message_type') == 'text' else ''
    except Exception:
        text = ''
    mentions = msg.get('mentions') or []
    bot = feishu.bot_info()
    is_p2p = msg.get('chat_type') == 'p2p'
    if not bot.get('open_id'):
        # bot_info 拿不到自己的 open_id 时,at_me 恒为 False —— 群里 @ 了它也会被
        # 当成"不是给我的"静默丢掉。这条必须吵,否则症状是"群里 @ 它没反应",
        # 而日志上一个字都没有。
        print('[coo] 取不到机器人自身信息(bot_info),无法判断有没有 @ 我', flush=True)
    at_me = any(((m.get('id') or {}).get('open_id') == bot.get('open_id')) for m in mentions) if bot.get('open_id') else False
    if not (is_p2p or at_me):
        # 静默丢掉"不是给我的"消息,正是"我发了消息它不回"最像的样子。
        print(f'[coo] 这条不是给我的(chat_type={msg.get("chat_type")} at_me={at_me}),不处理', flush=True)
        return
    for m in mentions:
        if (m.get('id') or {}).get('open_id') == bot.get('open_id'):
            text = text.replace(m.get('key', ''), ' ')
        else:
            text = text.replace(m.get('key', ''), f"@{m.get('name', '')} ")
    text = re.sub(r'\s+', ' ', text).strip()
    # 走到这里说明这条**确实**是给我的。正文长度是判断"读没读懂"的第一个数 ——
    # 只有附件时它是 0,后面那句"没有正文,不回复"才有上下文。
    print(f'[coo] 开始处理消息 chat_type={msg.get("chat_type")} event={eid[:16]} 正文{len(text)}字', flush=True)
    sender_oid = ((ev.get('sender') or {}).get('sender_id') or {}).get('open_id')
    sender = feishu.name_of(sender_oid, chat_id) if sender_oid else ''
    # 私聊会话映射。feishu_msg 没有 chat_type 列、飞书发私聊的接口也不回 chat_id,
    # 所以"这是他跟我的私聊"这个身份**只在这一瞬存在**(上面那个 is_p2p)。
    # 不在这儿记下来,回执就没法把他的私聊回复从群发言里分出来。
    # 必须放在 sender_oid 取到之后;失败不影响消息处理。
    if is_p2p and sender_oid:
        store.remember_p2p(sender_oid, chat_id, sender)
    # 入口只决定身份**怎么解析**:飞书这边靠 open_id 反查邮箱。查不到就降级成
    # "只读事实"的匿名身份,而不是放行(见 identity.resolve_feishu_actor)。
    actor = identity.resolve_feishu_actor(sender_oid, chat_id, roles_of=_roles_of)
    actor = identity.Actor(email=actor.email, name=actor.name or sender, roles=actor.roles,
                           surface='feishu', trace=f'feishu:{eid[:16]}')
    # 先入台账再判空:带附件的 @ 消息(8D 报告这种)没有 text,但文件名必须记下来。
    # 放在这里而不是等 6h 那轮,是为了下一句说"这份报告"时当场能对上。
    try:
        store.upsert_msgs([ingest.row_from_event(ev, None, {sender_oid: sender} if sender_oid else {})])
    except Exception as e:
        print(f'[coo] 消息入台账失败(不影响回复): {e}', flush=True)
    if not text:
        print('[coo] 这条消息没有正文(可能只带了附件),已入台账,不回复', flush=True)
        return
    # 指令式操作(完成/采纳/作废 T-编号、任务、帮助)只有 ERP 认识 —— 飞书事件订阅一个应用
    # 只能填一个请求地址,指向 coo 之后 ERP 就收不到事件了。所以先问它一句:认领了就照它的回复走,
    # 否则同一句话会被两边各回一条,派活那类还会被各建一个任务。
    # 问不通(没配 COO_KEY、超时)就当没认领,退回 LLM —— 不能把群里那条消息吞掉。
    if os.getenv('COO_CMD_DELEGATE', '1') != '0':
        try:
            cmd = erp.command(text, sender)
        except Exception as e:
            print(f'[coo] 指令委派异常,退回对话: {e}', flush=True)
            cmd = None
        if cmd and cmd.get('handled') and cmd.get('reply'):
            store.log_event(eid, chat_id, sender, text, cmd.get('action') or 'command', cmd['reply'])
            if mid:
                try:
                    feishu.reply_text(mid, cmd['reply'])
                except Exception as e:
                    print(f'[coo] 回指令结果失败: {e}', flush=True)
            return
    try:
        reply = agent.chat(text, actor, surface='feishu', chat_id=chat_id, allow_send=False)
        action = 'chat'
    except Exception as e:
        traceback.print_exc()
        reply, action = f'我这边出错了：{str(e)[:120]}', 'error'
    store.log_event(eid, chat_id, sender, text, action, reply)
    if reply and mid:
        try:
            feishu.reply_text(mid, reply)
            # 成功也要留一行。只记失败的话,"回没回"和"压根没走到这里"分不出来。
            print(f'[coo] 已回复 {eid[:16]}({action},{len(reply)}字)', flush=True)
        except Exception as e:
            print(f'[coo] 回复失败: {e}', flush=True)
    elif not mid:
        print(f'[coo] 没有 message_id,回不了 {eid[:16]}', flush=True)


@app.route('/feishu/event', methods=['POST'])
def feishu_event():
    """飞书事件回调。**这里每一条分支都必须留一行日志。**

    coo 的 gunicorn 没开访问日志,于是"飞书到底有没有把事件发过来"在线上
    完全看不见 —— 「一条事件都没收到」和「收到了、被我们 403 掉了」长得一模一样。
    排查「给机器人发私聊它不回」卡死的正是这里:只能看见结果,看不见过程。
    """
    body = request.get_json(silent=True) or {}
    if not body:
        print('[coo] /feishu/event 收到空 body(不是 JSON?)', flush=True)
        return jsonify({'code': 0})
    try:
        if body.get('encrypt'):
            body = _decrypt(body['encrypt'])
    except Exception as e:
        print(f'[coo] /feishu/event 解密失败: {e}', flush=True)
        return jsonify({'code': 1, 'msg': str(e)}), 400
    if body.get('type') == 'url_verification':
        print('[coo] /feishu/event 收到 url_verification,已回 challenge', flush=True)
        return jsonify({'challenge': body.get('challenge')})
    hdr = body.get('header') or {}
    # 这个路由在 OPEN_ROUTES 里(飞书不会带 X-COO-Key),所以**校验 token 是它唯一的门**。
    # 以前写的是 `if vtok and ...` —— 没配就等于完全不校验。而 open_id 是公开的
    # (/api/erp/roles/directory),于是谁都能伪造一条"某总发来的消息"冒充本人,
    # 连 admin 都能扮。所以改成不配就拒:宁可吵着让你去配,也不要静默地人人可冒充。
    vtok = (os.getenv('FEISHU_VERIFICATION_TOKEN') or '').strip()
    if not vtok:
        print('[coo] 拒收飞书事件:未配置 FEISHU_VERIFICATION_TOKEN(这个路由没有别的门)', flush=True)
        return jsonify({'code': 1, 'msg': 'server not configured: FEISHU_VERIFICATION_TOKEN'}), 503
    if hdr.get('token') != vtok:
        # **不打印收到的 token 值** —— 它是凭据。只报"对不上"和两边的长度:
        # 长度不同 = 配错了另一个 token,长度相同 = 别的原因。这一个数就能分岔。
        got = str(hdr.get('token') or '')
        print(f"[coo] 拒收飞书事件:token 不匹配 event_type={hdr.get('event_type')} "
              f"(收到长度={len(got)}, 配置长度={len(vtok)})", flush=True)
        return jsonify({'code': 1, 'msg': 'bad token'}), 403
    if hdr.get('event_type') != 'im.message.receive_v1':
        print(f"[coo] 飞书事件收到了,但类型不关心:{hdr.get('event_type')}", flush=True)
        return jsonify({'code': 0})
    eid = hdr.get('event_id') or ''
    now = time.time()
    for k in [k for k, v in _seen_events.items() if now - v > 3600]:
        _seen_events.pop(k, None)
    if eid in _seen_events:
        print(f'[coo] 飞书把同一条事件又投了一次,跳过 {eid[:16]}', flush=True)
        return jsonify({'code': 0})
    _seen_events[eid] = now
    print(f'[coo] 收到飞书消息事件 {eid[:16]}', flush=True)
    # 飞书要求 3 秒内应答,模型对话要更久 → 后台处理
    threading.Thread(target=_handle_message, args=(eid, body.get('event') or {}), daemon=True).start()
    return jsonify({'code': 0})


start_scheduler()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', '8090')))
