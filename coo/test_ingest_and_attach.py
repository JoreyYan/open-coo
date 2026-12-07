# -*- coding: utf-8 -*-
"""回归:飞书那句“把刚刚的 8D 报告挂到相应的品质议题上”暴露出来的三层问题,逐条钉住。

跑法(不碰生产库、不发飞书、不调 LLM —— 全部打桩):
    cd coo && PYTHONIOENCODING=utf-8 python test_ingest_and_attach.py

实测背景:2026-10-14 群里 @soai 说了那句话,回复是「（步骤太多,先到这里）」。查下来:
  1) ingest.poll_one 用了 time.time() 却没 import time → 群消息入库**一次都没成功过**,
     台账 feishu_msg 长期为空,于是 search_messages / list_group_files 对所有群恒空;
  2) 入库和"发消息"的定时任务共用一个 COO_SCHED 开关,为了防双发派工关掉它,
     顺带把入库也关了 → 第 1 条永远暴露不出来;
  3) 工具集里没有任何一个能写品质议题附件(ERP 早有 upload-file,coo 没有对应的口)
     → 即使台账是满的,那句话也做不到;
  4) 步数用尽时 llm.chat_with_tools 直接返回一句占位符,用户拿不到任何信息。
"""
import os
import pathlib
import sys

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

FAIL = []


def chk(name, cond, detail=''):
    print(f"  [{'OK' if cond else '!!'}]  {name}{'  ' + detail if detail else ''}")
    if not cond:
        FAIL.append(name)


# ---------------------------------------------------------------- 1) 入库不再 NameError
def test_ingest_runs():
    print('=== 1) 群消息入库能跑(以前必炸 NameError) ===')
    import ingest
    import store

    saved = (ingest.feishu.messages, store.poll_state, store.poll_save, store.upsert_msgs,
             ingest.feishu.members)
    ingest.feishu.messages = lambda *a, **k: []
    ingest.feishu.members = lambda *a, **k: []
    store.poll_state = lambda *a, **k: None
    store.poll_save = lambda *a, **k: None
    store.upsert_msgs = lambda *a, **k: 0
    try:
        r = ingest.poll_one('oc_test', '测试群')
    except NameError as e:
        chk('poll_one 不抛 NameError', False, str(e))
        return
    finally:
        (ingest.feishu.messages, store.poll_state, store.poll_save, store.upsert_msgs,
         ingest.feishu.members) = saved
    chk('poll_one 跑通并返回结构', isinstance(r, dict) and 'added' in r, str(r))
    chk('ingest 模块里 import 了 time', hasattr(ingest, 'time'))


# ------------------------------------------------- 2) 入库与"发消息"的定时任务解耦
def test_scheduler_split():
    print('=== 2) COO_SCHED=0 只关"会发消息的",不再连带关掉入库 ===')
    import app as coo_app

    def ids(env):
        old = {k: os.environ.get(k) for k in ('COO_SCHED', 'COO_INGEST')}
        os.environ.update(env)
        coo_app._sched = None
        try:
            coo_app.start_scheduler()
            s = coo_app._sched
            out = sorted(j.id for j in s.get_jobs()) if s else []
            return out
        finally:
            if coo_app._sched:
                coo_app._sched.shutdown(wait=False)
            coo_app._sched = None
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    # 防双发派工只需要关后者 —— 入库必须照跑,否则台账永远是空的
    got = ids({'COO_SCHED': '0', 'COO_INGEST': '1'})
    chk('COO_SCHED=0 → 只剩 poll 在跑', got == ['poll'], str(got))

    got = ids({'COO_SCHED': '1', 'COO_INGEST': '0'})
    chk('COO_INGEST=0 → 没有 poll,其余照常', 'poll' not in got and 'morning' in got, str(got))

    got = ids({'COO_SCHED': '1', 'COO_INGEST': '1'})
    chk('都开 → 5 个任务全在', got == ['evening', 'morning', 'poll', 'schedule', 'watch'], str(got))

    os.environ['COO_SCHED'] = '0'
    os.environ['COO_INGEST'] = '0'
    coo_app._sched = None
    coo_app.start_scheduler()
    chk('都关 → 不起调度器', coo_app._sched is None)
    os.environ.pop('COO_SCHED', None)
    os.environ.pop('COO_INGEST', None)


# --------------------------------------------- 3) 步数用尽时要有内容,不是占位符
def test_tool_budget_wrapup():
    print('=== 3) 步数用尽 → 再开一轮收口,别再回「（步骤太多…）」 ===')
    import llm

    def fake_post(path, body):
        # 收口那一轮没有 tools,而且末尾会多一条 user 提示
        has_tools = 'tools' in body
        if has_tools:
            return {'choices': [{'finish_reason': 'tool_calls', 'message': {
                'role': 'assistant', 'content': '',
                'tool_calls': [{'id': 'c1', 'type': 'function',
                                'function': {'name': 'list_group_files', 'arguments': '{}'}}]}}]}
        return {'choices': [{'finish_reason': 'stop', 'message': {
            'role': 'assistant', 'content': '台账里没有 8D,入库还没跑过'}}]}

    saved = llm._post
    llm._post = fake_post
    try:
        txt, used = llm.chat_with_tools('sys', [{'role': 'user', 'content': '挂 8D'}], [{'name': 'x'}],
                                        lambda n, a: {'ok': True}, max_steps=2, max_tokens=100)
    finally:
        llm._post = saved
    chk('收口内容出现在回复里', '台账里没有 8D' in txt, repr(txt[:80]))
    chk('不再出现"步骤太多"占位符', '步骤太多' not in txt)
    chk('工具确实被调过', used.count('list_group_files') == 2, str(used))

    # 收口那一轮自己也失败时,至少要退回"已有内容 + 一句人话",不能是空壳
    def boom(path, body):
        if 'tools' in body:
            return fake_post(path, body)
        raise RuntimeError('模拟收口失败')

    llm._post = boom
    try:
        txt2, _ = llm.chat_with_tools('sys', [{'role': 'user', 'content': 'x'}], [{'name': 'x'}],
                                      lambda n, a: {}, max_steps=1, max_tokens=100)
    finally:
        llm._post = saved
    chk('收口失败时给出可读的兜底', '再说一句我接着查' in txt2 and '步骤太多' not in txt2, repr(txt2[:80]))


# ------------------------------------------------ 4) 新工具:往品质议题挂群里的文件
def _fake_agent_env():
    import agent
    return agent


def test_attach_tool():
    print('=== 4) attach_file_to_issue ===')
    import agent
    import erp
    import store
    import feishu
    import identity

    ISSUE = {'id': '11111111-2222-3333-4444-555555555555', 'issue_no': 'QI-20260922-001',
             'status': '开启', 'files': []}
    ROW = {'chat': '主群', 'sender': '赵明远', 'name': '8D报告.xlsx', 'at': '2026-10-14 22:00',
           'message_id': 'om_1', 'files': [{'file_name': '8D报告.xlsx', 'file_key': 'fk_1', 'kind': 'file'}]}
    ctx = {'actor': identity.Actor(email='zhao.mingyuan@example.com', name='赵明远', surface='feishu')}

    saved = (erp.quality_issue_by_no, store.group_files, feishu.download, erp.quality_issue_attach)

    def reset(issue=None, rows=None, dl=(b'data', None), up=None):
        erp.quality_issue_by_no = lambda no: (dict(issue) if issue else None)
        store.group_files = lambda *a, **k: (rows or [])
        feishu.download = lambda *a, **k: dl
        erp.quality_issue_attach = up or (lambda *a, **k: {'success': True, 'files': [{'title': '8D报告.xlsx'}]})

    try:
        reset(ISSUE, [ROW])
        r = agent._attach_file_to_issue({'issue_no': 'QI-20260922-001', 'file_name': '8D'}, ctx, None)
        chk('正常挂上', r.get('ok') and r.get('file') == '8D报告.xlsx', str(r)[:120])

        # 议题号错 → 不猜,报错让人核对
        reset(None, [ROW])
        r = agent._attach_file_to_issue({'issue_no': 'QI-不存在', 'file_name': '8D'}, ctx, None)
        chk('议题号对不上就报错', '没有 QI-不存在 这条议题' in (r.get('error') or ''), str(r)[:100])

        # 议题已关闭 → 要明说"关了",不能含糊成"没找到"(否则模型会去翻看不见已关闭的列表)
        reset({'id': ISSUE['id'], 'issue_no': ISSUE['issue_no'], 'status': '关闭', 'files': []}, [ROW])
        r = agent._attach_file_to_issue({'issue_no': 'QI-20260922-001', 'file_name': '8D'}, ctx, None)
        chk('已关闭的议题明说已关闭', '已关闭' in (r.get('error') or ''), str(r)[:110])

        # 台账里没有 → 说清"要等入库"
        reset(ISSUE, [])
        r = agent._attach_file_to_issue({'issue_no': 'QI-20260922-001', 'file_name': '8D'}, ctx, None)
        chk('台账空时提示等入库', '入库' in (r.get('error') or ''), str(r)[:100])

        # 同名文件多份 → 不猜,回候选
        two = [ROW, {**ROW, 'sender': '冯岩', 'message_id': 'om_2',
                     'files': [{'file_name': '8D报告(恒通).xlsx', 'file_key': 'fk_2', 'kind': 'file'}]}]
        reset(ISSUE, two)
        r = agent._attach_file_to_issue({'issue_no': 'QI-20260922-001', 'file_name': '8D'}, ctx, None)
        chk('多份候选时要求人选', r.get('need_choice') and len(r.get('candidates') or []) == 2, str(r)[:110])

        # 已经挂过 → 不重复挂
        reset({'id': ISSUE['id'], 'issue_no': ISSUE['issue_no'], 'status': '开启',
               'files': [{'title': '8D报告.xlsx', 'file_url': 'u'}]}, [ROW])
        r = agent._attach_file_to_issue({'issue_no': 'QI-20260922-001', 'file_name': '8D'}, ctx, None)
        chk('同名不重复挂', r.get('already') is True, str(r)[:110])

        # 下载失败 → 如实说,不要假装挂上了
        reset(ISSUE, [ROW], dl=(None, 'code=234037 超过飞书大小上限'))
        r = agent._attach_file_to_issue({'issue_no': 'QI-20260922-001', 'file_name': '8D'}, ctx, None)
        chk('下载失败如实报错', '234037' in (r.get('error') or ''), str(r)[:110])

        # 上传被 ERP 拒 → 透传 ERP 的错
        reset(ISSUE, [ROW], up=lambda *a, **k: {'success': False, 'error': '议题不存在'})
        r = agent._attach_file_to_issue({'issue_no': 'QI-20260922-001', 'file_name': '8D'}, ctx, None)
        chk('上传失败透传原因', '挂附件失败' in (r.get('error') or ''), str(r)[:110])
    finally:
        (erp.quality_issue_by_no, store.group_files, feishu.download, erp.quality_issue_attach) = saved


# ------------------------- 4b) 挂附件得在"这句话所在的群"里找,不能只搜主群
def test_attach_group_scope():
    print('=== 4b) 附件不在主群时也要找得到 ===')
    import agent
    import erp
    import store
    import feishu
    import identity

    ISSUE = {'id': '11111111-2222-3333-4444-555555555555', 'issue_no': 'QI-20260922-001',
             'status': '开启', 'files': []}
    X = 'oc_22kw'          # 实测里那份 8D 就发在这个群,不在主群
    MH = feishu.MAIN_CHAT_ID
    FILE = {'file_name': '8D报告.pptx', 'file_key': 'fk_1', 'kind': 'file'}

    def row(mid='om_1', chat='22KW 变压器'):
        return {'chat': chat, 'sender': '赵明远', 'name': '8D报告.pptx', 'at': 't',
                'message_id': mid, 'files': [dict(FILE)]}

    calls = []

    def fake_group_files(kw=None, days=90, limit=30, chat_id=None):
        calls.append(chat_id)
        if chat_id == X:
            return [row()]
        if chat_id == MH:
            # 同一个群同一个文件不会两遍;但主群也有一份**同样的**(同 message_id)用来验去重
            return [row()]
        return []

    saved = (erp.quality_issue_by_no, store.group_files, feishu.download, erp.quality_issue_attach)
    erp.quality_issue_by_no = lambda no: dict(ISSUE)
    store.group_files = fake_group_files
    feishu.download = lambda *a, **k: (b'data', None)
    erp.quality_issue_attach = lambda *a, **k: {'success': True, 'files': [{'title': '8D报告.pptx'}]}
    try:
        # 不是 admin:政策收窄到主群 —— 但这句话是在「22KW 变压器」群说的,那个群也得搜
        a = identity.Actor(email='zhao.mingyuan@example.com', name='赵明远', surface='feishu')
        ctx = {'actor': a, 'chat_id': X}
        calls.clear()
        r = agent.run_tool('attach_file_to_issue',
                           {'issue_no': ISSUE['issue_no'], 'file_name': '8D'}, ctx)
        chk('两个群都搜了(主群是政策给的下限,来话的群补上)', calls == [X, MH], str(calls))
        chk('去重后只剩一份,不再需要人选', r.get('ok') and not r.get('need_choice'), str(r)[:110])

        # 侧边栏没有"来话的群" → 只剩政策给的主群,不能退化成全群搜
        ctx = {'actor': a, 'chat_id': None}
        calls.clear()
        r = agent.run_tool('attach_file_to_issue',
                           {'issue_no': ISSUE['issue_no'], 'file_name': '8D'}, ctx)
        chk('侧边栏只搜主群,不退化成全群', calls == [MH], str(calls))

        # admin 没有政策收窄 → 照旧全群搜(传 None)
        ad = identity.Actor(email='a@x.com', name='a', roles=frozenset({'admin'}), surface='erp')
        calls.clear()
        agent.run_tool('attach_file_to_issue',
                       {'issue_no': ISSUE['issue_no'], 'file_name': '8D'}, {'actor': ad, 'chat_id': None})
        chk('admin 不受限', calls == [None], str(calls))
    finally:
        (erp.quality_issue_by_no, store.group_files, feishu.download, erp.quality_issue_attach) = saved


# ------------------------------------------------------- 5) 闸门:新工具的档位
def test_policy_tier():
    print('=== 5) 闸门 ===')
    import policy
    import identity
    import feishu

    a_anon = identity.Actor(email='', name='', surface='feishu')
    ok, why, sc = policy.allowed('attach_file_to_issue', {}, a_anon)
    chk('匿名不给挂附件', not ok and '身份' in why, why)

    a_user = identity.Actor(email='zhao.mingyuan@example.com', name='赵明远', surface='feishu')
    ok, why, sc = policy.allowed('attach_file_to_issue', {}, a_user)
    chk('有身份的人可以挂', ok, why)
    chk('非 admin 的群搜索被收窄到主群', (sc or {}).get('chat_id') == feishu.MAIN_CHAT_ID, str(sc))

    a_admin = identity.Actor(email='a@x.com', name='a', roles=frozenset({'admin'}), surface='feishu')
    ok, why, sc = policy.allowed('attach_file_to_issue', {}, a_admin)
    chk('admin 不收窄', ok and sc is None, str(sc))

    chk('工具已登记在 TIER 里', policy.tier_of('attach_file_to_issue') == 'issue_file')

    # 每个 TOOLS 里的工具都必须在 policy.TIER 里有档,否则 run_tool 一律拒绝(静默废掉)
    import agent
    missing = [t['name'] for t in agent.TOOLS if policy.tier_of(t['name']) is None]
    chk('TOOLS 全部有档', not missing, str(missing))


def main():
    test_ingest_runs()
    print()
    test_scheduler_split()
    print()
    test_tool_budget_wrapup()
    print()
    test_attach_tool()
    print()
    test_attach_group_scope()
    print()
    test_policy_tier()
    print()
    if FAIL:
        print(f'有 {len(FAIL)} 项没过: ' + ', '.join(FAIL))
        return 1
    print('全过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
