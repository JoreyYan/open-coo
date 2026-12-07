# -*- coding: utf-8 -*-
"""后端总闸:没带身份的请求,进不了业务接口。

为什么要有它
    登录墙以前只在前端页面上(`/erp` 的 layout 做跳转),后端的绝大多数接口自己不认人。
    挡住外人的只是"不知道有哪些接口"。代码一旦公开,这层遮挡就没了。
    所以规则反过来定:**默认要身份,公开的要写在名单里**。新加的接口不用记得加校验,
    忘了也是关着的。

每个接口属于三类之一
    public    名单里写明、谁都能调(登录注册本身、探活、飞书回调、设计工具、公开小工具)。
    self      有自己一套凭据、不是员工登录(供应商门户令牌、工位软件上报令牌、会议桥令牌)。
              总闸不替它们校验,由 tests/test_auth_gate.py 静态核对"每个接口确实调了自己的校验"。
    protected 其余全部。要下面任意一种身份:
                - 员工登录:`Authorization: Bearer <登录令牌>`
                  (GET/HEAD 还认 `soai_at` cookie 和 `?access_token=`,给下载链接用 ——
                   `<a href>` 带不了请求头;写操作不认 cookie,免得被跨站请求借用)
                - SOAI 助手:`X-COO-Key`
                - 代理工具:`X-SOAI-Token`(共享令牌),或研发成员的个人令牌
                  (`rd_member_token`,放在 Authorization: Bearer 或 X-SOAI-Token 里都行)
                - 管理脚本:`X-Admin-Key`

三档开关(环境变量 AUTH_GATE;没设时读私有配置 site_config.json 的 AUTH_GATE,再没有就是 enforce)
    log      只记录、不拦截。**线上当前的档位**(写在私有配置里)。日志里 `[auth-gate] would-block …` 就是
             "打开拦截后会被挡掉的请求",用来在真拦之前把名单补齐。
    enforce  拦截:没身份 401,登录服务不通 503。
    off      完全不查。只给本地排障用。
    写错的值按 enforce 处理 —— 想改配置却打错字,不该变成"悄悄不设防"。

    开源版没有私有配置,默认就是 enforce。线上切拦截:Railway 上设 AUTH_GATE=enforce(删掉即回到 log)。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time

from flask import g, jsonify, request

HEADER = 'X-Auth-Gate'          # 只有总闸自己的拒绝才带这个头,前端据此决定要不要刷新令牌重发
COOKIE = 'soai_at'              # 前端 AuthContext 写入;只在 GET/HEAD 时认

# ── 谁都能调 ────────────────────────────────────────────────────────────
# 写的是"路径段":'/api/auth' 同时放行 '/api/auth' 和 '/api/auth/…',但不放行 '/api/authx'。
PUBLIC = (
    # 探活
    '/api/health', '/api/terminal-config/health',
    '/api/loadtest/ping', '/api/pdtest/ping', '/api/erp/production/ingest/ping',
    # 登录注册本身(me / profile / signout 在各自接口里另有 require_auth)
    '/api/auth',
    '/api/supplier/login',
    # 飞书发来的:事件回调、多维表格自动化。飞书带不了我们的凭据,各接口自己验
    '/api/erp/feishu/event', '/hooks',
    # 设计工具(/ai):产品设计就是匿名可用,自带用量限制
    '/api/chat', '/api/optimize', '/api/recommend', '/api/status', '/api/results',
    '/api/usage/check', '/api/messages', '/api/sessions', '/api/session',
    '/api/config', '/api/configs', '/api/design', '/api/designs', '/api/history/designs',
    '/api/favorites', '/api/share', '/api/group-orders', '/api/pricing-strategies',
    '/api/terminal-templates', '/api/terminal-packages', '/api/terminal-layout',
    # 公开小工具(/tools)
    '/api/hg-calc', '/api/n-calc', '/api/images/batch-crop',
)

# ── 自带凭据 ────────────────────────────────────────────────────────────
# (路径段, 这是谁在用, 接口里应当出现的校验函数名)。第三项给静态测试用。
SELF_GUARDED = (
    ('/api/supplier', '供应商门户:登录后拿到的门户令牌',
     ('_auth_supplier', '_guard', '_scoped', 'save_supplier')),
    ('/api/loadtest', '拉载工位软件:X-Ingest-Token(见 station_auth)',
     ('_auth_ok',)),
    ('/api/pdtest', '局放工位软件:X-Ingest-Token,或 ERP 生成的工位同步码',
     ('_ingest_auth', '_reader_auth', '_channel')),
    ('/api/erp/production/ingest', '变压器测试软件上报:X-Ingest-Token(见 station_auth)',
     ('station_guard',)),
    ('/api/erp/software', '工位软件自更新:任一工位令牌或工位同步码',
     ('station_guard',)),
    ('/api/erp/coo', '会议桥令牌或员工登录',
     ('require_auth', '_verify_session_or_bridge_auth', '_verify_admin_bearer', '_verify_bridge_token')),
)

# 上面"自带凭据"的区域里,现在其实**没有**校验的接口(文件:函数名)。
# 这是欠账清单,不是许可;tests/test_auth_gate.py 两头都查,多一条少一条都不过。
# 12-07 清零:工位接口都调了 station_auth。过渡期(没配工位令牌、总闸 log 档)仍放行匿名工位,
# 由总闸记 anon-on-self;切 enforce 或在服务器配上令牌后就真的要凭据。
KNOWN_UNGUARDED = set()


def _under(path, base):
    return path == base or path.startswith(base + '/')


def classify(path):
    """'public' | 'self' | 'protected'。public 先判:它是 self 区域里的例外(如供应商登录)。"""
    for base in PUBLIC:
        if _under(path, base):
            return 'public'
    for base, _who, _guards in SELF_GUARDED:
        if _under(path, base):
            return 'self'
    return 'protected'


def mode():
    """环境变量 AUTH_GATE > 私有配置 site_config.json 的 AUTH_GATE > enforce。

    线上的私有配置写着 log(观察期);开源版的配置是空的,所以默认就拦。
    """
    import site_config
    m = (os.getenv('AUTH_GATE') or site_config.file_value('AUTH_GATE') or 'enforce').strip().lower()
    return m if m in ('off', 'log', 'enforce') else 'enforce'


# ── 认人 ────────────────────────────────────────────────────────────────
class Denied(Exception):
    """没有可用的身份。reason 只进日志,不回给调用方。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Upstream(Exception):
    """登录服务暂时问不到。这不是"令牌无效",不能把人登出。"""


def _same(env, given):
    want = (os.getenv(env) or '').strip()
    given = (given or '').strip()
    return bool(want) and bool(given) and hmac.compare_digest(want.encode(), given.encode())


def _bearer():
    """这次请求带来的登录令牌。写操作只认请求头。"""
    h = request.headers.get('Authorization', '')
    if h[:7].lower() == 'bearer ' and h[7:].strip():
        return h[7:].strip()
    if request.method in ('GET', 'HEAD'):
        return (request.cookies.get(COOKIE) or request.args.get('access_token') or '').strip()
    return ''


def _jwt_exp(token):
    """令牌自己写的过期时间;读不出来返回 None。**不验签**,只用来少问一次上游。"""
    try:
        seg = token.split('.')[1]
        exp = json.loads(base64.urlsafe_b64decode(seg + '=' * (-len(seg) % 4))).get('exp')
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


_auth_client = None
_lock = threading.Lock()
_FRESH = 300          # 验过的令牌,这么久之内不再问上游
_NEGATIVE = 30        # 无效的令牌也记一会儿,免得被同一枚坏令牌打穿上游
_MAX_CACHE = 5000
_cache = {}           # sha256(令牌) -> (who 或 None, 再问上游的时间, 令牌自己的过期时间)


def _client():
    global _auth_client
    if _auth_client is None:
        from infrastructure.supabase_client import SupabaseManager
        _auth_client = SupabaseManager().client
    return _auth_client


def _fetch_user(token):
    """问 Supabase 这枚登录令牌是谁的。无效返回 None;上游不通抛 Upstream。"""
    from services.auth_service import _retryable_auth_error
    try:
        user = getattr(_client().auth.get_user(token), 'user', None)
    except Exception as e:
        if _retryable_auth_error(e):
            raise Upstream(type(e).__name__) from None
        return None
    return {'id': str(user.id), 'email': user.email} if user else None


def _fetch_member(token):
    """研发成员的个人令牌(库里只存哈希)。口径同 rd_progress_api._authenticate:
    没撤销、没过期、成员在用。查不到返回 None;库问不到抛 Upstream。"""
    from datetime import datetime, timezone
    digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    try:
        sb = _client()
        rows = sb.table('rd_member_token').select('member_id,revoked_at,expires_at') \
                 .eq('token_hash', digest).limit(1).execute().data or []
        if not rows or rows[0].get('revoked_at'):
            return None
        expires = rows[0].get('expires_at')
        if expires and datetime.fromisoformat(str(expires).replace('Z', '+00:00')) <= datetime.now(timezone.utc):
            return None
        member = sb.table('rd_member').select('id,email,name').eq('id', rows[0].get('member_id')) \
                   .eq('active', True).limit(1).execute().data or []
    except Exception as e:
        raise Upstream(type(e).__name__) from None
    if not member:
        return None
    return {'id': str(member[0].get('id')), 'email': member[0].get('email') or member[0].get('name')}


def _user_of(token):
    """→ {'id','email'};令牌过期/无效抛 Denied;上游不通且没有可用的旧结论时抛 Upstream。

    登录令牌是 JWT,自己带过期时间;读不出过期时间的就不是登录令牌,按成员个人令牌查。
    """
    now = time.time()
    exp = _jwt_exp(token)
    if exp is not None and exp <= now:
        raise Denied('expired-token')
    key = hashlib.sha256(token.encode('utf-8', 'ignore')).hexdigest()
    with _lock:
        hit = _cache.get(key)
    if hit and hit[1] > now:
        if hit[0] is None:
            raise Denied('invalid-token')
        return hit[0]
    try:
        who = _fetch_user(token) if exp is not None else _fetch_member(token)
    except Upstream:
        # 刚验过、令牌自己也没过期 —— 上游抖一下不该把在用的人踢出去
        if hit and hit[0] is not None and hit[2] > now:
            return hit[0]
        raise
    entry = (who, now + (_FRESH if who else _NEGATIVE), exp if exp is not None else now + _FRESH)
    if who and exp is not None:
        entry = (who, min(entry[1], exp), exp)
    with _lock:
        if len(_cache) >= _MAX_CACHE:
            for k in [k for k, v in _cache.items() if v[1] <= now]:
                _cache.pop(k, None)
            if len(_cache) >= _MAX_CACHE:
                _cache.clear()
        _cache[key] = entry
    if who is None:
        raise Denied('invalid-token')
    return who


def identify():
    """这次请求是谁 → (类别, 标识)。认不出来抛 Denied / Upstream。"""
    try:
        from erp_write_context import delegated_actor
        delegated = delegated_actor()
    except Exception:
        delegated = None
    if delegated:
        return 'delegated', delegated.get('email') or 'delegated'

    h = request.headers
    wrong_key = False
    for header, env, name in (('X-COO-Key', 'COO_KEY', 'coo'),
                              ('X-SOAI-Token', 'AI_ACCESS_TOKEN', 'agent'),
                              ('X-Admin-Key', 'ADMIN_KEY', 'admin')):
        given = h.get(header)
        if given is None:
            continue
        if _same(env, given):
            return 'service', name
        wrong_key = True

    token = _bearer()
    if token and _same('AI_ACCESS_TOKEN', token):       # 代理工具把共享令牌放在 Bearer 里
        return 'service', 'agent'
    token = token or (h.get('X-SOAI-Token') or '').strip()
    if token:
        who = _user_of(token)
        return ('user' if _jwt_exp(token) is not None else 'member'), who.get('email') or who.get('id') or 'user'
    raise Denied('bad-service-key' if wrong_key else 'no-credential')


def _has_any_credential():
    h = request.headers
    return any(h.get(k) for k in ('Authorization', 'X-COO-Key', 'X-SOAI-Token', 'X-Ingest-Token',
                                  'X-Admin-Key', 'X-Meeting-Bridge-Token', 'X-PD-Key')) \
        or bool(request.args.get('token') or request.args.get('access_token')
                or request.cookies.get(COOKIE))


# ── 记录 ────────────────────────────────────────────────────────────────
_REPEAT = 600          # 同一种情况最多每 10 分钟打一行,带上这段时间的次数
_stats = {}            # (事件, 方法, 路由规则, 原因) -> [总次数, 上次打日志的时间, 上次打日志时的次数]


def _note(event, reason):
    """记一笔。**绝不记令牌、请求体、查询串** —— 只有路由规则、方法、原因、来源页路径。"""
    rule = request.url_rule.rule if request.url_rule is not None else request.path
    key = (event, request.method, rule, reason)
    now = time.time()
    with _lock:
        if key not in _stats and len(_stats) >= 4000:
            return
        rec = _stats.setdefault(key, [0, 0.0, 0])
        rec[0] += 1
        if now - rec[1] < _REPEAT:
            return
        n, rec[1], rec[2] = rec[0] - rec[2], now, rec[0]
    ref = request.headers.get('Referer', '')
    try:
        from urllib.parse import urlsplit
        ref = urlsplit(ref).path if ref else ''
    except Exception:
        ref = ''
    ua = (request.headers.get('User-Agent') or '')[:40].replace(' ', '_')
    print(f'[auth-gate] {event} method={request.method} rule={rule} reason={reason} '
          f'n={n} from={ref or "-"} ua={ua or "-"}', flush=True)


def _reject(status, gate, payload):
    resp = jsonify(dict(success=False, ok=False, **payload))
    resp.status_code = status
    resp.headers[HEADER] = gate
    resp.headers['Cache-Control'] = 'no-store'
    return resp


def _unauthorized():
    return _reject(401, 'login', {'login_required': True, 'error': '请先登录'})


def _unavailable():
    return _reject(503, 'unavailable', {'retryable': True, 'error': '登录服务暂时不可用，请稍后重试'})


def check():
    """before_request:返回 None 放行,返回响应就地结束。"""
    m = mode()
    if m == 'off' or request.method == 'OPTIONS':
        return None
    if request.url_rule is None or request.endpoint == 'static':
        return None                      # 404 交给 Flask 自己回
    try:
        kind = classify(request.path)
        if kind == 'public':
            return None
        if kind == 'self':
            if not _has_any_credential():
                _note('anon-on-self', 'no-credential')
            return None
        try:
            g.auth_gate = dict(zip(('kind', 'who'), identify()))
            return None
        except Denied as e:
            _note('blocked' if m == 'enforce' else 'would-block', e.reason)
            return _unauthorized() if m == 'enforce' else None
        except Upstream:
            _note('blocked' if m == 'enforce' else 'would-block', 'upstream')
            return _unavailable() if m == 'enforce' else None
    except Exception as e:               # 总闸自己出错:log 档绝不影响业务,enforce 档关着
        print(f'[auth-gate] internal-error {type(e).__name__}', flush=True)
        return _unavailable() if m == 'enforce' else None


def stats():
    """给人看的汇总:现在哪一档、各类情况累计多少次。"""
    with _lock:
        rows = [{'event': k[0], 'method': k[1], 'rule': k[2], 'reason': k[3], 'count': v[0]}
                for k, v in _stats.items()]
    rows.sort(key=lambda r: -r['count'])
    return {'mode': mode(), 'since_process_start': True, 'rows': rows}


def install(app):
    """挂到应用上。要在注册蓝图之前或之后都行:app 级的 before_request 总是先于蓝图级的。"""
    app.before_request(check)

    @app.route('/api/erp/admin/auth-gate', methods=['GET'])
    def auth_gate_stats():
        # 这个接口自己任何一档都要身份 —— log 档下总闸不拦,不能让它成了例外
        try:
            identify()
        except Denied:
            return _unauthorized()
        except Upstream:
            return _unavailable()
        return jsonify(success=True, **stats())
