# -*- coding: utf-8 -*-
"""ERP 侧边栏「soai 助手」的入口蓝图。

职责只有三件,别的都不做:
  1. **认人**:身份只从登录态来(request.user)。请求头里带的 X-Actor-* / X-COO-* 一律**忽略**,
     因为浏览器同源请求可以自带这些头 —— 信它们等于把隔离交给攻击者。
  2. **归属**:会话/问询的读写条件里带 user_id / email,不是"查出来再在 Python 里比对"。
  3. **转发**:把对话转给 coo 服务(带服务密钥 + 从零构造的身份头),把 SSE 原样吐回浏览器。

为什么不把 AI 逻辑放这儿:coo 是独立部署的第二个 Railway 服务(see coo/README.md)。
ERP 这边只做"门",不做"脑"。ER 这边的规则改了不该连带重启 AI 服务,反之亦然。

三条实测过的坑,写在这里免得后人踩:
  * SupabaseManager 用 service_role,RLS 被绕过 —— 隔离只能靠本文件的查询条件,别指望策略。
  * uuid 列拿非 uuid 字符串去 .eq() 会抛 22P02 变 500 —— 一律先 is_uuid() 挡一道。
  * SSE 必须显式关掉缓冲(X-Accel-Buffering / no-transform),否则 Vercel 会把流攒成一坨。
"""
import json
import os
import traceback
from production_filters import page_context as production_page_context
from urllib.parse import quote

import requests as _rq
from flask import Blueprint, Response, jsonify, request, stream_with_context

import assistant_store
import role_api
from middleware.auth_middleware import require_auth
from services.session_service import SessionService, is_uuid

assistant_bp = Blueprint('assistant', __name__)

COO_BASE = (os.getenv('COO_BASE') or os.getenv('COO_URL') or '').rstrip('/')
COO_KEY = os.getenv('COO_KEY', '')
KIND = 'erp'
HISTORY_TURNS = 24              # 每次带多少条历史给模型(旧→新)
CHAT_TIMEOUT = (10, 900)        # (连接, 读):工具循环可能跑几分钟


def _me():
    """登录态里的人和角色。**唯一权威身份来源** —— 不读请求头里的任何 X-Actor-*。"""
    u = getattr(request, 'user', None) or {}
    email = (u.get('email') or '').strip().lower()
    roles = [r for r in role_api.ROLES if email and email in role_api.get_role(r)]
    # 姓名**不取 u['display_name']** —— 那个是注册时自己填的,能改成别人的名字,而 coo 拿它
    # 判任务归属(list_tasks / set_task 比对 harness_task.owner)。只认 user_profile 这张
    # 权威映射表;查不到就是空,coo 那边表现为"没有任务归属权"(fail closed,不是放行)。
    return {'id': u.get('id'), 'email': email, 'name': role_api.authoritative_name(email),
            'company': u.get('company'), 'department': u.get('department'), 'roles': roles}


def _hdr(v):
    """HTTP 头的值只能是 latin-1,而同事的姓名是中文 —— 非 ASCII 一律 percent-encode。

    不这么做会怎样(2026-10-15 实测):`requests` 在**发包之前**抛
    `UnicodeEncodeError: 'latin-1' codec can't encode characters in position 0-2` ——
    也就是说 `X-Actor-Name: 张三` 让侧边栏那条 `/chat/stream` 根本发不出去。
    coo 侧的 `Actor.from_headers` 会 unquote 还原。

    **`coo/identity._hdr` 是同一份约定,改一边必须同时改另一边**(和号码算法的前后端两份同理)。
    """
    s = str(v)
    return quote(s, safe='') if any(ord(c) > 127 for c in s) else s


def _coo_headers(me, trace=''):
    """coo 的出站头。**从零构造**,不透传入站 header —— 这是整条链上最关键的一行。

    带过去的是"这个人是谁"(已由 ERP 鉴权),不是"浏览器说了什么"。
    每个值都过 `_hdr`:中文姓名是这里的常态,不过就是上面那个 UnicodeEncodeError。
    """
    h = {'Content-Type': 'application/json; charset=utf-8',
         'X-Actor-Surface': 'erp',
         'X-Actor-Email': _hdr(me['email']),
         'X-COO-Trace': _hdr(trace or 'erp-assistant')}
    if me['name']:
        h['X-Actor-Name'] = _hdr(me['name'])
    if me['roles']:
        h['X-Actor-Roles'] = _hdr(','.join(me['roles']))
    if COO_KEY:
        h['X-COO-Key'] = COO_KEY
    return h


def _coo_missing():
    if not COO_BASE:
        return jsonify({'success': False, 'error': 'COO_BASE 未配置(ERP 侧边栏需要指向 coo 服务)'}), 503
    return None


def _sse(event, data):
    return f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n'


def _history(svc, cs):
    """这条会话之前的轮次(旧→新),从库里取。

    **不接前端传来的 history**:那等于让浏览器自己编造"助手之前说过什么"，
    顺手就能往模型上下文里塞指令。库里有什么就是什么。
    """
    r = svc.get_session_messages(cs)
    out = []
    for m in (r.get('messages') or [])[-HISTORY_TURNS:]:
        if m.get('message_type') not in (None, 'text'):
            continue
        c = (m.get('content') or '').strip()
        if c and m.get('role') in ('user', 'assistant'):
            out.append({'role': m['role'], 'content': c})
    return out


# ================= 会话 =================

@assistant_bp.route('/api/erp/assistant/sessions', methods=['POST'])
@require_auth
def assistant_session_create():
    """新建(或复用)一条侧边栏会话。body: {session_id, title?}"""
    me = _me()
    d = request.get_json(silent=True) or {}
    sid = (d.get('session_id') or '').strip()
    if not sid:
        return jsonify({'success': False, 'error': '缺少 session_id'}), 400
    if len(sid) > 128:
        return jsonify({'success': False, 'error': 'session_id 过长'}), 400
    svc = SessionService()
    r = svc.create_session_scoped(sid, me['id'], KIND, title=(d.get('title') or '')[:80] or '新会话')
    if not r.get('success'):
        return jsonify({'success': False, 'error': r.get('error'),
                        'migration_required': bool(r.get('migration_required'))}), 409
    return jsonify({'success': True, 'session': r['session'], 'is_new': r.get('is_new')})


@assistant_bp.route('/api/erp/assistant/sessions', methods=['GET'])
@require_auth
def assistant_session_list():
    me = _me()
    svc = SessionService()
    r = svc.list_sessions_scoped(me['id'], KIND)
    if not r.get('success'):
        return jsonify({'success': False, 'error': r.get('error'),
                        'migration_required': bool(r.get('migration_required')),
                        'sessions': []}), 409
    return jsonify({'success': True, 'sessions': r.get('sessions') or [],
                    'me': {'name': me['name'], 'email': me['email'], 'roles': me['roles'],
                           'financial': bool(set(me['roles']) & {'admin', 'procurement', 'finance'})}})


@assistant_bp.route('/api/erp/assistant/sessions/<chat_session_id>', methods=['GET'])
@require_auth
def assistant_session_get(chat_session_id):
    me = _me()
    svc = SessionService()
    r = svc.get_owned_session(chat_session_id, me['id'], KIND)
    if not r.get('success'):
        # 不是自己的 → 404 而不是 403:403 等于确认"这条会话存在",可以拿来探测。
        code = 409 if r.get('migration_required') else 404
        return jsonify({'success': False, 'error': r.get('error'),
                        'migration_required': bool(r.get('migration_required'))}), code
    m = svc.get_session_messages(chat_session_id)
    return jsonify({'success': True, 'session': r['session'], 'messages': m.get('messages') or []})


@assistant_bp.route('/api/erp/assistant/sessions/<chat_session_id>', methods=['DELETE'])
@require_auth
def assistant_session_delete(chat_session_id):
    me = _me()
    r = SessionService().delete_session_scoped(chat_session_id, me['id'], KIND)
    if not r.get('success'):
        return jsonify({'success': False, 'error': r.get('error'),
                        'migration_required': bool(r.get('migration_required'))}), 409
    return jsonify({'success': True})


@assistant_bp.route('/api/erp/assistant/sessions/<chat_session_id>/title', methods=['PUT'])
@require_auth
def assistant_session_title(chat_session_id):
    me = _me()
    d = request.get_json(silent=True) or {}
    title = (d.get('title') or '').strip()[:80]
    if not title:
        return jsonify({'success': False, 'error': '标题不能为空'}), 400
    r = SessionService().rename_session_scoped(chat_session_id, me['id'], title, KIND)
    if not r.get('success'):
        return jsonify({'success': False, 'error': r.get('error')}), 404
    return jsonify({'success': True, 'session': r.get('session')})


# ================= 对话(SSE)=================

@assistant_bp.route('/api/erp/assistant/chat/stream', methods=['POST'])
@require_auth
def assistant_chat_stream():
    """侧边栏对话。转发给 coo,把 SSE 原样吐回,收尾时把这一轮存进会话。

    存库**只存两条**(user + assistant):session_messages 上有 UNIQUE(chat_session_id, created_at),
    逐 token 落库会撞唯一键;工具轨迹塞进 assistant 行的 card_data,不另开表。
    """
    missing = _coo_missing()
    if missing:
        return missing
    me = _me()
    d = request.get_json(silent=True) or {}
    text = (d.get('text') or '').strip()
    cs = (d.get('chat_session_id') or '').strip()
    if not text:
        return jsonify({'success': False, 'error': 'text 不能为空'}), 400
    if not is_uuid(cs):
        return jsonify({'success': False, 'error': 'chat_session_id 不是合法的会话 id'}), 400
    try:
        page_context = production_page_context(d.get('page_context'))
    except ValueError as exc:
        return jsonify(success=False,error=str(exc)),400

    svc = SessionService()
    owned = svc.get_owned_session(cs, me['id'], KIND)
    if not owned.get('success'):
        code = 409 if owned.get('migration_required') else 404
        return jsonify({'success': False, 'error': owned.get('error'),
                        'migration_required': bool(owned.get('migration_required'))}), code

    history = _history(svc, cs)
    is_first = not history
    svc.add_message(cs, 'user', text, **({'card_data':{'page_context':page_context}} if page_context else {}))
    if is_first:
        svc.rename_session_scoped(cs, me['id'], text[:24], KIND)

    model_text = text if not page_context else (
        '当前产线看板筛选（仅查询条件，不改变权限；用户明确另给条件时以用户为准）：\n'
        + json.dumps(page_context,ensure_ascii=False) + '\n\n用户问题：\n' + text)
    payload = {'text': model_text, 'history': history, 'session_id': cs, 'surface': 'erp'}

    def gen():
        got = {'reply': '', 'tools': [], 'error': ''}
        yield ': connected\n\n'
        try:
            r = _rq.post(f'{COO_BASE}/chat/stream', json=payload,
                         headers=_coo_headers(me, cs), stream=True, timeout=CHAT_TIMEOUT)
        except Exception as e:
            yield _sse('error', {'message': f'连不上 AI 服务:{e}'})
            svc.add_message(cs, 'assistant', f'（连不上 AI 服务:{str(e)[:120]}）')
            return
        if r.status_code != 200:
            body = (r.text or '')[:300]
            yield _sse('error', {'message': f'AI 服务返回 {r.status_code}:{body}'})
            svc.add_message(cs, 'assistant', f'（AI 服务返回 {r.status_code}）')
            return
        ev, data = None, ''
        for raw in r.iter_lines(chunk_size=1, decode_unicode=True):
            line = '' if raw is None else raw
            if line == '':
                if data:
                    try:
                        j = json.loads(data)
                    except Exception:
                        j = {}
                    if ev == 'done':
                        got['reply'] = j.get('reply') or ''
                        # coo 在 done 里也带一份工具名。tool 帧万一丢一个,这里能补齐轨迹。
                        for n in (j.get('used') or []):
                            if n and n not in got['tools']:
                                got['tools'].append(n)
                    elif ev == 'tool':
                        if j.get('name'):
                            got['tools'].append(j['name'])
                    elif ev == 'error':
                        got['error'] = j.get('message') or ''
                ev, data = None, ''
                yield '\n'
                continue
            if line.startswith('event:'):
                ev = line[6:].strip()
            elif line.startswith('data:'):
                data += line[5:].strip()
            yield line + '\n'          # 原样转发:少拼一次帧,就不会和 coo 的格式走岔
        # 收尾落库。add_message 拒绝空正文,所以给个占位,别让整个请求在最后炸掉。
        try:
            body = got['reply'] or (f"（这一轮没给出答复:{got['error']}）" if got['error'] else '（没有生成内容）')
            svc.add_message(cs, 'assistant', body[:20000],
                            card_data=({'tools': got['tools']} if got['tools'] else None))
        except Exception as e:
            print(f'[assistant] 落库失败(不影响已显示的回复): {e}')

    return Response(stream_with_context(gen()), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache, no-transform',
                             'X-Accel-Buffering': 'no',
                             'Connection': 'keep-alive'})


# ================= 跨人问询 =================

def _inquiry_accounts(me):
    """Resolve inquiry ownership from the trusted COO directory, never browser-supplied aliases."""
    if not COO_BASE:
        return [me['email']]
    response = _rq.get(COO_BASE + '/work/accounts', headers=_coo_headers(me), timeout=(5, 20))
    response.raise_for_status()
    data = response.json()
    accounts = data.get('accounts') if isinstance(data, dict) else None
    if not isinstance(data, dict) or not data.get('success') or not isinstance(accounts, list) or not 1 <= len(accounts) <= 50 or any(
            not isinstance(value, str) or not value.strip() or len(value) > 200 for value in accounts):
        raise RuntimeError('问询身份关联暂不可用，请稍后刷新')
    if me['email'] not in accounts:
        raise RuntimeError('问询身份关联与当前登录账号不一致')
    return accounts

@assistant_bp.route('/api/erp/assistant/inquiries', methods=['GET'])
@require_auth
def assistant_inquiries():
    """box=inbox(问我的)|outbox(我问出去的)。带未答/新答复角标数。"""
    me = _me()
    box = 'inbox' if (request.args.get('box') or 'inbox') == 'inbox' else 'outbox'
    status = request.args.get('status') or None
    try:
        accounts = _inquiry_accounts(me)
        rows = assistant_store.list_for(me['email'], box, status, accounts=accounts)
        counts = assistant_store.counts(me['email'], accounts=accounts)
        return jsonify({'success': True, 'box': box, 'items': rows, 'counts': counts})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@assistant_bp.route('/api/erp/assistant/schedules', methods=['GET'])
@require_auth
def assistant_schedules():
    """我登记过的延时任务(还没跑 / 跑完了都在这)。"""
    me = _me()
    try:
        return jsonify({'success': True, 'items': assistant_store.schedules(me['email'])})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
