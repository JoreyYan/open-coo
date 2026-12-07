# -*- coding: utf-8 -*-
"""事项台账(items.py)与它在 remind 里的那两个钩子的自检。

跑法(**不需要任何凭据**):
    cd coo && PYTHONIOENCODING=utf-8 python test_items.py

**这份文件不读 `.env`,也不连任何库。** 底下的 FakeDB 是内存版 Supabase,只实现
items.py 真正用到的那三个口(select / insert / _patch)。这是刻意的:第 8 号用例
就是"台账在没配库的环境里也必须跑得动",而它跑得动的前提正是这里没有任何真凭据
可以漏出去 —— 见 coo/test_remind.py 文件头那段「写闸」:那份测试就是因为顺手把
仓库根目录的 .env 读进来,把打桩夹具写进了生产台账(2026-10-15,老板的回执上
多出一个不存在的同事「张伟」)。

这个文件要钉住的,是台账里**最贵的三条错**(items.py 文件头那三条约定的反面):
  1. ERP 取数挂了 → 台账被整本关干净(不可逆,而且没人会发现)
  2. 同一天里对着同一件事反复催 → 人被烦到屏蔽机器人(屏蔽不可逆)
  3. 被截断掉、对方根本没看见的条目被算成"提过" → 退避提前,该催的不催了
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FAIL = []
_CN = timezone(timedelta(hours=8))
T0 = datetime(2026, 10, 15, 9, 0, tzinfo=_CN)          # 一个固定的"现在",别用真时钟


def chk(name, cond, detail=''):
    print(f"  [{'OK' if cond else '!!'}]  {name}{'  ' + detail if detail else ''}")
    if not cond:
        FAIL.append(name)


# ---------------------------------------------------------------- 内存版 Supabase

class FakeDB:
    """只实现 items.py 用到的那三个口。多的一个都不实现 —— 测试不该替真库做主。

    但**列默认值要照 DDL 抄一份**:真库对没写的列会填 default(coo_open_item 里
    nudge_count 的默认是 0),不抄的话"没提到的那条还是 0 次"这种断言会撞 KeyError,
    而那是桩的毛病、不是代码的毛病 —— 桩撒谎比没有桩更贵。
    """
    _DEFAULTS = {'state': 'open', 'nudge_count': 0, 'title': '', 'history': [],
                 'source': '', 'ref': None, 'owner_email': None, 'owner_name': None,
                 'due_at': None, 'last_nudge_at': None, 'next_nudge_at': None,
                 'closed_at': None, 'close_reason': None}

    def __init__(self):
        self.rows = {}
        self.seq = 0
        self.writes = []            # [('insert'|'patch', item_key)] 用来断言"一个字都没写"

    def select(self, table, params):
        assert table == 'coo_open_item', f'读了别的表:{table}'
        return [dict(r) for r in self.rows.values()]

    def insert(self, table, row):
        assert table == 'coo_open_item', f'写了别的表:{table}'
        k = row['item_key']
        self.writes.append(('insert', k))
        if k in self.rows:
            raise RuntimeError('duplicate key value violates unique constraint')
        self.seq += 1
        self.rows[k] = dict(dict(self._DEFAULTS, item_key=k, owner_key=''), **row)
        self.rows[k]['id'] = self.seq
        return dict(self.rows[k])

    def _patch(self, table, where, values):
        assert table == 'coo_open_item', f'改了别的表:{table}'
        k = str(where.get('item_key') or '').split('eq.', 1)[-1]
        self.writes.append(('patch', k))
        if k not in self.rows:
            raise RuntimeError(f'{table} patch 404: 没有 {k}')
        self.rows[k].update(values)
        return dict(self.rows[k])

    def put(self, **kw):
        """直接塞一行(模拟库里已有的历史事项),不走 insert 的口。"""
        self.seq += 1
        self.rows[kw['item_key']] = dict(kw, id=self.seq)
        return self.rows[kw['item_key']]


def _iso(dt):
    return dt.isoformat()


def _person(em, name, its):
    return {'email': em if '@' in em else '', 'name': name, 'items': its, 'inquiry': 0}


def _task(no, title, **kw):
    """照 `remind._task_item` 的样子造:逾期天数**是写在正文里的** ——
    所以同一件事的 title 每天都会变,而台账那张表要能跟着刷新(见 test_sync)。"""
    od = int(kw.get('overdue_days') or 0)
    text = f'{no} {title}' + (f'，已逾期 {od} 天' if od else '')
    return dict({'kind': 'task', 'no': no, 'key': no, 'text': text, 'pri': 2}, **kw)


def _rule(ref, text):
    """规则项:ref 可能是空串(derive 里有些条目本来就没有号)。"""
    return {'kind': 'rule', 'no': ref, 'key': 'purchase:' + ref, 'text': text, 'pri': 1}


# ---------------------------------------------------------------- 0) 不碰生产

def test_no_credentials():
    """这份测试必须在**没有任何凭据**的环境里跑绿,而且这一点本身要被钉住。

    做法:import items 之前先把 store 的三个写口换掉是没用的(items 自己 import store),
    所以这里反过来验 —— FakeDB 是**唯一**被注进 items 的 store,断言这件事成立。
    """
    print('=== 0) 不碰生产:items.store 只能是 FakeDB ===')
    import items
    chk('items.store 是内存桩,不是真 store', isinstance(items.store, FakeDB),
        type(items.store).__name__)
    chk('这个进程里没有任何 Supabase 凭据可用',
        not (os.getenv('SUPABASE_URL') or os.getenv('SUPABASE_SERVICE_ROLE_KEY')),
        '有凭据!这份测试不该加载 .env —— 见文件头')


# ---------------------------------------------------------------- 1) 身份

def test_identity():
    print('=== 1) 一件事的身份:优先用号,不靠文案 ===')
    import items
    chk('有号就用号', items.what_of(_task('T-20261001-001', '磁芯到货')) == 'T-20261001-001')
    chk('没号退到 key', items.what_of({'no': '', 'key': 'QI-20260901-002'}) == 'QI-20260901-002')
    chk('key 是空前缀(dept:)时不认它,退到文案',
        items.what_of(_rule('', '跟进 PO-1 在途')) == '跟进PO-1在途')
    chk('身份是 (谁 + 什么事)', items.key_of('liu@x.com', _task('T-1', 'a')) == 'liu@x.com|T-1')
    chk('同一件事两个人欠 = 两条(不是一条)',
        items.key_of('liu@x.com', _task('T-1', 'a')) != items.key_of('qiu@x.com', _task('T-1', 'a')))
    chk('邮箱大小写不制造第二条',
        items.key_of('LIU@x.com', _task('T-1', 'a')) == items.key_of('liu@x.com', _task('T-1', 'a')))


# ---------------------------------------------------------------- 2) 只算看见的

def test_seen_in():
    print('=== 2) 只算他真的看见的(截断掉的不算提过)===')
    import items
    full = '【soai】\n  1. T-1 磁芯到货\n  2. T-2 耐压报告\n'
    chk('正文里有号 → 算看见', items.seen_in(full, _task('T-1', '磁芯到货')))
    chk('**被截断掉的那条不算**', not items.seen_in('【soai】\n  1. T-1 磁芯到货\n', _task('T-2', '耐压报告')))

    # _MAX_CHARS 截断:号本身被截掉一半 —— 他看见的是"T-",不是"T-2"
    chk('号被截断一半 → 不算看见', not items.seen_in(full[:full.index('T-2') + 2], _task('T-2', 'x')))

    # 没有号的条目只能按文案认;宁可少算(判没看见)不可多算
    it = _rule('', '跟进 PO-20260101-001 在途')
    chk('没号的按文案开头认', items.seen_in('本部门今天要盯的\n  1. 跟进 PO-20260101-001 在途', it))
    chk('没号且文案也不在 → 判没看见(宁可少算)', not items.seen_in('一堆无关的话', it))


# ---------------------------------------------------------------- 3) sync

def test_sync():
    print('=== 3) sync:只增不关,变了才写 ===')
    import items
    db = FakeDB()
    items.store = db
    people = {'liu@x.com': _person('liu@x.com', '钱立新',
                                   [_task('T-1', '磁芯到货', overdue_days=2),
                                    _rule('PO-9', 'PO-9 在途')])}
    rows = items.sync(people, '2026-10-15')
    chk('两条都建了', len(rows) == 2, str(sorted(rows)))
    chk('新建即 open', all(r['state'] == 'open' for r in rows.values()))
    chk('owner_key 按人存(key 和它分开,查人不用 split)',
        all(r['owner_key'] == 'liu@x.com' for r in rows.values()))
    chk('ref 取的是 ERP 的号', {r['ref'] for r in rows.values()} == {'T-1', 'PO-9'})

    n0 = len(db.writes)
    items.sync(people, '2026-10-15')
    chk('同样的输入再跑一遍:**一行都不写**(不重复建、也没瞎刷 updated_at)',
        len(db.writes) == n0, f'{len(db.writes) - n0} 次写')

    # 逾期天数每天都在变 → title 该刷新
    p2 = {'liu@x.com': _person('liu@x.com', '钱立新',
                               [_task('T-1', '磁芯到货', overdue_days=3),
                                _rule('PO-9', 'PO-9 在途')])}
    items.sync(p2, '2026-10-16')
    chk('title 变了就刷新(逾期天数会变,留着旧的只会误导读的人)',
        any(w == ('patch', 'liu@x.com|T-1') for w in db.writes), str(db.writes[-2:]))
    chk('没变的那条不动', db.rows['liu@x.com|PO-9']['title'] == 'PO-9 在途')

    # 今天事实里没有它 —— 但**绝不许**因此关掉
    items.sync({}, '2026-10-17')
    chk('今天没出现 ≠ 闭环:一条都不许关',
        all(r['state'] == 'open' for r in db.rows.values()),
        str({k: v['state'] for k, v in db.rows.items()}))


# ---------------------------------------------------------------- 4) 退避

def test_backoff():
    print('=== 4) 催的频率挂在事项上(防骚扰的唯一闸门)===')
    import items
    # nudge_count 一律读作"**已经**提过几次":提过 1 次 → 隔 1 天,2 次 → 2 天……
    gaps = [(items.next_nudge_at({'nudge_count': n, 'state': 'open'}, T0) - T0).days
            for n in range(1, 6)]
    chk('指数退避,不是每天一遍', gaps == [1, 2, 4, 7, 14], str(gaps))
    chk('封顶在 14 天(不会越退越离谱)', gaps[-1] == 14)
    chk('从没提过的:现在就可以提',
        items.next_nudge_at({'nudge_count': 0, 'state': 'open'}, T0) == T0)

    due = _iso(T0 + timedelta(days=90))
    got = items.next_nudge_at({'state': 'promised', 'due_at': due, 'nudge_count': 1}, T0)
    chk('对方给了时间的,按他给的点 + 2 小时 —— 他说的点过了才开口',
        got == T0 + timedelta(days=90, hours=2), str(got))
    expired = {'state':'promised','due_at':_iso(T0 - timedelta(hours=3)), 'nudge_count':1}
    chk('过期承诺在成功提醒后仍须等待下一次跟进', items.next_nudge_at(expired, T0) == T0 + timedelta(days=1))


def test_mark_nudged():
    print('=== 4b) mark_nudged:只记他看见的,发失败的不记 ===')
    import items
    db = FakeDB()
    items.store = db
    rows = items.sync({'liu@x.com': _person('liu@x.com', '钱立新',
                                            [_task('T-1', 'a'), _task('T-2', 'b')])}, '2026-10-15')
    keys = items.keys_seen('liu@x.com', _person('liu@x.com', '钱立新',
                                                [_task('T-1', 'a'), _task('T-2', 'b')]), '只有 T-1 这句')
    chk('只挑出正文里真出现的那条', keys == ['liu@x.com|T-1'], str(keys))
    n = items.mark_nudged(rows, keys, at=T0)
    chk('记了 1 条', n == 1, str(n))
    chk('nudge_count = 1', rows['liu@x.com|T-1']['nudge_count'] == 1)
    chk('next_nudge_at = +1 天(第 1 次之后)',
        items._dt(rows['liu@x.com|T-1']['next_nudge_at']) == T0 + timedelta(days=1),
        str(rows['liu@x.com|T-1']['next_nudge_at']))
    chk('没被提到的那条一个字段都没动', rows['liu@x.com|T-2']['nudge_count'] == 0)


# ---------------------------------------------------------------- 5) 闭环

def test_reconcile_unverified():
    print('=== 5) **取数不完整时,闭环一个字都不改** ===')
    import items
    db = FakeDB()
    items.store = db
    db.put(item_key='liu@x.com|T-1', owner_key='liu@x.com', source='task', ref='T-1',
           title='磁芯到货', state='open', nudge_count=2, history=[])
    db.put(item_key='liu@x.com|T-2', owner_key='liu@x.com', source='task', ref='T-2',
           title='耐压报告', state='open', nudge_count=1, history=[])

    r = items.reconcile(open_refs=set(), verified=False)      # ← ERP 挂了,拿回来的是空集
    chk('报告 skipped', r == {'closed': 0, 'reopened': 0, 'skipped': True}, str(r))
    chk('**一次写都没有**(网络抖动不该把整本台账关干净)', db.writes == [], str(db.writes))
    chk('两条还是 open', all(x['state'] == 'open' for x in db.rows.values()))


def test_reconcile():
    print('=== 5b) 闭环:机械判、可逆、不推翻人的判断 ===')
    import items
    db = FakeDB()
    items.store = db
    db.put(item_key='a|T-1', owner_key='a', source='task', ref='T-1', title='x',
           state='open', nudge_count=1, history=[])
    db.put(item_key='a|T-2', owner_key='a', source='task', ref='T-2', title='y',
           state='open', nudge_count=1, history=[])
    # 上一趟被机械关掉的,今天号又回来了 → 该重开
    db.put(item_key='a|T-3', owner_key='a', source='task', ref='T-3', title='z',
           state='closed', nudge_count=1, closed_at=_iso(T0),
           close_reason='ERP 里已不在未关闭列表(T-3)', history=[])
    # 人说"不做了" → **不许**被一次取数翻掉
    db.put(item_key='a|T-4', owner_key='a', source='task', ref='T-4', title='w',
           state='dropped', nudge_count=1, close_reason='他说不做了', history=[])
    # 没有号的:认不稳,一律不碰
    db.put(item_key='a|某种没号的事', owner_key='a', source='rule', ref=None, title='v',
           state='open', nudge_count=1, history=[])

    r = items.reconcile(open_refs={'T-1', 'T-3'}, verified=True)
    chk('关掉不再开着的 T-2', db.rows['a|T-2']['state'] == 'closed' and r['closed'] == 1, str(r))
    chk('close_reason 照抄事实,不加工成"他没做"',
        db.rows['a|T-2']['close_reason'] == 'ERP 里已不在未关闭列表(T-2)',
        str(db.rows['a|T-2']['close_reason']))
    chk('关掉时把 next_nudge_at 清掉(别对着关了的条目再催)',
        db.rows['a|T-2']['next_nudge_at'] is None)
    chk('还开着的 T-1 不动', db.rows['a|T-1']['state'] == 'open')
    chk('机械关掉的、号又回来了 → 重开', db.rows['a|T-3']['state'] == 'open' and r['reopened'] == 1)
    chk('**人说"不做了"的不重开**(机器不许推翻人)', db.rows['a|T-4']['state'] == 'dropped')
    chk('没号的条目一个字都没碰', db.rows['a|某种没号的事']['state'] == 'open')
    chk('状态变迁进了 history', any(e.get('kind') == 'close'
                                     for e in db.rows['a|T-2']['history']))


def test_refs_from_facts():
    print('=== 5c) refs:四路都得算进来,漏一路就是每天误关一遍 ===')
    import items
    facts = {'stored': [{'task_no': 'T-1'}],
             'proposed': [{'task_no': 'T-9'}],            # 建议不在 tasks 里,漏了它每天被误关
             'tasks': {'purchase': [{'no': 'T-2'}, {'ref': 'PO-3'}, {'no': '', 'ref': ''}]}}
    got = items.refs_from_facts(facts, issues=[{'issue_no': 'QI-5'}])
    chk('stored / proposed / 规则项 / 议题 全在内',
        got == {'T-1', 'T-9', 'T-2', 'PO-3', 'QI-5'}, str(sorted(got)))
    chk('**AI 建议在里面**(它不在 tasks 那份里,漏了就是每天把它误关一遍)', 'T-9' in got)
    chk('议题在里面(它不在 facts 里,是调用方一起传的)', 'QI-5' in got)
    chk('空号不进集合', '' not in got)


# ---------------------------------------------------------------- 6) 扫

def test_scan():
    print('=== 6) 扫:该催 / 该升级 / 挂太久 ===')
    import items
    db = FakeDB()
    items.store = db
    old = _iso(T0 - timedelta(days=20))
    # 从没发出去过的(收件人认不出来):没有"催"可言
    db.put(item_key='a|T-0', owner_key='a', ref='T-0', state='open', nudge_count=0,
           opened_at=old, title='x', history=[])
    # 提过一次、退避已过 → 该催
    db.put(item_key='a|T-1', owner_key='a', ref='T-1', state='open', nudge_count=1,
           last_nudge_at=_iso(T0 - timedelta(days=2)), next_nudge_at=_iso(T0 - timedelta(hours=1)),
           opened_at=old, title='x', history=[])
    # 提过一次、还没到点 → 不该催
    db.put(item_key='a|T-2', owner_key='a', ref='T-2', state='open', nudge_count=1,
           last_nudge_at=_iso(T0), next_nudge_at=_iso(T0 + timedelta(days=1)),
           opened_at=_iso(T0 - timedelta(days=1)), title='y', history=[])
    # 催到 3 次还没下文 → 该升级(不再算"该催")
    db.put(item_key='a|T-3', owner_key='a', ref='T-3', state='open', nudge_count=3,
           last_nudge_at=old, next_nudge_at=_iso(T0 - timedelta(days=1)),
           opened_at=old, title='z', history=[])
    # 关掉的不算
    db.put(item_key='a|T-4', owner_key='a', ref='T-4', state='closed', nudge_count=5,
           opened_at=old, closed_at=_iso(T0 - timedelta(hours=2)), title='w', history=[])

    s = items.scan(now=T0)
    chk('在册 open = 4(关掉的不算)', s['open'] == 4, str(s['open']))
    chk('该催的只有 T-1', [r['ref'] for r in s['due']] == ['T-1'], str([r['ref'] for r in s['due']]))
    chk('**从没发出去过的不算"该催"**(对着空气喊没有意义)',
        'T-0' not in [r['ref'] for r in s['due']])
    chk('催到 3 次 → 该升级,不再重复列进"该催"',
        [r['ref'] for r in s['escalate']] == ['T-3'], str([r['ref'] for r in s['escalate']]))
    chk('挂超过 14 天的挑得出来', {'T-0', 'T-1', 'T-3'} <= {r['ref'] for r in s['stale']},
        str(sorted(r['ref'] for r in s['stale'])))
    chk('近 24 小时关掉的算得出来', s['closed_recent'] == 1, str(s['closed_recent']))

    brief = items.summarize(now=T0)
    chk('摘要只给数 + 挂最久的几条', brief['open'] == 4 and brief['due'] == 1
        and brief['escalate'] == 1 and len(brief['oldest']) <= 3, str(brief['oldest']))
    chk('挂最久的带上了天数', all('days' in o for o in brief['oldest']), str(brief['oldest']))


# ---------------------------------------------------------------- 7) 台账不可用

def test_no_table():
    print('=== 7) 表还没建时:全程按空处理,不抛(DDL 和部署谁先谁后都不炸)===')
    import items

    class Boom:
        def select(self, *a, **k):
            raise RuntimeError('coo_open_item select 404: PGRST205')

        def insert(self, *a, **k):
            raise RuntimeError('404')

        def _patch(self, *a, **k):
            raise RuntimeError('404')

    items.store = Boom()
    chk('all_items 返回空,不抛', items.all_items() == [])
    chk('sync 返回空,不抛', items.sync({'a': _person('a@x.com', '甲', [_task('T-1', 'x')])}, '2026-10-15') == {})
    chk('reconcile 不抛', items.reconcile({'T-1'}, verified=True)['closed'] == 0)
    chk('scan 全 0,不抛', items.scan(now=T0)['open'] == 0)
    chk('summarize 不抛', items.summarize(now=T0)['open'] == 0)


# ---------------------------------------------------------------- 8) remind 那两个钩子

class FakeItems:
    """记下 remind 调了什么,不碰库。"""

    def __init__(self, rows=None):
        self.calls = []
        self.rows = rows or {}

    def enabled(self):
        return True

    def sync(self, people, date_s):
        self.calls.append(('sync', len(people)))
        return dict(self.rows)

    def keys_seen(self, em, p, text):
        return [k for k in ('k1', 'k2') if k == 'k1' and text]

    def mark_nudged(self, rows, keys):
        self.calls.append(('mark', list(keys)))
        return len(keys)

    def all_items(self):
        return []

    def open_for(self, em, rows=None):
        return []


def test_deliver_hooks():
    print('=== 8) _deliver:dry 一个字节都不写;发失败的记成"提过"同样是事故 ===')
    import remind
    fake = FakeItems()
    saved_items, saved_send, saved_log, saved_resolve = (
        remind.items, remind.feishu.send_dm, remind._log_dm, remind._resolve)
    sent, logged = [], []
    try:
        remind.items = fake
        remind.feishu.send_dm = lambda oid, text: (sent.append((oid, text)) or 'om_1')
        remind._log_dm = lambda *a, **k: logged.append(a[1].get('message_id'))
        remind._resolve = lambda em, name='': 'ou_x'

        people = {'a@x.com': _person('a@x.com', '甲', [_task('T-1', 'x')])}

        out = remind._deliver(people, lambda p, d: '正文 T-1', True, '2026-10-15')
        chk('dry 一个字都不发', sent == [])
        chk('**dry 一个字节都不写台账**', fake.calls == [], str(fake.calls))
        chk('dry 仍然给出预览正文', out and out[0]['text'] == '正文 T-1')

        sent[:] = []
        out = remind._deliver(people, lambda p, d: '正文 T-1', False, '2026-10-15')
        chk('真发:发一次', len(sent) == 1)
        chk('真发:先 sync 再 mark', [c[0] for c in fake.calls] == ['sync', 'mark'], str(fake.calls))
        chk('记的是他真收到的那段正文', out[0]['message_id'] == 'om_1')

        # 发失败 → 他没看见 → **绝不能**记成提过
        fake.calls[:] = []

        def boom(oid, text):
            raise RuntimeError('230002 不在可用范围')

        remind.feishu.send_dm = boom
        out = remind._deliver(people, lambda p, d: '正文 T-1', False, '2026-10-15')
        chk('发失败时不记"提过"', [c[0] for c in fake.calls] == ['sync'], str(fake.calls))
        chk('发失败仍然落私聊台账(否则回执上它凭空消失)', logged[-1] is None and out[0].get('error'),
            str(out[0].get('error')))

        # 认不出收件人 → 也没发出去 → 同样不记
        fake.calls[:] = []
        remind._resolve = lambda em, name='': ''
        out = remind._deliver(people, lambda p, d: '正文 T-1', False, '2026-10-15')
        chk('认不出收件人时不记"提过"', [c[0] for c in fake.calls] == ['sync'], str(fake.calls))
    finally:
        remind.items, remind.feishu.send_dm, remind._log_dm, remind._resolve = (
            saved_items, saved_send, saved_log, saved_resolve)


def test_ledger_extra():
    print('=== 8b) verified:议题取数挂了就不许判闭环 ===')
    import remind
    ok = remind._ledger_extra({'people': {}, 'unrouted': [], 'errors': {}, 'refs': {'T-1'}})
    chk('取数齐全 → verified', ok['verified'] is True and ok['refs'] == {'T-1'})
    bad = remind._ledger_extra({'people': {}, 'unrouted': [], 'errors': {'issues': 'timeout'}, 'refs': {'T-1'}})
    chk('**议题那条路挂了 → verified=False**(refs 里少了所有议题号,照着关就是全关掉)',
        bad['verified'] is False, str(bad))
    chk('refs / errors 原样带出去', bad['errors'] == {'issues': 'timeout'})


def test_render_nudge():
    print('=== 8c) 补催稿:只提"上次那几件",不重铺一遍完整清单 ===')
    import remind
    rows = [{'ref': 'T-1', 'title': 'T-1 磁芯到货', 'nudge_count': 3,
             'opened_at': _iso(T0 - timedelta(days=5))},
            {'ref': 'T-2', 'title': 'T-2 耐压报告', 'nudge_count': 1,
             'opened_at': _iso(T0 - timedelta(days=1))}]
    t = remind._render_nudge('钱立新', rows, '2026-10-15')
    chk('抬头保留持续跟进，不断言没有回复', '持续跟进' in t and '没有下文' not in t, t.splitlines()[0])
    chk('催得多的排前面', t.index('T-1') < t.index('T-2'))
    chk('带了催过几次 + 挂了几天', '已提 3 次' in t and '5 天' in t, t)
    chk('给了下一条怎么回，允许只汇报进展', '直接汇报进展' in t and '不必修改日期' in t)
    chk('空列表不生成稿子', remind._render_nudge('甲', [], '2026-10-15') is None)


# ---------------------------------------------------------------- 跑

def main():
    print('=== 事项台账自检(不读 .env、不连库)===')
    print()
    # 先把 items.store 换成内存桩,再 import items —— 保证它在整个进程里就没接过真 store
    import items
    items.store = FakeDB()
    for fn in (test_no_credentials, test_identity, test_seen_in, test_sync, test_backoff,
               test_mark_nudged, test_reconcile_unverified, test_reconcile, test_refs_from_facts,
               test_scan, test_no_table, test_deliver_hooks, test_ledger_extra, test_render_nudge):
        fn()
        print()
    if FAIL:
        print(f'有 {len(FAIL)} 项没过: ' + ', '.join(FAIL))
        return 1
    print('全过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
