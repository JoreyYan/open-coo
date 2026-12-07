# -*- coding: utf-8 -*-
"""回归:08:30 / 17:30 从"主群一条部门级广播"改成"每人一条私聊"。

跑法(**写库被闸死、不发飞书、不调 LLM** —— 除了必须真算的那几段,全部打桩):
    cd coo && PYTHONIOENCODING=utf-8 python test_remind.py

**这份文件会加载仓库根目录的 `.env`(生产 Supabase 的 service_role),所以写口必须闸住**
—— 见下面的「写闸」和第 0 号用例。

要钉住的几件事,每一条都对应一个真实会出事的写法:
  1) 收件范围是**硬边界**:外部邮箱(sinexcel / 163 …)一条都发不出去;
  2) 收件人不是固定名单 —— 谁名下有内容谁才收到,没内容的人收到的是 **None**(一条都不发);
  3) 规则项(只有单号、没有"人")回落到部门负责人,但**不许把已登记任务重复算一遍**
     (`derive()` 会把 stored 任务也塞进同一个部门桶里,漏了 `no` 判断就会一人收两条一样的);
  4) 同一议题同一个人(既开单又是处理人)只出一条;
  5) 17:30 只提逾期/今天到期/待采纳的,不把整份清单再发一遍;
  6) `dry=1` 真的一发不发(没有测试环境,这是唯一的验证手段);
  7) 主群那条**默认关着**(COO_MAIN_POST 不设时 job_morning 不许调 morning_post)。
"""
import os
import pathlib
import sys
from datetime import date, datetime, timedelta, timezone

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_ENV = _ROOT / '.env'
if _ENV.exists():
    for _l in _ENV.read_text(encoding='utf-8', errors='ignore').splitlines():
        _l = _l.strip()
        if _l and not _l.startswith('#') and '=' in _l:
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('COO_ALLOW_NO_KEY', '1')
os.environ.pop('COO_MAIN_POST', None)          # 默认关 —— 这一条本身就是被测项

# ---------- 写闸:这份测试一次都不许写进生产库 ----------
# 上面 22-29 行刚把仓库根目录的 .env 读进环境,里面是**生产 Supabase 的 service_role**。
# 而 test_delivery / test_no_email_colleague / test_inquiry_dm 跑的是**真发**路径
# (`remind_all(dry=False)`、`evening_all()`、`job_inquiries()`):它们只桩了
# `feishu.send_dm`,可 `remind._deliver` → `store.log_dm` → `store.insert` 是一路真发出去的。
#
# 后果 2026-10-15 实测到了:12 行打桩私聊(open_id 是 ou_liu / ou_zhang / …、
# message_id 是 om_test、冯岩那两行还带着 `fail_oid` 造出来的"230002 不在可用范围")
# 被写进生产 coo_dm_log;随后 17:30 的回执把它们当成真同事报给了老板 ——
# 「张伟一句话没回。我问他消息 他也不回复」,而**张伟只是这份文件里的一个夹具**。
# 测试跑完就忘,台账却是持久的,而且回执是拿去问责的。所以在这里断掉,不靠每个用例自觉。
#
# **只闸写口,不动 URL/KEY**:读的口保持原样,免得顺手改掉别处对读的桩假设
# (test_inquiry_dm 会把 store.ok 桩成 True,清 URL 反而会让它去请求一个相对路径)。
import store as _store          # noqa: E402
import task_progress as _progress

# These fixtures contain no reports. Progress persistence has offline coverage in dsh/test_task_progress.py.
_progress.read = lambda: []

_WRITES = []                    # 被闸下来的写次数,跑完在末尾报一句


def _gated(fn_name):
    def gate(*a, **k):
        _WRITES.append(fn_name)
        return None
    gate.__name__ = fn_name
    return gate


for _n in ('insert', 'upsert_msgs', 'poll_save', 'remember_p2p', '_patch'):
    setattr(_store, _n, _gated(_n))

FAIL = []


def chk(name, cond, detail=''):
    print(f"  [{'OK' if cond else '!!'}]  {name}{'  ' + detail if detail else ''}")
    if not cond:
        FAIL.append(name)


TODAY = date(2026, 10, 14)
_CN = timezone(timedelta(hours=8))

# 通讯录(姓名 → 邮箱 / 邮箱 → open_id)。**注意 sinexcel 那个是外部的。**
DIR = {
    '钱立新': 'liu.zijiang@example.com',
    '冯岩': 'qiu.ke@example.com',
    '张伟': 'zhang.wei@example.com',
    '赵明远': 'zhao.mingyuan@example.com',
    '吴一凡': 'zheyuan.yu@example.com',
    '刘海': 'liu.hai@sinexcel.com',            # 外部供应商
}
OPEN = {
    'liu.zijiang@example.com': 'ou_liu',
    'qiu.ke@example.com': 'ou_qiu',
    'zhang.wei@example.com': 'ou_zhang',
    'zhao.mingyuan@example.com': 'ou_yan',
    'liu.hai@sinexcel.com': 'ou_liuhai',
}
# **没有企业邮箱的同事** —— 飞书那侧有 open_id、邮箱为空(实测 18 条里 11 条)。
# 他们不在 DIR/OPEN 里,走的是「姓名 → 通讯录 → open_id」那条路。
NO_EMAIL = {'方舟': 'ou_wang', '何一川': 'ou_chen', '两个张伟': ''}   # 最后一个是"同名作废"
GROUP_NAMES = {'方舟', '何一川', '刘海'}          # 群成员表里有的姓名(含外部供应商)


def _dir_stub(by_name=None, by_email=None, by_name_open=None, names=None):
    """一份**形状和 `identity._directory()` 逐键一致**的桩。

    形状必须齐全:少一个键,被测代码 `.get(...)` 拿到 None,测试就变成
    "在测一个假状态"而不是真状态 —— 通讯录这条路以前就是这么被漏掉的。
    """
    bn = dict(DIR if by_name is None else by_name)
    be = dict(OPEN if by_email is None else by_email)
    bno = dict(NO_EMAIL if by_name_open is None else by_name_open)
    return {'by_name': bn, 'by_email': be, 'by_open': {},
            'by_name_open': bno,
            'names': set(bn) | (set(bno) if names is None else set(names))}

FACTS = {
    'success': True, 'date': TODAY.isoformat(),
    'owners': {'purchase': '钱立新', 'quality': '冯岩'},
    'tasks': {
        'purchase': [
            # 规则项:只有单号,没有"人" —— 该回落到钱立新
            {'pri': 1, 'ord': 0, 'ref': 'PO-1', 'text': '催交期:PO-1 恒通 剩 100,交期 10-01 已逾期 3 天'},
            # 已登记任务从 derive 里也进同一个桶,带 no —— **不许重复算**
            {'pri': 2, 'ord': 1, 'ref': 'T-20261001-001', 'no': 'T-20261001-001',
             'owner': '钱立新', 'text': 'T-20261001-001 恒通 IQC 报告补齐'},
        ],
        'quality': [{'pri': 2, 'ord': 1, 'ref': 'iqc', 'text': 'IQC 待检 3 单:IQC001 磁芯×500'}],
        'rd': [], 'other': [],
    },
    'stored': [
        {'task_no': 'T-20261001-001', 'title': '恒通 IQC 报告补齐', 'owner': '钱立新', 'dept': 'purchase',
         'due_date': '2026-10-10', 'overdue_days': 4, 'priority': 2, 'remind_count': 3},
        {'task_no': 'T-20261001-002', 'title': '外协件交期确认', 'owner': '刘海', 'dept': 'purchase',
         'due_date': '2026-10-20', 'overdue_days': 0, 'priority': 2, 'remind_count': 0},
        {'task_no': 'T-20261001-003', 'title': '没人认领的事', 'owner': '', 'dept': 'other',
         'due_date': None, 'overdue_days': 0, 'priority': 2, 'remind_count': 0},
    ],
    'proposed': [
        {'task_no': 'T-20261001-009', 'title': '供应商资质导入准备', 'owner': '冯岩', 'dept': 'quality',
         'ai_note': '恒通资质 10-31 到期', 'priority': 2},
    ],
    'errors': {},
}

ISSUES = [
    {'issue_no': 'QI-20261009-001', 'status': '开启', 'severity': '严重',
     'description': '22KW 变压器异响客诉', 'opened_by': 'zhang.wei@example.com',
     'opened_by_name': '张伟', 'handler': '张伟',           # 同一个人:只许出一条
     'created_at': '2026-10-09T02:00:00+00:00'},
]

INQ = [{'email': 'zhao.mingyuan@example.com', 'name': '赵明远', 'n': 2}]


def _drop_group_cache():
    """群成员表是按小时缓存的模块级状态 —— 不手动清,上一节的结果会漏到下一节。"""
    import remind
    remind._group_dir.update({'at': 0.0, 'by_name': {}})


def _patch(fail_oid='ou_qiu'):
    """装桩,返回 (发出去的, 还原函数)。fail_oid 用来模拟"这个人发不出去"。"""
    import remind
    saved = (remind.erp.daily_facts, remind.erp.quality_issues, remind.identity.email_of,
             remind.identity.open_id_of_email, remind.feishu.send_dm, remind.store.inquiry_open_by_owner,
             remind.identity._directory, remind.feishu.members, remind.feishu.chats)
    sent = []

    def send_dm(oid, text):
        if fail_oid and oid == fail_oid:        # 模拟"这位不在应用可用范围内"
            raise RuntimeError('私聊失败 230002 不在可用范围')
        sent.append((oid, text))
        return 'om_test'

    remind.erp.daily_facts = lambda *a, **k: dict(FACTS)
    remind.erp.quality_issues = lambda *a, **k: list(ISSUES)
    def email_of(s):
        """照 `identity.email_of` 的实样:认不出的姓名返回 **''**,不是把姓名原样当邮箱。"""
        s = str(s).strip()
        return s.lower() if '@' in s else DIR.get(s, '')

    remind.identity.email_of = email_of
    remind.identity.open_id_of_email = lambda e: OPEN.get(str(e or '').strip().lower(), '')
    remind.feishu.send_dm = send_dm
    remind.store.inquiry_open_by_owner = lambda: list(INQ)
    # 不桩 _directory 的话 build 会去真打 ERP 的通讯录口 —— 测试必须离线
    remind.identity._directory = _dir_stub
    # 群成员表是"通讯录查不到时的第二条路",默认给空 —— 这样这一节测的还是通讯录那条路,
    # 回落本身另外单独测(见 4b)
    remind.feishu.chats = lambda *a, **k: []
    remind.feishu.members = lambda *a, **k: []
    _drop_group_cache()

    def restore():
        (remind.erp.daily_facts, remind.erp.quality_issues, remind.identity.email_of,
         remind.identity.open_id_of_email, remind.feishu.send_dm, remind.store.inquiry_open_by_owner,
         remind.identity._directory, remind.feishu.members, remind.feishu.chats) = saved
        _drop_group_cache()
    return sent, restore


# ------------------------------------------------ 0) 写闸
def test_write_gate():
    """这份测试为什么必须有个闸,见文件头「写闸」那段。

    钉住的是**结构性事实**,不是某次行为:五个写口在导入时就换成了闸。谁要是把闸删了、
    或者在别处重新 `from store import insert`,这里立刻红 —— 而不是等到又一批夹具
    出现在老板的回执上才发现。
    """
    print('=== 0) 写闸:测试进程一次都不许写生产库 ===')
    import store
    for name in ('insert', 'upsert_msgs', 'poll_save', 'remember_p2p', '_patch'):
        chk(f'store.{name} 是闸,不是真实现', getattr(store, name).__name__ == name)
    before = len(_WRITES)
    got = store.insert('coo_dm_log', {'dedup_key': '闸的自检,不该落库'})
    chk('被闸住的写:不返回行(所以调用方拿不到 message_id/行号)也不发请求',
        got is None and len(_WRITES) == before + 1, str(got))
    chk('闸认得表名(出事了知道是谁写的)', _WRITES[-1] == 'insert', str(_WRITES[-1:]))


# ------------------------------------------------ 1) 按人聚合 + 收件范围
def test_build():
    print('=== 1) 按人聚合:提到谁就有谁,外部邮箱一律不进 ===')
    import remind
    sent, restore = _patch()
    try:
        d = remind.build(today=TODAY)
    finally:
        restore()
    people = d['people']
    chk('只出现 @example.com 的人', all(e.endswith('@example.com') for e in people), str(sorted(people)))
    chk('外部供应商刘海一条都没有', 'liu.hai@sinexcel.com' not in people)

    def kinds(e):
        return sorted(i['kind'] for i in people[e]['items'])

    chk('钱立新:名下任务 + 采购规则项', kinds('liu.zijiang@example.com') == ['rule', 'task'],
        str(kinds('liu.zijiang@example.com')))
    chk('冯岩:AI 建议 + 品质规则项', kinds('qiu.ke@example.com') == ['proposed', 'rule'],
        str(kinds('qiu.ke@example.com')))
    chk('张伟:议题一条(开单人=处理人,不重复)', kinds('zhang.wei@example.com') == ['issue'],
        str(kinds('zhang.wei@example.com')))
    chk('仅有旧问询不进派工', 'zhao.mingyuan@example.com' not in people)

    # 已登记任务不许被 derive 的部门桶重复算一遍
    liu = [i for i in people['liu.zijiang@example.com']['items'] if i['kind'] == 'rule']
    chk('带 T-编号的部门项没被当成规则项重复算', all(i['no'] != 'T-20261001-001' for i in liu), str(liu))

    unr = {u['what']: u['why'] for u in d['unrouted']}
    chk('外部负责人的任务记进未送达', 'T-20261001-002' in unr, str(unr))
    chk('没负责人的任务记进未送达', 'T-20261001-003' in unr, str(unr))


# ------------------------------------------------ 2) 渲染:没内容就是 None
def test_render():
    print('=== 2) 渲染:底部的"今天最该先做"取最急的一条 ===')
    import remind
    sent, restore = _patch()
    try:
        d = remind.build(today=TODAY)
    finally:
        restore()
    P = d['people']

    liu = remind.render_person(P['liu.zijiang@example.com'], d['date'])
    chk('钱立新的稿子里有逾期任务', 'T-20261001-001' in liu and '已逾期 4 天' in liu, liu.splitlines()[0])
    chk('逾期排在本部门规则项前面', liu.index('T-20261001-001') < liu.index('PO-1'))
    chk('末尾列待关注事项而不替人决定首要工作', '待关注:' in liu)

    zhang = remind.render_person(P['zhang.wei@example.com'], d['date'])
    chk('议题写清"你开的/你是处理人"', 'QI-20261009-001' in zhang and '已开 5 天' in zhang, zhang)

    # 什么都没挂到人身上 → None(调用方据此决定一条都不发)
    empty = {'email': 'x@example.com', 'name': '某人', 'items': [], 'inquiry': 0}
    chk('没内容的人 render 出 None', remind.render_person(empty, d['date']) is None)


# ------------------------------------------------ 3) 17:30 只提逾期的
def test_evening_render():
    print('=== 3) 收工稿:只提逾期/今天到期/待采纳 ===')
    import remind
    sent, restore = _patch()
    try:
        d = remind.build(today=TODAY)
    finally:
        restore()
    P = d['people']

    liu = remind.render_evening(P['liu.zijiang@example.com'], d['date'])
    chk('钱立新:逾期任务在', 'T-20261001-001' in liu)
    chk('收工稿不提"本部门规则项"', 'PO-1' not in liu, liu)

    qiu = remind.render_evening(P['qiu.ke@example.com'], d['date'])
    chk('冯岩:待采纳建议在收工稿里', qiu and 'T-20261001-009' in qiu)

    zhang = remind.render_evening(P['zhang.wei@example.com'], d['date'])
    chk('张伟:议题没到期 → 收工不发', zhang is None, repr(zhang))
    chk('赵明远:只有问询 → 收工不发', 'zhao.mingyuan@example.com' not in P)


def test_contact_cadence():
    import remind
    from unittest.mock import patch
    now = datetime(2026, 10, 14, 8, 30, tzinfo=_CN)
    future = datetime(2027, 2, 18, 8, 30, tzinfo=_CN)
    row = {'item_key':'liu.zijiang@example.com|T-20261001-001', 'ref':'T-20261001-001',
           'owner_name':'钱立新','state':'open','next_nudge_at':future.isoformat(),'history':[]}
    _, restore = _patch()
    try:
        with patch.object(remind.task_progress,'read',return_value=[row]):
            data = remind.build(today=TODAY)
            p = data['people']['liu.zijiang@example.com']
            assert row['ref'] in data['refs'] and row['ref'] not in (remind.render_person(p, data['date']) or '')
            assert row['ref'] not in (remind.render_evening(p, data['date']) or '')
            assert row['item_key'] not in remind._ledger_extra(data)['eligible_keys']
        assert not remind.reminder_due({}, {'state':'closed'}, None, now)
        assert not remind.reminder_due({}, {'state':'waiting'}, None, now)
        assert not remind.reminder_due({}, {'state':'promised','due_at':future.isoformat()}, None, now)
        assert not remind.reminder_due({}, None, future, now)
        assert remind.reminder_due({}, row, future, future)
    finally:
        restore()


# ------------------------------------------------ 3b) 对着生产数据撞出来的坑
# 这几个形状都是 2026-10-15 拿生产数据 dry 跑出来的实物,不是想出来的:
#   a) 议题的 `opened_by` 只有邮箱 → 抬头写成了一串邮箱;
#   b) ERP 里真有两对完全一样的 proposed(同一个人、同一条标题),私聊里同一句出现两遍;
#   c) 议题类的部门规则项(`跟进 QI-…`)和"你是处理人"那条是同一件事,一人收两遍;
#   d) `opened_by_name` 里存的**是邮箱**(QI-20260918-001 / QI-20260920-001)→ 名字照抄不得;
#   e) 处理人写的是"管理员"、开单人挂的是 gmail → 认不出真人,**别名表**把它们归到本人。
LIVE_FACTS = {
    'success': True, 'date': TODAY.isoformat(),
    'owners': {'purchase': '钱立新', 'quality': '冯岩'},
    'tasks': {
        'purchase': [],
        'quality': [{'pri': 2, 'ord': 2, 'ref': 'QI-20261009-001',
                     'text': '跟进 QI-20261009-001(开 5 天,开启):22KW 变压器异响客诉'}],
        'rd': [], 'other': [],
    },
    'stored': [],
    'proposed': [
        {'task_no': 'T-20261014-003', 'title': 'IQC 待检 0813-001 已等 62 天优先处理',
         'owner': '冯岩', 'priority': 2},
        {'task_no': 'T-20261014-005', 'title': 'IQC 待检 0813-001 已等 62 天优先处理',
         'owner': '冯岩', 'priority': 2},
    ],
    'errors': {},
}

LIVE_ISSUES = [
    {'issue_no': 'QI-20261009-001', 'severity': '严重', 'description': '22KW 变压器异响客诉',
     'opened_by': 'zhang.wei@example.com', 'opened_by_name': '',   # 姓名要自己去通讯录换
     'handler': '冯岩', 'created_at': '2026-10-09T02:00:00+00:00'},
    # 生产库真长这样:`opened_by_name` 存的是**邮箱**(QI-20260918-001 / QI-20260920-001),
    # 处理人是"管理员"这种认不出人的名字(QI-20260903-001/002),开单人是 gmail(赵明远那条)。
    {'issue_no': 'QI-20261010-002', 'severity': '部分不合格', 'description': 'PCB 耐压不良',
     'opened_by': 'zheyuan.yu@example.com', 'opened_by_name': 'zheyuan.yu@example.com',
     'handler': 'zheyuan.yu@example.com', 'created_at': '2026-10-10T02:00:00+00:00'},
    {'issue_no': 'QI-20261011-003', 'severity': '过程异常', 'description': '磁芯感值偏移',
     'opened_by': None, 'opened_by_name': None, 'handler': '管理员',
     'created_at': '2026-10-11T02:00:00+00:00'},
    {'issue_no': 'QI-20261012-004', 'severity': '严重', 'description': '客诉异音',
     'opened_by': 'admin.personal@example.net', 'opened_by_name': 'admin.personal@example.net',
     'handler': 'zhao.mingyuan@example.com', 'created_at': '2026-10-12T02:00:00+00:00'},
]


def test_live_shapes():
    print('=== 3b) 生产数据撞出来的五个坑 ===')
    import remind
    global FACTS, ISSUES
    old_f, old_i = FACTS, ISSUES
    FACTS, ISSUES = LIVE_FACTS, LIVE_ISSUES
    sent, restore = _patch()
    try:
        d = remind.build(today=TODAY)
    finally:
        restore()
        FACTS, ISSUES = old_f, old_i
    P = d['people']

    # a) 只给邮箱的人也要写姓名
    zhang = P.get('zhang.wei@example.com')
    chk('抬头是姓名不是邮箱', zhang and zhang['name'] == '张伟', str(zhang and zhang['name']))
    txt = remind.render_person(zhang, d['date'])
    chk('稿子里不出现自己的邮箱', 'zhang.wei@' not in txt, txt.splitlines()[0])

    # b) 同一个人同一条标题的重复建议只出一条
    qiu = P['qiu.ke@example.com']
    prop = [i for i in qiu['items'] if i['kind'] == 'proposed']
    chk('重复的 AI 建议只出一条', len(prop) == 1, str([i['no'] for i in prop]))

    # c) 已经是"你是处理人"的议题,不再作为部门规则项报一遍
    chk('议题没被部门规则项重复报一遍',
        not [i for i in qiu['items'] if i['kind'] == 'rule' and i['no'] == 'QI-20261009-001'],
        str([(i['kind'], i['no']) for i in qiu['items']]))
    chk('但议题本身还在他名下', any(i['kind'] == 'issue' and i['no'] == 'QI-20261009-001'
                                for i in qiu['items']))

    # d) opened_by_name 里存的是邮箱(生产库真有)→ 还是要去通讯录换姓名
    yu = P.get('zheyuan.yu@example.com')
    chk('opened_by_name 是邮箱时也不当姓名用', yu and yu['name'] == '吴一凡', str(yu and yu['name']))

    # e) 「管理员」和 gmail 这两条不再静默消失 —— 别名表把它们归到了本人
    unr = {u['what']: u['why'] for u in d['unrouted']}
    yan = P.get('zhao.mingyuan@example.com')
    chk('处理人写「管理员」的那条落到本人名下(占位称呼不再让人收不到)',
        yan and any(i['no'] == 'QI-20261011-003' for i in yan['items']),
        str(yan and [(i['kind'], i['no']) for i in yan['items']]))
    chk('开单人是 gmail 的那条也归到同一个人,和 handler 合成一条(不报两遍)',
        yan and len([i for i in yan['items'] if i['no'] == 'QI-20261012-004']) == 1,
        str(yan and [(i['kind'], i['no']) for i in yan['items']]))
    chk('这一批里没有条目再掉进 unrouted', unr == {}, str(unr))


# ------------------------------------------------ 4) 投递:dry 真的一发不发
def test_delivery():
    print('=== 4) 投递 ===')
    import remind
    sent, restore = _patch()
    try:
        dry = remind.remind_all(dry=True, today=TODAY)
        chk('dry 预览:一条都没发', sent == [], str(sent[:1]))
        chk('dry 预览里每个人都有全文', all(r.get('text') for r in dry['people']))
        chk('dry 预览标了 dry', dry['dry'] is True)
        # 预览要能回答"发得出去吗" —— 上线前唯一能查这个的地方
        reach = {r['email']: r.get('reachable') for r in dry['people']}
        chk('预览标了每个人发不发得出去', reach.get('liu.zijiang@example.com') is True
            and reach.get('zhang.wei@example.com') is True, str(reach))
        chk('open_id 本身没带出来', not any('ou_' in str(r) for r in dry['people']))

        # 通讯录里有些人就是没 open_id(ERP 登录过、飞书那边没进应用可用范围)——
        # 预览必须如实标出来,否则上线后是"日志正常、人没收到"
        popped = OPEN.pop('liu.zijiang@example.com', None)
        try:
            dry2 = remind.remind_all(dry=True, today=TODAY)
        finally:
            if popped:
                OPEN['liu.zijiang@example.com'] = popped
        yan = [r for r in dry2['people'] if r['email'] == 'liu.zijiang@example.com']
        chk('没 open_id 的人在预览里标成发不出去', yan and yan[0].get('reachable') is False,
            str(yan and yan[0].get('reachable')))

        real = remind.remind_all(today=TODAY)
    finally:
        restore()
    targets = {o for o, _ in sent}
    chk('真发:发出去的就是内部那几个', targets == {'ou_liu', 'ou_zhang'}, str(sorted(targets)))
    chk('外部供应商的 open_id 从没被调过', 'ou_liuhai' not in targets)
    chk('发送内容就是预览里的那段', sent[0][1] == dry['people'][0]['text'] and sent[0][1].startswith('【soai · 10-14'),
        repr(sent[0][1][:20]))
    chk('送达数对得上', real['sent'] == 2, str(real['sent']))
    bad = {r['email'] for r in real['failed']}
    chk('发不出去的人如实记下来(不重试、不假装发了)', 'qiu.ke@example.com' in bad, str(bad))
    chk('所有人的稿子都留着(失败的也在)', len(real['people']) == 3, str(len(real['people'])))

    sent, restore = _patch(fail_oid=None)
    try:
        ev = remind.evening_all(today=TODAY)
    finally:
        restore()
    evtargets = {o for o, _ in sent}
    chk('17:30 只发给有逾期/待采纳内容的', evtargets == {'ou_liu', 'ou_qiu'}, str(sorted(evtargets)))
    chk('17:30 没内容的人一条都不发', len(ev['people']) == 2, str(len(ev['people'])))


# ------------------------------------------------ 4b) 送达的两条路
def test_open_id_fallback():
    """通讯录没开权限时(实测生产库 26 人 open_id 全空)还能从**群成员表**捞到人。

    这条不是锦上添花:全靠通讯录的话,线上表现是"每天跑完、日志正常、一个人都没收到"。
    而且必须是**机器人在的所有群**,不是主群 —— 主群只有十几个人,同事散在十来个群里。
    """
    print('=== 4b) 送达:通讯录优先,回落到群成员表(所有群,只认唯一命中) ===')
    import remind
    saved = (remind.identity.open_id_of_email, remind.feishu.members, remind.identity._directory,
             remind.feishu.chats)
    MAIN, MAIN_SAVED = 'oc_main', remind.feishu.MAIN_CHAT_ID
    # 主群里只有两个人;**大部分人在别的群** —— 这正是只认主群会漏掉的那批。
    CHATS = {'oc_main': [{'name': '钱立新', 'open_id': 'ou_liu'},
                         {'name': '张伟', 'open_id': 'ou_zhang'}],
             'oc_22kw': [{'name': '冯岩', 'open_id': 'ou_qiu'},
                         {'name': '钱立新', 'open_id': 'ou_liu'},   # 同一个人,两个群都有
                         {'name': '李四', 'open_id': 'ou_lisi_1'}],
             'oc_pcb':  [{'name': '李四', 'open_id': 'ou_lisi_2'},  # 同名不同人 —— 宁可不发
                         {'name': '郑子墨', 'open_id': 'ou_sun'},
                         {'name': '吴一凡', 'open_id': 'ou_yu'}]}
    seen_chats = []

    def members(cid=None, *a, **k):
        seen_chats.append(cid or MAIN)
        return list(CHATS.get(cid or MAIN, []))

    remind.feishu.MAIN_CHAT_ID = MAIN
    remind.feishu.chats = lambda *a, **k: [{'chat_id': c, 'name': ''} for c in CHATS]
    remind.feishu.members = members
    # 第三条路要**反查名字**,它走 `identity.name_of_email` → `_directory()`;
    # 不桩的话这一节会去真打 ERP 通讯录口(测试必须离线)。
    remind.identity._directory = lambda: _dir_stub(
        by_name={'钱立新': 'liu.zijiang@example.com'}, by_email={}, by_name_open={})
    try:
        _drop_group_cache()
        remind.identity.open_id_of_email = lambda e: ''
        chk('只在一个非主群里的人,也捞得到(主群只有十几个人,漏不起)',
            remind._open_id_by_name('郑子墨') == 'ou_sun' and remind._open_id_by_name('吴一凡') == 'ou_yu')
        chk('所有群都翻了,不是只翻主群',
            set(seen_chats[:3]) == set(CHATS), str(seen_chats[:3]))
        chk('同一个人在好几个群里出现 → 按 open_id 去重后仍是唯一命中,照发',
            remind._open_id_by_name('钱立新') == 'ou_liu')
        chk('同名对上两个不同 open_id → 整条丢掉,宁可发不出去',
            remind._open_id_by_name('李四') == '')
        chk('哪个群里都没有这个人 → 空', remind._open_id_by_name('王五') == '' and remind._open_id_by_name('') == '')
        # 两种"找不到"要分开说:合成一句会让人去通讯录里找一个明明就在群里的同事。
        # 这一节是"通讯录整张空"(权限没开)的处境 —— 所以王五那句只说"在通讯录里认不出",
        # 不能提"群里没有他",那会把"通讯录没开"误报成"公司没这个人"。
        chk('群里有人、公司通讯录里没这个姓名 → 要说清是"在群里、通讯录里没有"',
            '在群里找得到' in remind._unreachable('郑子墨')
            and '公司通讯录里没有这个姓名' in remind._unreachable('郑子墨')
            and '通讯录里认不出' in remind._unreachable('王五'),
            str((remind._unreachable('郑子墨'), remind._unreachable('王五'))))
        chk('通讯录查不到(权限没开)→ 按姓名从群成员表捞到',
            remind._resolve('liu.zijiang@example.com', '钱立新') == 'ou_liu')
        chk('调用方没给名字 → 回通讯录反查名字再捞(问询私聊就走这条)',
            remind._resolve('liu.zijiang@example.com') == 'ou_liu'
            and remind.open_id_for('liu.zijiang@example.com') == 'ou_liu')

        n1 = len(seen_chats)
        remind._open_id_by_name('郑子墨')
        chk('一小时内的第二次不重打飞书(10 个群 × 每天一次,别翻成几十次)', len(seen_chats) == n1)

        # 读群列表失败 → 至少主群还在(退回窄口径,不是全瘫)
        _drop_group_cache()
        def boom(*a, **k):
            raise RuntimeError('读群列表 403')
        remind.feishu.chats = boom
        chk('读不到群列表 → 退回到只读主群', remind._open_id_by_name('张伟') == 'ou_zhang')

        # **所有群都读不到时不许把缓存刷成空** —— 一次网络抖动会让接下来一小时全员"发不出去"
        remind.feishu.chats = lambda *a, **k: [{'chat_id': c, 'name': ''} for c in CHATS]
        remind.feishu.members = members
        _drop_group_cache()
        remind._open_id_by_name('郑子墨')                    # 先正常读一轮,把表填满
        n2 = len(seen_chats)
        def boom2(cid=None, *a, **k):
            seen_chats.append(cid)                           # 记一笔,好在下面数它试了几个群
            raise RuntimeError('读群成员超时')
        remind.feishu.members = boom2
        remind._group_dir['at'] = 0.0                        # 只让缓存过期,内容留着
        got = remind._open_id_by_name('郑子墨')               # 每个群都炸
        chk('一个群都读不到 → 留着上一份表,不刷成空', got == 'ou_sun', str(remind._group_dir['by_name']))
        chk('是每个群都试过才认输的', len(seen_chats) - n2 == len(CHATS))

        remind.identity.open_id_of_email = lambda e: 'ou_from_dir'
        chk('通讯录能查到就用通讯录的(群成员表只是兜底)',
            remind._resolve('liu.zijiang@example.com', '钱立新') == 'ou_from_dir')
    finally:
        (remind.identity.open_id_of_email, remind.feishu.members, remind.identity._directory,
         remind.feishu.chats) = saved
        remind.feishu.MAIN_CHAT_ID = MAIN_SAVED
        _drop_group_cache()


# ------------------------------------------------ 5) 早/晚两步真的接上了
def test_jobs():
    print('=== 5) job_morning / job_evening 接到了新路径 ===')
    import app as coo_app
    calls = []

    saved = (coo_app.remind.remind_all, coo_app.remind.evening_all, coo_app.agent.morning_post,
             coo_app.agent.morning_suggest, coo_app.erp.daily_facts, coo_app.store.get_flag,
             coo_app.store.set_flag)
    coo_app.store.get_flag = lambda k: None
    coo_app.store.set_flag = lambda k, m: None
    coo_app.erp.daily_facts = lambda *a, **k: {'success': True}
    coo_app.agent.morning_post = lambda *a, **k: calls.append('main_post') or {}
    coo_app.agent.morning_suggest = lambda *a, **k: []
    coo_app.remind.remind_all = lambda **k: (calls.append('remind_all'), {'sent': 3, 'people': [1, 2, 3, 4]})[1]
    coo_app.remind.evening_all = lambda **k: (calls.append('evening_all'), {'sent': 1, 'people': [1]})[1]
    try:
        coo_app.job_morning()
        chk('COO_MAIN_POST 不设 → 不发主群', 'main_post' not in calls, str(calls))
        chk('COO_MAIN_POST 不设 → 走每人私聊', 'remind_all' in calls, str(calls))
        calls.clear()
        coo_app.job_evening()
        chk('17:30 走逐人私聊', 'evening_all' in calls, str(calls))
        calls.clear()
        os.environ['COO_MAIN_POST'] = '1'
        coo_app.job_morning()
        chk('COO_MAIN_POST=1 → 老路子还在(想恢复不用改代码)', 'main_post' in calls and 'remind_all' not in calls, str(calls))
        calls.clear()

        os.environ.pop('COO_MAIN_POST', None)      # 上面那截设过,这里要回到默认的关

        def boom(*a, **k):
            raise RuntimeError('ERP 写建议炸了')
        coo_app.agent.morning_suggest = boom
        coo_app.job_morning()
        chk('AI 建议挂了也要把私聊发出去(锦上添花的不许拖垮正事)',
            'remind_all' in calls, str(calls))
    finally:
        os.environ.pop('COO_MAIN_POST', None)
        (coo_app.remind.remind_all, coo_app.remind.evening_all, coo_app.agent.morning_post,
         coo_app.agent.morning_suggest, coo_app.erp.daily_facts, coo_app.store.get_flag,
         coo_app.store.set_flag) = saved


# ------------------------------------------------ 6) 开关还在管着它
def test_scheduler():
    print('=== 6) COO_SCHED=0 时早/晚两步都不在 ===')
    import app as coo_app
    old = {k: os.environ.get(k) for k in ('COO_SCHED', 'COO_INGEST', 'COO_MAIN_POST')}
    os.environ.update({'COO_SCHED': '0', 'COO_INGEST': '1'})
    coo_app._sched = None
    try:
        coo_app.start_scheduler()
        got = sorted(j.id for j in coo_app._sched.get_jobs()) if coo_app._sched else []
    finally:
        if coo_app._sched:
            coo_app._sched.shutdown(wait=False)
        coo_app._sched = None
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    chk('只关发消息的:入库照跑', got == ['poll'], str(got))


# ------------------------------------------------ 6b) 通讯录读不到要炸,不许静默
def test_directory_guard():
    print('=== 6b) 通讯录读不到 → 停发,不许"看起来正常但一条都没发" ===')
    import remind
    sent, restore = _patch()
    remind.identity._directory = lambda: _dir_stub(by_name={}, by_email={}, by_name_open={})
    try:
        try:
            remind.remind_all(dry=True, today=TODAY)
            chk('通讯录空时报错', False, '居然没报错')
        except RuntimeError as e:
            chk('通讯录空时报错', '通讯录是空的' in str(e), str(e))
        chk('报错时一条都没发', sent == [], str(sent))
    finally:
        restore()


# ------------------------------------------------ 6c) 别名:第二个邮箱 / 占位称呼
def test_alias():
    """`admin.personal@example.net` 和 `管理员` 都归到同一个人(本人确认过"这两个都是我")。

    不做映射的后果不是"少发一条":这些条目会躺在 unrouted 里,理由写的是
    "不在内部域名里,按规则不发" —— 看着像收件范围配错了,实际上是"这个邮箱就是某人",
    排查的人会往错的方向跑。
    """
    print('=== 6c) 别名:第二个邮箱 / 占位称呼 → 主邮箱 ===')
    import remind
    MAIN = 'zhao.mingyuan@example.com'
    chk('gmail 别名认得出本人', remind._email_of('admin.personal@example.net') == MAIN, remind._email_of('admin.personal@example.net'))
    chk('「管理员」这种占位称呼也认得出', remind._email_of('管理员') == MAIN, remind._email_of('管理员'))
    chk('大小写和空格不影响', remind._email_of('  Admin.Personal@Example.Net ') == MAIN)

    saved = (remind.identity.email_of, remind.identity._directory, remind.erp.quality_issues,
             remind.erp.daily_facts, remind.store.inquiry_open_by_owner)
    # 别名是**断言**,不许被通讯录里的模糊匹配盖掉 —— 所以让通讯录对这两个键都说错话。
    remind.identity.email_of = lambda s: 'wrong@example.com' if str(s).strip() in ('管理员', 'admin.personal@example.net') else ''
    remind.identity._directory = lambda: _dir_stub(by_name={'赵明远': MAIN}, by_email={},
                                                   by_name_open={})
    remind.erp.daily_facts = lambda *a, **k: {'success': True, 'owners': {}, 'tasks': {},
                                              'stored': [], 'proposed': []}
    remind.store.inquiry_open_by_owner = lambda: []
    remind.erp.quality_issues = lambda *a, **k: [
        {'issue_no': 'QI-A', 'opened_by': 'admin.personal@example.net', 'opened_by_name': '',
         'handler': '管理员', 'severity': '严重', 'description': '客诉',
         'created_at': '2026-10-01T00:00:00+08:00', 'status': '处理中'}]
    try:
        chk('别名优先于通讯录(通讯录说什么都不算)', remind._email_of('管理员') == MAIN)
        got = remind.build(today=TODAY)
        chk('gmail / 管理员 都落到本人名下,不再进 unrouted',
            list(got['people']) == [MAIN] and not got['unrouted'],
            str((list(got['people']), got['unrouted'])))
        chk('同一议题的两个角色(你开的 + 你是处理人)合成一条,不报两遍',
            len(got['people'][MAIN]['items']) == 1, str(got['people'][MAIN]['items']))
        chk('别名不认得的姓名照旧返回空(没把别人也一并映射了)', remind._email_of('谁啊') == '')
    finally:
        (remind.identity.email_of, remind.identity._directory, remind.erp.quality_issues,
         remind.erp.daily_facts, remind.store.inquiry_open_by_owner) = saved

    # 别名不许变成"给外部邮箱开后门":映射的是本人,不是把外部域名洗成内部
    chk('别名不影响外部邮箱照样发不出去',
        remind._email_of('liu.hai@sinexcel.com') == 'liu.hai@sinexcel.com'
        and not remind.is_internal(remind._email_of('liu.hai@sinexcel.com')))


# ------------------------------------------------ 6d) 通讯录缓存真的缓存
def test_directory_cache():
    """`identity._directory()` 必须真的缓存 —— 线上实测是每次调用都重下整张表。

    真实状态:ERP 通讯录按**登录账号**建表,飞书 open_id 拿不到时(权限没开)
    整张表 `open_id` 全空。于是 `by_open` 恒为 {},旧判据 `if by_open and ...`
    永远不成立 → 每次调用都 `erp.directory()`。一次 4.2 秒,而 `build()` 是按条目
    调它的:采购 30 + 品质 8 条 = 38 次往返 → 一次 /remind 从 60 秒变 285 秒。
    """
    print('=== 6d) 通讯录缓存(by_open 结构性为空时也必须缓存)===')
    import identity
    import erp as _erp

    def counts(people):
        """装一个会数调用次数的 erp.directory,并把缓存清空。返回 (次数表, 还原函数)。"""
        n = []
        saved_dir, saved_cache = _erp.directory, dict(identity._dir_cache)
        _erp.directory = lambda *a, **k: (n.append(1), {'people': people})[1]
        identity._dir_cache.update({'at': 0.0, 'by_open': {}, 'by_name': {}, 'by_email': {},
                                    'by_name_open': {}, 'names': set()})

        def restore():
            _erp.directory = saved_dir
            identity._dir_cache.update(saved_cache)

        return n, restore

    # 生产现状:有姓名、有邮箱,**open_id 全空**
    OPEN_LESS = [{'name': '钱立新', 'email': 'liuzijiang@example.com', 'open_id': ''},
                 {'name': '冯岩', 'email': 'qiuke@example.com', 'open_id': ''}]
    FULL = [{'name': '钱立新', 'email': 'liuzijiang@example.com', 'open_id': 'ou_liu'}]
    n, restore = counts(OPEN_LESS)
    try:
        identity._directory(); identity._directory(); identity._directory()
        chk('open_id 全空时也只下一次(旧判据在这里永远不缓存)', len(n) == 1, f'下了 {len(n)} 次')
        chk('姓名表照样能用', identity.email_of('钱立新') == 'liuzijiang@example.com')
        chk('查 open_id 不会把缓存清掉重下(旧代码每次都会)',
            identity.open_id_of_email('liuzijiang@example.com') == '' and len(n) == 1,
            f'下了 {len(n)} 次')
        identity.email_of('钱立新'); identity.email_of('冯岩'); identity.email_of('钱立新')
        chk('连查几个人还是一次都不再下', len(n) == 1, f'下了 {len(n)} 次')
    finally:
        restore()

    # 反过来钉住原意:**整张表都空**时不许缓存(拉失败了就该下次重试)
    n, restore = counts([])
    try:
        identity._directory(); identity._directory()
        chk('整张表空(拉失败)→ 不缓存,下次重试', len(n) == 2, f'下了 {len(n)} 次')
    finally:
        restore()

    # open_id 有了之后(通讯录权限开通)也要正常缓存并查得到
    n, restore = counts(FULL)
    try:
        chk('open_id 有值时查得到',
            identity.open_id_of_email('liuzijiang@example.com') == 'ou_liu')
        chk('open_id 有值时同样只下一次',
            identity.open_id_of_email('liuzijiang@example.com') == 'ou_liu' and len(n) == 1,
            f'下了 {len(n)} 次')
    finally:
        restore()

    # **一张全是"没有企业邮箱的人"的表**(生产现状 18 条里 11 条)——
    # 在 by_open / by_name 看来它是空的。判据漏了 by_name_open 就又变成每次重下,
    # 也就是把刚修好的那个 bug 换个形状重新种回去。
    NO_MAIL = [{'name': '方舟', 'email': '', 'open_id': 'ou_wang'},
               {'name': '何一川', 'email': '', 'open_id': 'ou_chen'},
               # 同名两条 → 整条作废:宁可认不出,也不能把话发给同名的另一个
               {'name': '张伟', 'email': '', 'open_id': 'ou_zw1'},
               {'name': '张伟', 'email': '', 'open_id': 'ou_zw2'}]
    n, restore = counts(NO_MAIL)
    try:
        identity._directory(); identity._directory()
        chk('整张表只有没邮箱的人 → 也算拉成功,要缓存', len(n) == 1, f'下了 {len(n)} 次')
        chk('姓名 → open_id 通了(他们一个邮箱都没有)',
            identity.open_id_of_name('方舟') == 'ou_wang')
        chk('对他们 open_id_of_email 不乱报,也不把缓存清掉重下',
            identity.open_id_of_email('wangweihao@example.com') == '' and len(n) == 1,
            f'下了 {len(n)} 次')
        chk('重名的整条作废:知道有这个姓名,但取不到 open_id',
            identity.name_known('张伟') and identity.open_id_of_name('张伟') == '')
        chk('查无此人不算"知道"', not identity.name_known('查无此人')
            and identity.open_id_of_name('查无此人') == '')
    finally:
        restore()


# ------------------------------------------------ 6e) 没有企业邮箱的同事也收得到
def test_no_email_colleague():
    """飞书那边有一批同事**没有企业邮箱**(2026-10-15 实测:回来 18 条、11 条为空),
    方舟、何一川、田雨都在里面。

    以前 `slot()` 硬要内部邮箱,他们连收件人都当不上 —— 可**送达要的只是 open_id,
    邮箱不过是格子上的键**:他们在群里、能被 @,私聊也收得到,只是没有公司邮箱。

    同时钉住边界:判据必须是**公司通讯录**。顺手用群成员表会把客户也放进来 ——
    那张表覆盖客户群、代工厂群,这是"只发内部"这条硬边界唯一的守门人。
    """
    print('=== 6e) 没有企业邮箱的同事:按姓名开格子(只认公司通讯录,不认群成员表)===')
    import remind
    facts = dict(FACTS)
    facts['stored'] = list(FACTS['stored']) + [
        {'task_no': 'T-20261014-100', 'title': '供应商资料整理', 'owner': '方舟', 'dept': 'other',
         'due_date': '2026-10-20', 'overdue_days': 0, 'priority': 2, 'remind_count': 0},
        {'task_no': 'T-20261014-101', 'title': '客户提的那件事', 'owner': '客户小李', 'dept': 'other',
         'due_date': None, 'overdue_days': 0, 'priority': 2, 'remind_count': 0},
    ]
    sent, restore = _patch()
    saved_facts = remind.erp.daily_facts
    try:
        remind.erp.daily_facts = lambda *a, **k: facts
        # 群成员表里**三个人都在**,而且给方舟一个**和通讯录不一样的** open_id ——
        # 这样"到底走的哪条路"是可断言的,不是靠巧合。
        remind.feishu.MAIN_CHAT_ID = 'oc_main'
        remind.feishu.chats = lambda *a, **k: [{'chat_id': 'oc_main', 'name': ''}]
        remind.feishu.members = lambda cid=None, *a, **k: [
            {'name': '方舟', 'open_id': 'ou_wang_group'},
            {'name': '客户小李', 'open_id': 'ou_kehu'},
            {'name': '刘海', 'open_id': 'ou_liuhai_group'},
        ]
        _drop_group_cache()

        d = remind.build()
        wang = d['people'].get('方舟')
        chk('没有企业邮箱的人开出了格子', wang is not None, str(sorted(d['people'])))
        chk('格子上 email 留空(不拿姓名冒充邮箱)',
            wang and wang['email'] == '' and wang['name'] == '方舟', str(wang))
        chk('他名下那条任务真在里面',
            wang and any(i['no'] == 'T-20261014-100' for i in wang['items']))

        unr = {u['what']: u['why'] for u in d['unrouted']}
        chk('**客户不许开格子** —— 他在机器人的群里,但不在公司通讯录里',
            'T-20261014-101' in unr
            and '公司通讯录里没有这个姓名' in unr['T-20261014-101'], str(unr))
        chk('对外部邮箱的人也不许拿姓名兜底(刘海在群成员表里,邮箱却是 sinexcel 的)',
            '刘海' not in d['people']
            and 'sinexcel' in unr.get('T-20261001-002', ''), str(unr.get('T-20261001-002')))

        rows = remind.remind_all(facts=facts, dry=False)
        got = [oid for oid, _ in sent]
        chk('私聊真的发到了他手上', 'ou_wang' in got, str(got))
        chk('走的是**通讯录**那个 open_id,不是群成员表里那个',
            'ou_wang_group' not in got, str(got))
        chk('客户一个字节都没发出去', 'ou_kehu' not in got, str(got))
        chk('预览里这个人的 email 是空的、name 是他',
            any(r['email'] == '' and r['name'] == '方舟' for r in rows['people']),
            str([r.get('name') for r in rows['people']]))
    finally:
        remind.erp.daily_facts = saved_facts
        restore()


# ------------------------------------------------ 7) 路由真的注册上了
def test_routes():
    print('=== 7) /remind 与 /evening 的 dry 口 ===')
    import app as coo_app
    sent, restore = _patch()
    try:
        c = coo_app.app.test_client()
        # 本地 .env 里配了 COO_KEY 就带上(值从进程环境读,不写进本文件);
        # 没配时靠 COO_ALLOW_NO_KEY=1 + test_client 的 127.0.0.1 走闸门。
        H = {'X-COO-Key': os.environ.get('COO_KEY') or ''}

        def j(resp):
            return resp.get_json() or {}

        r = j(c.get('/remind', headers=H))          # GET = 只看
        chk('GET /remind 是预览', r.get('success') and r.get('dry') is True, str(r)[:90])
        chk('预览给全文、一条没发', r.get('people') and sent == [], str(len(r.get('people') or [])))

        r = j(c.post('/remind?dry=1', headers=H))              # POST + dry 也是只看
        chk('POST /remind?dry=1 同样不发', r.get('success') and r.get('dry') is True and sent == [], str(r)[:90])

        r = j(c.post('/remind', headers=H))                    # 不带 dry 才真发
        chk('POST /remind 真发', r.get('success') and r.get('sent') == 2, str(r.get('sent')))
        chk('私有字段没漏出去(不返回 open_id)', 'ou_liu' not in str(r))

        sent.clear()
        r = j(c.post('/evening?dry=1', headers=H))
        chk('POST /evening?dry=1 是预览', r.get('success') and r.get('dry') is True and sent == [], str(r)[:90])
        chk('收工预览只给有到期内容的人', len(r.get('people') or []) == 2, str(len(r.get('people') or [])))
    finally:
        restore()


# ------------------------------------------------ 8) 回执:出站台账
#
# 这一节测的是"发出去的话有没有留下来"。以前 message_id 拿到就扔,于是老板问
# 「你给别人发了什么」在数据上无法回答。台账是整份回执的唯一事实来源。

def _iso(mins_ago=0):
    return (datetime.now(timezone.utc) - timedelta(minutes=mins_ago)).isoformat()


def _h_facts(n_tasks):
    """钱立新名下 n_tasks 条任务 —— 用来撞 _LIMIT(每段最多 8 条)和 _MAX_CHARS。"""
    f = dict(FACTS)
    f['tasks'] = dict(FACTS['tasks'])
    f['tasks']['purchase'] = [
        {'task_no': f'T-20261001-{i:03d}', 'title': f'第 {i} 件采购跟进事项' + '要盯紧' * 10,
         'owner': '钱立新', 'dept': 'purchase', 'due_date': '2026-10-20',
         'overdue_days': 0, 'priority': 2, 'remind_count': 0}
        for i in range(1, n_tasks + 1)]
    f['proposed'] = []
    return f


def _patch_ledger(fail_log=False):
    """装桩:捕获写进 coo_dm_log 的行。返回 (捕获列表, 还原函数)。

    **`store.ok` 也要一起桩成 True。** `store.log_dm` 第一行是 `if not ok(): return None`
    —— 那是线上该有的行为(没配库就别指望台账),但它会让这一节在**没有凭据的环境里**
    必然变红:发送照跑、台账一行都捕获不到。而"测试红了"的自然反应是给它配上凭据,
    于是又回到"测试连着生产库"那个洞。所以这里把 ok 一起打掉,断言
    「每次发送恰好留一行」才真的是在测代码,而不是在测本机有没有 .env。
    """
    import store
    saved = (store.insert, store.ok)
    rows = []

    def insert(table, row):
        if table == 'coo_dm_log':
            if fail_log:                       # 模拟"台账表还没建 / 写挂了"
                raise RuntimeError('coo_dm_log insert 404: PGRST205')
            rows.append(dict(row))
            return dict(row, id=len(rows))
        return saved[0](table, row)

    store.insert = insert
    store.ok = lambda: True

    def unledger():
        store.insert, store.ok = saved
    return rows, unledger


def test_receipt_ledger():
    print('=== 8) 回执:发出去的话真的留下来了 ===')
    import remind
    rows, unledger = _patch_ledger()
    sent, restore = _patch()
    try:
        dry = remind.remind_all(dry=True, today=TODAY)
        chk('dry 预览:台账一个字都不写', rows == [], str(len(rows)))
        real = remind.remind_all(today=TODAY)

        # 真发:3 个人有内容,2 个发得出去,1 个(冯岩)发不出去
        chk('每个有内容的人各一行(含发不出去的)', len(rows) == len(real['people']) == 3, str(len(rows)))
        okrows = [r for r in rows if r.get('message_id')]
        badrows = [r for r in rows if r.get('error')]
        chk('发成功的那几条带 message_id', len(okrows) == 2 and len(badrows) == 1,
            f'ok={len(okrows)} bad={len(badrows)}')
        chk('**发失败的也留痕**(不然回执上它凭空消失)',
            badrows and badrows[0]['error'] and badrows[0]['message_id'] is None,
            str(badrows[:1]))
        chk('存的是**原样发出去那段**', okrows[0]['text'] == sent[0][1])
        chk('收件人 open_id 记下来了(回复靠它关联)', {r['to_open_id'] for r in okrows} ==
            {'ou_liu', 'ou_zhang'}, str(sorted(r['to_open_id'] for r in okrows)))
        chk('kind 标对了', {r['kind'] for r in rows} == {'morning'})
        chk('业务日是今天', {r['biz_date'] for r in rows} == {TODAY.isoformat()})
        chk('dedup_key 各不相同(同一天不会互相顶掉)', len({r['dedup_key'] for r in rows}) == 3)
        chk('kinds 把三栏分开了', okrows[0]['kinds'].get('task', 0) > 0
            and 'rule' in okrows[0]['kinds'], str(okrows[0]['kinds']))

        rows.clear()
        remind.evening_all(today=TODAY)
        chk('17:30 那批的 kind=evening', {r['kind'] for r in rows} == {'evening'}, str(rows[:1]))
    finally:
        restore()
        unledger()

    # 台账挂了**不许**拖垮发送 —— 这是最要紧的一条:重发/回滚都是事故
    rows, unledger = _patch_ledger(fail_log=True)
    sent, restore = _patch()
    try:
        r = remind.remind_all(today=TODAY)
    finally:
        restore()
        unledger()
    chk('台账写挂了,私聊照样发出去', len(sent) == 2, str(len(sent)))
    chk('台账写挂了,返回值不变', r['sent'] == 2 and len(r['failed']) == 1, str(r['sent']))

    # task_nos 必须来自**最终文本**,不能来自 items —— 被截掉的那几条对方根本没看见
    rows, unledger = _patch_ledger()
    sent, restore = _patch()
    try:
        f = _h_facts(20)
        remind.erp.daily_facts = lambda *a, **k: f
        remind.remind_all(today=TODAY)
    finally:
        restore()
        unledger()
    liu = [r for r in rows if r['to_open_id'] == 'ou_liu']
    chk('有人被截断时也留下了台账', bool(liu), str(len(rows)))
    if liu:
        got = set(liu[0]['task_nos'])
        chk('**真看到的那条在 task_nos 里**', 'T-20261001-001' in got, str(sorted(got)[:3]))
        chk('**被 _LIMIT 截掉的那条不在里面** —— 没看见的不能拿去问责',
            'T-20261001-020' not in got, f'got={len(got)} 条,最大={max(got) if got else "无"}')
        chk('task_nos 确实是从文本里抠的(文本里没有的它就没有)',
            all(no in liu[0]['text'] for no in got), str([n for n in got if n not in liu[0]['text']]))


# ------------------------------------------------ 9) 回执:回复关联
def _patch_receipt(dm_rows=None, p2p=None, msgs=None, tasks=None, judge_ret=None,
                   send_fail=False, capture=None, saved_judge=None):
    """装桩整套回执依赖。返回 (发出去的, 还原函数)。

    saved_judge:传一个 dict,`store.save_judge` 的调用会被记进去 —— 缓存测试要拿它
    喂回下一轮,才能验"同一批回复不重读"。
    """
    import store, receipt, remind as remind_mod
    saved = (store.select, store.save_judge, receipt.erp.tasks,
             receipt.llm.complete_json, receipt.feishu.send_dm, remind_mod.open_id_for)
    sent = []

    def select(table, params):
        if table == 'coo_dm_log':
            return list(dm_rows or [])
        if table == 'coo_p2p':
            return [{'open_id': k, 'chat_id': v} for k, v in (p2p or {}).items()]
        if table == 'feishu_msg':
            return list(msgs or [])
        raise RuntimeError(f'测试没桩的表: {table}')

    def complete_json(prompt, system=None, model=None, max_tokens=2000):
        if capture is not None:
            capture.append({'prompt': prompt, 'system': system or ''})
        return judge_ret

    def send_dm(oid, text):
        if send_fail:
            raise RuntimeError('私聊失败 230002 不在可用范围')
        sent.append((oid, text))
        return 'om_receipt'

    def save_judge(row_id, judge_key, judge):
        if saved_judge is not None:
            saved_judge.update({'id': row_id, 'key': judge_key, 'judge': judge})
        return None

    store.select = select
    store.save_judge = save_judge
    receipt.erp.tasks = lambda status='open': list(tasks if tasks is not None else OPEN_TASKS)
    receipt.llm.complete_json = complete_json
    receipt.feishu.send_dm = send_dm
    remind_mod.open_id_for = lambda em, name='': 'ou_yan'

    def restore():
        (store.select, store.save_judge, receipt.erp.tasks,
         receipt.llm.complete_json, receipt.feishu.send_dm, remind_mod.open_id_for) = saved
    return sent, restore


# 钱立新:名下两条,一条还开着、一条已经不在未关闭里;他私聊回了一句、群里点了单号
DM_LIU = {
    'id': 1, 'kind': 'morning', 'biz_date': TODAY.isoformat(),
    'to_email': 'liu.zijiang@example.com', 'to_name': '钱立新', 'to_open_id': 'ou_liu',
    'text': '【soai · 10-14 你名下的事】 钱立新\n  1. T-20261001-001 磁芯补料',
    'message_id': 'om_1', 'error': None,
    'task_nos': ['T-20261001-001', 'T-20261001-099'],
    'kinds': {'task': 2, 'issue': 0, 'proposed': 0, 'rule': 30},
    'judge': None, 'judge_key': None, 'created_at': _iso(120),
}
# 冯岩:发不出去的那种(没有 open_id)
DM_QIU = {
    'id': 2, 'kind': 'morning', 'biz_date': TODAY.isoformat(),
    'to_email': 'qiu.ke@example.com', 'to_name': '冯岩', 'to_open_id': '',
    'text': '【soai · 10-14 你名下的事】 冯岩', 'message_id': None,
    'error': '发不出去:通讯录和机器人在的群里都找不到他',
    'task_nos': ['T-20261001-002'], 'kinds': {'task': 1, 'issue': 0, 'proposed': 0, 'rule': 0},
    'judge': None, 'judge_key': None, 'created_at': _iso(118),
}
# 张伟:发得出去,但一句没回
DM_ZHANG = {
    'id': 3, 'kind': 'morning', 'biz_date': TODAY.isoformat(),
    'to_email': 'zhang.wei@example.com', 'to_name': '张伟', 'to_open_id': 'ou_zhang',
    'text': '【soai · 10-14 你名下的事】 张伟', 'message_id': 'om_3', 'error': None,
    'task_nos': ['T-20261001-003'], 'kinds': {'task': 1, 'issue': 0, 'proposed': 0, 'rule': 0},
    'judge': None, 'judge_key': None, 'created_at': _iso(119),
}
OPEN_TASKS = [{'task_no': 'T-20261001-001', 'title': '磁芯补料', 'overdue_days': 4,
               'remind_count': 3, 'due_date': '2026-10-10'},
              {'task_no': 'T-20261001-003', 'title': '客户样机', 'overdue_days': 0,
               'remind_count': 0, 'due_date': '2026-10-20', 'due_today': True}]
MSG_PRIV = {'message_id': 'm_1', 'sender_id': 'ou_liu', 'chat_id': 'oc_p2p_liu',
            'chat_name': None, 'text': 'IQC 报告下午给', 'msg_time': _iso(60), 'sender_type': 'user'}
MSG_GROUP_HIT = {'message_id': 'm_2', 'sender_id': 'ou_liu', 'chat_id': 'oc_main',
                 'chat_name': '22KW 变压器', 'text': 'T-20261001-001 磁芯到了',
                 'msg_time': _iso(30), 'sender_type': 'user'}
MSG_GROUP_OTHER = {'message_id': 'm_3', 'sender_id': 'ou_liu', 'chat_id': 'oc_main',
                   'chat_name': '22KW 变压器', 'text': '中午吃啥', 'msg_time': _iso(20),
                   'sender_type': 'user'}
MSG_APP = {'message_id': 'm_4', 'sender_id': 'ou_liu', 'chat_id': 'oc_p2p_liu',
           'chat_name': None, 'text': '【soai】催办', 'msg_time': _iso(50), 'sender_type': 'app'}
MSG_BEFORE = {'message_id': 'm_5', 'sender_id': 'ou_liu', 'chat_id': 'oc_p2p_liu',
              'chat_name': None, 'text': '发私聊之前说的话', 'msg_time': _iso(200),
              'sender_type': 'user'}


def test_receipt_correlate():
    print('=== 9) 回执:回复真的对上了人、也对上了会话 ===')
    import receipt
    sent, restore = _patch_receipt(
        dm_rows=[DM_LIU, DM_QIU, DM_ZHANG],
        p2p={'ou_liu': 'oc_p2p_liu', 'ou_zhang': 'oc_p2p_zhang'},
        msgs=[MSG_PRIV, MSG_GROUP_HIT, MSG_GROUP_OTHER, MSG_APP, MSG_BEFORE],
        judge_ret={'points': [], 'unclear': True})
    try:
        r = receipt.build(judge=False)
        by = {p['name']: p for p in r['people']}
        liu = by['钱立新']
        chk('私聊回复跟群发言分开了', [m['message_id'] for m in liu['priv']] == ['m_1'],
            str([m['message_id'] for m in liu['priv']]))
        chk('群里点到本条 T-编号的那句被挑出来了', [m['message_id'] for m in liu['hits']] == ['m_2'],
            str([m['message_id'] for m in liu['hits']]))
        chk('**与他无关的群发言只给条数**(私聊稿里翻得动)', liu['other_n'] == 1, str(liu['other_n']))
        chk('机器人自己发的排掉了', all(m['message_id'] != 'm_4' for m in liu['priv'] + liu['hits']))
        chk('**发私聊之前说的话不算回复**', all(m['message_id'] != 'm_5' for m in liu['priv']))

        # 左栏:ERP 事实,分「还开着」和「不在未关闭里」两种
        objs = [o for d in liu['dms'] for o in d['objective']]
        st = {o['no']: o['state'] for o in objs}
        chk('还开着的那条说"还开着",不邀功也不定罪', st.get('T-20261001-001') == 'open',
            str(objs[:1]))
        chk('查不到的说"不在未关闭的任务里"', st.get('T-20261001-099') == 'closed')
        chk('逾期天数带出来了', any('已逾期 4 天' in o['text'] for o in objs), str(objs[0]['text']))

        zhang = by['张伟']
        chk('**知道他的私聊会话、但窗口内什么都没说** → "窗口内没有收到回复"',
            zhang['p2p_known'] is True and not zhang['priv'] and not zhang['hits'])
        chk('发不出去的人不编回复', not by['冯岩']['priv'] and not by['冯岩']['hits'])
        chk('发不出去的人在 unreachable 里留名', any(u['name'] == '冯岩' for u in r['unreachable']),
            str(r['unreachable']))
        chk('p2p_map 报出"关联能不能用"', r['p2p_map'] == 2, str(r['p2p_map']))
    finally:
        restore()

    # **还没有人回过私聊**时,措辞必须和"回了但没说话"分开 —— 这两种要去查的地方完全不同
    sent, restore = _patch_receipt(dm_rows=[DM_ZHANG], p2p={}, msgs=[],
                                   judge_ret={'points': [], 'unclear': True})
    try:
        txt = receipt.render(receipt.build(judge=False))
        chk('没有私聊映射时说"暂无记录",不说"没回复"',
            '还没建立私聊映射' in txt and '窗口内没有收到回复' not in txt, txt[-400:])
        chk('不许出现光秃秃的"没回复"', '没回复' not in txt)
    finally:
        restore()


# ------------------------------------------------ 10) 回执:模型判断要缓存、要能被证伪
def test_receipt_judge_cache():
    print('=== 10) 回执:右栏读一次就够,而且编的引用会被丢掉 ===')
    import receipt

    JD = {'points': [{'say': '他说下午给 IQC 报告', 'quote': 'IQC 报告下午给',
                      'from': '私聊', 'at': '09:12'}], 'unclear': False}

    cap, kept = [], {}
    sent, restore = _patch_receipt(
        dm_rows=[DM_LIU], p2p={'ou_liu': 'oc_p2p_liu'}, msgs=[MSG_PRIV],
        judge_ret=JD, capture=cap, saved_judge=kept)
    try:
        r = receipt.build(judge=True)
        chk('第一次读,调了模型', len(cap) == 1, str(len(cap)))
        chk('读出来的结论带上了照抄的引用',
            [p['quote'] for p in r['people'][0]['judge']['points']] == ['IQC 报告下午给'])
        chk('缓存写回了台账(judge + judge_key)', bool(kept.get('key')) and bool(kept.get('judge')),
            str(kept.get('key'))[:12])
    finally:
        restore()

    # 这一轮把上一轮的缓存带上 —— 回复没变,应当**一次都不调模型**
    cap2 = []
    sent, restore = _patch_receipt(
        dm_rows=[dict(DM_LIU, judge=kept.get('judge'), judge_key=kept.get('key'))],
        p2p={'ou_liu': 'oc_p2p_liu'}, msgs=[MSG_PRIV], judge_ret=JD, capture=cap2)
    try:
        r2 = receipt.build(judge=True)
        chk('**回复没变,第二次一次都不调模型**(页面每看一次不该花一次钱)',
            cap2 == [], str(len(cap2)))
        chk('用的是缓存里那份结论',
            [p['quote'] for p in r2['people'][0]['judge']['points']] == ['IQC 报告下午给'])
    finally:
        restore()

    # 多了一条回复 → judge_key 变了 → 必须重读
    cap3 = []
    sent, restore = _patch_receipt(
        dm_rows=[dict(DM_LIU, judge=kept.get('judge'), judge_key=kept.get('key'))],
        p2p={'ou_liu': 'oc_p2p_liu'}, msgs=[MSG_PRIV, MSG_GROUP_HIT], judge_ret=JD, capture=cap3)
    try:
        receipt.build(judge=True)
        chk('**回复多了一条,缓存失效、重读**', len(cap3) == 1, str(len(cap3)))
    finally:
        restore()

    # 编出来的引用必须被丢掉 —— 这是唯一能机械挡住模型幻觉的地方
    sent, restore = _patch_receipt(
        dm_rows=[DM_LIU], p2p={'ou_liu': 'oc_p2p_liu'}, msgs=[MSG_PRIV],
        judge_ret={'points': [{'say': '他说明天发货', 'quote': '明天一定发货', 'from': '私聊'},
                              {'say': '他说下午给报告', 'quote': 'IQC 报告下午给', 'from': '私聊'}],
                   'unclear': False})
    try:
        r = receipt.build(judge=True)
        pts = (r['people'][0]['judge'] or {}).get('points') or []
        chk('**源文里搜不到的引用被丢掉**', [p['quote'] for p in pts] == ['IQC 报告下午给'],
            str([p['quote'] for p in pts]))
        chk('留下的那条真能在源文里搜到', all(receipt._quote_ok(p['quote'], 'IQC报告下午给') for p in pts))
        chk('系统提示里写死了"没提到≠没做"', '没提到' in receipt._JUDGE_SYS and '≠' in receipt._JUDGE_SYS)
        chk('系统提示要求照抄引用', '照抄' in receipt._JUDGE_SYS)
    finally:
        restore()

    # ── "不调模型" 与 "不显示右栏" 是两件事,页面默认走的是前者(judge=0)──
    # 只认缓存:17:30 真读过的行,页面上照旧看得到,一个 token 都不花。
    cap4 = []
    sent, restore = _patch_receipt(
        dm_rows=[dict(DM_LIU, judge=kept.get('judge'), judge_key=kept.get('key'))],
        p2p={'ou_liu': 'oc_p2p_liu'}, msgs=[MSG_PRIV], judge_ret=JD, capture=cap4)
    try:
        r = receipt.build(judge=False)
        chk('judge=0(页面默认):一次都不调模型', cap4 == [], str(len(cap4)))
        chk('judge=0 时**缓存里那份右栏照旧显示**(关模型 ≠ 关右栏)',
            [p['quote'] for p in (r['people'][0]['judge'] or {}).get('points', [])] == ['IQC 报告下午给'],
            str(r['people'][0]['judge']))
    finally:
        restore()

    # 没缓存过的人:judge=0 → 右栏留空(如实说"还没读过"),不编也不报错
    cap4b = []
    sent, restore = _patch_receipt(
        dm_rows=[DM_LIU], p2p={'ou_liu': 'oc_p2p_liu'}, msgs=[MSG_PRIV],
        judge_ret=JD, capture=cap4b)
    try:
        r = receipt.build(judge=False)
        chk('judge=0 且没缓存过 → 右栏留空、不调模型',
            r['people'][0]['judge'] is None and cap4b == [], str(r['people'][0]['judge']))
    finally:
        restore()

    # 环境变量那条总开关:连缓存都不算了(整块右栏关掉)
    sent, restore = _patch_receipt(
        dm_rows=[DM_LIU], p2p={'ou_liu': 'oc_p2p_liu'}, msgs=[MSG_PRIV], judge_ret=JD)
    try:
        os.environ['COO_RECEIPT_JUDGE'] = '0'
        r = receipt.build(judge=True)
        chk('COO_RECEIPT_JUDGE=0 时右栏整块关掉(不花模型钱)', r['people'][0]['judge'] is None,
            str(r['people'][0]['judge']))
    finally:
        os.environ.pop('COO_RECEIPT_JUDGE', None)
        restore()


# ------------------------------------------------ 11) 回执:措辞与路由
def test_receipt_render_rules():
    print('=== 11) 回执:措辞、路由、dry ===')
    import receipt, app as coo_app, store

    sent, restore = _patch_receipt(
        dm_rows=[DM_LIU, DM_QIU, DM_ZHANG], p2p={'ou_liu': 'oc_p2p_liu'},
        msgs=[MSG_PRIV, MSG_GROUP_HIT, MSG_GROUP_OTHER],
        judge_ret={'points': [{'say': '他说下午给 IQC 报告', 'quote': 'IQC 报告下午给'}],
                   'unclear': False})
    try:
        txt = receipt.render(receipt.build(judge=True))
        # **措辞是这个功能的良心**:没关掉只说明没登记关闭,不说明没做
        for bad in ('他没做', '未完成', '没完成'):
            chk(f'左栏措辞里没有「{bad}」', bad not in txt)
        chk('说了"还开着"', '还开着' in txt)
        chk('右栏标了 [AI] 和待核实', '[AI]' in txt and '待核实' in txt)
        chk('三个数分开印,不合成一个', '名下登记' in txt and '本部门待盯' in txt)
        chk('部门那批说明了"不是他一个人的活"', '不是他一个人的活' in txt)
        chk('群发言折叠规则写在脚注里(让人知道没藏东西)', '折成条数' in txt)
        chk('回执有长度上限', len(txt) <= receipt._RECEIPT_MAX + 60, str(len(txt)))
    finally:
        restore()

    # 路由:GET / ?dry=1 一个字都不发,也不写幂等 flag
    sent, restore = _patch_receipt(dm_rows=[DM_LIU], p2p={}, msgs=[],
                                   judge_ret={'points': [], 'unclear': True})
    saved_flag = store.set_flag
    flags = []
    store.set_flag = lambda k, m: flags.append(k)
    # 本地 .env 配了 COO_KEY 就带上(值从进程环境读,不写进本文件),和 test_routes 同一套
    H = {'X-COO-Key': os.environ.get('COO_KEY') or ''}
    try:
        c = coo_app.app.test_client()
        for url, method in (('/receipt', 'get'), ('/receipt?dry=1', 'post')):
            r = c.open(url, method=method, headers=H)
            j = r.get_json()
            chk(f'{method.upper()} {url} 是预览', r.status_code == 200 and j.get('dry') is True,
                str(r.status_code))
        chk('**预览一个字都没发给老板**', sent == [], str(sent))
        chk('预览不写幂等 flag(不然真发那次会被当成已发)', flags == [], str(flags))
        chk('预览里能看到 p2p_map', 'p2p_map' in (j or {}))
    finally:
        store.set_flag = saved_flag
        restore()

    # 真发:POST /receipt(不带 dry)才发,并且是发给 COO_RECEIPT_TO 那个人
    sent, restore = _patch_receipt(dm_rows=[DM_LIU], p2p={}, msgs=[],
                                   judge_ret={'points': [], 'unclear': True})
    try:
        c = coo_app.app.test_client()
        j = c.post('/receipt', headers=H).get_json()
        chk('POST /receipt 真发了', len(sent) == 1 and j.get('message_id') == 'om_receipt',
            str(j.get('error')))
        chk('发给了回执收件人(默认赵明远)', sent and sent[0][0] == 'ou_yan', str(sent[:1]))
        chk('dry=False 如实标出来', j.get('dry') is False)
    finally:
        restore()

    # 回执自己不能被算进窗口(否则它会引用自己,越滚越长)
    sent, restore = _patch_receipt(dm_rows=[], p2p={}, msgs=[], judge_ret=None)
    try:
        seen = {}
        orig = store.select

        def spy(table, params):
            seen[table] = params
            return orig(table, params)
        store.select = spy
        receipt.build(judge=False)
        chk('查台账时排掉了 kind=receipt(回执不引用自己)',
            seen.get('coo_dm_log', {}).get('kind') == 'neq.receipt', str(seen.get('coo_dm_log')))
        chk('窗口是 24 小时', receipt.WINDOW_HOURS == 24)
    finally:
        restore()


def test_tool_loop():
    """工具循环的步数与收口。钉住的是 10-14 那次真事故:

    用户问"有哪些品质议题",模型把**没有参数**的 `get_quality_issues` 连调 3 遍
    (每次都是同一张 30 条的列表),7 次工具调用撞上 5 步上限 → 收口那一轮**不带工具**,
    模型于是把"我没定下来选哪条"说成了「没查到品质议题列表」—— 列表当时就在它上下文里。
    """
    import llm
    import agent

    print('工具循环')
    chk('步数默认够用(不是 5 步就被缴械)', agent.MAX_STEPS >= 20, str(agent.MAX_STEPS))
    chk('收口那一轮禁止把已查到的说成"没查到"', '不许说成' in llm._WRAP_UP)

    saved = llm._post
    bodies, calls = [], []

    def fake_post(path, body):
        bodies.append(body)
        if 'tools' in body:                       # 主循环:永远要求调同一个无参工具
            return {'choices': [{'message': {
                'role': 'assistant', 'content': '',
                'tool_calls': [{'id': f'c{len(calls)}', 'type': 'function',
                                'function': {'name': 'get_quality_issues', 'arguments': '{}'}}]},
                'finish_reason': 'tool_calls'}]}
        return {'choices': [{'message': {'role': 'assistant', 'content': '查到 30 条品质议题'}}]}

    tools = [{'name': 'get_quality_issues', 'description': '查品质议题',
              'input_schema': {'type': 'object', 'properties': {}}}]
    try:
        llm._post = fake_post
        same = lambda n, a: (calls.append(n), {'issues': [1, 2, 3]})[1]
        final, used = llm.chat_with_tools('你是 ERP 助手', [{'role': 'user', 'content': '有哪些品质议题'}],
                                          tools, same, max_steps=2, max_tokens=300)
        last = bodies[-1]
        tms = [m for m in last['messages'] if m.get('role') == 'tool']
        chk('同工具同参数**照跑不拦**(可能真的需要重查)', len(calls) == 2, str(len(calls)))
        chk('返回一模一样 → 结果后面点破"在打转"',
            len(tms) == 2 and '没有新信息' in tms[1]['content']
            and '没有新信息' not in tms[0]['content'],
            str([m['content'][:30] for m in tms]))
        chk('收口那一轮真的没有工具可用', 'tools' not in last, str(list(last)))
        chk('收口后的回答照常返回', bool(final) and '30 条' in final, repr((final or '')[:24]))

        # 返回**每次都不一样**时不许唠叨 —— 真需要重查的场景别烦人
        bodies, calls, n = [], [], [0]

        def bump(name, args):
            n[0] += 1
            return {'issues': list(range(n[0]))}
        llm.chat_with_tools('你是 ERP 助手', [{'role': 'user', 'content': '再查一遍'}],
                            tools, bump, max_steps=2, max_tokens=300)
        tms2 = [m for m in bodies[-1]['messages'] if m.get('role') == 'tool']
        chk('返回不一样就不唠叨', len(tms2) == 2 and all('没有新信息' not in m['content'] for m in tms2),
            str(len(tms2)))
        chk('点破不改变工具真返回的内容', tms2 and tms2[0]['content'].startswith('{"issues"'),
            (tms2[0]['content'][:20] if tms2 else ''))
    finally:
        llm._post = saved


def test_actor_headers():
    """身份头里不许有非 latin-1 的字节。钉住 2026-10-15 那次"整个服务哑火一天":

    出站头带上 `X-Actor-Name: 赵明远`,requests 在**发包之前**抛
    `UnicodeEncodeError: 'latin-1' codec can't encode characters in position 0-2`,
    于是 coo→ERP 的每一次取数全灭 —— 而异常在 requests 内部抛,工具层把它吞成
    `{'error': …}` 交给模型,界面上只看到"查询工具报错了"。定时派工没事,正因为
    它的 actor 叫 `soai`,纯 ASCII。
    """
    import identity

    print('身份头')
    a = identity.Actor(email='zhao.mingyuan@example.com', name='赵明远',
                       roles=frozenset({'admin', 'procurement'}), surface='feishu')
    h = identity.outbound_headers(a, {'X-COO-Caller': 'coo'})
    bad = []
    for k, v in h.items():
        try:
            f'{k}: {v}'.encode('latin-1')
        except UnicodeEncodeError:
            bad.append(k)
    chk('每个出站头都能按 latin-1 发出', not bad, str(bad or h.get('X-Actor-Name')))

    back = identity.Actor.from_headers(h)
    chk('中文姓名往返不变形', back.name == '赵明远', repr(back.name))
    chk('邮箱 / 角色 / surface 往返不变', (back.email, sorted(back.roles), back.surface) ==
        ('zhao.mingyuan@example.com', ['admin', 'procurement'], 'feishu'),
        f'{back.email} {sorted(back.roles)} {back.surface}')

    # 对照:纯 ASCII 的值不许被动(不然 ERP 那边的老读方要对着一串 %XX 解析)
    a2 = identity.Actor(email='a@x.com', name='Yan', roles=frozenset({'admin'}), surface='erp')
    h2 = identity.outbound_headers(a2)
    chk('ASCII 姓名不编码', h2.get('X-Actor-Name') == 'Yan', str(h2.get('X-Actor-Name')))
    chk('ASCII 往返也不变', identity.Actor.from_headers(h2).name == 'Yan')

    # 真发一次?不用 —— 会炸的就是 "按 latin-1 编码" 这一步,上面已经编过一遍了。
    import requests
    try:
        requests.Request('GET', 'http://127.0.0.1:1/x', headers=h).prepare()
        prepared = True
    except Exception as e:
        prepared = False
        print('   requests 预处理就炸了:', e)
    chk('requests 能接受这份头', prepared)


def test_feishu_event():
    """`/feishu/event` 的每一条分支。

    这个入口原本是**全盲**的:coo 的 gunicorn 没开访问日志,分支之间又只用状态码
    区分,于是「飞书根本没把事件发过来」和「发过来了、被我们 403 掉了」在线上长得
    一模一样 —— 「给机器人发私聊它不回」就是卡在这里查不下去的。所以要钉住三件事:

      1) 每个分支都有**约定的**应答(飞书只认它认的那几种,别把重试变成风暴);
      2) 每个分支都留一行日志(直接抓 stdout 断言,**日志本身是交付物**);
      3) 鉴权那道门真的挡得住,而且**一个字都不许把收到的 token 打出来**。
    """
    print('=== 16) /feishu/event:每条分支都留痕,但不许漏 token ===')
    import io
    import time
    import contextlib
    import app as coo_app

    seen = []
    saved_handle = coo_app._handle_message
    saved_vtok = os.environ.get('FEISHU_VERIFICATION_TOKEN')
    saved_seen = dict(coo_app._seen_events)
    coo_app._handle_message = lambda eid, ev: seen.append((eid, ev))
    os.environ['FEISHU_VERIFICATION_TOKEN'] = 'tok-for-test'
    coo_app._seen_events.clear()

    def call(payload):
        """调一次并把 stdout 抓回来 —— 这一轮断言的就是那几行日志。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = coo_app.app.test_client().post('/feishu/event', json=payload)
        return r, buf.getvalue()

    def ev(eid='ev-1', tok='tok-for-test', et='im.message.receive_v1'):
        return {'header': {'event_id': eid, 'token': tok, 'event_type': et},
                'event': {'message': {'chat_id': 'oc_x', 'message_id': 'om_x',
                                      'chat_type': 'p2p', 'message_type': 'text',
                                      'content': '{"text":"你好"}'}}}

    try:
        # 1) 配 URL 时的握手:必须原样回 challenge,否则飞书那边根本存不下这个地址。
        r, log = call({'type': 'url_verification', 'challenge': 'ch-1'})
        chk('url_verification 回 challenge', r.status_code == 200
            and (r.get_json() or {}).get('challenge') == 'ch-1', str(r.get_json())[:60])
        chk('url_verification 留了日志', 'url_verification' in log, log.strip()[:80])

        # 2) token 不匹配:403,不派发,而且日志里**不能有那个 token 的值**。
        r, log = call(ev(tok='wrong-token-value-1234'))
        chk('token 不匹配回 403', r.status_code == 403, str(r.get_json())[:60])
        chk('token 不匹配不派发', seen == [], str(seen)[:60])
        # 长度是**唯一**能区分"配错了另一个 token"(长度不同)和"别的原因"的线索,
        # 而值本身是凭据 —— 所以这一行要同时断言"有长度"和"没有值"。
        chk('token 不匹配留了日志(含两边长度)',
            '不匹配' in log and '长度=' in log, log.strip()[:110])
        chk('日志里没有收到的 token 值', 'wrong-token-value-1234' not in log, log.strip()[:110])

        # 3) 收到了但类型不关心:回 200 code 0(回 4xx 会让飞书重投到天荒地老)。
        r, log = call(ev(et='im.chat.updated_v1'))
        chk('不关心的类型回 200 / code 0', r.status_code == 200
            and (r.get_json() or {}).get('code') == 0, str(r.get_json())[:60])
        chk('不关心的类型留了日志', '类型不关心' in log, log.strip()[:110])

        # 4) 正常一条:回 200,派发一次,并且"收到"这行必须有。
        r, log = call(ev())
        chk('正常事件回 200 / code 0', r.status_code == 200
            and (r.get_json() or {}).get('code') == 0, str(r.get_json())[:60])
        for _ in range(40):                      # 处理线程是异步起的,等一下
            if seen:
                break
            time.sleep(0.05)
        chk('正常事件派发了一次', len(seen) == 1, f'{len(seen)} 次')
        chk('正常事件留了日志', '收到飞书消息事件' in log, log.strip()[:110])

        # 5) 同一条 event_id 再投一次:飞书会重投,不能变成第二条消息。
        r, log = call(ev())
        chk('重复投递不再派发', len(seen) == 1, f'{len(seen)} 次')
        chk('重复投递留了日志', '又投了一次' in log, log.strip()[:110])

        # 6) 空 body:不能 500 —— 500 会让飞书重投,而我们这边连原因都看不见。
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = coo_app.app.test_client().post('/feishu/event', data='',
                                               content_type='application/json')
        chk('空 body 不炸', r.status_code == 200, f'HTTP {r.status_code}')
        chk('空 body 留了日志', '空 body' in buf.getvalue(), buf.getvalue().strip()[:80])
    finally:
        coo_app._handle_message = saved_handle
        coo_app._seen_events.clear()
        coo_app._seen_events.update(saved_seen)
        if saved_vtok is None:
            os.environ.pop('FEISHU_VERIFICATION_TOKEN', None)
        else:
            os.environ['FEISHU_VERIFICATION_TOKEN'] = saved_vtok


def main():
    test_write_gate()
    print()
    test_build()
    print()
    test_render()
    print()
    test_evening_render()
    test_contact_cadence()
    print()
    test_live_shapes()
    print()
    test_delivery()
    print()
    test_open_id_fallback()
    print()
    test_jobs()
    print()
    print()
    test_scheduler()
    print()
    test_directory_guard()
    print()
    test_alias()
    print()
    test_directory_cache()
    test_no_email_colleague()
    print()
    test_routes()
    print()
    test_receipt_ledger()
    print()
    test_receipt_correlate()
    print()
    test_receipt_judge_cache()
    print()
    test_receipt_render_rules()
    print()
    test_tool_loop()
    print()
    test_actor_headers()
    print()
    test_feishu_event()
    print()
    if FAIL:
        print(f'有 {len(FAIL)} 项没过: ' + ', '.join(FAIL))
        return 1
    # 报一下闸拦了多少次:数字大不是问题(测试本来就在跑真发路径),但**它必须只被闸接住**。
    # 真要出事的形态是 `_WRITES` 为空却仍然写进了库 —— 那说明有人绕开 store 直接发了请求。
    print(f'全过。(写闸拦下 {len(_WRITES)} 次写库调用 —— 一次请求都没发出去)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
