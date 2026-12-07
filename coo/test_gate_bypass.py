# -*- coding: utf-8 -*-
"""回归:安全审查报出来的三条绕过,逐条钉住。

跑法:
    cd coo && COO_ALLOW_NO_KEY=1 PYTHONIOENCODING=utf-8 python test_gate_bypass.py

三条都是**实测复现过**的,不是理论风险:
  1) body 里写 surface/email/roles 能改身份 → `{"surface":"system"}` 打开 policy 的
     "system 全放行"分支,群搜索不再收窄、任务不再按 owner 过滤。
  2) read_feishu_doc 只查链接拼法,而 erp.feishu_doc_text 认不出链接就把输入当 token 用
     → 贴一串裸 token 绕过整张黑名单。
  3) /feishu/event 在 OPEN_ROUTES 里(没有 X-COO-Key),没配 VERIFICATION_TOKEN 时
     **完全不校验** → 拿公开通讯录里的 open_id 伪造任意人(含 admin)。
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

import policy  # noqa: E402
import identity  # noqa: E402

FAIL = []


def chk(name, cond, detail=''):
    print(f"  [{'OK' if cond else '!!'}]  {name}{'  ' + detail if detail else ''}")
    if not cond:
        FAIL.append(name)


def main():
    print('=== 绕过回归 ===')

    # --- 1) body 不能改身份 ---
    for mod in ('app',):
        sys.modules.pop(mod, None)
    import app as coo_app

    c = coo_app.app.test_client()
    # COO_KEY 现在配上了(在 .env 里),所以过闸要带正确 key。
    # 注意:这正说明闸门是开的 —— 下面这些请求都是"拿着服务密钥"的调用方在试,
    # 已经是**能被信任的边界之内**了,它们仍然不该能改身份。
    K = {'X-COO-Key': identity.SERVICE_KEY}

    r = c.post('/chat', json={'text': 'hi', 'surface': 'system', 'email': 'boss@x.com',
                              'roles': 'admin'}, headers=K)
    chk('body 里写 surface 不再算数', r.status_code == 400,
        f'实际 {r.status_code}(期望 400 缺身份)—— {r.data[:120]}')

    # 身份只在头部:头部说 erp 就是 erp,body 说 system 也没用
    with coo_app.app.test_request_context(
            '/', headers={'X-Actor-Surface': 'erp', 'X-Actor-Email': 'a@x.com'}):
        a = coo_app._actor_from_headers(default_system=False)
        chk('身份取自头部', a.surface == 'erp' and a.email == 'a@x.com',
            f'surface={a.surface} email={a.email}')
    chk('_actor_from_headers 已不收 body', 'body' not in coo_app._actor_from_headers.__code__.co_varnames,
        str(coo_app._actor_from_headers.__code__.co_varnames[:3]))

    # 头部没有 roles → 不是 admin。这条挡的是"roles 从 body 冒出来"
    with coo_app.app.test_request_context(
            '/', headers={'X-Actor-Surface': 'erp', 'X-Actor-Email': 'a@x.com'}):
        a2 = coo_app._actor_from_headers(default_system=False)
        chk('不会凭空是 admin', not a2.is_admin, f'roles={a2.roles}')

    # --- 2) 文档闸门是白名单 ---
    ok_cases = ['https://x.feishu.cn/docx/AbCdEf123', 'https://x.feishu.cn/docs/AbCdEf123',
                'https://x.feishu.cn/file/AbCdEf123', 'https://x.feishu.cn/wiki/AbCdEf123',
                'https://x.feishu.cn/sheets/AbCdEf123', 'https://x.feishu.cn/base/AbCdEf123']
    bad_cases = ['AbCdEf123',                                   # 裸 token:以前能绕过
                 'file:///etc/passwd', '../../etc/passwd', '']
    for u in ok_cases:
        chk(f'放行 {u.rsplit("/", 2)[-2]}/…', policy._doc_denied(u) == '', policy._doc_denied(u))
    for u in bad_cases:
        chk(f'拒绝 {u[:38] or "(空)"}', policy._doc_denied(u) != '')
    chk('裸 token 认不出类型', policy.doc_kind_of('AbCdEf123') == ('', ''))

    # --- 3) 飞书事件:没配 token 必须拒收 ---
    saved = os.environ.pop('FEISHU_VERIFICATION_TOKEN', None)
    try:
        r = c.post('/feishu/event', json={
            'header': {'event_type': 'im.message.receive_v1', 'event_id': 'x', 'token': 'anything'},
            'event': {'sender': {'sender_id': {'open_id': 'ou_fake'}},
                      'message': {'chat_id': 'oc_x', 'message_id': 'm1', 'chat_type': 'p2p',
                                  'message_type': 'text', 'content': '{"text":"hi"}'}}})
        chk('没配 token 时拒收事件', r.status_code == 503, f'实际 {r.status_code}')
    finally:
        if saved is not None:
            os.environ['FEISHU_VERIFICATION_TOKEN'] = saved

    os.environ['FEISHU_VERIFICATION_TOKEN'] = 'tok-secret'
    r = c.post('/feishu/event', json={
        'header': {'event_type': 'im.message.receive_v1', 'event_id': 'y', 'token': 'wrong'},
        'event': {'sender': {'sender_id': {'open_id': 'ou_fake'}}, 'message': {}}})
    chk('配了 token 后错 token 被拒', r.status_code == 403, f'实际 {r.status_code}')
    r = c.post('/feishu/event', json={'type': 'url_verification', 'challenge': 'c1'})
    chk('url_verification 仍能应答(否则后台配不上)', r.status_code == 200
        and (r.get_json() or {}).get('challenge') == 'c1', str(r.data[:80]))

    print()
    if FAIL:
        print(f'有 {len(FAIL)} 项没过: ' + ', '.join(FAIL))
        return 1
    print('全过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
