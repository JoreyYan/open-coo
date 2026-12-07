# -*- coding: utf-8 -*-
"""事项台账 —— 一条**长期挂着**的账,不是每天一份派工单。

派工每天从 ERP 事实重新算一遍,算完就散。于是系统里**没有**"我 10-14 跟采购要过 IQC
报告、他 09:12 说下午给、到现在没有"这个东西 —— 而"盯事情、盯进度"要盯的正是它。
日期是这条账上的一条时间戳,不是它的身份;今天早上发的那条消息不是新派工,是**同一个
事项上的第二条出站记录**。

它和现有的东西是什么关系(免得后人以为这是又一份真相):

  * **不复制业务数据。** ERP 里有号的(T-… / QI-… / PO-…)只存"交代给谁、催过几次、
    什么时候关的",事实仍然只有 ERP 一个来源。
  * **不复制出站轨迹。** 我发给谁什么,`coo_dm_log` 已经在记了;这里靠 `ref` 去 join 它。
    一份东西只有一个写入口 —— 这是这套代码里为数不多还站得住的纪律。
  * **这里独有的**,是 ERP 里根本没有的那部分:催促节奏、闭环记录、挂了多久。

三条硬约束,每一条都是踩出来的形状、不是理论:

  1. **闭环尽量机械判。** ERP 能判的(号还在不在未关闭列表里)走 ERP;只能靠人话判的
     一律留给人,**绝不自动关** —— 读回复的模型会漏会误判,误判一次就是把该盯的事静默
     关掉,那比不盯更糟(而且没人会发现)。
  2. **不能每次扫都发。** 催的频率是事项上的状态,不是"每天一遍"。同一件事连着催 30 天,
     人会把这个机器人整个屏蔽掉 —— 而**屏蔽是不可逆的**:那之后所有事都送不到了。
  3. **取数失败时一个字都不改。** ERP 那条路挂了拿回来的是空集合,而空集合在闭环逻辑里
     正好读作"这些号全关了" —— 一次网络抖动就能把整本台账关干净。所以"这次取数成功了"
     必须由调用方**明确**告诉这里(reconcile 的 `verified`),不许默认。
"""
import os
import re
from datetime import datetime, timedelta, timezone

import store

_CN = timezone(timedelta(hours=8))
TABLE = 'coo_open_item'
_OPEN_STATES = ('open', 'promised', 'waiting')
# 催过 n 次之后,隔多少天才能再催一次(下标就是 n)。**指数退避是刻意的**,见文件头第 2 条。
_BACKOFF_DAYS = (1, 2, 4, 7, 14)
_ESCALATE_AFTER = int(os.getenv('COO_ITEM_ESCALATE_AFTER', '3'))
_STALE_DAYS = int(os.getenv('COO_ITEM_STALE_DAYS', '14'))
_HISTORY_MAX = 50
_PAGE = 1000          # 一次最多读多少行。到顶会打日志 —— 静默少读是这套代码里最贵的 bug
_WS = re.compile(r'\s+')
# 机械闭环留下的 close_reason 前缀。**只有这种**才能被 reconcile 自动重新打开:
# 人明确说"不做了"(dropped)是人的判断,不能被一次 ERP 取数翻掉。
_MECH = 'ERP 里已不在未关闭列表'


def enabled():
    return os.getenv('COO_ITEMS', '1') != '0'


def _soft(fn, default):
    """台账不可用时按空处理,不抛 —— 和 store._soft 一个路子。
    (表还没建时每次都会走到这里,日志里那行就是提醒。)"""
    try:
        return fn()
    except Exception as e:
        print(f'[items] 台账不可用({e}),按空处理', flush=True)
        return default


def _now():
    return datetime.now(_CN)


def _iso(dt=None):
    return (dt or _now()).isoformat()


def _dt(ts):
    """库里读出来的 timestamptz → aware datetime。认不出返回 None(调用方按"没有"处理)。"""
    s = str(ts or '').strip()
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _ev(kind, at, **meta):
    e = {'at': str(at), 'kind': kind}
    if meta:
        e['m'] = {k: str(v) for k, v in meta.items()}
    return e


def _hist(row, ev):
    h = list(row.get('history') or [])
    h.append(ev)
    return h[-_HISTORY_MAX:]


# ---------------- 身份 ----------------

def owner_of(em):
    """台账上的"谁"。就是 `remind.build()` 里 people 的键 —— 有企业邮箱的按邮箱、
    没有的按姓名(见 remind.slot 的两条路)。**两者不能混**:同一个人的邮箱和姓名
    是两个格子,合成一个会让"催过几次"算到别人头上。"""
    return str(em or '').strip().lower() or '?'


def what_of(item):
    """一件事的稳定身份。**优先用 ERP 里的号** —— 那是唯一不会因为文案改一个字就漂移的
    东西。没有号的(部分规则项)退到 key,再退到文案;那种事项天生认不稳,所以
    reconcile 不敢碰它(ref 为空一律跳过,见文件头第 1 条)。"""
    no = str(item.get('no') or '').strip()
    if no:
        return no
    k = str(item.get('key') or '').strip()
    if k and not k.endswith(':'):
        return k
    return _WS.sub('', str(item.get('text') or ''))[:60]


def key_of(owner, item):
    """(谁 + 什么事)。"""
    return f'{owner_of(owner)}|{what_of(item)}'


def seen_in(text, item):
    """这条内容在他**真收到的那段正文**里出现过没有。

    和 `store.log_dm` 用正则从最终文本里抠 task_nos 是同一条纪律:render_person 会截断
    (`_section` 的 _LIMIT、末尾的 _MAX_CHARS),被截掉的条目他根本没看见 ——
    拿它去算"提过 3 次",退避就会提前,下一步是把他烦到屏蔽机器人。

    有 `no` 就按 `no` 找(号是唯一的);没有号的只能按文案找,找不到就算没看见 ——
    **宁可少算不可多算**:多算的代价是"该催的没催",少算的代价只是多提一次。
    """
    t = str(text or '')
    if not t:
        return False
    no = str(item.get('no') or '').strip()
    if no:
        return no in t
    head = _WS.sub('', str(item.get('text') or ''))[:20]
    return len(head) >= 8 and head[:12] in _WS.sub('', t)


def is_open(row):
    return str((row or {}).get('state') or 'open') in _OPEN_STATES


# ---------------- 读 ----------------

def _read(limit=_PAGE):
    """读整本台账,**读不到就抛**(给 sync 用 —— 它必须知道"读不到",见那里)。"""
    rows = store.select(TABLE, {
        'select': '*', 'order': 'updated_at.desc', 'limit': str(limit)}) or []
    if len(rows) >= limit:
        # 到顶了就得说一声:静默地只看见一页,reconcile 会把看不见的那半永远判成"没关"。
        print(f'[items] 台账读到 {limit} 行上限,这一页之外的事项看不见 —— 该归档了', flush=True)
    return rows


def all_items(limit=_PAGE):
    """读整本台账,读不到按空处理。**给"读"的人用**;要写的人用 _read()。"""
    return _soft(lambda: _read(limit), [])


def open_for(owner, rows=None):
    """这个人名下还开着的事项。"""
    o = owner_of(owner)
    return [r for r in (all_items() if rows is None else rows)
            if is_open(r) and str(r.get('owner_key') or '') == o]


def age_days(row, now=None):
    """开了多久。`ref` 为空、又不是从 opened_at 起的行返回 0 —— 不编。"""
    d = _dt(row.get('opened_at'))
    return max(0, ((now or _now()) - d).days) if d else 0


# ---------------- 写 ----------------

def _patch(key, values):
    """改一行。失败只打日志 —— 台账是"记一笔",绝不能反过来打断派工。"""
    try:
        return store._patch(TABLE, {'item_key': f'eq.{key}'}, values)
    except Exception as e:
        print(f'[items] 台账更新失败 {key}: {e}', flush=True)
        return None


def sync(people, date_s):
    """把今天算出来的事实 ensure 进台账。返回 {item_key: 行}(含本次新建的)。

    `people` 就是 `remind.build()` 那份 {键: {email, name, items:[…]}}。

    **只增不关。** 今天没出现的事项留在台账里 —— 它可能只是今天没被这条规则命中,而
    "今天没出现"完全不足以判定它闭环了(见文件头第 1 条)。闭环只有 reconcile 那条
    机械路径能判。
    """
    if not enabled():
        return {}
    # **这里用会抛的 _read(),不是 all_items()。** 全公司一上午能算出几十条事项;表还没建
    # (或库不可用)时,`all_items()` 按空处理 → 下面每一条都去 insert,一趟就是几十次注定
    # 失败的请求,日志刷满,真正的错反而看不见。读都读不到就一个字都别写。
    try:
        rows = {r.get('item_key'): r for r in _read()}
    except Exception as e:
        print(f'[items] 台账读不到({e}),这一趟不建也不改', flush=True)
        return {}
    at = _iso()
    made = touched = 0
    for em, p in (people or {}).items():
        owner = owner_of(em)
        for it in p.get('items') or []:
            k = key_of(owner, it)
            cur = rows.get(k)
            # title 存的是**最近一次给他看的说法**:逾期天数在里面,所以它每天都会变,
            # 变了就刷新 —— 台账上留着两周前的"已逾期 4 天"只会误导读的人。
            want = {'source': str(it.get('kind') or 'task'),
                    'ref': str(it.get('no') or '').strip() or None,
                    'title': str(it.get('text') or '').strip(),
                    'owner_key': owner,
                    'owner_email': (p.get('email') or '').strip().lower() or None,
                    'owner_name': p.get('name') or (em if not p.get('email') else None)}
            if cur is None:
                try:
                    row = store.insert(TABLE, dict(want, item_key=k, state='open',
                                                   opened_at=at, updated_at=at,
                                                   history=[_ev('open', date_s)]))
                except Exception as e:
                    print(f'[items] 建事项失败 {k}: {e}', flush=True)
                    continue
                if row:
                    rows[k] = row
                    made += 1
                continue
            diff = {f: v for f, v in want.items() if cur.get(f) != v}
            if diff:
                got = _patch(k, dict(diff, updated_at=at))
                if got:
                    rows[k] = got
                    touched += 1
    if made or touched:
        print(f'[items] 台账 新增 {made} / 刷新 {touched} / 在册 {len(rows)}', flush=True)
    return rows


def next_nudge_at(row, at):
    """下一次最早什么时候可以再提 —— **防骚扰的唯一闸门**,别在别处再算一套。

    对方给了时间的(promised + due_at)按他给的点 + 2 小时:他自己说的点都过了还没下文,
    这时候开口才站得住。其余按**已经提过几次**指数退避(见文件头第 2 条)。

    `nudge_count` 在这里一律读作"**已经**提过几次":提过 1 次 → 隔 1 天,2 次 → 2 天……
    没提过 → 现在就可以提。两种读法都能让代码跑起来,所以更要写死一种 ——
    差一个下标就是"第 1 次提完等 2 天",而没人会看出哪里不对。
    """
    if str(row.get('state') or '') == 'promised':
        d = _dt(row.get('due_at'))
        if d and d + timedelta(hours=2) > at:
            return d + timedelta(hours=2)
    n = int(row.get('nudge_count') or 0)
    if n <= 0:
        return at
    return at + timedelta(days=_BACKOFF_DAYS[min(n - 1, len(_BACKOFF_DAYS) - 1)])


def reminder_after(row):
    """Earliest repeat contact, respecting both the stored cooldown and a dated commitment."""
    after = _dt(row.get('next_nudge_at'))
    due = _dt(row.get('due_at'))
    if due and row.get('state') in ('promised', 'waiting'):
        milestone = due + timedelta(hours=2)
        return max(after, milestone) if after else milestone
    return after


def keys_seen(em, p, text):
    """这次发出去的正文里,**他真的看到了**哪些事项 → 它们的 item_key。

    单独一个函数是因为"看到了什么"只有一个判据(见 seen_in),而调用它的有两处:
    派工(_deliver)和补催(nudge_missed)。两处各写一遍迟早走岔。
    """
    return [key_of(em, it) for it in (p.get('items') or []) if seen_in(text, it)]


def mark_nudged(rows, keys, at=None):
    """把"这一轮我跟他提过"记到事项上。`keys` **只放他真看到的那些**(见 seen_in)。

    `rows` 是 sync() 那份 {item_key: 行} 的**可变**字典 —— 就地更新,免得同一次派工里
    后面再有人读它时拿到的是旧数。返回记了几条。
    """
    if not enabled() or not keys:
        return 0
    at = at or _now()
    n = 0
    for k in keys:
        cur = rows.get(k)
        if not cur or not is_open(cur):
            continue
        cnt = int(cur.get('nudge_count') or 0) + 1
        got = _patch(k, {'nudge_count': cnt, 'last_nudge_at': _iso(at),
                         'next_nudge_at': _iso(next_nudge_at(dict(cur, nudge_count=cnt), at)),
                         'updated_at': _iso(at)})
        if got:
            rows[k] = got
            n += 1
    return n


def reconcile(open_refs, verified):
    """机械闭环:号还在不在 ERP 的"未关闭"里。返回 {closed, reopened, skipped}。

    **`verified=False` 时一个字都不改。** 见文件头第 3 条:一次网络抖动就能把整本台账
    关干净,而且没有人会发现(台账静默变空,回执也就没内容可报)。

    判据只有一条,措辞也不加工:**不在未关闭列表里 ≠ 他做了** —— 可能作废、可能被别的
    流程关掉。close_reason 照抄这个事实,让读的人自己判断(左栏那条纪律同理)。
    """
    if not enabled():
        return {'closed': 0, 'reopened': 0, 'skipped': True}
    if not verified:
        print('[items] 这次 ERP 取数不完整,闭环判定整体跳过(一个字都没改)', flush=True)
        return {'closed': 0, 'reopened': 0, 'skipped': True}
    refs = {str(r).strip() for r in (open_refs or []) if str(r or '').strip()}
    at, now = _iso(), _now()
    closed = reopened = 0
    for row in all_items():
        ref = str(row.get('ref') or '').strip()
        if not ref:
            continue          # 没有号的认不稳,闭环只能靠人确认(见文件头第 1 条)
        k = row.get('item_key')
        if ref in refs:
            # 只有**我们机械关掉的**才自动重开。人明确说"不做了"是人的判断,
            # 不能被一次 ERP 取数翻掉 —— 那等于让机器推翻人。
            if not is_open(row) and str(row.get('close_reason') or '').startswith(_MECH):
                _patch(k, {'state': 'open', 'closed_at': None, 'close_reason': None,
                           'next_nudge_at': _iso(now), 'updated_at': at,
                           'history': _hist(row, _ev('reopen', at, ref=ref))})
                reopened += 1
        elif is_open(row):
            _patch(k, {'state': 'closed', 'closed_at': at, 'next_nudge_at': None,
                       'close_reason': f'{_MECH}({ref})', 'updated_at': at,
                       'history': _hist(row, _ev('close', at, ref=ref))})
            closed += 1
    if closed or reopened:
        print(f'[items] 闭环 {closed} / 重开 {reopened}', flush=True)
    return {'closed': closed, 'reopened': reopened, 'skipped': False}


def refs_from_facts(facts, issues=None):
    """从 `erp.daily_facts()` 那份事实里取出"此刻在 ERP 里还开着的号"。

    **必须把 stored / proposed / 规则项 / 议题四路都算进来。** 只取其中一路的话,
    另外几路会被判成"已关闭" —— 比如 AI 建议(proposed,号也是 T-…)本来就没进
    `tasks` 那份(建议还没转正),漏了它就是每天把建议误关一遍。

    `issues` 是 `erp.quality_issues()` 的结果,由调用方一起传:它不在 facts 里
    (build 是自己去拉的),少这一路 → 所有品质议题每天被误关。
    """
    refs = set()

    def add(*vals):
        for v in vals:
            s = str(v or '').strip()
            if s:
                refs.add(s)

    f = facts or {}
    for t in f.get('stored') or []:
        add(t.get('task_no'))
    for t in f.get('proposed') or []:
        add(t.get('task_no') or t.get('no'))
    for items in (f.get('tasks') or {}).values():
        for it in items or []:
            add(it.get('no'), it.get('ref'))
    for i in issues or []:
        add(i.get('issue_no'))
    return refs


# ---------------- 扫 ----------------

def scan(now=None):
    """每日一扫:算"现在该动谁"。**只算,不发。**

    返回 `{open, due, escalate, stale, closed_recent}`;`due` / `escalate` / `stale`
    里是整行,调用方自己决定怎么用(回执里报、页面上看、或者催)。

    `due` 要求 `nudge_count >= 1`:从没发出去过的(收件人认不出来的那种)没有"催"可言 ——
    该做的是去后台把人加上,不是对着一片空气再喊一次。

    `stale` 量的是**开了多久**,不是"多久没提过" —— 那两件事问的不是同一个问题:
    一件被催得很勤、却已经挂了 40 天的事,仍然是"挂了 40 天"(催不动由 escalate 说)。
    从 opened_at 起算还有个好处:台账刚上线时每条都是当天开的,不会一上来就满屏陈旧。
    """
    now = now or _now()
    rows = all_items()
    living = [r for r in rows if is_open(r)]
    opened_of = lambda r: _dt(r.get('opened_at')) or now
    due, escalate, stale = [], [], []
    for r in living:
        cnt = int(r.get('nudge_count') or 0)
        reports = [e for e in (r.get('history') or []) if e.get('kind') == 'progress']
        last_report = _dt(reports[-1].get('at')) if reports else None
        # Reminder counts accumulated before a report cannot establish a lack of response.
        awaiting = r.get('state') == 'waiting' or bool(last_report and
                    last_report >= (_dt(r.get('last_nudge_at')) or last_report))
        since_report = cnt - int(reports[-1].get('nudge_count') or 0) if reports else cnt
        if since_report >= _ESCALATE_AFTER and not awaiting:
            escalate.append(r)
        elif cnt:
            base = _dt(r.get('next_nudge_at')) or next_nudge_at(r, _dt(r.get('last_nudge_at')) or now)
            if base <= now:
                due.append(r)
        if (now - opened_of(r)).days >= _STALE_DAYS:
            stale.append(r)
    due.sort(key=lambda r: _dt(r.get('last_nudge_at')) or opened_of(r))
    escalate.sort(key=lambda r: opened_of(r))
    stale.sort(key=opened_of)
    recent = [r for r in rows
              if not is_open(r) and (_dt(r.get('closed_at')) or now) >= now - timedelta(hours=24)]
    return {'open': len(living), 'due': due, 'escalate': escalate, 'stale': stale,
            'closed_recent': len(recent)}


def summarize(now=None):
    """给回执用的一句话摘要(它已经很长了,这里只给数和最该看的那几条)。"""
    s = scan(now=now)
    return {'open': s['open'], 'due': len(s['due']), 'escalate': len(s['escalate']),
            'stale': len(s['stale']), 'closed_recent': s['closed_recent'],
            # 挂最久的几条,回执里点名 —— 只报个总数等于没说
            'oldest': [{'owner': r.get('owner_name') or r.get('owner_email') or '',
                        'ref': r.get('ref') or '', 'title': str(r.get('title') or '')[:60],
                        'days': age_days(r, now), 'nudge_count': int(r.get('nudge_count') or 0)}
                       for r in s['stale'][:3]]}
