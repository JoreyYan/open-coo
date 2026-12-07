# -*- coding: utf-8 -*-
"""自检:跑一遍就知道这个服务接对了没有。只读,不写业务数据,不打印任何密钥。

用法(在 coo/ 目录下):
    python selftest.py
环境变量从进程环境读;本地调试时由 .env 提供(仓库根目录)。
"""
import os
import sys
import pathlib

# 本地调试:允许从仓库根目录的 .env 取(线上是 Railway 注入的进程环境)
_ROOT = pathlib.Path(__file__).resolve().parent.parent
_ENV = _ROOT / '.env'
if _ENV.exists():
    for _l in _ENV.read_text(encoding='utf-8', errors='ignore').splitlines():
        _l = _l.strip()
        if _l and not _l.startswith('#') and '=' in _l:
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

import llm
import feishu
import store
import identity
import policy

FAIL = []


def line(ok, name, detail=''):
    print(('  [OK]  ' if ok else '  [!!]  ') + f'{name:<26} {detail}')
    if not ok:
        FAIL.append(name)


print('=== soai-coo 自检 ===')

# 1) 模型 key 与真实模型名
line(llm.ok(), 'DEEPSEEK_API_KEY', '已配置' if llm.ok() else '缺失')
available = []
if llm.ok():
    try:
        available = llm.models()
        line(True, 'GET /v1/models', ', '.join(available))
        line(llm.MODEL in available, 'COO_MODEL 在列表里',
             f'{llm.MODEL}' + ('' if llm.MODEL in available else f'  ← 不在 {available} 里,换一个'))
        line(llm.FAST_MODEL in available, 'COO_FAST_MODEL 在列表里', llm.FAST_MODEL)
    except Exception as e:
        line(False, 'GET /v1/models', str(e)[:120])

# 2) 纯文本 + JSON 模式
if llm.ok():
    try:
        txt = llm.complete_text('回答两个字:收到', max_tokens=200)
        line(bool(txt), '纯文本补全(thinking 关)', repr(txt[:30]))
    except Exception as e:
        line(False, '纯文本补全(thinking 关)', str(e)[:160])
    try:
        # thinking 开着 + 小 max_tokens → 正文为空,应该报错而不是静默返回空串
        llm.complete_text('用一百字说明什么是磁性元件', max_tokens=30, thinking=True)
        line(False, '空正文能被发现', '本该报错却返回了内容')
    except RuntimeError as e:
        line('吃光' in str(e) or 'max_tokens' in str(e), '空正文能被发现', str(e)[:70])
    except Exception as e:
        line(False, '空正文能被发现', str(e)[:120])
    try:
        j = llm.complete_json('返回一个 json:{"ok": true, "who": "soai"}', max_tokens=100)
        line(isinstance(j, dict) and j.get('ok') is True, 'JSON 模式', repr(j)[:80])
    except Exception as e:
        line(False, 'JSON 模式', str(e)[:120])

# 3) 工具循环:给一个假工具,看它会不会被调用
if llm.ok():
    called = []

    def _fake(name, args):
        called.append((name, args))
        return {'code': args.get('code'), 'stock': 1234}

    tools = [{'name': 'get_stock', 'description': '查某个料号的库存',
              'input_schema': {'type': 'object', 'properties': {'code': {'type': 'string'}},
                               'required': ['code']}}]
    try:
        final, used = llm.chat_with_tools('你是 ERP 助手', [{'role': 'user', 'content': '查一下料号 ZZ-H2500031 的库存'}],
                                          tools, _fake, max_steps=4, max_tokens=300)
        line('get_stock' in used, '工具循环', f'调用={used} 参数={called}')
        line(bool(final), '工具后仍给出回答', repr((final or '')[:60]))
    except Exception as e:
        line(False, '工具循环', str(e)[:160])

    # 3b) 流式:侧边栏和飞书@都走这条。**最容易写错的一块** ——
    #     DeepSeek 的 tool_calls 是分片 delta(arguments 是字符串片段),不按 index
    #     累积拼完就 json.loads 会炸;thinking 模式下 reasoning_content 也得累积回传。
    called2 = []
    events = []
    try:
        final2, used2 = llm.chat_with_tools(
            '你是 ERP 助手', [{'role': 'user', 'content': '查一下料号 ZZ-H2500031 的库存,一句话回答'}],
            tools, lambda n, a: (called2.append((n, a)) or {'code': a.get('code'), 'stock': 1234}),
            max_steps=4, max_tokens=300, on_event=lambda ev, d: events.append((ev, d)))
        line(used2 == ['get_stock'], '流式工具循环', f'调用={used2} 参数={called2}')
        line(sum(1 for e, _ in events if e == 'delta') >= 2, '流式分片到达',
             f'delta={sum(1 for e, _ in events if e == "delta")} 事件总数={len(events)}')
        line(any(e == 'tool' for e, _ in events) and any(e == 'tool_done' for e, _ in events),
             '流式工具事件', str([e for e, _ in events][:8]))
        line(bool(final2), '流式后仍给出回答', repr((final2 or '')[:60]))
    except Exception as e:
        line(False, '流式工具循环', str(e)[:200])

# 4) 飞书
try:
    cs = feishu.chats()
    line(True, '飞书群列表', f'{len(cs)} 个群')
except Exception as e:
    line(False, '飞书群列表', str(e)[:120])

# 5) Supabase 表
line(store.ok(), 'SUPABASE 凭据', '已配置' if store.ok() else '缺失')
for t in ('coo_memory', 'harness_task', 'feishu_msg', 'feishu_poll', 'ai_inquiry', 'ai_schedule',
          'coo_dm_log', 'coo_p2p', 'coo_open_item'):
    try:
        store.select(t, {'select': '*', 'limit': '1'})
        line(True, f'表 {t}', '存在')
    except Exception as e:
        line(False, f'表 {t}', f'不可用(要跑 backend/sql/… 建表): {str(e)[:70]}')

# 6) 隔离地基本身:这几条不过,后面全是漏的
line(bool(identity.SERVICE_KEY) or os.getenv('COO_ALLOW_NO_KEY', '0') == '1', 'COO_KEY 已配置',
     '已配置' if identity.SERVICE_KEY else '缺失 → 所有请求会被拒(本地调试可设 COO_ALLOW_NO_KEY=1)')
try:
    identity.Actor.from_headers({'X-Actor-Surface': 'erp'})
    line(False, 'erp 缺邮箱要炸', '本该抛异常却放过了')
except ValueError:
    line(True, 'erp 缺邮箱要炸', '已抛(不给匿名兜底)')
anon = identity.Actor(surface='feishu')
admin = identity.Actor(email='a@b.c', name='管理员', roles=frozenset({'admin'}), surface='erp')
staff = identity.Actor(email='c@d.e', name='同事', roles=frozenset(), surface='erp')
line(policy.allowed('read_feishu_doc', {'url': 'https://x.feishu.cn/sheets/sht123'}, admin)[0] is False,
     '文档闸门(表格被拒)', '/sheets/ 已挡')
line(policy.allowed('read_feishu_doc', {'url': 'https://x.feishu.cn/docx/abc'}, admin)[0] is True,
     '文档闸门(普通文档放行)', '')
line(policy.allowed('ask_colleague', {'to': 'x', 'question': 'y'}, anon)[0] is False,
     '匿名不能发起问询', '已拒')
line(policy.allowed('send_group_message', {'text': 'hi'}, staff)[0] is False,
     '侧边栏不能发群', '已拒')
line(policy.allowed('search_messages', {'keyword': 'x'}, staff)[2] is not None,
     '非 admin 搜群被收窄', '已收到主群')
line(policy.allowed('没登记过的工具', {}, admin)[0] is False, '未登记工具默认拒绝', '已拒')

print()
if FAIL:
    print('有 %d 项没过: %s' % (len(FAIL), ', '.join(FAIL)))
    sys.exit(1)
print('全部通过。')
