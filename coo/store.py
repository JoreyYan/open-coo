# -*- coding: utf-8 -*-
"""COO 自己的记忆与事件日志:直接走 Supabase REST(和 ERP 同一个库),不引 supabase-py。
表:coo_memory(kind,text,meta) / harness_event_log / feishu_msg / feishu_poll /
    ai_inquiry(跨人问询) / ai_schedule(延时任务) —— 见 backend/sql。

服务端用 service_role,RLS 在这里是被绕过的:所以**归属过滤必须显式写进查询**,
不能指望数据库策略兜底。凡是带 email 的查询,email 一律由调用方从 identity.Actor 传进来。"""
import os
import random
import re
import string
import json
import hashlib
import requests
from datetime import datetime, timezone, timedelta

_CN = timezone(timedelta(hours=8))
URL = (os.getenv('SUPABASE_URL') or '').rstrip('/')
KEY = os.getenv('SUPABASE_SERVICE_ROLE_KEY') or os.getenv('SUPABASE_SERVICE_KEY') or os.getenv('SUPABASE_KEY') or ''


def _h(extra=None):
    h = {'apikey': KEY, 'Authorization': f'Bearer {KEY}', 'Content-Type': 'application/json'}
    if extra:
        h.update(extra)
    return h


def ok():
    return bool(URL and KEY)


def fmt_cn(ts, fmt='%Y-%m-%d %H:%M'):
    """把库里读出来的 timestamptz 转成北京时间再格式化。**念给人/给模型听的一律走这个。**

    PostgREST 回的是 **UTC 串**(线上实测:'2026-10-14T16:14:06.060273+00:00')。直接
    str(...)[:16] 会把尾部偏移一起裁掉,等于把 UTC 挂钟时间当北京时间念出来 ——
    20:14 说"2 小时后"登记成 00:14(+08:00),读回来显示 16:14,那是 6 小时**前**,
    用户照着错时间安排事而且不会有人发现。
    注意判定用的过滤值(run_at=lte.…)不受影响:PostgREST 能正确解析带偏移的串。
    只有"念出来"这条要转。
    """
    s = str(ts or '').strip()
    if not s:
        return ''
    try:
        d = datetime.fromisoformat(s.replace('Z', '+00:00'))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(_CN).strftime(fmt)
    except Exception:
        return s[:16].replace('T', ' ')   # 认不出就退回原样截断,别为了显示把流程炸掉


_UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


def uuid_or_none(v):
    """只放真像 uuid 的值进 uuid 列,否则给 None。

    session_id 在调试口 `POST /chat` 是从 body 传进来的,拿 'abc' 去写 ai_inquiry 的
    uuid 列会让 PostgREST 抛 22P02,用户看到的是 Postgres 报错而不是"问询已登记"。
    (CLAUDE.md 上就写着这条:uuid 列不要拿非 uuid 字符串去用。)
    """
    s = str(v or '').strip()
    return s if _UUID_RE.match(s) else None


def insert(table, row):
    if not ok():
        return None
    r = requests.post(f'{URL}/rest/v1/{table}', headers=_h({'Prefer': 'return=representation'}),
                      data=json.dumps(row, ensure_ascii=False, default=str).encode('utf-8'), timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f'{table} insert {r.status_code}: {r.text[:200]}')
    d = r.json()
    return d[0] if isinstance(d, list) and d else d


def select(table, params):
    if not ok():
        return []
    r = requests.get(f'{URL}/rest/v1/{table}', headers=_h(), params=params, timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f'{table} select {r.status_code}: {r.text[:200]}')
    return r.json()


# ---- 记忆 ----

def remember(kind, text, meta=None):
    """kind: note(人交代的偏好/规则) / decision / seen(已处理标记) / plan(某天发过的稿)"""
    return insert('coo_memory', {'kind': kind, 'text': text, 'meta': meta or {}})


def recall(kind=None, limit=30):
    p = {'select': 'kind,text,meta,created_at', 'order': 'created_at.desc', 'limit': str(limit)}
    if kind:
        p['kind'] = f'eq.{kind}'
    return select('coo_memory', p)


def compact_memories(rows, *, max_text=1200, max_meta_chars=600):
    """Bound oversized memory entries so legacy dumps do not bloat every model prompt."""
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            out.append(row)
            continue
        item = dict(row)
        text = item.get('text')
        if isinstance(text, str) and len(text) > max_text:
            item['text'] = text[:max_text] + f'…[已截断，原长 {len(text)} 字]'
            item['text_truncated'] = True
        if 'meta' in item and item['meta'] is not None:
            raw_meta = json.dumps(item['meta'], ensure_ascii=False, default=str)
            if len(raw_meta) > max_meta_chars:
                item['meta'] = {'_trimmed': True, 'original_chars': len(raw_meta),
                                'preview': raw_meta[:max_meta_chars]}
        out.append(item)
    return out


def get_flag(key):
    rows = select('coo_memory', {'select': 'text,meta', 'kind': 'eq.seen', 'text': f'eq.{key}',
                                 'order': 'created_at.desc', 'limit': '1'})
    return (rows[0].get('meta') if rows else None)


def set_flag(key, meta):
    return insert('coo_memory', {'kind': 'seen', 'text': key, 'meta': meta})


# ---- 群消息台账(feishu_msg / feishu_poll,见 backend/sql/feishu_msg.sql)----
# 表还没建时一律返回空,不抛——AI 少一层记忆不该让整条流程挂掉。

def _soft(fn, default):
    try:
        return fn()
    except Exception as e:
        print(f'[store] 台账不可用({e}),按空处理', flush=True)
        return default


def recent_chat(chat_id, limit=12):
    """该群最近的消息(旧→新)。进系统提示,让"它/那个"这类指代接得住。"""
    if not chat_id:
        return []
    def go():
        rows = select('feishu_msg', {'select': 'sender_name,text,msg_time', 'chat_id': f'eq.{chat_id}',
                                     'order': 'msg_time.desc', 'limit': str(limit)})
        return list(reversed(rows))
    return _soft(go, [])


def search_msgs(keyword, chat_name=None, days=30, limit=30, chat_id=None):
    """按关键词在台账里找历史消息。keyword 为空则返回最近的消息。

    chat_id 是**作用域**(侧边栏里非 admin 被强制收窄到主群,见 policy.allowed)。
    它和 chat_name 是两个维度:chat_name 是模型想按名字模糊找的,chat_id 是系统钉死的边界。
    两者都传时以 chat_id 为准 —— 边界不能被模型的参数绕开。
    """
    since = (now() - timedelta(days=max(1, days))).isoformat()
    p = {'select': 'chat_name,sender_name,text,msg_time', 'msg_time': f'gte.{since}',
         'order': 'msg_time.desc', 'limit': str(min(limit, 200))}
    if keyword:
        p['text'] = f'ilike.*{keyword}*'
    if chat_id:
        p['chat_id'] = f'eq.{chat_id}'
    elif chat_name:
        p['chat_name'] = f'ilike.*{chat_name}*'
    return _soft(lambda: select('feishu_msg', p), [])


def group_files(keyword=None, days=90, limit=30, chat_id=None):
    """群里发过的文件。8D 报告、承认书、测试报告都从这儿找。chat_id 语义同 search_msgs。

    **必须带 message_id**:附件要真拿到手上得调飞书的
    `/im/v1/messages/{message_id}/resources/{file_key}`,少了它 files 里那串 file_key
    只是一串没有出处的编号,下载不了(attach_file_to_issue 就卡在这)。
    """
    since = (now() - timedelta(days=max(1, days))).isoformat()
    p = {'select': 'message_id,chat_id,chat_name,sender_name,text,files,msg_time', 'msg_time': f'gte.{since}',
         'msg_type': 'eq.file', 'order': 'msg_time.desc', 'limit': str(min(limit, 200))}
    if keyword:
        p['text'] = f'ilike.*{keyword}*'
    if chat_id:
        p['chat_id'] = f'eq.{chat_id}'
    rows = _soft(lambda: select('feishu_msg', p), [])
    return [{'chat': r.get('chat_name'), 'chat_id': r.get('chat_id'), 'sender': r.get('sender_name'), 'name': r.get('text'),
             'at': fmt_cn(r.get('msg_time')), 'message_id': r.get('message_id'),
             'files': r.get('files') or []} for r in rows]


def upsert_msgs(rows):
    """只追加。message_id 唯一,重复拉不会写两遍。"""
    if not ok() or not rows:
        return 0
    r = requests.post(f'{URL}/rest/v1/feishu_msg',
                      headers=_h({'Prefer': 'resolution=merge-duplicates,return=minimal'}),
                      params={'on_conflict': 'message_id'},
                      data=json.dumps(rows, ensure_ascii=False, default=str).encode('utf-8'), timeout=60)
    if r.status_code >= 300:
        raise RuntimeError(f'feishu_msg upsert {r.status_code}: {r.text[:200]}')
    import matter_ingest
    matter_ingest.messages(rows)
    return len(rows)


def poll_state(chat_id):
    rows = _soft(lambda: select('feishu_poll', {'select': '*', 'chat_id': f'eq.{chat_id}', 'limit': '1'}), [])
    return rows[0] if rows else None


def poll_save(chat_id, chat_name=None, last_msg_time=None, ok_=True, error=None, msg_count=0):
    row = {'chat_id': chat_id, 'chat_name': chat_name, 'last_ok': bool(ok_), 'last_error': (error or '')[:500],
           'last_poll_at': now().isoformat(), 'msg_count': int(msg_count or 0)}
    if last_msg_time:
        row['last_msg_time'] = last_msg_time
    if not ok():
        return None
    r = requests.post(f'{URL}/rest/v1/feishu_poll',
                      headers=_h({'Prefer': 'resolution=merge-duplicates,return=minimal'}),
                      params={'on_conflict': 'chat_id'},
                      data=json.dumps([row], ensure_ascii=False, default=str).encode('utf-8'), timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f'feishu_poll upsert {r.status_code}: {r.text[:200]}')
    return row


def log_event(event_id, chat_id, sender, text, action, result):
    try:
        insert('harness_event_log', {'event_id': event_id, 'chat_id': chat_id, 'sender': sender,
                                     'text': (text or '')[:1000], 'action': action, 'result': (result or '')[:1000]})
    except Exception as e:
        print(f'[store] 事件日志失败: {e}', flush=True)


# ---- 私聊出站台账(coo_dm_log / coo_p2p,见 backend/sql/coo_dm_log.sql)----
# 「我私下跟你说了什么,你回了没有、做了没有」—— 在这张表之前,发出去的话一个字都没留。

_TASK_NO_RE = re.compile(r'T-\d{8}-\d{3}')


def log_dm(kind, text, to_open_id='', to_email='', to_name='', message_id=None,
           error=None, kinds=None, biz_date=None):
    """记一条**已经发出去**(或明确发失败)的私聊。

    时序铁律:**只在 send_dm 返回之后调**,绝不先记 —— 先记的话,一次发送失败会被记成
    "已发出"。dry 一个字都不记(见 remind._deliver)。

    task_nos 用**正则从最终文本里抠**,不从调用方的 items 取:render_person 会截断
    (_section 的 _LIMIT、末尾的 _MAX_CHARS),被截掉的条目对方根本没看见 ——
    拿它去问责"你怎么没做"是错的。**记他真看到的东西。**

    台账写不进去**绝不能**让一条已发出的私聊变成"看起来没发"(重发/回滚都是事故),
    所以这里的异常一律吃掉、只打日志,和 log_event 一个路子。
    """
    try:
        if not ok():
            return None
        t = str(text or '')
        return insert('coo_dm_log', {
            'dedup_key': hashlib.sha1(
                f'{kind}|{biz_date or ""}|{to_open_id or ""}|{t}'.encode('utf-8')).hexdigest(),
            'biz_date': biz_date or now().date().isoformat(), 'kind': kind,
            'to_email': to_email or '', 'to_name': to_name or '', 'to_open_id': to_open_id or '',
            'text': t, 'message_id': message_id, 'error': error or None,
            'task_nos': sorted(set(_TASK_NO_RE.findall(t))),
            'kinds': kinds or {}})
    except Exception as e:
        # 撞 unique(dedup_key)不是错:同一条稿子重跑一遍,本来就只该有一行。
        # 其余错误(表还没建)也只是记不到台账,不该影响已经发出去的消息。
        if ' 409' not in str(e):
            print(f'[store] 私聊台账写入失败(不影响已发出的消息): {e}', flush=True)
        return None


def p2p_chat_of(open_id):
    """open_id → 私聊 chat_id。表还没建 / 他从没私聊过 → ''(调用方自己决定怎么措辞)。"""
    oid = str(open_id or '').strip()
    if not oid:
        return ''
    rows = _soft(lambda: select('coo_p2p', {'select': 'chat_id', 'open_id': f'eq.{oid}', 'limit': '1'}), [])
    return (rows[0].get('chat_id') if rows else '') or ''


def remember_p2p(open_id, chat_id, name=''):
    """记一条私聊会话映射。best-effort:失败只打日志(和 log_event 一样)。

    feishu_msg 没有 chat_type 列、飞书的发私聊接口也不回 chat_id,所以"这是他跟我
    的私聊"这个身份**只在事件回调那一瞬**存在(见 app._handle_message)。不在这里
    记下来,回执就没法把私聊回复从群发言里分出来。
    """
    oid, cid = str(open_id or '').strip(), str(chat_id or '').strip()
    if not (oid and cid):
        return None
    try:
        if not ok():
            return None
        r = requests.post(f'{URL}/rest/v1/coo_p2p',
                          headers=_h({'Prefer': 'resolution=merge-duplicates,return=minimal'}),
                          params={'on_conflict': 'open_id'},
                          data=json.dumps([{'open_id': oid, 'chat_id': cid, 'name': name or '',
                                            'last_seen': now().isoformat()}],
                                          ensure_ascii=False, default=str).encode('utf-8'), timeout=30)
        if r.status_code >= 300:
            raise RuntimeError(f'coo_p2p upsert {r.status_code}: {r.text[:200]}')
        return cid
    except Exception as e:
        print(f'[store] 私聊映射写入失败(不影响消息处理): {e}', flush=True)
        return None


def save_judge(row_id, judge_key, judge):
    """把模型读回复的结果**缓存到台账行上**,而不是每次看都重算。

    页面默认读缓存(judge=0),只有 judge_key 变了(回复集合变了)才重跑 ——
    这是"看一次页面不调一次 LLM"的全部机制。
    """
    try:
        return _patch('coo_dm_log', {'id': f'eq.{row_id}'},
                      {'judge': judge, 'judge_key': judge_key, 'judged_at': now().isoformat()})
    except Exception as e:
        print(f'[store] 判断缓存写入失败: {e}', flush=True)
        return None


# ---- 跨人问询(ai_inquiry,见 backend/sql/ai_inquiry.sql)----
# 为什么不复用 harness_task:那张表的生命周期绑在主群广播 + 每日催办上(每天 +1 remind_count、
# 渲染进派工稿)。对"任务"那是特性,对"某个人的一句私密提问"是事故 —— 问题正文会被发到全公司群里。
# 语义不同,表就不共用。

Q_OPEN, Q_ANSWERED, Q_CLOSED, Q_DECLINED = 'open', 'answered', 'closed', 'declined'
_INQ_COLS = ('thread_no,from_email,from_name,to_email,to_name,question,status,context_ref,'
             'answer,answered_at,created_at')


def _missing_table(table, e):
    """新表还没建时的报错文案。别把 PostgREST 的 404 原样丢给模型/用户。"""
    s = str(e)
    if 'PGRST205' in s or '42P01' in s or ' 404' in s:
        return RuntimeError(f'{table} 表不存在:请在 Supabase 执行 backend/sql 里对应的建表脚本')
    return e


def _thread_no():
    """Q-YYYYMMDD-NNN。今天第几条 —— 并发下可能撞车,靠 unique 约束兜,撞了就重试。"""
    day = now().strftime('%Y%m%d')
    try:
        n = len(select('ai_inquiry', {'select': 'id', 'thread_no': f'like.Q-{day}-%', 'limit': '1000'}))
    except Exception:
        n = random.randint(0, 900)
    return f'Q-{day}-{n + 1:03d}'


# 少打扰人:同一件任务对同一个人只留一条未答的问询。再问就接在原来那条上,最多问 ASK_LIMIT 次,
# 两次之间至少隔 ASK_GAP_HOURS 小时;问满了还没回,就停下来交给交办人定,不再催这个人。
# 2026-12 实际发生过:一条任务累计开了 44 条问询,对方早就不回了,还在每天新开一条。
ASK_LIMIT, ASK_GAP_HOURS = 3, 48


class InquiryHeld(RuntimeError):
    """这件事已经问过这个人,现在不该再打扰他。消息是写给模型看的下一步怎么办。"""


def _task_ref(context_ref):
    m = re.search(r'T-\d{8}-\d+', context_ref or '')
    return m.group(0) if m else ''


def _open_for_task(to_email, task_no):
    # 查不到就当没有:宁可多开一条,也不能因为这一步读失败让问询发不出去
    rows = _soft(lambda: select('ai_inquiry', {'select': '*', 'to_email': f'eq.{to_email}', 'status': f'eq.{Q_OPEN}',
                                               'context_ref': f'like.*{task_no}*', 'order': 'created_at.asc',
                                               'limit': '20'}), [])
    return [r for r in rows or [] if task_no in re.findall(r'T-\d{8}-\d+', r.get('context_ref') or '')]


def _ask_again(existing, question, context_json=None):
    """接着原来那条问:不新开单号。问满次数或隔得太近就拒绝,由调用方转给交办人。"""
    meta = dict(existing.get('context_json') or {})
    asks = int(meta.get('asks') or 1)
    last = meta.get('last_ask_at') or existing.get('created_at') or ''
    who = existing.get('to_name') or existing.get('to_email') or '对方'
    no = existing.get('thread_no')
    if asks >= ASK_LIMIT:
        raise InquiryHeld(f'{no} 已经就这件事问过{who} {asks} 次，都没有回复，不再催这个人。'
                          '先自己查业务记录能不能核实；核实不了就写进给交办人的简报，由交办人决定，交办人回话之前不要再问。')
    try:
        hours = (now() - datetime.fromisoformat(str(last).replace('Z', '+00:00'))).total_seconds() / 3600
    except ValueError:
        hours = ASK_GAP_HOURS
    if hours < ASK_GAP_HOURS:
        raise InquiryHeld(f'{no} 在 {fmt_cn(last)} 刚问过{who}，还没有回复。'
                          f'同一件事两次之间至少隔 {ASK_GAP_HOURS} 小时；这段时间先自己查证据，或者等回复。')
    at = now().isoformat()
    meta.update(asks=asks + 1, last_ask_at=at,
                followups=(meta.get('followups') or [])[-4:] + [{'at': at, 'question': (question or '')[:1000]}])
    if (context_json or {}).get('operation_id'):
        meta['operation_id'] = context_json['operation_id']     # 同一次操作重试时能认回这一条
    _patch('ai_inquiry', {'thread_no': f'eq.{no}', 'status': f'eq.{Q_OPEN}'}, {'context_json': meta})
    return {**existing, 'context_json': meta, 'reused': True, 'asks': asks + 1, 'latest_question': (question or '').strip()}


def inquiry_add(from_actor, to_email, question, to_name='', context_ref='', context_json=None,
                session_id=None, surface='erp'):
    """开一条问询。返回落库后的行(含 thread_no)。

    from_email 只能是**已解析出身份**的人 —— 匿名问询没有收件人可回,放进去就是死信。
    """
    if not (from_actor.email or '').strip():
        raise RuntimeError('发起问询需要先确认你的身份')
    to_email = (to_email or '').strip().lower()
    if not to_email:
        raise RuntimeError('要问谁?给我一个邮箱或姓名')
    row = {'from_email': from_actor.email.lower(), 'from_name': from_actor.name or from_actor.email,
           'to_email': to_email, 'to_name': (to_name or '').strip(), 'question': (question or '').strip()[:4000],
           'status': Q_OPEN, 'context_ref': (context_ref or '')[:300], 'context_json': context_json or {},
           'from_session_id': uuid_or_none(session_id), 'from_surface': surface}
    if not row['question']:
        raise RuntimeError('问题不能为空')
    task_no = _task_ref(row['context_ref'])
    if task_no:
        opened = _open_for_task(to_email, task_no)
        if opened:
            return _ask_again(opened[0], row['question'], context_json)
    row['context_json'] = {**row['context_json'], 'asks': 1, 'last_ask_at': now().isoformat()}
    last = None
    for _ in range(5):
        row['thread_no'] = _thread_no()
        try:
            return insert('ai_inquiry', row)
        except Exception as e:
            last = e
            if ' 409' not in str(e):          # 只有单号撞车才重试,别的错(缺表/缺列)立刻报
                raise _missing_table('ai_inquiry', e)
    raise RuntimeError(f'问询单号生成失败: {last}')


def inquiry_by_no(thread_no):
    rows = select('ai_inquiry', {'select': '*', 'thread_no': f'eq.{thread_no}', 'limit': '1'})
    return rows[0] if rows else None


def inquiry_answer(thread_no, answer, to_email=None, answer_session_id=None):
    """回一条问询。to_email 非空时**必须**是收件人本人(防越权替别人作答)。"""
    row = inquiry_by_no(thread_no)
    if not row:
        return None, f'没有找到问询 {thread_no}'
    if to_email and (row.get('to_email') or '').lower() != to_email.lower():
        return None, f'{thread_no} 不是问你的,不能替你答复'
    if row.get('status') != Q_OPEN:
        return None, f'{thread_no} 已经是 {row.get("status")} 状态,不用再答'
    upd = {'answer': (answer or '').strip()[:8000], 'status': Q_ANSWERED,
           'answered_at': now().isoformat(), 'answer_session_id': uuid_or_none(answer_session_id)}
    return _patch('ai_inquiry', {'thread_no': f'eq.{thread_no}'}, upd), ''


def inquiry_list(email, box='inbox', status=None, limit=50):
    """inbox = 问我的,outbox = 我问出去的。email 必填 —— 这是唯一的作用域。"""
    col = 'to_email' if box == 'inbox' else 'from_email'
    p = {'select': _INQ_COLS, 'order': 'created_at.desc', 'limit': str(min(limit, 200))}
    if email:
        p[col] = f'eq.{email.lower()}'
    if status:
        p['status'] = f'eq.{status}'
    return _soft(lambda: select('ai_inquiry', p), [])


def inquiry_open_by_owner():
    """按收件人汇总还没答的问询条数:[{email, name, n}]。

    派工稿只拿它拼一行**条数**。问题正文绝不进派工稿 —— 那张稿子发全公司群
    (harness_api.MAIN_CHAT_ID),而问询是"某个人问某个人"的私事。正文只走私聊和侧边栏。
    """
    rows = _soft(lambda: select('ai_inquiry', {'select': 'to_email,to_name', 'status': f'eq.{Q_OPEN}',
                                               'limit': '1000'}), [])
    agg = {}
    for r in rows:
        em = (r.get('to_email') or '').lower()
        if not em:
            continue
        a = agg.setdefault(em, {'email': em, 'name': r.get('to_name') or '', 'n': 0})
        a['n'] += 1
        if not a['name'] and r.get('to_name'):
            a['name'] = r['to_name']
    return sorted(agg.values(), key=lambda x: -x['n'])


def inquiry_counts(email):
    """未答角标:(问我且 open 的条数, 我问出去且已回答的条数)。"""
    if not email:
        return {'inbox_open': 0, 'outbox_answered': 0}
    a = _soft(lambda: select('ai_inquiry', {'select': 'id', 'to_email': f'eq.{email.lower()}',
                                            'status': f'eq.{Q_OPEN}', 'limit': '1000'}), [])
    b = _soft(lambda: select('ai_inquiry', {'select': 'id', 'from_email': f'eq.{email.lower()}',
                                            'status': f'eq.{Q_ANSWERED}', 'limit': '1000'}), [])
    return {'inbox_open': len(a), 'outbox_answered': len(b)}


# ---- 延时任务(ai_schedule,见 backend/sql/ai_schedule.sql)----
# 为什么落表而不是只塞 APScheduler 内存:Railway 每次重新部署都会换容器。
# 内存里的定时任务一重启就没了 —— 而"2 小时后拉今天的测试数据"正好跨过部署窗口。

def schedule_add(actor, action, args=None, run_at=None, delay_minutes=None, label='',
                 surface='erp', chat_id=None, session_id=None):
    if not (actor.email or '').strip():
        raise RuntimeError('登记定时任务需要先确认你的身份(到时结果要发回给你)')
    if run_at:
        when = str(run_at)
    else:
        mins = max(1, int(delay_minutes or 0))
        when = (now() + timedelta(minutes=mins)).isoformat()
    return insert('ai_schedule', {'owner_email': actor.email.lower(), 'owner_name': actor.name or '',
                                  'surface': surface, 'chat_id': chat_id, 'session_id': session_id,
                                  'action': action, 'args': args or {}, 'label': (label or '')[:200],
                                  'run_at': when, 'status': 'pending'})


def schedule_due(limit=5):
    """到点该跑的。只领 pending,并且**先标 running 再跑** —— 两个 worker/两次 tick 重叠时不重复执行。"""
    rows = _soft(lambda: select('ai_schedule', {'select': '*', 'status': 'eq.pending',
                                                'run_at': f'lte.{now().isoformat()}',
                                                'order': 'run_at.asc', 'limit': str(limit)}), [])
    out = []
    for r in rows:
        try:
            claimed = _patch('ai_schedule', {'id': f"eq.{r['id']}", 'status': 'eq.pending'},
                             {'status': 'running'})
        except Exception:
            continue
        if claimed:
            out.append(r)
    return out


def schedule_reap(stale_minutes=15):
    """把卡在 running 的行放回 pending。每分钟的 tick 开头调一次。

    认领是 pending → running,但进程如果在这中间没了(Railway 换容器 / OOM / 被 kill),
    行就永远停在 running —— 而 tick 只查 pending,于是用户 2 小时前登记的活儿**静默地
    再也不会跑**。这正好打在这张表"重启不丢、接着跑"的卖点上,只对"还没被认领"的行成立。

    代价说清楚:如果进程是在"飞书消息已经发出去、还没写 done"之间死的,重跑会**再发一次**。
    取这个取舍是因为"静默永不执行"比"偶尔重发一条"更难被发现。15 分钟远大于跑一轮的
    上限(ERP 调用 180s + 发送),正常执行不会被误收。
    """
    cutoff = (now() - timedelta(minutes=int(stale_minutes))).isoformat()
    stuck = _soft(lambda: select('ai_schedule', {'select': 'id,label,run_at', 'status': 'eq.running',
                                                 'run_at': f'lte.{cutoff}', 'limit': '20'}), [])
    n = 0
    for r in stuck:
        try:
            if _patch('ai_schedule', {'id': f"eq.{r['id']}", 'status': 'eq.running'},
                      {'status': 'pending'}):
                n += 1
        except Exception:
            pass
    if n:
        print(f'[coo] 收回 {n} 条卡在 running 的延时任务(上次多半是执行到一半进程就没了)', flush=True)
    return n


def schedule_finish(row_id, status, result=''):
    return _patch('ai_schedule', {'id': f'eq.{row_id}'},
                  {'status': status, 'result': str(result)[:8000], 'finished_at': now().isoformat()})


def schedule_list(email, limit=30):
    p = {'select': '*', 'order': 'run_at.desc', 'limit': str(min(limit, 100))}
    if email:
        p['owner_email'] = f'eq.{email.lower()}'
    return _soft(lambda: select('ai_schedule', p), [])


# ---- 局部更新(PostgREST PATCH)----

def _patch(table, where, values):
    if not ok():
        return None
    params = dict(where)
    r = requests.patch(f'{URL}/rest/v1/{table}', headers=_h({'Prefer': 'return=representation'}),
                       params=params, data=json.dumps(values, ensure_ascii=False, default=str).encode('utf-8'),
                       timeout=30)
    if r.status_code >= 300:
        raise _missing_table(table, RuntimeError(f'{table} patch {r.status_code}: {r.text[:200]}'))
    d = r.json()
    return d[0] if isinstance(d, list) and d else None


def rand_id(n=8):
    return ''.join(random.choice(string.ascii_lowercase + string.digits) for _ in range(n))


def now():
    return datetime.now(_CN)
