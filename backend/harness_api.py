# -*- coding: utf-8 -*-
"""工作提示 harness:把 ERP 里"该有人去做的事"派到人头上,发飞书主群 @ 到人,并能在群里被 @ 派活。

三层:
  1. 事实层(确定性):逾期/临期/无交期且卡交付缺口的采购单、原厂欠返修回货、迟迟不发的申报、
     今日新议题/久未关闭议题、IQC 待检、判退待入不良仓、退回预告待接收、7 天产线 FAIL。
     每条都能在 ERP 里查到出处,不落表——它们的状态就是数据本身。
  2. 任务层(harness_task 表):人派的(ERP 接口)、群里 @soai 说一句派的、AI 建议的(proposed,回复"采纳"转正)。
     有负责人、到期日、提醒次数,完成/作废留痕。
  3. AI 层(DeepSeek,见 llm.py;DEEPSEEK_API_KEY):
     · 把自然语言派活解析成结构化任务("某供应商的资质导入准备 @张三")
     · 每天早上把事实+任务写成一段真正给人看的群消息(合并同类、排优先级、逾期点名、给一句今日首要)
     · 从事实里提出人还没登记的任务(只作建议,人采纳才算)
     AI 不可用时回落到确定性文本,消息照发。

接口:
  GET  /api/erp/harness/daily-tasks?ai=1        预览(不发)
  POST /api/erp/harness/daily-tasks/post        立即发群 body:{chat_id?, ai?}
  GET  /api/erp/harness/tasks?status=open       任务列表
  POST /api/erp/harness/task                    加任务 body:{text} 或 {title, owner, dept, due_date, detail, ref, ref_url, priority, by}
  POST /api/erp/harness/task/<no>/done|adopt|drop
  POST /api/erp/feishu/event                    飞书事件回调(url_verification + im.message.receive_v1)
  GET  /api/erp/admin/chat-members?chat_id=
定时:08:30 派工发群;17:30 收工提醒(只提逾期/今天到期/待采纳)。HARNESS_POST=0 全关。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import json
import time
import hashlib
import threading
import requests
from datetime import datetime, timedelta, timezone
from flask import Blueprint, request, jsonify
from harness_task_identity import TaskRejected

harness_bp = Blueprint('harness', __name__)
_CN = timezone(timedelta(hours=8))
_FS = 'https://open.feishu.cn/open-apis'

MAIN_CHAT_ID = site_config.get('HARNESS_CHAT_ID')
SELF_BASE = site_config.get('HARNESS_SELF_BASE').rstrip('/')
_OWNERS_DEFAULT = {'purchase': site_config.get('PURCHASE_OWNER'), 'quality': site_config.get('QUALITY_OWNER')}
_DEPT_LABEL = {'purchase': '采购', 'quality': '品质', 'rd': '研发', 'other': '其他'}
_PURCHASE_KW = re.compile(r'承认|采购|交期|连接器|供应商|来料|IQC|物料|建档|MOQ|报价')
_TASK_NO = re.compile(r'T-\d{8}-\d{3}')
_TASK_WRITE_LOCK = threading.RLock()


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _token():
    r = requests.post(f'{_FS}/auth/v3/tenant_access_token/internal',
                      json={'app_id': os.getenv('FEISHU_APP_ID'),
                            'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15)
    return r.json().get('tenant_access_token')


def _H(tk):
    return {'Authorization': f'Bearer {tk}', 'Content-Type': 'application/json; charset=utf-8'}


def _owners():
    try:
        o = json.loads(os.getenv('HARNESS_OWNERS') or '{}')
        return {**_OWNERS_DEFAULT, **{k: v for k, v in o.items() if v}}
    except Exception:
        return dict(_OWNERS_DEFAULT)


def _dept_of(owner):
    for k, v in _owners().items():
        if v == owner:
            return k
    return 'other'


def _now():
    return datetime.now(_CN)


# ================= LLM =================

def _llm(prompt, max_tokens=1500, system=None):
    """DeepSeek(llm.py)。生成类任务,thinking 关闭。"""
    import llm
    return llm.complete(prompt, system=system, max_tokens=max_tokens, temperature=0.2)


def _json_in(text):
    """从模型输出里抠 JSON(容忍 ```json 包裹)。"""
    m = re.search(r'```(?:json)?\s*([\[{].*?[\]}])\s*```', text, re.S) or re.search(r'([\[{].*[\]}])', text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


# ================= 群成员 / open_id =================

_member_cache = {'at': 0, 'chat': '', 'items': []}
_bot_cache = {'at': 0, 'open_id': None, 'name': None}


def chat_members(chat_id, tk=None):
    if _member_cache['chat'] == chat_id and time.time() - _member_cache['at'] < 3600 and _member_cache['items']:
        return _member_cache['items']
    tk = tk or _token()
    out, pt = [], None
    while True:
        p = {'member_id_type': 'open_id', 'page_size': 100}
        if pt:
            p['page_token'] = pt
        r = requests.get(f'{_FS}/im/v1/chats/{chat_id}/members', headers=_H(tk), params=p, timeout=30).json()
        if r.get('code') != 0:
            raise RuntimeError(f"读群成员失败 {r.get('code')} {r.get('msg')}")
        d = r.get('data') or {}
        out += [{'name': (m.get('name') or '').strip(), 'open_id': m.get('member_id')} for m in d.get('items') or []]
        pt = d.get('page_token')
        if not d.get('has_more') or not pt:
            break
    _member_cache.update({'at': time.time(), 'chat': chat_id, 'items': out})
    return out


def bot_info(tk=None):
    """机器人自己的 open_id/名字(判断群里是不是在 @ 我)。"""
    if _bot_cache['open_id'] and time.time() - _bot_cache['at'] < 86400:
        return _bot_cache
    tk = tk or _token()
    r = requests.get(f'{_FS}/bot/v3/info', headers=_H(tk), timeout=15).json()
    b = (r.get('bot') or {}) if r.get('code') == 0 else {}
    _bot_cache.update({'at': time.time(), 'open_id': b.get('open_id'), 'name': b.get('app_name')})
    return _bot_cache


def resolve_open_ids(names, chat_id, tk=None):
    got = {}
    try:
        got.update({k: v for k, v in json.loads(os.getenv('HARNESS_OPENIDS') or '{}').items() if v})
    except Exception:
        pass
    missing = [n for n in names if n and n not in got]
    if missing:
        try:
            for m in chat_members(chat_id, tk):
                if m.get('name') in missing and m.get('open_id'):
                    got[m['name']] = m['open_id']
        except Exception as e:
            print(f'[harness] 群成员查询失败: {e}', flush=True)
    missing = [n for n in names if n and n not in got]
    if missing:
        try:
            from po_draft_api import _name_to_openid_map
            mp = _name_to_openid_map(tk or _token())
            for n in missing:
                if mp.get(n):
                    got[n] = mp[n]
        except Exception:
            pass
    return got


def _name_of_open_id(open_id, chat_id):
    try:
        for m in chat_members(chat_id):
            if m.get('open_id') == open_id:
                return m.get('name')
    except Exception:
        pass
    return ''


# ================= 任务表 =================

def _gen_task_no(sb):
    pre = 'T-' + _now().strftime('%Y%m%d') + '-'
    rows = sb.table('harness_task').select('task_no').like('task_no', pre + '%').execute().data or []
    n = 0
    for r in rows:
        try:
            n = max(n, int(str(r['task_no']).rsplit('-', 1)[-1]))
        except (ValueError, IndexError):
            continue
    return f'{pre}{n + 1:03d}'


def task_add(title, owner=None, dept=None, detail='', due_date=None, ref='', ref_url='',
             priority=2, source='manual', created_by='', status='open', ai_note='', task_id=None):
    """Reuse active exact work and apply supplements; explicit board submissions reject an existing task."""
    title = re.sub(r'\s+', ' ', str(title or '')).strip()
    if not title:
        raise TaskRejected('任务标题不能为空')
    if len(title) > 200 or len(ref or '') > 100 or len(detail or '') > 2000 or len(ref_url or '') > 500:
        raise TaskRejected('任务字段过长，请保留准确的事项和关联信息，不能截断后重复登记')
    owner = (owner or '').strip()
    dept = dept or (_dept_of(owner) if owner else 'other')
    if dept in _owners() and not owner:
        owner = _owners()[dept]
    sb = _sb()
    row = {'title': title[:200], 'detail': (detail or '')[:2000] or None,
           'dept': dept, 'owner': owner or None, 'source': source, 'ref': (ref or '')[:100] or None,
           'ref_url': (ref_url or '')[:500] or None, 'priority': int(priority or 2),
           'due_date': due_date or None, 'status': status, 'created_by': (created_by or '')[:50] or None,
           'ai_note': (ai_note or '')[:500] or None}
    if task_id is not None:
        row['id'] = task_id
    from harness_task_identity import active_matches, supplement, tracked_suggestion
    # The ERP runs one threaded process. Serialize identity resolution, task-number
    # allocation and insertion together; this is not a cross-process database lock.
    with _TASK_WRITE_LOCK:
        matches = active_matches(sb, row, reject_ambiguous=True)
        if matches:
            existing = matches[0]
            if task_id is not None:
                if existing['id'] == task_id:
                    return existing
                raise TaskRejected(f"已有同一事项 {existing['task_no']}，负责人 {existing['owner']}；请查看或补充原任务，不重复登记")
            return supplement(sb, existing, row, _now().isoformat())
        tracked = tracked_suggestion(sb, row)
        if tracked:
            return tracked
        row['task_no'] = _gen_task_no(sb)
        res = sb.table('harness_task').insert(row).execute().data
        return (res or [row])[0]


def tasks_open(sb=None):
    sb = sb or _sb()
    return (sb.table('harness_task').select('*').in_('status', ['open', 'proposed'])
            .order('priority').order('created_at').execute().data or [])


def task_set(task_no, status, note='', by=''):
    """Change one task without reopening a duplicate of active work."""
    with _TASK_WRITE_LOCK:
        return _task_set(task_no, status, note, by)


def _task_set(task_no, status, note='', by=''):
    sb = _sb()
    rows = sb.table('harness_task').select('*').eq('task_no', task_no).execute().data or []
    if not rows:
        return None, f'没有 {task_no} 这条任务'
    if status in ('done', 'dropped') and rows[0]['status'] == status:
        _close_task_followups(sb, rows[0], by)
        return rows[0], None
    if status == 'open':
        from harness_task_identity import active_matches, normalized
        marker = re.search(r'【重复登记归并】主任务 (T-\d{8}-\d+)', rows[0].get('ai_note') or '')
        if marker:
            primary = sb.table('harness_task').select('*').eq('task_no', marker.group(1)).execute().data or []
            if primary and all(normalized(primary[0].get(k)) == normalized(rows[0].get(k)) for k in ('title', 'owner', 'ref')):
                return None, f"该编号已归并至 {marker.group(1)}，请操作主编号，不恢复重复记录"
        other = [r for r in active_matches(sb, rows[0]) if r['id'] != rows[0]['id']]
        if other:
            return None, f"同一事项已由 {other[0]['task_no']} 跟进，请操作主编号，不重复恢复旧记录"
    upd = {'status': status, 'updated_at': _now().isoformat()}
    if status == 'done':
        upd['done_at'] = _now().isoformat()
        upd['done_note'] = ((note or '') + (f'（{by}）' if by else ''))[:500] or None
    elif status == 'dropped' and note:
        previous = rows[0].get('ai_note') or ''
        record = f"【作废说明】{note}" + (f'（{by}）' if by else '')
        combined = previous + ('\n' if previous else '') + record
        if len(combined) > 500:
            return None, '作废说明空间不足，请先整理原记录；尚未作废'
        upd['ai_note'] = combined
    sb.table('harness_task').update(upd).eq('task_no', task_no).execute()
    rows[0].update(upd)
    if status in ('done', 'dropped'):
        _close_task_followups(sb, rows[0], by)
    return rows[0], None


def _close_task_followups(sb, task, by):
    """Stop exact task references; retries retain the original task and closure history."""
    number = task['task_no']
    from inquiry_followups import on_task_ended
    on_task_ended(sb, task)     # 挂在这条任务名下、还没答的问询一起收掉,不再催人
    rows = sb.table('coo_open_item').select('*').eq('ref', number).execute().data or []
    for row in rows:
        if row['state'] not in ('open', 'promised', 'waiting'):
            continue
        at = _now().isoformat()
        # coo.items.reconcile uses this marker to reopen only mechanical closures.
        reason = f"ERP 里已不在未关闭列表（{number} 已{'完成' if task['status'] == 'done' else '作废'}）"
        evidence = task.get('done_note') if task['status'] == 'done' else task.get('ai_note')
        if evidence:
            reason += '：' + evidence
        update = {'state': 'closed', 'closed_at': at, 'next_nudge_at': None,
                  'close_reason': reason, 'updated_at': at,
                  'history': (row.get('history') or []) + [{'at': at, 'kind': 'erp-terminal-sync',
                              'by': by or 'system:erp-task', 'ref': number, 'status': task['status']}]}
        query = sb.table('coo_open_item').update(update).eq('id', row['id']).eq('state', row['state'])
        if row.get('updated_at'):
            query = query.eq('updated_at', row['updated_at'])
        query.execute()
        saved = sb.table('coo_open_item').select('*').eq('id', row['id']).execute().data or []
        if not saved or saved[0]['state'] != 'closed' or saved[0].get('next_nudge_at') is not None:
            raise RuntimeError(f'{number} 原任务已结束，关联责任记录同步待重试；请保留原编号')


def _bump_reminded(task_nos):
    if not task_nos:
        return
    try:
        sb = _sb()
        for r in sb.table('harness_task').select('task_no,remind_count').in_('task_no', task_nos).execute().data or []:
            sb.table('harness_task').update({'last_reminded_at': _now().isoformat(),
                                             'remind_count': int(r.get('remind_count') or 0) + 1}).eq('task_no', r['task_no']).execute()
    except Exception:
        pass


def parse_task_text(text, by=''):
    """自然语言派活 → 结构化。先 AI,AI 不可用就按 @ 与关键词硬拆。"""
    text = str(text or '').strip()
    names = list(_owners().values())
    try:
        members = [m['name'] for m in chat_members(MAIN_CHAT_ID) if m.get('name')]
    except Exception:
        members = []
    today = _now().date().isoformat()
    prompt = f"""把下面这句派活的话解析成 JSON,只输出 JSON,不要解释。
今天是 {today}。可选负责人(必须从这里面挑,挑不到就 null):{json.dumps(sorted(set(names + members)), ensure_ascii=False)}
部门取值:purchase(采购)/quality(品质)/rd(研发)/other。默认:{json.dumps(_owners(), ensure_ascii=False)}
字段:title(动词开头的一句话,≤40字,不含@)、owner、dept、due_date(YYYY-MM-DD 或 null;"下周""三天内"要换算)、priority(1急/2常规/3低)、detail(原话里除标题外的补充,可空)、ref(涉及的单号/供应商/客户名,可空)
原话:{text}"""
    try:
        j = _json_in(_llm(prompt, max_tokens=400)) or {}
        if j.get('title'):
            if j.get('owner') and j['owner'] not in names + members:
                j['owner'] = None
            return {'title': j['title'], 'owner': j.get('owner'), 'dept': j.get('dept') or (_dept_of(j.get('owner')) if j.get('owner') else 'other'),
                    'due_date': j.get('due_date') or None, 'priority': int(j.get('priority') or 2),
                    'detail': j.get('detail') or '', 'ref': j.get('ref') or '', 'by_ai': True}
    except Exception as e:
        print(f'[harness] AI 解析派活失败,回落规则: {e}', flush=True)
    m = re.findall(r'@\s*([^\s@,，。;；]{2,8})', text)
    owner = next((n for n in m if n in names + members), None)
    title = re.sub(r'@\s*[^\s@,，。;；]{2,8}', '', text).strip(' ,，。;；') or text
    pri = 1 if re.search(r'紧急|急|今天|马上|立刻', text) else 2
    return {'title': title[:60], 'owner': owner, 'dept': _dept_of(owner) if owner else 'other',
            'due_date': None, 'priority': pri, 'detail': '', 'ref': '', 'by_ai': False}


# ================= 取数 =================

def _get(path, timeout=300):
    """经公网地址读自己的接口。要带服务密钥:这些接口归总闸(auth_gate)管,匿名读不到。"""
    try:
        key = (os.getenv('COO_KEY') or '').strip()
        return requests.get(SELF_BASE + path, timeout=timeout,
                            headers={'X-COO-Key': key} if key else {}).json()
    except Exception as e:
        return {'success': False, 'error': str(e)}


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _day(v):
    if not v:
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000, _CN).date()
        s = str(v)
        if len(s) == 10:
            return datetime.strptime(s, '%Y-%m-%d').date()
        return datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(_CN).date()
    except Exception:
        return None


def collect(today=None):
    today = today or _now().date()
    sb = _sb()
    d = {'date': today.isoformat(), 'errors': {}}

    try:
        rows = (sb.table('quality_issue').select('id,issue_no,status,severity,source,material_code,material,'
                                                'description,doc_url,created_at,supplier_name')
                .neq('status', '关闭').order('created_at', desc=True).execute().data or [])
        for r in rows:
            c = _day(r.get('created_at'))
            r['age_days'] = (today - c).days if c else 0
            r['is_new'] = bool(c and c == today)
        d['issues'] = rows
    except Exception as e:
        d['errors']['issues'] = str(e); d['issues'] = []

    try:
        rows = (sb.table('iqc_inspection').select('iqc_no,status,supplier_name,material,material_code,qty,'
                                                 'accepted_qty,inbounded_qty,created_at')
                .in_('status', ['待检', '已完成']).execute().data or [])
        for r in rows:
            c = _day(r.get('created_at'))
            r['age_days'] = (today - c).days if c else 0
        d['iqc_pending'] = [r for r in rows if r['status'] == '待检']
        d['iqc_to_inbound'] = [r for r in rows if r['status'] == '已完成'
                               and _num(r.get('accepted_qty')) - _num(r.get('inbounded_qty')) > 0]
    except Exception as e:
        d['errors']['iqc'] = str(e); d['iqc_pending'] = []; d['iqc_to_inbound'] = []

    ng = _get('/api/erp/ng/pending', 120)
    d['ng_pending'] = ng.get('items') or []
    d['return_notices'] = ng.get('returns') or []

    rt = _get('/api/erp/subcontract-return/list', 120)
    d['rework_owed'] = [r for r in (rt.get('items') or []) if _num(r.get('owed_qty')) > 0]

    # 数据巡航:待签核的报告(品质每天签核核对)
    try:
        rows = (sb.table('quality_patrol').select('id,patrol_date,status,alert_count,warn_count,findings')
                .eq('status', '待签核').order('patrol_date', desc=True).limit(7).execute().data or [])
        for r in rows:
            r['alerts'] = [f.get('text') for f in (r.get('findings') or []) if f.get('level') == 'alert']
        d['patrol_unsigned'] = rows
    except Exception as e:
        d['errors']['patrol'] = str(e); d['patrol_unsigned'] = []

    try:
        rows = (sb.table('supplier_asn').select('asn_no,status,supplier_name,material,total_pcs,kind,created_at,shipped_at')
                .in_('status', ['已申报', '已发货']).execute().data or [])
        for r in rows:
            c = _day(r.get('shipped_at') if r['status'] == '已发货' else r.get('created_at'))
            r['age_days'] = (today - c).days if c else 0
        d['asn'] = rows
    except Exception as e:
        d['errors']['asn'] = str(e); d['asn'] = []

    pl = _get('/api/erp/delivery/planning', 400)
    pos = []
    for p in pl.get('products') or []:
        gap = _num(p.get('gap'))
        for ps in p.get('positions') or []:
            for ip in ps.get('intransit_pos') or []:
                if _num(ip.get('remain')) <= 0:
                    continue
                due = _day(ip.get('due'))
                pos.append({'po_no': ip.get('po_no'), 'supplier': ip.get('supplier'),
                            'remain': _num(ip.get('remain')), 'ordered': _num(ip.get('ordered')),
                            'due': due.isoformat() if due else None,
                            'overdue_days': (today - due).days if due and due < today else 0,
                            'in_days': (due - today).days if due and due >= today else None,
                            'product': p.get('part_no') or p.get('product'), 'gap': gap,
                            'position': ps.get('position_code') or ps.get('category')})
    d['po_intransit'] = pos
    if not pl.get('success'):
        d['errors']['planning'] = pl.get('error')

    try:
        from dashboard_api import _production_block
        d['production'] = _production_block(today)
    except Exception as e:
        d['errors']['production'] = str(e); d['production'] = {}

    # 任务表(人派的 / 群里派的 / AI 建议的)
    try:
        rows = tasks_open(sb)
        for r in rows:
            dd = _day(r.get('due_date'))
            r['overdue_days'] = (today - dd).days if dd and dd < today else 0
            r['due_today'] = bool(dd and dd == today)
            c = _day(r.get('created_at'))
            r['age_days'] = (today - c).days if c else 0
        d['stored'] = [r for r in rows if r['status'] == 'open']
        d['proposed'] = [r for r in rows if r['status'] == 'proposed']
    except Exception as e:
        d['errors']['tasks'] = str(e); d['stored'] = []; d['proposed'] = []
    return d


# ================= 规则 → 任务 =================

def _short(s, n=40):
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    return s if len(s) <= n else s[:n] + '…'


_SUP_CUT = ('股份', '有限', '控股', '科技', '电子', '磁业', '精密', '电路', '（', '(')


def _sup_short(name):
    s = str(name or '').strip()
    best = s
    for cut in _SUP_CUT:
        i = s.find(cut)
        if i >= 2 and i < len(best):
            best = s[:i]
    return best or s


def derive(d):
    """确定性规则 → {dept: [task]}。task = {dept, pri, ord, ref, text, no?}"""
    out = {k: [] for k in _DEPT_LABEL}
    P, Q = out['purchase'], out['quality']

    seen = set()
    for ip in sorted(d.get('po_intransit') or [], key=lambda x: (-x['overdue_days'], x['in_days'] is None, x['in_days'] or 0)):
        if ip['po_no'] in seen:
            continue
        seen.add(ip['po_no'])
        base = f"{ip['po_no']} {_sup_short(ip.get('supplier'))} 剩 {ip['remain']:g}"
        hit = f"，影响 {ip['product']} 缺口 {ip['gap']:g}" if ip['gap'] > 0 else ''
        if ip['overdue_days'] > 0:
            P.append({'dept': 'purchase', 'pri': 1, 'ord': 0, 'ref': ip['po_no'],
                      'text': f"催交期：{base}，交期 {ip['due'][5:]} 已逾期 {ip['overdue_days']} 天{hit}"})
        elif ip['due'] is None:
            if ip['gap'] > 0:
                P.append({'dept': 'purchase', 'pri': 2, 'ord': 3, 'ref': ip['po_no'],
                          'text': f"补交期：{base}，交期未定{hit}"})
        elif ip['in_days'] is not None and ip['in_days'] <= 7 and ip['gap'] > 0:
            P.append({'dept': 'purchase', 'pri': 2, 'ord': 2, 'ref': ip['po_no'],
                      'text': f"跟进到货：{base}，交期 {ip['due'][5:]}（{ip['in_days']} 天后）{hit}"})
    for r in d.get('rework_owed') or []:
        P.append({'dept': 'purchase', 'pri': 2, 'ord': 2, 'ref': r.get('return_no'),
                  'text': f"催返修回货：{_sup_short(r.get('return_to'))} 欠 {_num(r.get('owed_qty')):g}"
                          f"（{r.get('return_no')} {_short(r.get('material'), 14)}，{r.get('return_date')} 退出）"})
    for a in d.get('asn') or []:
        if a['status'] == '已申报' and a['age_days'] >= 3:
            P.append({'dept': 'purchase', 'pri': 3, 'ord': 4, 'ref': a['asn_no'],
                      'text': f"催发货：{a['asn_no']} {_sup_short(a.get('supplier_name'))} {_num(a.get('total_pcs')):g} 申报 {a['age_days']} 天未发"})
    for i in d.get('issues') or []:
        if _PURCHASE_KW.search(i.get('description') or ''):
            P.append({'dept': 'purchase', 'pri': 2 if i.get('is_new') else 3, 'ord': 1, 'ref': i['issue_no'],
                      'text': f"配合品质议题 {i['issue_no']}：{_short(i.get('description'), 36)}"
                              + (f" {i['doc_url']}" if i.get('doc_url') else '')})

    for i in d.get('issues') or []:
        if i.get('is_new'):
            Q.append({'dept': 'quality', 'pri': 1, 'ord': 0, 'ref': i['issue_no'],
                      'text': f"新议题 {i['issue_no']}（{i.get('severity') or ''}）：{_short(i.get('description'), 40)}"
                              + (f" {i['doc_url']}" if i.get('doc_url') else '')})
    stale = [i for i in (d.get('issues') or []) if not i.get('is_new') and i['age_days'] >= 3]
    for i in sorted(stale, key=lambda x: -x['age_days'])[:4]:
        Q.append({'dept': 'quality', 'pri': 2, 'ord': 2, 'ref': i['issue_no'],
                  'text': f"跟进 {i['issue_no']}（开 {i['age_days']} 天，{i.get('status')}）：{_short(i.get('description'), 30)}"})
    if len(stale) > 4:
        Q.append({'dept': 'quality', 'pri': 3, 'ord': 5, 'ref': 'issues',
                  'text': f"另有 {len(stale) - 4} 条议题超过 3 天未关，见 品质→品质议题"})
    for p in (d.get('patrol_unsigned') or [])[:2]:
        al = p.get('alerts') or []
        Q.append({'dept': 'quality', 'pri': 1 if al else 2, 'ord': 0 if al else 4, 'ref': f"patrol:{p['patrol_date']}",
                  'text': f"数据巡航签核 {p['patrol_date']}：警报 {p.get('alert_count') or 0} 提醒 {p.get('warn_count') or 0}"
                          + (f"——{_short(al[0], 44)}" if al else '') + " → 品质→数据巡航"})
    iq = d.get('iqc_pending') or []
    if iq:
        iq.sort(key=lambda x: -x['age_days'])
        lst = '、'.join(f"{x['iqc_no'][-8:]} {_short(x.get('material'), 10)}×{_num(x.get('qty')):g}"
                       + (f"(等 {x['age_days']} 天)" if x['age_days'] >= 1 else '') for x in iq[:4])
        Q.append({'dept': 'quality', 'pri': 1 if any(x['age_days'] >= 1 for x in iq) else 2, 'ord': 1, 'ref': 'iqc',
                  'text': f"IQC 待检 {len(iq)} 单：{lst}" + (f" 等{len(iq) - 4}单" if len(iq) > 4 else '')})
    ngp = d.get('ng_pending') or []
    if ngp:
        Q.append({'dept': 'quality', 'pri': 2, 'ord': 3, 'ref': 'ng',
                  'text': f"IQC 判退待入不良仓 {len(ngp)} 单：" + '、'.join(
                      f"{x.get('iqc_no', '')[-8:]} {_short(x.get('material'), 10)}×{_num(x.get('rejected_qty')):g}" for x in ngp[:3])})
    rn = d.get('return_notices') or []
    if rn:
        Q.append({'dept': 'quality', 'pri': 2, 'ord': 3, 'ref': 'returns',
                  'text': f"代工厂退回预告待接收 {len(rn)} 笔：" + '、'.join(
                      f"{x.get('return_no')} {_sup_short(x.get('supplier_text') or x.get('supplier_name'))} "
                      f"{_short(x.get('material'), 10)}×{_num(x.get('declared_qty')):g} {_short(x.get('reason'), 10)}" for x in rn[:3])})
    prod = d.get('production') or {}
    if _num(prod.get('fail_units_7d')) > 0:
        tops = '、'.join(f"{t.get('item')}×{t.get('count')}" for t in (prod.get('top_defects_7d') or [])[:3])
        Q.append({'dept': 'quality', 'pri': 2, 'ord': 4, 'ref': 'production',
                  'text': f"近 7 天产线 FAIL {int(_num(prod.get('fail_units_7d')))} 件" + (f"，主要：{tops}" if tops else '')})
    ti = d.get('iqc_to_inbound') or []
    if ti:
        Q.append({'dept': 'quality', 'pri': 3, 'ord': 6, 'ref': 'iqc_inbound',
                  'text': f"IQC 已完成待仓库入库 {len(ti)} 单（提醒仓库）"})

    # 任务表里的 open 任务:按负责人归部门;逾期升级为急
    for t in d.get('stored') or []:
        dept = t.get('dept') if t.get('dept') in out else (_dept_of(t.get('owner')) if t.get('owner') else 'other')
        pri = 1 if (t['overdue_days'] > 0 or int(t.get('priority') or 2) == 1) else int(t.get('priority') or 2)
        due = ''
        if t['overdue_days'] > 0:
            due = f"，已逾期 {t['overdue_days']} 天"
        elif t.get('due_today'):
            due = '，今天到期'
        elif t.get('due_date'):
            due = f"，{str(t['due_date'])[5:]} 到期"
        who = f"（{t['owner']}）" if t.get('owner') and dept == 'other' else ''
        rem = f"，已提醒 {t['remind_count']} 次" if int(t.get('remind_count') or 0) >= 2 else ''
        out[dept].append({'dept': dept, 'pri': pri, 'ord': 0 if pri == 1 else 1, 'ref': t['task_no'], 'no': t['task_no'],
                          'owner': t.get('owner'),
                          'text': f"{t['task_no']} {t['title']}{who}{due}{rem}" + (f" {t['ref_url']}" if t.get('ref_url') else '')})

    for k in out:
        out[k].sort(key=lambda x: (x['pri'], x.get('ord', 9)))
    return out


# ================= 渲染 =================

_LIMIT = 8


def _at(name, open_id):
    return f'<at user_id="{open_id}">{name}</at>' if open_id else f'@{name}'


def _mark(pri):
    return '🔴' if pri == 1 else ('🟡' if pri == 2 else '·')


def render_text(tasks, d, owners, open_ids):
    """确定性群消息(AI 不可用时的回落)。"""
    lines = [f"【今日工作提示 · {d['date']}】ERP 自动派工，每条都能在系统里查到出处"]
    for dept in ('purchase', 'quality', 'rd', 'other'):
        ts = tasks.get(dept) or []
        if dept in ('rd', 'other') and not ts:
            continue
        name = owners.get(dept, '')
        lines.append('')
        head = f"▎{_DEPT_LABEL[dept]}"
        if name:
            head += ' ' + _at(name, open_ids.get(name))
        lines.append(head)
        if not ts:
            lines.append('  今天没有需要你处理的事项')
        for i, t in enumerate(ts[:_LIMIT], 1):
            txt = t['text']
            if dept == 'other' and t.get('owner'):
                txt = txt.replace(f"（{t['owner']}）", ' ' + _at(t['owner'], open_ids.get(t['owner'])))
            lines.append(f"  {i}. {_mark(t['pri'])} {txt}")
        if len(ts) > _LIMIT:
            lines.append(f"  …另有 {len(ts) - _LIMIT} 条，见 ERP 看板")
    pr = d.get('proposed') or []
    if pr:
        lines.append('')
        lines.append('▎AI 建议（回复「采纳 T-编号」转为正式任务，「作废 T-编号」丢弃）')
        for t in pr[:5]:
            lines.append(f"  · {t['task_no']} {t['title']}" + (f" → {t['owner']}" if t.get('owner') else '')
                         + (f"（{_short(t.get('ai_note'), 30)}）" if t.get('ai_note') else ''))
    errs = {k: v for k, v in (d.get('errors') or {}).items() if v}
    if errs:
        lines.append('')
        lines.append(f"（数据缺块：{'、'.join(errs.keys())}，该部分未派）")
    return '\n'.join(lines)


def render_markdown(tasks, owners, proposed=None):
    out = ['## 采购与品质任务']
    for dept in ('purchase', 'quality', 'rd', 'other'):
        ts = tasks.get(dept) or []
        if dept in ('rd', 'other') and not ts:
            continue
        out.append(f"**{_DEPT_LABEL[dept]}（{owners.get(dept, '')}）**" if owners.get(dept) else f"**{_DEPT_LABEL[dept]}**")
        if not ts:
            out.append('- 今天没有需要处理的事项')
        for t in ts[:_LIMIT]:
            out.append(f"- {_mark(t['pri'])} {t['text']}")
        if len(ts) > _LIMIT:
            out.append(f"- …另有 {len(ts) - _LIMIT} 条")
        out.append('')
    if proposed:
        out.append('**AI 建议（待采纳）**')
        for t in proposed[:5]:
            out.append(f"- {t['task_no']} {t['title']}" + (f" → {t['owner']}" if t.get('owner') else ''))
    return '\n'.join(out).strip()


# ================= AI 写稿 + 主动建议 =================

def _facts_for_ai(d, tasks):
    def slim(ts):
        return [{'pri': t['pri'], 'text': t['text']} for t in ts[:12]]
    prod = d.get('production') or {}
    return {
        'date': d['date'],
        'rule_tasks': {k: slim(v) for k, v in tasks.items() if v},
        'stored_tasks': [{'no': t['task_no'], 'title': t['title'], 'owner': t.get('owner'), 'dept': t.get('dept'),
                          'due': t.get('due_date'), 'overdue_days': t['overdue_days'], 'remind_count': t.get('remind_count'),
                          'source': t.get('source')} for t in (d.get('stored') or [])],
        'proposed': [{'no': t['task_no'], 'title': t['title'], 'owner': t.get('owner'), 'why': t.get('ai_note')}
                     for t in (d.get('proposed') or [])],
        'issues_open': [{'no': i['issue_no'], 'age_days': i['age_days'], 'new': i['is_new'], 'desc': _short(i.get('description'), 60),
                         'doc': i.get('doc_url')} for i in (d.get('issues') or [])[:12]],
        'production_7d': {'fail_units': prod.get('fail_units_7d'), 'top_defects': (prod.get('top_defects_7d') or [])[:3]},
        'errors': d.get('errors') or {},
    }


def compose_ai(d, tasks, owners):
    """让模型把事实和任务写成给人看的群消息;顺带提最多 3 条人还没登记的任务建议。
    返回 (text, suggestions)。text 里用 {@purchase} {@quality} {@姓名} 占位,发送前替换成真 @。"""
    facts = _facts_for_ai(d, tasks)
    known = [t['title'] for t in (d.get('stored') or []) + (d.get('proposed') or [])]
    prompt = f"""你是{site_config.get('COMPANY_SHORT')}(磁性元件制造)的运营协调员,每天早上在飞书主群里给采购和品质派活。
下面是 ERP 今天({d['date']})的事实和任务(JSON)。请写一条群消息,要求:

格式(严格):
【今日工作提示 · {d['date']}】
▎采购 {{@purchase}}
  1. 🔴/🟡/· 一条一件事
  …
▎品质 {{@quality}}
  1. …
(若 rule_tasks/stored_tasks 里有 rd 或 other 部门的任务,再加「▎研发」「▎其他」段,other 段每条末尾用 {{@姓名}} 点到人)
最后一行:「今天最该先做：xxx」(≤30字)

写法:
- 每段最多 8 条,🔴=今天必须动、🟡=本周内、·=顺手。逾期的必须写"已逾期 N 天"。
- 同类可以合并成一条(例如多张交期未定的采购单合成"补交期:单号、单号…"),但单号、数量、天数必须照抄事实,不许编造、不许四舍五入。
- stored_tasks 是人登记的任务,必须逐条列出并保留任务编号 T-…;remind_count≥2 的要点明"已提醒 N 次"。
- proposed 是 AI 之前的建议,若仍有价值在末尾加「▎AI 建议」段列出编号+一句话,并提示"回复 采纳 T-编号";没价值就不列。
- 每条 ≤ 60 字,不要寒暄,不要解释规则,不要 markdown 符号(不要 ** 和 #)。
- errors 里有内容说明该块数据没取到,末尾用一行括号说明。

然后另起一行输出 <<SUGGEST>>,后面给一个 JSON 数组:从事实里你认为**人还没登记、但明显该有人负责**的任务(最多 3 条,没有就给 []),
每项 {{"title": "...", "dept": "purchase|quality|rd|other", "owner": "姓名或null", "due_date": "YYYY-MM-DD或null", "reason": "≤30字,指出依据的单号/议题"}}。
已登记过的不要重复:{json.dumps(known, ensure_ascii=False)}
可选负责人:{json.dumps(owners, ensure_ascii=False)}

事实:
```json
{json.dumps(facts, ensure_ascii=False, default=str)[:14000]}
```"""
    raw = _llm(prompt, max_tokens=2000)
    text, sugg = raw, []
    if '<<SUGGEST>>' in raw:
        text, tail = raw.split('<<SUGGEST>>', 1)
        j = _json_in(tail)
        if isinstance(j, list):
            sugg = [s for s in j if isinstance(s, dict) and s.get('title')][:3]
    return text.strip(), sugg


def _fill_at(text, owners, open_ids):
    def rep(m):
        key = m.group(1)
        name = owners.get(key, key)
        return _at(name, open_ids.get(name))
    return re.sub(r'\{@([^}]+)\}', rep, text)


def _store_suggestions(sugg, d):
    """AI 建议入表(proposed),同标题 7 天内不重复。返回新增列表。"""
    if not sugg:
        return []
    try:
        sb = _sb()
        since = (_now() - timedelta(days=7)).isoformat()
        recent = {r['title'] for r in (sb.table('harness_task').select('title').gte('created_at', since).execute().data or [])}
        added = []
        for s in sugg:
            if s['title'] in recent:
                continue
            row = task_add(s['title'], owner=s.get('owner'), dept=s.get('dept') or 'other', due_date=s.get('due_date'),
                           ref=s.get('ref') or '', priority=2, source='ai', created_by='AI', status='proposed',
                           ai_note=s.get('reason') or '')
            if not row.get('reused'):
                added.append(row)
            recent.add(s['title'])
        return added
    except Exception as e:
        print(f'[harness] 建议入表失败: {e}', flush=True)
        return []


def build(today=None):
    d = collect(today)
    return d, derive(d)


def compose(d, tasks, owners, open_ids, use_ai=True):
    """返回 (text, mode, suggestions_added)。AI 失败回落确定性文本。"""
    if use_ai and os.getenv('HARNESS_AI', '1') != '0':
        try:
            text, sugg = compose_ai(d, tasks, owners)
            added = _store_suggestions(sugg, d)
            if added:
                text += '\n' + '\n'.join(f"  · 新建议 {t['task_no']} {t['title']}" + (f" → {t['owner']}" if t.get('owner') else '')
                                          + f"（{_short(t.get('ai_note'), 30)}）" for t in added)
            return _fill_at(text, owners, open_ids), 'ai', added
        except Exception as e:
            print(f'[harness] AI 写稿失败,回落规则文本: {e}', flush=True)
    return render_text(tasks, d, owners, open_ids), 'rule', []


def tasks_markdown(today=None):
    try:
        d, tasks = build(today)
        return render_markdown(tasks, _owners(), d.get('proposed'))
    except Exception as e:
        print(f'[harness] tasks_markdown 失败: {e}', flush=True)
        return ''


# ================= 发消息 =================

def send_text(chat_id, text, tk=None):
    """Reject proactive SOAI broadcasts; direct conversation replies use reply_text."""
    raise ValueError('所有主动消息只允许私聊，请指定实际收件人')


def reply_text(message_id, text, tk=None):
    tk = tk or _token()
    r = requests.post(f'{_FS}/im/v1/messages/{message_id}/reply', headers=_H(tk),
                      json={'msg_type': 'text', 'content': json.dumps({'text': text}, ensure_ascii=False)}, timeout=30).json()
    if r.get('code') != 0:
        raise RuntimeError(f"回复失败 {r.get('code')} {r.get('msg')}")
    return (r.get('data') or {}).get('message_id')


_last = {'at': None, 'chat': None, 'message_id': None, 'mode': None, 'text': None, 'error': None}


def send_dm(open_id, text, tk=None):
    """私聊发给某人(open_id)。"""
    tk = tk or _token()
    r = requests.post(f'{_FS}/im/v1/messages', headers=_H(tk), params={'receive_id_type': 'open_id'},
                      json={'receive_id': open_id, 'msg_type': 'text',
                            'content': json.dumps({'text': text}, ensure_ascii=False)}, timeout=30).json()
    if r.get('code') != 0:
        raise RuntimeError(f"私聊发送失败: {r.get('msg')} ({r.get('code')})")
    return (r.get('data') or {}).get('message_id')


@harness_bp.route('/api/erp/harness/say', methods=['POST'])
def harness_say():
    """往群里发一段话并 @ 到人,可同时私聊抄送。body:{text, at:[姓名], dm:[姓名], chat_id?}
    text 里写 @姓名 会替换成真正的 @;at 里的人若 text 没提到,自动加在开头。"""
    d = request.get_json() or {}
    text = str(d.get('text') or '').strip()
    if not text:
        return jsonify({'success': False, 'error': '缺 text'}), 400
    chat_id = d.get('chat_id') or MAIN_CHAT_ID
    names = [str(x).strip() for x in (d.get('at') or []) if str(x).strip()]
    dms = [str(x).strip() for x in (d.get('dm') or []) if str(x).strip()]
    try:
        tk = _token()
        ids = resolve_open_ids(sorted(set(names + dms)), chat_id, tk)
        body = text
        for n in names:
            if f'@{n}' in body:
                body = body.replace(f'@{n}', _at(n, ids.get(n)))
            else:
                body = _at(n, ids.get(n)) + ' ' + body
        mid = send_text(chat_id, body, tk)
        dm_result = {}
        for n in dms:
            oid = ids.get(n)
            if not oid:
                dm_result[n] = '群里找不到此人,未私聊'
                continue
            try:
                dm_result[n] = send_dm(oid, text.replace(f'@{n}', n), tk)
            except Exception as e:
                dm_result[n] = f'失败: {e}'
        return jsonify({'success': True, 'message_id': mid, 'chat_id': chat_id,
                        'at_resolved': {n: bool(ids.get(n)) for n in names}, 'dm': dm_result})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def post_daily(chat_id=None, today=None, use_ai=True):
    chat_id = chat_id or MAIN_CHAT_ID
    tk = _token()
    d, tasks = build(today)
    owners = _owners()
    names = list(owners.values()) + [t.get('owner') for t in (d.get('stored') or []) + (d.get('proposed') or []) if t.get('owner')]
    ids = resolve_open_ids(sorted(set(names)), chat_id, tk)
    text, mode, added = compose(d, tasks, owners, ids, use_ai)
    mid = send_text(chat_id, text, tk)
    _bump_reminded([t['task_no'] for t in d.get('stored') or []])
    _last.update({'at': _now().isoformat(), 'chat': chat_id, 'message_id': mid, 'mode': mode, 'text': text, 'error': None})
    return {'message_id': mid, 'mode': mode, 'text': text, 'tasks': tasks, 'open_ids': ids,
            'suggested': [t['task_no'] for t in added]}


def post_evening(chat_id=None):
    """17:30 收工提醒:只提逾期/今天到期的登记任务和待采纳的 AI 建议。没有就不发。"""
    chat_id = chat_id or MAIN_CHAT_ID
    today = _now().date()
    rows = tasks_open()
    hot, prop = [], []
    for t in rows:
        dd = _day(t.get('due_date'))
        if t['status'] == 'proposed':
            prop.append(t)
        elif dd and dd <= today:
            t['overdue_days'] = (today - dd).days
            hot.append(t)
    if not hot and not prop:
        return None
    tk = _token()
    names = sorted({t.get('owner') for t in hot + prop if t.get('owner')})
    ids = resolve_open_ids(names, chat_id, tk)
    lines = [f"【收工提醒 · {today.isoformat()}】还没关掉的任务，做完回复「完成 T-编号」"]
    for t in sorted(hot, key=lambda x: -x['overdue_days']):
        due = f"已逾期 {t['overdue_days']} 天" if t['overdue_days'] > 0 else '今天到期'
        lines.append(f"  🔴 {t['task_no']} {t['title']}（{due}）" + (' ' + _at(t['owner'], ids.get(t['owner'])) if t.get('owner') else ''))
    if prop:
        lines.append('  AI 建议待采纳：' + '、'.join(f"{t['task_no']} {_short(t['title'], 18)}" for t in prop[:5]))
    text = '\n'.join(lines)
    mid = send_text(chat_id, text, tk)
    _bump_reminded([t['task_no'] for t in hot])
    return {'message_id': mid, 'text': text}


# ================= 飞书事件:群里 @soai 派活 / 完成 / 采纳 =================

_seen_events = {}


def _decrypt_event(enc):
    key = os.getenv('FEISHU_ENCRYPT_KEY', '')
    if not key:
        raise RuntimeError('收到加密事件但未配置 FEISHU_ENCRYPT_KEY(建议飞书后台留空 Encrypt Key)')
    import base64
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    raw = base64.b64decode(enc)
    k = hashlib.sha256(key.encode()).digest()
    dec = Cipher(algorithms.AES(k), modes.CBC(raw[:16])).decryptor()
    pt = dec.update(raw[16:]) + dec.finalize()
    pt = pt[:-pt[-1]]
    return json.loads(pt.decode('utf-8'))


def _log_event(event_id, chat_id, sender, text, action, result):
    try:
        _sb().table('harness_event_log').insert({'event_id': event_id, 'chat_id': chat_id, 'sender': sender,
                                                 'text': (text or '')[:1000], 'action': action, 'result': (result or '')[:1000]}).execute()
    except Exception:
        pass


def _command_only(text, sender_name):
    """只认指令式操作,不做 AI 解析、不新建任务。返回 (action, reply);不是指令就 (None, None)。

    单独抽出来,是因为飞书事件订阅**一个应用只能填一个请求地址**:地址指向 coo 之后
    ERP 就收不到事件了,而「完成/采纳/作废 T-编号」「任务」「帮助」这几条**只有这里认识**。
    coo 收到消息会先问一句 /api/erp/harness/command,这里认领了 coo 就直接用这个回复——
    否则同一句话会被两边各回一条,派活那类还会被各建一个任务。
    """
    t = (text or '').strip()
    m = re.search(r'(完成|做完|关闭)\s*(' + _TASK_NO.pattern + ')(.*)', t)
    if m:
        row, err = task_set(m.group(2), 'done', note=m.group(3).strip(), by=sender_name)
        return ('task_done', err or f"✅ {m.group(2)} 已关闭：{row['title']}")
    m = re.search(r'(采纳|接受|确认)\s*(' + _TASK_NO.pattern + ')', t)
    if m:
        row, err = task_set(m.group(2), 'open', by=sender_name)
        return ('adopt', err or f"📌 {m.group(2)} 已转为正式任务" + (f"，负责人 {row.get('owner')}" if row and row.get('owner') else ''))
    m = re.search(r'(作废|取消|丢弃|删除)\s*(' + _TASK_NO.pattern + ')', t)
    if m:
        row, err = task_set(m.group(2), 'dropped', by=sender_name)
        return ('drop', err or f"🗑 {m.group(2)} 已作废")
    if re.fullmatch(r'\s*(任务|清单|今天|我的任务|列表|list)\s*[?？]?\s*', t):
        rows = tasks_open()
        mine = [r for r in rows if r['status'] == 'open' and (r.get('owner') == sender_name or not sender_name)]
        if not mine:
            return ('list', f"{sender_name or '你'} 名下没有未完成的登记任务")
        return ('list', f"{sender_name} 的未完成任务：\n" + '\n'.join(
            f"  {r['task_no']} {r['title']}" + (f"（{str(r['due_date'])[5:]} 到期）" if r.get('due_date') else '') for r in mine[:10]))
    if re.fullmatch(r'\s*(帮助|help|怎么用|\?|？)\s*', t):
        return ('help', '我能做的：\n  · @我 说一句要派的事，如「某供应商的资质导入准备 @张三 下周三前」→ 登记任务并 @ 负责人\n'
                        '  · 「完成 T-编号 备注」关闭任务\n  · 「采纳 T-编号」把 AI 建议转正式，「作废 T-编号」丢弃\n  · 「任务」看自己名下未完成的\n'
                        '  · 每天 08:30 派工、17:30 收工提醒')
    return (None, None)


def _coo_key_ok():
    """只认带了正确 X-COO-Key 的调用方,没配 COO_KEY 就一律拒。

    **不能学取数接口那套"没配就放行"**:这个口能关任务、把 AI 建议转正式,
    敞着等于谁都能改任务状态。取数接口放行顶多是多读,这里是写。
    """
    want = (os.getenv('COO_KEY') or '').strip()
    return bool(want) and (request.headers.get('X-COO-Key') or '').strip() == want


@harness_bp.route('/api/erp/harness/command', methods=['POST'])
def command_delegate():
    """给 coo 调:只跑指令式操作,**不发飞书、不做 AI 解析、不建任务**。

    返回 {handled: bool, action, reply}。handled=false 表示"这不是指令,你让 LLM 去答",
    coo 收到 false 就走自己的对话。委派失败(403/超时)时 coo 也按 false 处理 ——
    宁可退回 LLM 答一句,也不能让群里那条消息石沉大海。
    """
    if not _coo_key_ok():
        return jsonify({'success': False, 'error': 'forbidden'}), 403
    b = request.get_json(silent=True) or {}
    action, reply = _command_only(b.get('text') or '', (b.get('sender') or '').strip())
    return jsonify({'success': True, 'handled': bool(action), 'action': action, 'reply': reply})


def handle_chat_text(text, sender_name, chat_id):
    """群里的一句话 → 动作。返回要回复的文本。"""
    action, reply = _command_only(text, sender_name)
    if action:
        return (action, reply)
    t = (text or '').strip()
    if len(t) < 4:
        return ('ignored', None)
    p = parse_task_text(t, by=sender_name)
    row = task_add(p['title'], owner=p.get('owner'), dept=p.get('dept'), detail=p.get('detail') or t, due_date=p.get('due_date'),
                   ref=p.get('ref') or '', priority=p.get('priority') or 2, source='chat', created_by=sender_name)
    who = f" → {row['owner']}" if row.get('owner') else '（没认出负责人，先挂在「其他」）'
    due = f"，{row['due_date']} 到期" if row.get('due_date') else ''
    return ('task_add', f"📝 已登记 {row['task_no']}：{row['title']}{who}{due}" + ('' if p.get('by_ai') else '（AI 未启用，按规则解析）'))


@harness_bp.route('/api/erp/feishu/event', methods=['POST'])
def feishu_event():
    """飞书事件订阅回调。先在飞书开发者后台把请求地址配成本接口,并开通「接收消息」相关权限。"""
    body = request.get_json(silent=True) or {}
    try:
        if body.get('encrypt'):
            body = _decrypt_event(body['encrypt'])
    except Exception as e:
        return jsonify({'code': 1, 'msg': str(e)}), 400
    if body.get('type') == 'url_verification':
        return jsonify({'challenge': body.get('challenge')})
    hdr = body.get('header') or {}
    vtok = os.getenv('FEISHU_VERIFICATION_TOKEN', '')
    if vtok and hdr.get('token') != vtok:
        return jsonify({'code': 1, 'msg': 'bad token'}), 403
    if hdr.get('event_type') != 'im.message.receive_v1':
        return jsonify({'code': 0})
    eid = hdr.get('event_id') or ''
    now = time.time()
    for k in [k for k, v in _seen_events.items() if now - v > 3600]:
        _seen_events.pop(k, None)
    if eid in _seen_events:
        return jsonify({'code': 0})
    _seen_events[eid] = now

    ev = body.get('event') or {}
    msg = ev.get('message') or {}
    chat_id = msg.get('chat_id') or ''
    mid = msg.get('message_id')
    if msg.get('message_type') != 'text':
        return jsonify({'code': 0})
    try:
        text = json.loads(msg.get('content') or '{}').get('text', '')
    except Exception:
        text = ''
    mentions = msg.get('mentions') or []
    tk = _token()
    bot = bot_info(tk)
    is_p2p = msg.get('chat_type') == 'p2p'
    at_me = any(((m.get('id') or {}).get('open_id') == bot.get('open_id')) for m in mentions) if bot.get('open_id') else False
    if not (is_p2p or at_me):
        return jsonify({'code': 0})
    for m in mentions:
        if (m.get('id') or {}).get('open_id') == bot.get('open_id'):
            text = text.replace(m.get('key', ''), ' ')
        else:
            text = text.replace(m.get('key', ''), f"@{m.get('name', '')} ")
    text = re.sub(r'\s+', ' ', text).strip()
    sender_oid = ((ev.get('sender') or {}).get('sender_id') or {}).get('open_id')
    sender = _name_of_open_id(sender_oid, chat_id or MAIN_CHAT_ID) if sender_oid else ''
    try:
        action, reply = handle_chat_text(text, sender, chat_id)
    except Exception as e:
        import traceback; traceback.print_exc()
        action, reply = 'error', f'处理失败：{e}'
    _log_event(eid, chat_id, sender, text, action, reply)
    if reply and mid:
        try:
            reply_text(mid, reply, tk)
        except Exception as e:
            print(f'[harness] 回复失败: {e}', flush=True)
    return jsonify({'code': 0})


# ================= 接口 =================

@harness_bp.route('/api/erp/harness/daily-tasks', methods=['GET'])
def daily_tasks_preview():
    """预览今天会派什么(不发群)。?ai=0 只看确定性文本"""
    try:
        chat_id = request.args.get('chat_id') or MAIN_CHAT_ID
        use_ai = request.args.get('ai', '1') != '0'
        d, tasks = build()
        owners = _owners()
        names = list(owners.values()) + [t.get('owner') for t in (d.get('stored') or []) + (d.get('proposed') or []) if t.get('owner')]
        ids = {}
        try:
            ids = resolve_open_ids(sorted(set(names)), chat_id)
        except Exception as e:
            d['errors']['open_ids'] = str(e)
        text, mode, added = compose(d, tasks, owners, ids, use_ai)
        return jsonify({'success': True, 'date': d['date'], 'owners': owners, 'open_ids': ids, 'mode': mode,
                        'tasks': tasks, 'stored': d.get('stored'), 'proposed': d.get('proposed'),
                        'suggested_now': [t['task_no'] for t in added],
                        'text': text, 'rule_text': render_text(tasks, d, owners, ids),
                        'markdown': render_markdown(tasks, owners, d.get('proposed')),
                        'errors': d.get('errors'), 'last_post': _last})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@harness_bp.route('/api/erp/harness/daily-tasks/post', methods=['POST'])
def daily_tasks_post():
    b = request.get_json(silent=True) or {}
    try:
        res = post_daily(b.get('chat_id'), use_ai=b.get('ai', True) is not False)
        return jsonify({'success': True, **res})
    except Exception as e:
        import traceback; traceback.print_exc()
        _last['error'] = str(e)
        return jsonify({'success': False, 'error': str(e)}), 500


@harness_bp.route('/api/erp/harness/evening/post', methods=['POST'])
def evening_post():
    try:
        res = post_evening((request.get_json(silent=True) or {}).get('chat_id'))
        return jsonify({'success': True, 'sent': bool(res), **(res or {})})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@harness_bp.route('/api/erp/harness/tasks', methods=['GET'])
def tasks_list():
    st = request.args.get('status') or 'open'
    try:
        rows, offset = [], 0
        while True:
            q = _sb().table('harness_task').select('*')
            q = q.in_('status', ['open', 'proposed']) if st == 'open' else q.eq('status', st)
            page = q.order('id').range(offset, offset + 499).execute().data or []
            rows.extend(page)
            if len(page) < 500:
                break
            offset += len(page)
        return jsonify({'success': True, 'items': rows, 'count': len(rows)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@harness_bp.route('/api/erp/harness/task', methods=['POST'])
def task_create():
    """加任务:{text:"某供应商的资质导入准备 @张三 下周前", by} 由 AI 解析;或直接给结构化字段。"""
    b = request.get_json(silent=True) or {}
    try:
        if b.get('text') and not b.get('title'):
            p = parse_task_text(b['text'], by=b.get('by') or '')
            b = {**p, 'detail': p.get('detail') or b['text'], 'by': b.get('by'), 'source': 'manual'}
        st = b.get('status') if b.get('status') in ('open', 'proposed') else 'open'
        if 'scope_kind' in b or 'product_code' in b or 'customer_code' in b:
            from coo_projects import products
            from coo_tasks import assignment_fields
            catalog = products() if b.get('scope_kind') in ('product', 'new_product') else []
            b.update(assignment_fields({**b, 'category': b.get('dept')}, catalog, b.get('detail')))
        row = task_add(b.get('title'), owner=b.get('owner'), dept=b.get('dept'), detail=b.get('detail') or '',
                       due_date=b.get('due_date'), ref=b.get('ref') or '', ref_url=b.get('ref_url') or '',
                       priority=b.get('priority') or 2, source=b.get('source') or 'manual', created_by=b.get('by') or '',
                       status=st, ai_note=b.get('ai_note') or '')
        return jsonify({'success': True, 'item': row})
    except TaskRejected as error:
        return jsonify({'success': False, 'error': str(error), 'effect_state': 'not_started'}), 400
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@harness_bp.route('/api/erp/harness/task-options', methods=['GET'])
def task_options():
    """Expose the same product catalog and categories used by the administrator board."""
    if not _coo_key_ok():
        return jsonify({'success': False, 'error': 'forbidden'}), 403
    from coo_projects import products
    from coo_tasks import CATEGORIES
    try:
        return jsonify({'success': True, 'products': products(),
                        'categories': [{'id': key, 'name': value} for key, value in CATEGORIES.items()]})
    except Exception:
        return jsonify({'success': False, 'error': '产品目录读取失败，不能确认有效料号'}), 503


def _assignment_actor():
    from urllib.parse import unquote
    from erp_write_context import delegated_actor
    from role_api import is_admin
    actor = delegated_actor()
    if not actor:
        email = unquote(request.headers.get('X-Actor-Email', '')).strip().lower()
        actor = {'email': email, 'roles': ['admin'] if email and is_admin(email) else []}
    if 'admin' not in actor.get('roles', []):
        raise TaskRejected('请由内部管理员通过已核实的ERP交办转交负责人')
    return actor


def _assignment_people(actor):
    base = (os.getenv('COO_BASE') or os.getenv('COO_URL') or '').rstrip('/')
    if not base:
        raise TaskRejected('COO通讯录服务未配置，未改负责人')
    headers = {'X-COO-Key': os.getenv('COO_KEY', ''), 'X-Actor-Surface': 'erp',
               'X-Actor-Email': actor['email'], 'X-Actor-Roles': ','.join(actor['roles'])}
    try:
        response = requests.get(base + '/work/board/people', headers=headers, timeout=(10, 45), allow_redirects=False)
        response.raise_for_status()
        directory = response.json() if not response.is_redirect else None
    except (requests.RequestException, ValueError):
        raise TaskRejected('在职通讯录读取未完成，未改负责人') from None
    if not isinstance(directory, dict) or not directory.get('success') or not isinstance(directory.get('people'), list):
        raise TaskRejected('在职通讯录尚未核实，未改负责人')
    if any(not isinstance(person, dict) or not isinstance(person.get('id'), str) or not person['id']
           or not isinstance(person.get('name'), str) or not person['name']
           for person in directory['people']):
        raise TaskRejected('在职通讯录成员资料不完整，未改负责人')
    return directory['people']


@harness_bp.route('/api/erp/harness/task/<task_no>/assignment', methods=['GET', 'POST'])
def task_assignment(task_no):
    """Update original scope/category or explicitly transfer its owner, never create another task.

    Owner transfer body: {owner_id, expected_owner, expected_updated_at, source_quote}.
    GET returns the original task/version; include_people=1 also returns eligible directory IDs.
    The new owner is resolved from the active server directory; source is broker-verified.
    """
    if not _coo_key_ok():
        return jsonify({'success': False, 'error': 'forbidden'}), 403
    from urllib.parse import unquote
    from coo_projects import products
    from coo_tasks import assign_task, transfer_task_owner
    body = request.get_json(silent=True)
    try:
        if request.method == 'GET':
            actor = _assignment_actor()
            rows = _sb().table('harness_task').select('*').eq('task_no', task_no).execute().data or []
            if len(rows) != 1:
                raise TaskRejected('未找到唯一的原任务编号')
            result = {'success': True, 'item': rows[0], 'expected_owner': rows[0].get('owner') or '',
                      'expected_updated_at': rows[0].get('updated_at'),
                      'owner_transfer_fields': ['owner_id', 'expected_owner', 'expected_updated_at', 'source_quote']}
            if request.args.get('include_people') in ('1', 'true'):
                result['people'] = _assignment_people(actor)
            return jsonify(result)
        if isinstance(body, dict) and 'owner_id' in body:
            from erp_write_context import delegated_source
            actor, source = _assignment_actor(), delegated_source()
            if not isinstance(source, dict) or source.get('human_instruction') is not True or source.get('untrusted_content') or source.get('kind') == 'email':
                raise TaskRejected('改变负责人须有内部明确交办，不能由邮件或自动跟进自行转交')
            people = _assignment_people(actor)
            with _TASK_WRITE_LOCK:
                row = transfer_task_owner(_sb(), task_no, body, people, actor, source, _now().isoformat())
            return jsonify({'success': True, 'item': row})
        catalog = products() if isinstance(body, dict) and body.get('scope_kind') in ('product', 'new_product') else []
        with _TASK_WRITE_LOCK:
            row = assign_task(_sb(), task_no, body, catalog,
                              unquote(request.headers.get('X-Actor-Name', 'soai')), _now().isoformat())
        return jsonify({'success': True, 'item': row})
    except TaskRejected as error:
        return jsonify({'success': False, 'error': str(error), 'effect_state': 'not_started'}), 400
    except Exception:
        return jsonify({'success': False, 'error': '原任务更新未确认，请只读核对原编号，不重复建任务'}), 503


@harness_bp.route('/api/erp/harness/task/reassign', methods=['POST'])
def tasks_reassign():
    """Admin-directed direct owner / due_date update on 1..20 existing tasks without creating duplicates."""
    if not _coo_key_ok():
        return jsonify({'success': False, 'error': 'forbidden'}), 403
    from urllib.parse import unquote
    body = request.get_json(silent=True) or {}
    raw_nos = body.get('task_nos') or ([body['task_no']] if body.get('task_no') else [])
    if not isinstance(raw_nos, list) or not (1 <= len(raw_nos) <= 20):
        return jsonify({'success': False, 'error': '请提供 1～20 个有效任务号 task_nos', 'effect_state': 'not_started'}), 400
    task_nos = []
    for tno in raw_nos:
        s = str(tno or '').strip()
        if not re.fullmatch(r'T-\d{8}-\d+', s):
            return jsonify({'success': False, 'error': f'任务号格式无效：{s}', 'effect_state': 'not_started'}), 400
        if s not in task_nos:
            task_nos.append(s)

    target_owner_raw = str(body.get('new_owner') or '').strip()
    due_date_raw = str(body.get('due_date') or '').strip()
    note_raw = str(body.get('note') or '').strip()[:200]
    by_who = str(body.get('by') or unquote(request.headers.get('X-Actor-Name', 'admin'))).strip()[:60]

    if not target_owner_raw and not due_date_raw:
        return jsonify({'success': False, 'error': '请提供 new_owner 或 due_date', 'effect_state': 'not_started'}), 400
    if due_date_raw and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', due_date_raw):
        return jsonify({'success': False, 'error': 'due_date 格式须为 YYYY-MM-DD', 'effect_state': 'not_started'}), 400

    resolved_owner = None
    if target_owner_raw:
        try:
            actor = _assignment_actor()
        except TaskRejected as e:
            return jsonify({'success': False, 'error': str(e), 'effect_state': 'not_started'}), 403
        if 'admin' not in (actor.get('roles') or []):
            return jsonify({'success': False, 'error': '修改任务负责人需要管理员权限', 'effect_state': 'not_started'}), 403
        try:
            people = _assignment_people(actor)
            matches = [
                p for p in people
                if p.get('active') is not False and (p.get('id') == target_owner_raw or p.get('name') == target_owner_raw)
            ]
            if len(matches) != 1:
                return jsonify({'success': False, 'error': f'未在在职飞书通讯录中唯一匹配到成员：{target_owner_raw}', 'effect_state': 'not_started'}), 400
            resolved_owner = matches[0]['name']
        except Exception as e:
            return jsonify({'success': False, 'error': f'核验通讯录成员失败：{e}', 'effect_state': 'not_started'}), 503

    sb = _sb()
    now_iso = _now().isoformat()
    stamp = _now().strftime('%m-%d %H:%M')
    updated_items = []
    skipped_items = []
    with _TASK_WRITE_LOCK:
        for tno in task_nos:
            rows = sb.table('harness_task').select('*').eq('task_no', tno).execute().data or []
            if not rows:
                skipped_items.append({'task_no': tno, 'reason': '任务号不存在'})
                continue
            old = rows[0]
            if old.get('status') not in ('open', 'proposed'):
                skipped_items.append({'task_no': tno, 'status': old.get('status'), 'reason': '任务已结束，保留历史责任人'})
                continue
            changes = {}
            audit_parts = []
            if resolved_owner and (old.get('owner') or '') != resolved_owner:
                changes['owner'] = resolved_owner
                audit_parts.append(f"负责人：{old.get('owner') or '未指定'}→{resolved_owner}")
            if due_date_raw and (old.get('due_date') or '') != due_date_raw:
                changes['due_date'] = due_date_raw
                audit_parts.append(f"截止日：{old.get('due_date') or '无'}→{due_date_raw}")
            if not changes:
                updated_items.append({
                    'task_no': tno, 'title': old.get('title'), 'owner': old.get('owner'),
                    'due_date': old.get('due_date'), 'changed': False,
                })
                continue
            audit_line = f"【{stamp}】{'；'.join(audit_parts)}" + (f"（{note_raw}）" if note_raw else '') + f" by {by_who}"
            combined_note = ((old.get('ai_note') or '') + ('\n' if old.get('ai_note') else '') + audit_line)
            if len(combined_note) > 500:
                combined_note = '…' + combined_note[-499:]
            changes['ai_note'] = combined_note
            changes['updated_at'] = now_iso
            sb.table('harness_task').update(changes).eq('id', old['id']).execute()
            saved = (sb.table('harness_task').select('*').eq('id', old['id']).execute().data or [old])[0]
            if 'owner' in changes:      # 发给旧负责人的未答问询收回,不再催他
                from inquiry_followups import on_owner_changed
                on_owner_changed(sb, tno, old.get('owner'), saved.get('owner'))
            updated_items.append({
                'task_no': tno,
                'title': saved.get('title'),
                'previous_owner': old.get('owner'),
                'owner': saved.get('owner'),
                'due_date': saved.get('due_date'),
                'changed': True,
            })
    return jsonify({
        'success': True,
        'updated_count': sum(1 for x in updated_items if x.get('changed')),
        'updated': updated_items,
        'skipped': skipped_items,
    })


@harness_bp.route('/api/erp/harness/task/<task_no>/<action>', methods=['POST'])
def task_action(task_no, action):
    st = {'done': 'done', 'adopt': 'open', 'drop': 'dropped', 'reopen': 'open'}.get(action)
    if not st:
        return jsonify({'success': False, 'error': '动作只能是 done/adopt/drop/reopen'}), 400
    b = request.get_json(silent=True) or {}
    try:
        row, err = task_set(task_no, st, note=b.get('note') or '', by=b.get('by') or '')
        if err:
            return jsonify({'success': False, 'error': err, 'effect_state': 'not_started'}), 404
        return jsonify({'success': True, 'item': row})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@harness_bp.route('/api/erp/admin/chat-members', methods=['GET'])
def admin_chat_members():
    try:
        chat_id = request.args.get('chat_id') or MAIN_CHAT_ID
        return jsonify({'success': True, 'chat_id': chat_id, 'items': chat_members(chat_id), 'bot': bot_info()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
