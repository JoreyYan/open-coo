# -*- coding: utf-8 -*-
"""工位软件的凭据:`X-Ingest-Token`。

工位软件(变压器测试、拉载、局放)不是员工登录,它们各自带一枚**工位令牌**,
令牌值配在服务器环境变量里,打包进工位软件的本地配置(不进代码仓库)。

    PRODUCTION_INGEST_TOKEN   变压器测试软件(autotest)直推测试记录
    LOADTEST_INGEST_TOKEN     拉载软件(module-test)
    PDTEST_INGEST_TOKEN       局放软件(pd-workstation)

局放软件另有**每台工位自己的同步码**(`X-PD-Channel` + `X-PD-Key`,ERP 生成、可单独撤销),
接口写 `pd_channel=True` 时也认它 —— 这比共享令牌好,局放工位不需要再分发新密钥。

接口用 `station_guard(...)` 写明认哪几枚令牌。判定:

    - 带对了任意一枚                → 放行
    - 员工登录 / 助手 / 管理脚本    → 放行(ERP 页面、SOAI 助手也会读这些接口)
    - 这些令牌**一枚都还没配**      → 过渡期:总闸是 log 档时放行(总闸已记一笔 anon-on-self),
                                      enforce 档时拒绝 —— 公开版默认 enforce、没配令牌就是关着的;
                                      私有配置 STATION_OPEN_WITHOUT_TOKEN=1 时 enforce 档也放行(过渡期)
    - 其余(配了令牌却没带或带错)    → 401

换句话说:**在服务器上配上某枚令牌的那一刻,对应的接口就开始认真查**。
所以上线顺序是:先发带令牌的工位软件 → 看总闸日志里 anon-on-self 归零 → 再在服务器上配令牌。
"""
from __future__ import annotations

import hmac
import os

from flask import jsonify, request

HEADER = 'X-Ingest-Token'
ALL = ('PRODUCTION_INGEST_TOKEN', 'LOADTEST_INGEST_TOKEN', 'PDTEST_INGEST_TOKEN')


def _given():
    return (request.headers.get(HEADER) or request.args.get('token') or '').strip()


def _configured(envs):
    return [v for v in ((os.getenv(e) or '').strip() for e in envs) if v]


def token_ok(*envs):
    """带来的工位令牌对不对上 envs 里任意一枚(没配的不算)。"""
    given = _given()
    return bool(given) and any(hmac.compare_digest(given.encode(), t.encode())
                               for t in _configured(envs or ALL))


def _pd_channel_ok():
    if not request.headers.get('X-PD-Channel'):
        return False
    try:
        from pd_recipes_api import _channel
        _channel()
        return True
    except Exception:
        return False


def _identified():
    """员工登录、SOAI 助手、代理工具、管理脚本 —— 同总闸的认法。"""
    import auth_gate
    try:
        auth_gate.identify()
        return True
    except Exception:
        return False


def allowed(*envs, pd_channel=False):
    """→ True 放行 / False 拒绝。见模块说明。"""
    envs = envs or ALL
    if token_ok(*envs):
        return True
    if pd_channel and _pd_channel_ok():
        return True
    if _identified():
        return True
    if not _configured(envs):
        import auth_gate
        return auth_gate.mode() != 'enforce' or _open_without_token()
    return False


def _open_without_token():
    """私有配置 STATION_OPEN_WITHOUT_TOKEN=1:令牌还没配时,enforce 档也放行工位接口。
    给"后端已经切到拦截、工位软件还没发带令牌的版本"的过渡期用;公开版不设,没配令牌就是关着的。"""
    import site_config
    return site_config.get('STATION_OPEN_WITHOUT_TOKEN').strip() == '1'


def station_guard(*envs, pd_channel=False):
    """接口开头调用:返回 None 放行,返回 401 响应就地结束。"""
    if allowed(*envs, pd_channel=pd_channel):
        return None
    resp = jsonify(ok=False, success=False, error='工位凭据无效或缺失')
    resp.status_code = 401
    return resp
