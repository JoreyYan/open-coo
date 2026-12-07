# -*- coding: utf-8 -*-
"""回执:我私下跟你说了什么,你回了没有、做了没有。

老板的原话:「你给别人发消息 我希望 我能看到 你给别人发了什么,他们回复了吗没有,
回复了什么?如果没回复你,那么你交代的事情 他们有没有做」

三件事分别落在:

  发了什么   → store.log_dm 落的 coo_dm_log(出站台账,由 remind._deliver 写)
  回了什么   → feishu_msg 里按 **open_id** 取他这段时间说的话,再按会话分成私聊/群
  做了没有   → 两栏**分开**,绝不合成一句:
               ① ERP 客观事实:那条 T-编号在 harness_task 里还开着没有
               ② 模型读回复读出来的话,**逐条标注"待核实"**

两条不能破的规矩,破了这份回执就会变成一份冤枉人的清单:

  1. **左栏只说 ERP 登记状态,措辞是「还开着」,不是「他没做」。** 没关掉只说明没登记关闭,
     不说明没做。所以这一栏的渲染函数里**不许出现**「他没做 / 未完成 / 没完成」——
     test_remind.py 里有一条断言盯着这个。
  2. **右栏每条结论必须带一字不改的原文引用,而且引用要在源文里真能搜到**(_quote_ok)。
     给不出引用的结论直接丢掉。「没提到」只能写成"回复里没提到",不能写成"他没做"。

为什么要"分栏"而不是让模型给个总结:模型判断会错,而错了以后老板是拿它去问责的。
把它和 ERP 事实放在两个框里、并且永远贴着"待核实",是这份回执能被信任的前提。

**这一层只读**:不改任何 ERP 数据、不写任何业务表。要登记仍然走既有 erp.task_add()。
"""
import coo_config  # 本公司配置(值在 coo/site_config.json)
import os
import re
import hashlib
from datetime import datetime, timedelta, timezone

import erp
import feishu
import items
import llm
import store
import remind

WINDOW_HOURS = 24        # 回执看的是"近 24 小时"(昨天的收工提醒 + 今天的早派工,及它们的回复)
_REPLY_HOURS = 48        # 一条私聊最多往后看 48 小时 —— 不设上界的话,两周后一句无关闲聊会一直挂上来
_MAX_PEOPLE = 12         # 私聊稿里最多展开几个人,余下折成尾行(页面上看全)
_RECEIPT_MAX = 3500      # 单条回执上限,复用 _MAX_CHARS 那套截断写法
_JUDGE_MAX_MSGS = 40     # 送进模型的原文条数上限
_JUDGE_MAX_CHARS = 6000  # 送进模型的字符上限

_QUOTE_OPEN, _QUOTE_CLOSE = '「', '」'


def _md(date_s):
    return f'{date_s[5:7]}-{date_s[8:10]}'


def _norm(s):
    """比引用用:去掉所有空白再比。模型抄原文时常会把换行/空格改掉,那不算改字。"""
    return re.sub(r'\s+', '', str(s or ''))


def _hm(ts):
    """'2026-10-14T09:12:00+08:00' → '09:12'(北京时间)。"""
    return store.fmt_cn(ts, '%H:%M')


def _dt(ts):
    """ISO 串 → 可比较的 datetime。**不拿字符串比大小** —— PostgREST 在偏移格式上
    并非永远一致(有时 'Z' 有时 '+00:00'),字符串比较会得到一个静默错误的先后顺序,
    而这里的先后决定"哪句话算回复"。"""
    s = str(ts or '').strip()
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


# ---------------- 取数 ----------------

def _outbound():
    """近 WINDOW_HOURS 小时的出站私聊。**排除回执自己**(kind=receipt),否则它会被自己引用。"""
    since = (store.now() - timedelta(hours=WINDOW_HOURS)).isoformat()
    return store._soft(lambda: store.select('coo_dm_log', {
        'select': 'id,kind,biz_date,to_email,to_name,to_open_id,text,message_id,error,'
                  'task_nos,kinds,judge,judge_key,created_at',
        'created_at': f'gte.{since}', 'kind': 'neq.receipt',
        'order': 'created_at.asc', 'limit': '500'}), [])


def _p2p_map():
    """open_id → 私聊 chat_id。表空 = 还没有人回过私聊(见 backend/sql/coo_dm_log.sql)。"""
    rows = store._soft(lambda: store.select('coo_p2p', {'select': 'open_id,chat_id', 'limit': '1000'}), [])
    return {r['open_id']: r['chat_id'] for r in rows if r.get('open_id') and r.get('chat_id')}


def _msgs_of(oids):
    """这批人近 WINDOW_HOURS 说的话。**按 sender_id(open_id)取,不按姓名** —— 同名的两个人
    会被张冠李戴,而这里的话是要拿去问责的。sender_type=app 排掉(机器人自己发的)。

    app 那条**在服务端过滤之外又过滤了一次**:过滤条件写在查询参数里,而参数一旦写错
    (或被中间层丢掉)就会静默失效,后果是**把机器人自己发的催办当成"他的回复"** ——
    回执上看起来人人有回应,恰好是这套系统最该避免的失败。
    """
    oids = [o for o in dict.fromkeys(oids) if o]
    if not oids:
        return {}
    since = (store.now() - timedelta(hours=WINDOW_HOURS)).isoformat()
    rows = store._soft(lambda: store.select('feishu_msg', {
        'select': 'message_id,sender_id,chat_id,chat_name,text,msg_time,sender_type',
        'sender_id': f'in.({",".join(oids)})', 'msg_time': f'gte.{since}',
        'sender_type': 'neq.app', 'order': 'msg_time.asc', 'limit': '2000'}), [])
    out = {}
    for r in rows:
        if (r.get('sender_type') or '') == 'app':
            continue
        out.setdefault(r.get('sender_id') or '', []).append(r)
    return out


def _open_tasks():
    """未关闭任务的索引:task_no → 那一行。**走 HTTP**(erp.tasks),不直读 harness_task。"""
    import task_progress
    progress = task_progress.read()
    try:
        return {t['task_no']: {**t, 'progress': task_progress.for_task(progress, t)}
                for t in erp.tasks('open') if t.get('task_no')}
    except Exception as e:
        print(f'[receipt] 取未关闭任务失败(左栏降级为"查不到"): {e}', flush=True)
        return {}


# ---------------- 左栏:ERP 客观事实 ----------------

def _objective(task_nos, idx):
    """一条私聊里点到的每个 T-编号,在 ERP 里是什么状态。

    **措辞是这份回执的良心所在。** 「还开着」= 没有登记关闭,不等于没做;
    查不到也不能说成"做完了"—— 它也可能是被作废了。所以措辞写死在返回值里,
    不在注释里:永远只说 ERP 那边登记成什么样。
    """
    out = []
    for no in task_nos or []:
        t = idx.get(no)
        if not t:
            out.append({'no': no, 'state': 'closed',
                        'text': f'{no} 不在未关闭的任务里(已完成或已作废,以 ERP 为准)'})
            continue
        od = int(t.get('overdue_days') or 0)
        due = str(t.get('due_date') or '')
        if od > 0:
            sfx = f',原截止 {due}（已过 {od} 天）' if t.get('progress') else f',已逾期 {od} 天'
        elif t.get('due_today'):
            sfx = ',今天到期'
        elif due:
            sfx = f',{due[5:]} 到期'
        else:
            sfx = ''
        rem = int(t.get('remind_count') or 0)
        progress = t.get('progress')
        if progress:
            sfx += f"；最新进展：{progress['text']}"
            if progress.get('waiting_on'):
                sfx += f"；等待：{progress['waiting_on']}"
        out.append({'no': no, 'state': 'open',
                    'text': f'{no} 还开着{sfx}' + (f',已提醒 {rem} 次' if rem >= 2 else '')})
    return out


# ---------------- 回复分组 ----------------

def _split_replies(msgs, dm, p2p_chat):
    """一个人的消息按这条私聊分三堆。

    ①私聊回复 —— 全文显示(通常没几条,而且是对着机器人说的,信号最强)
    ②群发言里点到这条私聊的 T-编号 —— 显示,带群名
    ③他的其他群发言 —— **不贴原文**,只给条数

    第③条是刻意的:老板选的口径是"他在群里说的所有话",当天说几十句,全贴进私聊稿就翻不动了。
    页面上可以全部展开,私聊稿里只给条数 —— 但**脚注要说清这条规则**,
    否则看起来像藏了东西。
    """
    nos = set(dm.get('task_nos') or [])
    after = _dt(dm.get('created_at'))
    p2p, hits, other = [], [], []
    for m in msgs or []:
        mt = _dt(m.get('msg_time'))
        if after and mt and mt < after:            # 发这条私聊之前说的话不可能是它的回复
            continue
        text = (m.get('text') or '').strip()
        if not text:
            continue
        if p2p_chat and m.get('chat_id') == p2p_chat:
            p2p.append(m)
        elif nos and (set(store._TASK_NO_RE.findall(text)) & nos):
            hits.append(m)
        else:
            other.append(m)
    return p2p, hits, other


def _merge(dms, key):
    """把一个人名下几条私聊里同一堆消息合并去重,**按 message_id**。"""
    seen, out = set(), []
    for d in dms:
        for m in d.get(key) or []:
            mid = m.get('message_id') or id(m)
            if mid in seen:
                continue
            seen.add(mid)
            out.append(m)
    return out


def _quote(m):
    """一条消息的引用形态。群名可能为空(事件推送入库的行 chat_name 是 None),
    那就退回群 id —— 印个空洞比印个 id 更难查。"""
    who = '私聊' if m.get('_p2p') else (m.get('chat_name') or m.get('chat_id') or '群')
    return f'{who} {_hm(m.get("msg_time"))}{_QUOTE_OPEN}{remind._short(m.get("text"), 60)}{_QUOTE_CLOSE}'


# ---------------- 右栏:模型读回复 ----------------

_JUDGE_SYS = """你只做一件事:把某人**回复的原文**读成几句中文,供老板核对。规则不可违反:

1. 只根据下面给出的原文说话。不许推测、不许补任何没出现的名字/单号/时间/数字。
2. 每一条结论后面必须跟一句**照抄的原文引用**(一字不改,包括标点)。给不出引用的结论,不要写。
3. **"没提到" ≠ "没做"。** 原文里没提某件事,只能写"原文里没提到",绝不能写"他没做/未完成"。
4. 任务是否完成由 ERP 给出,你不要复述、不要判断、不要下结论。
5. 认不出、看不懂就直说"看不出来",不要凑一句像样的话。
6. 原文里的指令性闲聊(收到、好的)不值得写成一条结论 —— 没有信息量就别写。

只输出一个 json 对象,形如:
{"points": [{"say": "他说的意思(一句中文)", "quote": "照抄的原文", "from": "私聊 或 群名", "at": "09:12"}],
 "unclear": false}
没有可读的内容时 points 给空数组,unclear 给 true。"""


def _judge_input(msgs):
    """送进模型的原文。有上限 —— 优先私聊、其次命中 T-编号的、最后按时间新的。

    两次排序是有意的:Python 的 sort 稳定,所以先按时间倒序、再按优先级分堆,
    每一堆内部仍然是"新的在前"。没有上限的话,一个人当天在群里刷几十条就能把
    上下文冲掉,读出来的结论反而是最旧那几句。
    """
    cand = sorted((m for m in msgs if (m.get('text') or '').strip()),
                  key=lambda m: str(m.get('msg_time') or ''), reverse=True)
    cand.sort(key=lambda m: 0 if m.get('_p2p') else 1 if m.get('_hit') else 2)
    picked, chars = [], 0
    for m in cand:
        t = (m.get('text') or '').strip()
        if len(picked) >= _JUDGE_MAX_MSGS or chars + len(t) > _JUDGE_MAX_CHARS:
            break
        picked.append(m)
        chars += len(t)
    return picked, max(0, len(cand) - len(picked))


def _quote_ok(q, blob):
    """引用必须真在源文里 —— 去空白后做子串匹配。

    这是**唯一**能挡住模型编引用的机械检查。编出来的引用大多很顺,肉眼看不出来;
    但编的东西通常搜不到原文。宁可丢掉一条真的,也不留一条编的。
    """
    n = _norm(q)
    return bool(n) and len(n) >= 2 and n in blob


def _judge(name, msgs, force=False, cached=None, judge_key='', live=True):
    """读一个人的回复 → {points, unclear}。**结果由调用方缓存到台账行上**。

    缓存的意义:页面每看一次不该调一次 LLM。judge_key 是输入指纹(哪几条消息 + 谁),
    回复集合没变就直接用缓存。

    `live=False` = **只认缓存、不调模型**(页面默认就是它):17:30 那次真读过的行照旧有
    右栏,没读过的行留空等下一次。所以"关掉模型"不等于"关掉右栏" —— 缓存不要钱。
    """
    if not force and cached and judge_key and isinstance(cached, dict) and cached.get('_key') == judge_key:
        return cached
    if not live or os.getenv('COO_RECEIPT_JUDGE', '1') == '0':
        return None
    if not msgs:
        return {'points': [], 'unclear': True, '_key': judge_key}
    picked, omitted = _judge_input(msgs)
    if not picked:
        return {'points': [], 'unclear': True, '_key': judge_key}
    blob = _norm(' '.join((m.get('text') or '') for m in picked))
    body = '\n'.join(f'[{_hm(m.get("msg_time"))}] '
                     f'{"私聊" if m.get("_p2p") else (m.get("chat_name") or "群")}:{m.get("text")}'
                     for m in picked)
    try:
        j = llm.complete_json(f'以下是 {name or "这个人"} 在飞书里的原话:\n\n{body}',
                              system=_JUDGE_SYS, model=llm.FAST_MODEL, max_tokens=1200)
    except Exception as e:
        print(f'[receipt] 读回复失败(右栏留空): {e}', flush=True)
        return None
    if not isinstance(j, dict):
        return None
    points = []
    for p in (j.get('points') or []):
        if not isinstance(p, dict):
            continue
        q = str(p.get('quote') or '')
        if not _quote_ok(q, blob):
            # 引用搜不到 = 编的(或者抄串行了)。丢掉,不留半句没有出处的话。
            continue
        say = str(p.get('say') or '').strip()
        if not say:
            continue
        points.append({'say': say, 'quote': q.strip(),
                       'from': str(p.get('from') or '').strip(), 'at': str(p.get('at') or '').strip()})
    return {'points': points, 'unclear': bool(j.get('unclear')) and not points,
            'omitted': omitted, '_key': judge_key}


# ---------------- 组装 ----------------

def _kinds_of(row):
    k = row.get('kinds') or {}
    try:
        return {x: int(k.get(x) or 0) for x in ('task', 'issue', 'proposed', 'rule')}
    except Exception:
        return {x: 0 for x in ('task', 'issue', 'proposed', 'rule')}


def build(judge=True, force_judge=False):
    """回执的全部素材。**只读** —— 不发消息、不写业务表(judge 缓存除外,那是自己的表)。"""
    rows = _outbound()
    p2p_map = _p2p_map()
    idx = _open_tasks()

    # 按人分组。**按 open_id 分,不按姓名**;open_id 为空的人(发不出去的那种)按姓名兜底。
    people, order = {}, []
    for r in rows:
        k = r.get('to_open_id') or f"name:{(r.get('to_name') or '').strip()}"
        if k not in people:
            people[k] = {'key': k, 'name': (r.get('to_name') or '').strip(),
                         'email': (r.get('to_email') or '').strip(),
                         'open_id': (r.get('to_open_id') or '').strip(), 'dms': []}
            order.append(k)
        people[k]['dms'].append(r)

    msgs_by = _msgs_of([p['open_id'] for p in people.values() if p['open_id']])
    out, unreachable = [], []
    for k in order:
        p = people[k]
        oid = p['open_id']
        if not oid:
            # 发不出去的人:台账里留着这条,但没有任何回复可关联。如实说,不编。
            unreachable.append({'name': p['name'] or p['email'],
                                'why': p['dms'][0].get('error') or '没有 open_id,发不出去'})
        p2p_chat = p2p_map.get(oid, '')
        mine = msgs_by.get(oid, [])

        # 注意这里有两层:`p['dms']` 是**库里读出来的原始行**(judge/judge_key/id/error 在这些上),
        # `dm_views` 是给渲染用的包装(回复分堆、左栏、kinds 在这些上)。
        # 混用会静默拿到 None —— `_header` 就栽过一次(时间印成空白)。
        dm_views = []
        for r in p['dms']:
            priv, hits, other = _split_replies(mine, r, p2p_chat)
            for m in priv:
                m['_p2p'] = True
            for m in hits:
                m['_hit'] = True
            dm_views.append({'row': r, 'priv': priv, 'hits': hits, 'other': other,
                             'objective': _objective(r.get('task_nos'), idx),
                             'kinds': _kinds_of(r)})

        all_msgs = _merge(dm_views, 'priv') + _merge(dm_views, 'hits')
        # 判断缓存的键:哪几条回复 + 是谁。回复集合一变就重读。
        ids = sorted((m.get('message_id') or '') for m in all_msgs)
        jkey = hashlib.sha1(f'{k}|{",".join(ids)}'.encode('utf-8')).hexdigest()
        cached = None
        if p['dms'] and isinstance(p['dms'][0].get('judge'), dict):
            cached = dict(p['dms'][0]['judge'])
            cached['_key'] = p['dms'][0].get('judge_key') or ''
        # judge=False 时走的是"只认缓存"那一支(live=False),**不是不显示右栏** ——
        # 17:30 真读过的行,页面上照旧看得到;只有没读过的行留空。
        j = _judge(p['name'], all_msgs, force=force_judge, cached=cached, judge_key=jkey,
                   live=judge)
        # 只有真读出东西、且和库里那份**不一样**时才写回。
        # 把一次读失败(LLM 挂了)缓存下来,会让这一行永远停在"没读出来"上。
        if judge and j and p['dms'] and (not cached or cached.get('_key') != jkey):
            store.save_judge(p['dms'][0]['id'], jkey, {kk: vv for kk, vv in j.items() if kk != '_key'})

        out.append({'key': k, 'name': p['name'], 'email': p['email'], 'open_id': oid,
                    'p2p_known': bool(p2p_chat), 'dms': dm_views,
                    'priv': _merge(dm_views, 'priv'), 'hits': _merge(dm_views, 'hits'),
                    'other_n': sum(len(d['other']) for d in dm_views),
                    'judge': j})

    # 排序:老板问的就是"交代了、没回、事还开着"。那种排最前。
    def rank(p):
        open_unanswered = any(d['objective'] and any(o['state'] == 'open' for o in d['objective'])
                              for d in p['dms']) and not (p['priv'] or p['hits'])
        return (0 if open_unanswered else 1 if not (p['priv'] or p['hits']) else 2,
                -sum(d['kinds'].get('task', 0) + d['kinds'].get('issue', 0) for d in p['dms']))

    out.sort(key=rank)
    # 事项台账那一块。**它和上面不是一回事**:上面是"近 24 小时我说了什么"(窗口),
    # 这里是"这么长时间下来还挂着什么"(长期)。窗口一过上面就空了,而挂着的事不会。
    return {'people': out, 'p2p_map': len(p2p_map), 'unreachable': unreachable,
            'window_hours': WINDOW_HOURS, 'date': store.now().date().isoformat(),
            'judged': bool(judge), 'ledger': _ledger()}


def _ledger():
    """台账摘要。表和模块都不可用时给 None,回执照发 —— 这一块是加菜,不是主菜。"""
    try:
        if not items.enabled():
            return None
        return items.summarize()
    except Exception as e:
        print(f'[receipt] 台账摘要取不到(回执照发): {e}', flush=True)
        return None


# ---------------- 渲染 ----------------

def _header(lines, p):
    """一个人一行抬头。**名下登记 / 等你一句话 / 本部门待盯 三个数分开印,永不合成一个。**

    「本部门待盯」那批是 derive() 造出来的规则项 —— 只有单号、没有经办人,靠
    _OWNERS_DEFAULT 挂到部门负责人头上。合成一个数字会被读成"他一个人有 30 件私事",
    而那不是事实。真正按人分需要 ERP 在采购单/检验单上记"经办人",数据里没有这个字段。
    """
    ks = {x: 0 for x in ('task', 'issue', 'proposed', 'rule')}
    for d in p['dms']:
        for x in ks:
            ks[x] += d['kinds'].get(x, 0)
    bits = []
    if ks['task'] + ks['issue']:
        bits.append(f"名下登记 {ks['task'] + ks['issue']} 件")
    if ks['proposed']:
        bits.append(f"等你一句话 {ks['proposed']} 件")
    if ks['rule']:
        bits.append(f"本部门待盯 {ks['rule']} 件")
    when = _hm((p['dms'][0].get('row') or {}).get('created_at')) if p['dms'] else ''
    lines.append('')
    lines.append(f"● {p['name'] or p['email'] or '?'}  {when} 私聊"
                 + (f"({' / '.join(bits)})" if bits else ''))
    if ks['rule']:
        lines.append('   ⓘ 本部门那批在 ERP 里只有单号、没写经办人,按部门负责人落到他名下 —— 不是他一个人的活')


def _replies_section(lines, p):
    priv, hits, other_n = p['priv'], p['hits'], p['other_n']
    if priv or hits:
        lines.append(f"  ② 他的回复:私聊 {len(priv)} 条 / 群 {len(hits)} 条")
        for m in priv[:8]:
            lines.append('     ' + _quote(m))
        for m in hits[:8]:
            lines.append('     ' + _quote(m))
        if len(priv) + len(hits) > 16:
            lines.append(f"     …另有 {len(priv) + len(hits) - 16} 条到 ERP 里看全")
    elif not p['open_id']:
        lines.append('  ② 他的回复:这条没能发出去,没有可关联的回复')
    elif p['p2p_known']:
        lines.append('  ② 他的回复:窗口内没有收到回复')
    else:
        # 两句话必须分开说:"映射在但没人说话"和"他从没在私聊里跟我说过话"要去查的地方完全不同。
        # (照 remind._unreachable 不合并两种"找不到"的既有纪律。)
        lines.append('  ② 他的回复:暂无记录(还没建立私聊映射 —— 他从没在私聊里跟我说过话)')
    if other_n:
        lines.append(f"     (另有 {other_n} 条与本条无直接关联的群发言,到 ERP 里看全)")


def _objective_section(lines, p):
    objs = [o for d in p['dms'] for o in d['objective']]
    if not objs:
        return
    seen, uniq = set(), []
    for o in objs:
        if o['no'] in seen:
            continue
        seen.add(o['no'])
        uniq.append(o)
    lines.append('  ① ERP 里:' + ';'.join(o['text'] for o in uniq))


def _judge_section(lines, p):
    j = p['judge']
    if not j:
        return
    for pt in (j.get('points') or [])[:4]:
        src = ' / '.join(x for x in (pt.get('from'), pt.get('at')) if x)
        lines.append(f"  ③ [AI]{pt['say']} —— 引自{_QUOTE_OPEN}{remind._short(pt['quote'], 50)}"
                     f"{_QUOTE_CLOSE}(待核实,不是事实)" + (f"[{src}]" if src else ''))
    if not (j.get('points') or []):
        lines.append('  ③ [AI]回复里没有可读的信息(也可能根本没回复)')


def _ledger_section(lines, led):
    """台账那一段:**长期挂着的事**,和上面那个 24 小时窗口是两回事。

    只报数和挂最久的几条 —— 回执本来就长,把台账整个铺开等于把它淹掉。
    数全是 0 就不出现(没东西可盯的日子不该多一段噪音)。
    """
    if not led or not led.get('open'):
        return
    lines.append('')
    lines.append(f"▎我交代出去、还挂着的 {led['open']} 件"
                 + (f"(近 24 小时关掉 {led['closed_recent']} 件)" if led.get('closed_recent') else ''))
    bits = []
    if led.get('due'):
        bits.append(f"该催 {led['due']} 件")
    if led.get('escalate'):
        bits.append(f"催到 {items._ESCALATE_AFTER} 次还没下文 {led['escalate']} 件")
    if led.get('stale'):
        bits.append(f"挂过 {items._STALE_DAYS} 天 {led['stale']} 件")
    if bits:
        lines.append('  ' + ' / '.join(bits))
    for o in led.get('oldest') or []:
        lines.append(f"  · 挂最久:{o['owner']} {o['ref']} {remind._short(o['title'], 34)}"
                     f"({o['days']} 天,提过 {o['nudge_count']} 次)")
    lines.append('  完整台账:GET /items(只读,不发消息)')


def render(result):
    """回执全文。超过 _RECEIPT_MAX 就砍尾 —— 和 render_person 一样,私聊里翻不动的等于没有。"""
    ppl = result['people']
    answered = [p for p in ppl if p['priv'] or p['hits']]
    silent = [p for p in ppl if not (p['priv'] or p['hits'])]
    lines = [f"【soai · {_md(result['date'])} 私聊回执】近 {WINDOW_HOURS} 小时我发出去的私聊"]
    if not ppl:
        lines.append('')
        lines.append('这段时间我一条私聊都没发出去。')
        return '\n'.join(lines)
    lines.append('')
    lines.append(f"▎发了 {len(ppl)} 人 · 有人搭话 {len(answered)} 人 · 一句话没回 {len(silent)} 人")
    for p in ppl[:_MAX_PEOPLE]:
        _header(lines, p)
        _objective_section(lines, p)
        _replies_section(lines, p)
        _judge_section(lines, p)
    if len(ppl) > _MAX_PEOPLE:
        lines.append('')
        lines.append(f"…另有 {len(ppl) - _MAX_PEOPLE} 人未展开,到 ERP → 设置 → AI 私聊回执 看全")
    if silent:
        lines.append('')
        lines.append('▎一句话没回的:' + '、'.join((p['name'] or p['email'] or '?') for p in silent[:12]))
    _ledger_section(lines, result.get('ledger'))
    lines.append('')
    lines.append('▎① 是 ERP 的登记状态,「还开着」= 没登记关闭,不等于没做。')
    lines.append('▎③ 是 AI 从回复里读出来的,**待核实,不是 ERP 事实**,一律以引用的原文为准。')
    lines.append('▎群里的话只在点到本条 T-编号时贴原文,其余折成条数;页面上可以看全。')
    text = '\n'.join(lines)
    return text[:_RECEIPT_MAX] + ('\n…(还有内容被截断,到 ERP 里看全)' if len(text) > _RECEIPT_MAX else '')


# ---------------- 投递 ----------------

def _to_email():
    return (os.getenv('COO_RECEIPT_TO') or coo_config.default('COO_RECEIPT_TO')).strip()


def send_digest(dry=False, judge=True, force_judge=False):
    """给老板发那份回执。dry 时只算不发(不存在"算错方向"的可能 —— 它一个字都不发)。"""
    result = build(judge=judge, force_judge=force_judge)
    text = render(result)
    out = {'date': result['date'], 'dry': bool(dry), 'text': text,
           'people': result['people'], 'p2p_map': result['p2p_map'],
           'unreachable': result['unreachable'], 'window_hours': result['window_hours'],
           'ledger': result.get('ledger')}
    if dry:
        return out
    to = _to_email()
    oid = remind.open_id_for(to)
    if not oid:
        out['error'] = f'发不出去:通讯录里认不出回执收件人 {to}(COO_RECEIPT_TO)'
        return out
    try:
        out['message_id'] = feishu.send_dm(oid, text)
        out['sent'] = 1
    except Exception as e:
        out['error'] = f'回执私聊失败:{str(e)[:160]}'
    return out
