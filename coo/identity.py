# -*- coding: utf-8 -*-
"""一次请求到底是"谁"在说话。

三个入口共用一个 Actor,入口只决定身份**怎么解析**:
  erp    —— ERP 后端转发;email / roles 由 ERP 从登录态推导后下发(唯一权威)
  feishu —— 飞书 @bot;靠 open_id 反查邮箱,查不到就降级成"只读事实"
  system —— coo 自己的定时任务(派工/催办/巡检/延时任务)

为什么要 Actor,而不是继续传一个 sender 字符串:
  权限判定的输入是「身份」,不是「入口」。入口和身份解耦之后,三个入口才能共用
  policy.TOOL_TIER —— 否则就得给飞书写一套权限、再给侧边栏写一套,迟早对不上。

安全前提(整条链的地基):
  coo 里所有碰数据的路由都要求 X-COO-Key(见 require_key)。没有 key 根本进不来,
  所以走到这里时 header 才可信。**唯一豁免的是 /feishu/event** —— 飞书发来的请求
  不可能带我们的 key,那条路是用 FEISHU_VERIFICATION_TOKEN 认证的。
"""
import os
import time
import contextvars
from dataclasses import dataclass, field
from urllib.parse import quote, unquote


def _hdr(v):
    """HTTP 头的值只能是 latin-1,而同事的姓名是中文 —— 非 ASCII 一律 percent-encode。

    不这么做会怎样(2026-10-15 实测,整个服务哑火了一天):`requests` 在**发包之前**
    抛 `UnicodeEncodeError: 'latin-1' codec can't encode characters in position 0-2`。
    也就是说 `X-Actor-Name: 张三` 会让 coo→ERP 的每一次取数都失败 —— 而异常是在
    `requests` 内部抛的,工具那一层把它吞成一个 `{'error': ...}` 交给模型(见 llm.py),
    界面上看起来像"这个接口不好使",不像"我们的头写坏了"。
    定时派工一直没事,正因为它的 actor 叫 `soai`,纯 ASCII。

    **读的一侧必须 unquote 还原**(见 from_headers)。
    **`backend/assistant_api._coo_headers` 是同一份约定,改一边必须同时改另一边。**
    """
    s = str(v)
    return quote(s, safe='') if any(ord(c) > 127 for c in s) else s

SURFACES = ('erp', 'feishu', 'system')
SERVICE_KEY = os.getenv('COO_KEY', '')

# 金额/客户/财务档:能看的人。对应到现有 role_api 的角色 + 新增的 finance。
FINANCIAL_ROLES = frozenset({'admin', 'procurement', 'finance'})


def _from_loopback():
    """请求是不是从本机来的。"""
    try:
        from flask import request
        return (request.remote_addr or '').strip() in ('127.0.0.1', '::1', 'localhost')
    except Exception:
        return False


def require_key(headers):
    """服务级密钥校验。通过返回 None,否则返回错误文案。

    没配 COO_KEY 时**拒绝所有请求**,而不是放行:coo 手上有 10 个群的历史消息、
    能往主群发消息、能写任务。真空着跑比配漏了严重得多。

    **本地调试开关 COO_ALLOW_NO_KEY=1 只对本机生效。** 以前它不限来源,而 README 和
    selftest 都在引导人设它 —— 一旦这个变量跟着部署跑到 Railway 上,公网任何人带个
    `X-Actor-Surface: system` 就能全放行(policy 对 system 是直接 return True),
    还能用 /post 往公司主群发消息。加 loopback 判断之后,这个开关在最坏情况下也只是
    "本机免鉴权"。
    """
    if not SERVICE_KEY:
        if os.getenv('COO_ALLOW_NO_KEY', '0') == '1' and _from_loopback():
            return None
        return 'COO_KEY 未配置,已拒绝所有请求(本地调试可设 COO_ALLOW_NO_KEY=1,且只对本机生效)'
    if (headers.get('X-COO-Key') or '') != SERVICE_KEY:
        return 'X-COO-Key 不匹配或缺失'
    return None


@dataclass(frozen=True)
class Actor:
    """一次请求的身份。frozen —— 传下去之后谁都改不了。"""
    email: str = ''
    name: str = ''
    roles: frozenset = field(default_factory=frozenset)
    surface: str = 'system'
    trace: str = ''

    @property
    def is_admin(self):
        return 'admin' in self.roles

    @property
    def financial(self):
        """能不能看金额/客户/财务。"""
        return bool(self.roles & FINANCIAL_ROLES)

    @property
    def anonymous(self):
        """没解析出邮箱。只给事实档,不给任何受限工具。"""
        return not self.email

    def as_scope(self):
        """写进日志/结果里的一份可读身份。"""
        return {'email': self.email, 'name': self.name, 'surface': self.surface,
                'roles': sorted(self.roles), 'trace': self.trace}

    @classmethod
    def from_headers(cls, h):
        surface = (h.get('X-Actor-Surface') or '').strip()
        if surface not in SURFACES:
            raise ValueError('X-Actor-Surface 必填,且须为 ' + ' / '.join(SURFACES))
        email = (h.get('X-Actor-Email') or '').strip().lower()
        if surface == 'erp' and not email:
            # 这里**故意不给匿名兜底**。原来 agent.py 里 ctx.get('sender') or 'soai' 那种
            # 静默降级,会让"身份丢了"变成"以某个默认人操作",审计直接断链。
            # 宁可炸出来。
            raise ValueError('surface=erp 必须带 X-Actor-Email(身份不能为空)')
        return cls(email=email,
                   # unquote:发头的那一侧给非 ASCII 做了 percent-encoding(见 _hdr)。
                   # 纯 ASCII 的值 unquote 之后原样不变,所以老调用方不用改。
                   name=unquote(h.get('X-Actor-Name') or '').strip(),
                   roles=frozenset(r.strip() for r in (h.get('X-Actor-Roles') or '').split(',') if r.strip()),
                   surface=surface,
                   trace=(h.get('X-COO-Trace') or '').strip())


def system_actor(what='system'):
    """coo 自己的定时任务。放行全部工具,但 financial 永远为假 —— 定时派工不该读财务。"""
    return Actor(name='soai', surface='system', trace=what)


def outbound_headers(actor, extra=None):
    """coo → ERP 取数时带的头。**从零构造**,不透传入站 header。

    每个值都过一遍 `_hdr` —— 今天只有中文姓名会真的被编码,但**整条链上一个非 ASCII
    的洞都不留**:这个 bug 已经用一整天"所有 ERP 取数全灭"教过一次了。
    """
    h = {'X-Actor-Surface': actor.surface or 'system'}
    if SERVICE_KEY:
        h['X-COO-Key'] = SERVICE_KEY
    if actor.trace:
        h['X-COO-Trace'] = _hdr(actor.trace)
    if actor.email:
        h['X-Actor-Email'] = _hdr(actor.email)
    if actor.name:
        h['X-Actor-Name'] = _hdr(actor.name)
    if actor.roles:
        h['X-Actor-Roles'] = _hdr(','.join(sorted(actor.roles)))
    if extra:
        h.update({k: _hdr(v) for k, v in extra.items()})
    return h


# 当前请求是谁。erp.py 每次取数都把这份身份带上,ERP 才能做字段级过滤。
# 用 ContextVar 而不是模块级全局:gthread 下多个请求在不同线程里并发,
# 全局变量会让 A 的取数带上 B 的身份 —— 那是比没有身份更糟的情况。
_current = contextvars.ContextVar('coo_actor', default=None)


def set_current(actor):
    _current.set(actor)


def current():
    return _current.get()


# ---------------- 飞书入口的身份还原 ----------------

_dir_cache = {'at': 0.0, 'by_open': {}, 'by_name': {}, 'by_email': {},
              'by_name_open': {}, 'names': set()}
_DIR_TTL = 3600


def _directory():
    """通讯录三个方向:open_id→邮箱(认人)、姓名→邮箱(飞书没给 open_id 时兜底)、
    邮箱→open_id(私聊送达)。来源 ERP 接口,缓存 1 小时。

    为什么要走 ERP 而不是 coo 自己读 role_member:角色有环境变量兜底(role_api.get_role),
    coo 绕过 ERP 直读表会丢掉兜底,在表还没 bootstrap 时把所有人判成非 admin。
    角色源只能有一个。
    """
    now = time.time()
    # 判据必须和下面那次 update 的判据**一致**(那里写的是 `if by_open or by_name`)。
    # 只看 `by_open` 会漏掉一个真实的生产状态:ERP 通讯录按**登录账号**建表,
    # 飞书那边 open_id 拿不到时(权限没开)26 条全是空的 —— 于是 `by_open` 恒为 {}、
    # 这个分支永远不成立、**每次调用都重下一遍整张通讯录**(实测 4.2 秒/次)。
    # 后果不是慢一点:build() 是按条目调它的,采购 30 + 品质 8 条 = 38 次往返、
    # 一次 /remind 从 60 秒变 285 秒。姓名表有内容就说明这次拉取是成功的,该缓存。
    if ((_dir_cache['by_open'] or _dir_cache['by_name'] or _dir_cache['by_name_open'])
            and now - _dir_cache['at'] < _DIR_TTL):
        return _dir_cache
    try:
        import erp
        r = erp.directory()
        by_open, by_name, by_email, by_name_open = {}, {}, {}, {}
        names = set()
        for p in (r.get('people') or r.get('items') or []):
            em = (p.get('email') or '').strip().lower()
            oid = p.get('open_id') or ''
            nm = (p.get('name') or '').strip()
            if nm:
                names.add(nm)
            if em:
                if oid:
                    by_open[oid] = em
                    by_email[em] = oid
                if nm:
                    by_name.setdefault(nm, em)
            # **没有企业邮箱的人也要收进来。** 飞书那侧有一批人根本没有企业邮箱
            # (2026-10-15 实测:回来 18 条、11 条邮箱为空 —— 好几位同事都在里面),
            # 从前 `if not em: continue` 把这些行整条丢掉,于是"人在公司里、却认不出他"。
            # 而**送达要的只是 open_id,邮箱是另一回事** —— 他们在群里、能被 @、
            # 也收得到私聊,只是没有公司邮箱。
            # 重名的整条作废(置 ''):宁可认不出这个人,也不能把话发给同名的另一个。
            if nm and oid:
                by_name_open[nm] = '' if nm in by_name_open else oid
        if by_open or by_name or by_name_open:
            _dir_cache.update(at=now, by_open=by_open, by_name=by_name, by_email=by_email,
                              by_name_open=by_name_open, names=names)
    except Exception as e:
        print(f'[coo] 通讯录读取失败(身份降级为只读事实): {e}', flush=True)
    return _dir_cache


def email_of(name_or_email):
    """姓名或邮箱 → 邮箱。给 ask_colleague 用:模型经常只拿得到一个姓名。"""
    s = (name_or_email or '').strip()
    if not s:
        return ''
    if '@' in s:
        return s.lower()
    d = _directory()
    return d['by_name'].get(s, '')


def open_id_of_email(email):
    """邮箱 → open_id。私聊送达用;查不到返回 ''(调用方自己决定降级到哪)。"""
    em = (email or '').strip().lower()
    if not em:
        return ''
    d = _directory()
    if not (d['by_open'] or d['by_name'] or d['by_name_open']):
        # 上一次**整张表**都是空的(拉失败 / ERP 还没有人),别把它缓存一小时 —— 重拉一次。
        # 判据是"整张表空",不是"by_email 空":通讯录权限没开时 by_email 结构性为空,
        # 拿它当判据等于每次调用都把缓存时间戳清掉,于是刚修好的缓存又白搭。
        # `by_name_open` 必须算进来 —— 有一批同事**只有 open_id 没有邮箱**,
        # 一张全是这种人的表在 by_open/by_name 看来就是空的,不加进来就又变成每次重下。
        _dir_cache['at'] = 0.0
        d = _directory()
    return d['by_email'].get(em, '')


def open_id_of_name(name):
    """姓名 → open_id,**只看公司通讯录**。查不到 / 同名不止一个都返回 ''。

    这条路是给"没有企业邮箱的同事"走的:飞书那侧有一批人邮箱是空的,
    `email_of()` 对他们返回 '',从前他们连收件人都当不上。可送达只要 open_id。

    **判据必须是公司通讯录,不能是群成员表。** 群成员表覆盖机器人在的所有群,
    里面有客户群、代工厂群的人;拿它当判据等于把客户也放进来,破了"只发内部"。
    通讯录是本企业成员名册 —— 客户和供应商不在里面,这才是"内部"的定义。
    """
    nm = (name or '').strip()
    if not nm:
        return ''
    return (_directory().get('by_name_open') or {}).get(nm, '')


def name_known(name):
    """通讯录里有没有这个姓名 —— **不管同名几条**。

    只为把两句话分开:"通讯录里根本没这个姓名"和"有、但同名不止一个分不清是谁"。
    这两句让人去查的地方完全不同,合成一句会让人白找一趟。
    """
    nm = (name or '').strip()
    if not nm:
        return False
    return nm in (_directory().get('names') or set())


def name_of_email(email):
    em = (email or '').strip().lower()
    if not em:
        return ''
    for nm, e in _directory()['by_name'].items():
        if e == em:
            return nm
    return em.split('@')[0]


def resolve_feishu_actor(open_id, chat_id=None, roles_of=None):
    """飞书 @soai 时的身份还原。

    拿不到邮箱时**降级到事实档,而不是放行**。主群里绝大多数提问("XX 的交期")
    事实档就够;要更敏感的东西,得先让管理员把人加进通讯录/角色。
    """
    import feishu
    name = ''
    try:
        name = feishu.name_of(open_id, chat_id) if open_id else ''
    except Exception:
        name = ''
    d = _directory()
    email = d['by_open'].get(open_id or '') or (d['by_name'].get(name) if name else '') or ''
    roles = frozenset()
    if email and roles_of:
        try:
            roles = frozenset(roles_of(email))
        except Exception:
            roles = frozenset()
    return Actor(email=email, name=name or ('同事' if not email else ''),
                 roles=roles, surface='feishu')
