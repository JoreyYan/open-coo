# -*- coding: utf-8 -*-
"""
角色权限:role_member 表管五种角色,权限管理页只对 admin 开放
  admin       权限管理员(能改所有角色成员)
  procurement 采购(请购自己批准)
  quality     品质审核(量产子件审批)
  rnd         研发审核(研发子件审批)
  subitem_admin 子件管理(删除待审子件、给已批准子件补充资料;权限管理员默认也有)
表为空时的兜底(平滑上线,不打断现有流程):
  admin → 默认管理员(老板);quality/rnd → 沿用原环境变量默认;procurement → 放行所有人
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
from collections import Counter

import requests as _rq
from flask import Blueprint, request, jsonify

role_bp = Blueprint('role', __name__)

ROLES = ['admin', 'project', 'procurement', 'quality', 'rnd', 'subitem_admin', 'master_data', 'finance']
ROLE_LABELS = {'admin': '权限管理员', 'project': '立项审批(决定新料号开不开)',
               'procurement': '采购(自审自批)',
               'quality': '品质审核(量产子件)', 'rnd': '研发审核(研发子件)',
               'subitem_admin': '子件管理(删待审/补已批资料)',
               'master_data': '主数据维护(客户/地址/出货主体/产品/供应商/子件资料)',
               # finance 是给 AI 助手的分级权限用的(金额/客户/财务档:admin + 采购 + 财务)。
               # **表空时 get_role('finance') 返回 []，含义是"谁都不是"** —— 不是 procurement 那种
               # "空 = 未启用门禁、放行所有人"。所以别把它加进下面任何默认名单,也别给它开兜底。
               'finance': '财务(可见金额/客户/财务数据)'}
# 权限页的说明文案。放服务端是为了跟 ROLES 一起长 —— 加角色时只改这里,
# 前端不用跟着改(前端以前把顺序和文案写死,新角色在页面上根本不出现)。
ROLE_DESC = {'admin': '能进这个页面、增删所有角色成员',
             'project': '立项审批(新料号开不开;名单为空=只有 admin 能批)',
             'procurement': '采购单审批权(名单为空=门禁未启用,所有人可批)',
             'quality': '量产子件承认审批',
             'rnd': '研发子件承认审批(研发物料采购的闸门)',
             'subitem_admin': '删除待审子件、给已批准子件补充资料(权限管理员默认也有)',
             'master_data': '在 ERP 里新建、修改、停用主数据(名单为空=只有权限管理员;新建子件仍走审批)',
             'finance': 'AI 助手可见金额/客户/财务数据(名单为空=谁都不是)'}

_DEFAULT_ADMINS = [e.strip().lower() for e in site_config.get('ADMIN_USERS').split(',') if e.strip()]
_DEFAULT_QUALITY = [e.strip().lower() for e in site_config.get('QUALITY_REVIEWERS').split(',') if e.strip()]
_DEFAULT_RND = [e.strip().lower() for e in site_config.get('RND_REVIEWERS').split(',') if e.strip()]
# 立项审批人。**默认空**:和 procurement 的"空=放行"相反 ——
# 这里空的意思是没有立项审批人,那就只有 admin 能批,比放行所有人安全。
# 名单由管理员在 /erp/admin/roles 里加,或配 PROJECT_REVIEWERS 环境变量。
_DEFAULT_PROJECT = [e.strip().lower() for e in os.getenv('PROJECT_REVIEWERS', '').split(',')
                    if e.strip()]


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def get_role(role, include_delegated=True):
    """某角色成员邮箱列表(小写)。表空/表不存在 → 角色兜底默认。"""
    from erp_write_context import delegated_role
    service_email = delegated_role(role) if include_delegated else None
    rows = []
    try:
        rows = _sb().table('role_member').select('email').eq('role', role).execute().data or []
    except Exception:
        pass
    emails = sorted({str(r['email']).strip().lower() for r in rows if r.get('email')})
    if not emails:
        defaults = {'admin': _DEFAULT_ADMINS, 'quality': _DEFAULT_QUALITY,
                    'rnd': _DEFAULT_RND, 'project': _DEFAULT_PROJECT}
        emails = list(defaults.get(role, []))
    if service_email and service_email not in emails:
        emails.append(service_email)
    return sorted(emails)  # procurement 空 = 未启用门禁(放行)


def is_admin(email):
    return str(email or '').strip().lower() in get_role('admin')


def _feishu_token():
    r = _rq.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                 json={'app_id': os.getenv('FEISHU_APP_ID'),
                       'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15)
    return r.json().get('tenant_access_token')


def merge_directory(people, auth_rows):
    """飞书那批(带 open_id)和 ERP 登录那批(带邮箱)—— **是同一个人的两半,按姓名合起来。**

    飞书行常常没有企业邮箱,而 ERP 登录行的 `open_id` 恒为空。2026-10-15 打开通讯录
    可见范围后实测:飞书回来 18 条、**全部**带 open_id,其中只有 7 条有邮箱;剩下 11 条
    (含好几位同事)企业邮箱是空的。原来只按**邮箱**去重,这些没邮箱的飞书行挡不住
    ERP 登录行,于是同一个人出现两行 —— 而 coo 的 `open_id_of_email()` 要找的
    「邮箱 → open_id」两半各在一行上,**谁也接不上**,私聊发给这个人就发不出去,
    权限页上还白多一个人。

    合并只做一件事:**给没邮箱的飞书行补上邮箱**(顺带 `open_id` 也就落到了有邮箱的那条上)。

      · 飞书行**已经有邮箱** → 不动。两边邮箱不同不是"数据分成了两半",是这个人真有两个
        账号(生产库里就有一位同事 = 公司邮箱 + 另一家公司的邮箱)。抹掉哪一边
        都等于在权限页上删掉一个真实登录,宁可留两行。
      · 姓名要在飞书侧、ERP 登录侧**都唯一命中**才合。同名是真实存在的,合错了就是
        把 A 的话发给 B —— 和 `coo/remind.py:_group_index()` 一个规矩:
        宁可这个人收不到,也不发给同名的另一个人。
      · 合不了一律照旧单独一行,即**和改之前的行为完全一致**。

    `auth_rows` 是 [(邮箱, 姓名), …]。返回新列表,不改调用方传进来的那份。
    """
    out = [dict(p) for p in people]
    known = {p['email'] for p in out if p.get('email')}
    fs_names = Counter((p.get('name') or '').strip() for p in out if (p.get('name') or '').strip())
    sb_names = Counter(nm for _, nm in auth_rows if nm)
    for em, nm in auth_rows:
        if not em or em in known:
            continue
        known.add(em)
        if nm and fs_names.get(nm) == 1 and sb_names.get(nm) == 1:
            row = next((p for p in out
                        if (p.get('name') or '').strip() == nm and not p.get('email')), None)
            if row is not None:
                row['email'] = em
                continue
        out.append({'name': nm, 'email': em, 'open_id': '', 'source': 'ERP登录'})
    return out


@role_bp.route('/api/erp/roles/directory', methods=['GET'])
def roles_directory():
    """飞书通讯录人员(姓名+邮箱),权限页选人用。
    需要应用开通通讯录读取权限;没开通时返回带申请链接的错误。"""
    try:
        token = _feishu_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
        H = {'Authorization': f'Bearer {token}'}
        # 根部门 + 一级子部门的成员
        dept_ids = ['0']
        try:
            rd = _rq.get('https://open.feishu.cn/open-apis/contact/v3/departments/0/children'
                         '?department_id_type=department_id&page_size=50', headers=H, timeout=15).json()
            for d in (rd.get('data') or {}).get('items') or []:
                if d.get('department_id'):
                    dept_ids.append(d['department_id'])
        except Exception:
            pass
        people, seen = [], set()
        first_err = None
        for did in dept_ids:
            page = None
            while True:
                url = ('https://open.feishu.cn/open-apis/contact/v3/users/find_by_department'
                       f'?department_id_type=department_id&department_id={did}&page_size=50')
                if page:
                    url += f'&page_token={page}'
                r = _rq.get(url, headers=H, timeout=15).json()
                if r.get('code') != 0:
                    if first_err is None:
                        first_err = r.get('msg')
                    break
                data = r.get('data') or {}
                for u in data.get('items') or []:
                    key = u.get('open_id')
                    if key in seen:
                        continue
                    seen.add(key)
                    people.append({'name': u.get('name'),
                                   'email': (u.get('enterprise_email') or u.get('email') or '').lower(),
                                   'open_id': key})
                page = data.get('page_token')
                if not data.get('has_more'):
                    break
        # Supabase Auth 注册用户(登录过ERP的邮箱)——飞书没权限时也有名单兜底
        try:
            from infrastructure.supabase_client import SupabaseManager
            resp = SupabaseManager().client.auth.admin.list_users()
            users = resp if isinstance(resp, list) else (getattr(resp, 'users', None) or [])
            def _meta_name(u):
                md = getattr(u, 'user_metadata', None) or (u.get('user_metadata') if isinstance(u, dict) else None) or {}
                return (md.get('display_name') or md.get('full_name') or md.get('name') or '').strip()
            auth_rows = []
            for u in users:
                em = (getattr(u, 'email', None) or
                      (u.get('email') if isinstance(u, dict) else '') or '').strip().lower()
                if em:
                    auth_rows.append((em, authoritative_name(em) or _meta_name(u) or em.split('@')[0]))
            people = merge_directory(people, auth_rows)
        except Exception:
            pass
        if not people:
            return jsonify({'success': False,
                            'error': f'通讯录读取失败(需开通权限): {first_err or "无数据"}'}), 403
        # 姓名优先级: user_profile映射 > 飞书姓名 > 邮箱前缀;飞书带邮箱的自动固化进映射
        names = get_names()
        try:
            sb = _sb()
            for p in people:
                em, nm = p.get('email'), p.get('name')
                if em and nm and (p.get('source') or '') != 'ERP登录' and not names.get(em):
                    sb.table('user_profile').upsert({'email': em, 'name': nm}).execute()
                    names[em] = nm
        except Exception:
            pass
        for p in people:
            if p.get('email') and names.get(p['email']):
                p['name'] = names[p['email']]
        people.sort(key=lambda x: x.get('name') or '')
        return jsonify({'success': True, 'people': people,
                        'feishu_error': first_err})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


_auth_names_cache = {'at': 0, 'names': {}}


def _auth_names():
    """Auth用户元数据里的display_name(权限页种子写在这);60秒缓存。"""
    import time
    if time.time() - _auth_names_cache['at'] < 60:
        return _auth_names_cache['names']
    names = {}
    try:
        sb = _sb()
        page = 1
        while page <= 10:
            res = sb.auth.admin.list_users(page=page, per_page=100)
            users = getattr(res, 'users', None) or (res if isinstance(res, list) else [])
            if not users:
                break
            for u in users:
                em = (getattr(u, 'email', None) or '').strip().lower()
                md = getattr(u, 'user_metadata', None) or {}
                nm = (md.get('display_name') or md.get('full_name') or md.get('name') or '').strip()
                if em and nm and nm != em.split('@')[0]:
                    names[em] = nm
            if len(users) < 100:
                break
            page += 1
    except Exception:
        pass
    _auth_names_cache.update({'at': time.time(), 'names': names})
    return names


def get_names():
    """邮箱→姓名。优先 user_profile 映射表;缺的用 Auth display_name 兜底。"""
    names = dict(_auth_names())
    try:
        for r in _sb().table('user_profile').select('*').execute().data or []:
            if r.get('name'):
                names[r['email']] = r['name']   # 映射表覆盖Auth
    except Exception:
        pass
    return names


_profile_names_cache = {'at': 0, 'names': {}}


def authoritative_name(email):
    """邮箱 → **权威**姓名。只认 user_profile 表(飞书通讯录同步 / 管理员改名的落点)。

    **刻意不回落到 Auth 的 display_name。** 那是注册时请求体里自己填的
    (`POST /api/auth/signup` 读 body 的 display_name),任何能自助注册的员工(限
    公司邮箱)都能把自己写成同事的名字。而侧边栏的任务归属正是拿姓名判的
    (coo 的 list_tasks / set_task 比对 harness_task.owner) —— 信任它等于改个名字
    就能看到并关掉同事的任务。

    查不到返回 ''(调用方据此不下发 X-Actor-Name)。**空 = 没有任务归属权**,是 fail closed。
    补名字的入口:打开权限页会拉飞书通讯录自动固化,管理员也可 POST /api/erp/roles/set-name。

    注意别把这个和 get_names() 混用:那个是**显示用**的,允许 display_name 兜底,
    拿去做鉴权就漏了。
    """
    em = str(email or '').strip().lower()
    from erp_write_context import delegated_actor
    delegated = delegated_actor()
    if delegated and delegated.get('principal') == 'david' and em == delegated['email']:
        return delegated['name']
    if not em:
        return ''
    import time
    if time.time() - _profile_names_cache['at'] > 60:
        names = {}
        try:
            for r in _sb().table('user_profile').select('*').execute().data or []:
                if r.get('email') and r.get('name'):
                    names[str(r['email']).strip().lower()] = r['name']
        except Exception:
            pass
        # 失败也更新时刻:否则库抖一下会变成每个请求都查一次
        _profile_names_cache.update({'at': time.time(), 'names': names})
    return _profile_names_cache['names'].get(em) or ''


@role_bp.route('/api/erp/user-names', methods=['GET'])
def user_names():
    """全站通用:邮箱→姓名。各页面显示人名用,邮箱始终是关联键。"""
    return jsonify({'success': True, 'names': get_names()})


@role_bp.route('/api/erp/roles/set-name', methods=['POST'])
def roles_set_name():
    """改/建 邮箱→姓名映射。仅admin。body: {email, name, by}"""
    d = request.get_json() or {}
    email = str(d.get('email') or '').strip().lower()
    name = str(d.get('name') or '').strip()
    by = str(d.get('by') or '').strip().lower()
    if not email or '@' not in email:
        return jsonify({'success': False, 'error': '邮箱格式不对'}), 400
    if not is_admin(by):
        return jsonify({'success': False, 'error': '仅权限管理员可改'}), 403
    profile_err = auth_err = None
    try:
        _sb().table('user_profile').upsert({'email': email, 'name': name or None}).execute()
        _profile_names_cache['at'] = 0
    except Exception as e:
        profile_err = str(e)
    # 同步改 Supabase Auth 的 Display name(dashboard与ERP一致)
    try:
        sb = _sb()
        resp = sb.auth.admin.list_users()
        users = resp if isinstance(resp, list) else (getattr(resp, 'users', None) or [])
        for u in users:
            em = (getattr(u, 'email', None) or '').strip().lower()
            if em == email:
                uid = getattr(u, 'id', None)
                if uid:
                    sb.auth.admin.update_user_by_id(uid, {'user_metadata': {'display_name': name}})
                break
    except Exception as e:
        auth_err = str(e)
    if profile_err and auth_err:
        return jsonify({'success': False, 'error': f'profile:{profile_err} auth:{auth_err}'}), 500
    return jsonify({'success': True, 'names': get_names(),
                    'profile_err': profile_err, 'auth_err': auth_err})


@role_bp.route('/api/erp/roles', methods=['GET'])
def roles_list():
    """全部角色成员。query: me=<email> 时附带 is_admin 判定"""
    out = {r: get_role(r, include_delegated=False) for r in ROLES}
    me = (request.args.get('me') or '').strip().lower()
    return jsonify({'success': True, 'roles': out, 'labels': ROLE_LABELS,
                    # order/desc 一起下发,权限页照它渲染 —— 前端不再写死角色清单
                    'order': ROLES, 'desc': ROLE_DESC,
                    'is_admin': (me in out['admin']) if me else None,
                    'procurement_gate_on': bool(out['procurement'])})


@role_bp.route('/api/erp/roles/add', methods=['POST'])
def roles_add():
    d = request.get_json() or {}
    role = d.get('role')
    email = str(d.get('email') or '').strip().lower()
    by = str(d.get('by') or '').strip().lower()
    if role not in ROLES:
        return jsonify({'success': False, 'error': f'角色须为 {ROLES}'}), 400
    if not email or '@' not in email:
        return jsonify({'success': False, 'error': '邮箱格式不对'}), 400
    if not is_admin(by):
        return jsonify({'success': False, 'error': '仅权限管理员可改'}), 403
    try:
        sb = _sb()
        # 首次写库:把当前生效的兜底名单固化进表,避免"加一个人,默认的全没了"
        for r in ROLES:
            exist = sb.table('role_member').select('id').eq('role', r).limit(1).execute().data
            if not exist:
                for e in get_role(r, include_delegated=False):
                    sb.table('role_member').upsert(
                        {'role': r, 'email': e, 'added_by': 'bootstrap'},
                        on_conflict='role,email').execute()
        sb.table('role_member').upsert(
            {'role': role, 'email': email, 'added_by': by},
            on_conflict='role,email').execute()
        return jsonify({'success': True, 'roles': {r: get_role(r, include_delegated=False) for r in ROLES}})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@role_bp.route('/api/erp/roles/remove', methods=['POST'])
def roles_remove():
    d = request.get_json() or {}
    role = d.get('role')
    email = str(d.get('email') or '').strip().lower()
    by = str(d.get('by') or '').strip().lower()
    if role not in ROLES or not email:
        return jsonify({'success': False, 'error': '缺少 role/email'}), 400
    if not is_admin(by):
        return jsonify({'success': False, 'error': '仅权限管理员可改'}), 403
    if role == 'admin' and email == by:
        return jsonify({'success': False, 'error': '不能把自己移出权限管理员'}), 400
    try:
        sb = _sb()
        # 若表还空着(兜底名单生效中),先固化再删,否则删了个寂寞
        exist = sb.table('role_member').select('id').eq('role', role).limit(1).execute().data
        if not exist:
            for e in get_role(role, include_delegated=False):
                sb.table('role_member').upsert(
                    {'role': role, 'email': e, 'added_by': 'bootstrap'},
                    on_conflict='role,email').execute()
        sb.table('role_member').delete().eq('role', role).eq('email', email).execute()
        return jsonify({'success': True, 'roles': {r: get_role(r, include_delegated=False) for r in ROLES}})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
