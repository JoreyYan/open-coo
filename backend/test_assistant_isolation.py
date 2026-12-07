# -*- coding: utf-8 -*-
"""soai 助手侧边栏的隔离自检(不写任何业务数据)。

跑法:
    cd backend && PYTHONIOENCODING=utf-8 python test_assistant_isolation.py

**只挂 assistant 蓝图,不 import api.py** —— api.py 会拉起整个优化器链路
(sympy/tabulate/…),本地跑不动,而这里要验的是蓝图自己,不是整站。

验两件事,都无副作用:
  1) 未带登录态打每一条 assistant 路由 —— 必须 401。200 说明漏挂 @require_auth;
     500 说明在鉴权前就去摸数据库了。
  2) `_coo_headers` 必须**从零构造**,入站伪造的 X-Actor-* / X-COO-* 一个都不能透传
     —— 这是整条隔离链最容易被写错的一环:一旦透传,浏览器可以自称 admin。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flask import Flask  # noqa: E402

FAIL = []


def chk(name, cond, detail=''):
    print(f"  [{'OK' if cond else '!!'}]  {name}{'  ' + detail if detail else ''}")
    if not cond:
        FAIL.append(name)


def main():
    print('=== assistant 蓝图隔离自检 ===')
    import assistant_api as aa

    app = Flask(__name__)
    # 不要注册 Exception 处理器:那会把真 500 变成 200,正好盖掉下面要验的东西。
    app.config['PROPAGATE_EXCEPTIONS'] = False
    app.register_blueprint(aa.assistant_bp)

    routes = sorted(str(r) for r in app.url_map.iter_rules())
    chk('蓝图已注册', len(routes) >= 6, f'{len(routes)} 条路由: {routes}')

    client = app.test_client()
    for path, method in [
        ('/api/erp/assistant/sessions', 'GET'),
        ('/api/erp/assistant/sessions', 'POST'),
        ('/api/erp/assistant/inquiries', 'GET'),
        ('/api/erp/assistant/schedules', 'GET'),
    ]:
        r = client.open(path, method=method, json={})
        chk(f'{method} {path} 未登录→401', r.status_code == 401, f'实际 {r.status_code}')

    # 越权读会话:非 uuid 的 id 不能变成 500(uuid 列直接 .eq 会抛 22P02)。
    # 注意这一条在**未登录**下只能证明"闸门在解析 id 之前",因为 require_auth 先返回 401。
    # is_uuid 本身单独验(下面),真正的越权路径必须有登录态才能测,那条留给线上。
    r = client.get('/api/erp/assistant/sessions/not-a-uuid')
    chk('非 uuid id 不是 500', r.status_code == 401, f'实际 {r.status_code}')
    chk('is_uuid 挡住非 uuid', not aa.is_uuid('not-a-uuid') and aa.is_uuid('1b4e28ba-2fa1-11d2-883f-0016d3cca427'))

    # 伪造的 X-Actor-* 单独打:仍然是 401,不能因为自称 admin 就放行
    r = client.get('/api/erp/assistant/sessions',
                   headers={'X-Actor-Email': 'boss@x.com', 'X-Actor-Roles': 'admin',
                            'X-Actor-Surface': 'system', 'X-COO-Key': 'forged'})
    chk('伪造 X-Actor-* 仍被拒', r.status_code == 401, f'实际 {r.status_code}')

    # --- _coo_headers:入站 header 一律不透传 ---
    me = {'id': 'u1', 'email': 'a@x.com', 'name': '甲', 'roles': ['admin'],
          'company': 'C', 'department': 'D'}
    h = aa._coo_headers(me)
    chk('邮箱已下发', h.get('X-Actor-Email') == 'a@x.com', str(h.get('X-Actor-Email')))
    chk('surface 已下发', h.get('X-Actor-Surface') == 'erp')
    chk('角色已下发', 'admin' in (h.get('X-Actor-Roles') or ''))

    # 头里**一个非 latin-1 的字节都不能有**。姓名字段里带中文是常态(甲/赵明远…),
    # 而 requests 在发包之前就会抛 UnicodeEncodeError: 'latin-1' codec can't encode …
    # —— 侧边栏那条 /chat/stream 会**根本发不出去**,界面上却只看到"查询工具报错了"。
    # 2026-10-15 真出过,整个服务哑火一天。这里直接按 HTTP 头的规矩编码一遍来钉死它。
    bad = []
    for k, v in h.items():
        try:
            f'{k}: {v}'.encode('latin-1')
        except UnicodeEncodeError:
            bad.append(k)
    chk('每个头都能按 latin-1 发出(中文名要 percent-encode)', not bad, str(bad or h.get('X-Actor-Name')))
    chk('中文名确实被编码了,不是被丢掉', h.get('X-Actor-Name') == '%E7%94%B2', str(h.get('X-Actor-Name')))
    chk('ASCII 值不被动', h.get('X-Actor-Email') == 'a@x.com', str(h.get('X-Actor-Email')))

    with app.test_request_context(
        '/api/erp/assistant/sessions',
        headers={'X-Actor-Email': 'boss@x.com', 'X-Actor-Roles': 'admin',
                 'X-COO-Key': 'forged', 'X-Actor-Surface': 'system'},
    ):
        h2 = aa._coo_headers(me)
        chk('入站 X-Actor-Email 未透传', h2.get('X-Actor-Email') == 'a@x.com',
            str(h2.get('X-Actor-Email')))
        chk('入站 X-Actor-Roles 未透传', h2.get('X-Actor-Roles') == h.get('X-Actor-Roles'))
        chk('入站 X-Actor-Surface 未透传', h2.get('X-Actor-Surface') == 'erp')
        chk('X-COO-Key 不取自请求', h2.get('X-COO-Key') != 'forged')

    print()
    if FAIL:
        print(f'有 {len(FAIL)} 项没过: ' + ', '.join(FAIL))
        return 1
    print('全过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
