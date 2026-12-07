# -*- coding: utf-8 -*-
"""ERP 只读/任务接口客户端。COO 服务不直接碰飞书业务表,所有事实都从 ERP 公网接口来——
ERP 那边的规则改了,这里自动跟着变。"""
import coo_config  # 本公司配置(值在 coo/site_config.json)
import os
import re
import requests

import policy

BASE = coo_config.get('ERP_BASE').rstrip('/')
_TOKEN = os.getenv('ERP_TOKEN', '')          # 将来 ERP 接口要鉴权时用


def _h(json_body=True):
    """出站头。身份从当前请求的 ContextVar 拿(见 identity.set_current)—— 这样每个取数
    函数都不必多带一个 actor 参数,也不会漏带。没有身份时(比如本地单跑 morning_text)
    照样能取数:ERP 侧第一期只记日志,不拦。

    **json_body=False 时绝不能带 Content-Type**:传文件那一版要 multipart,
    boundary 得由 requests 自己生成;写死 application/json 会让 ERP 那边解析不出文件。
    """
    h = {}
    if json_body:
        h['Content-Type'] = 'application/json; charset=utf-8'
    if _TOKEN:
        h['Authorization'] = 'Bearer ' + _TOKEN
    try:
        import identity
        # 服务密钥不论有没有"当前说话的人"都要带:ERP 后端总闸(backend/auth_gate.py)默认要身份,
        # 定时任务、后台工作这类没有具体人的调用以前一个凭据都不带,打开拦截后会全部被挡。
        if identity.SERVICE_KEY:
            h['X-COO-Key'] = identity.SERVICE_KEY
        a = identity.current()
        if a is not None:
            h.update(identity.outbound_headers(a, {'X-COO-Caller': 'coo'}))
    except Exception:
        pass
    return h


def get(path, params=None, timeout=300):
    r = requests.get(BASE + path, params=params, headers=_h(), timeout=timeout)
    try:
        return r.json()
    except ValueError:
        return {'success': False, 'error': f'HTTP {r.status_code}: {r.text[:200]}'}


def post(path, body=None, timeout=120):
    r = requests.post(BASE + path, json=body or {}, headers=_h(), timeout=timeout)
    try:
        return r.json()
    except ValueError:
        return {'success': False, 'error': f'HTTP {r.status_code}: {r.text[:200]}'}


def command(text, sender=''):
    """问 ERP:这句话是不是它能认领的指令(完成/采纳/作废 T-编号、任务、帮助)。

    coo 是飞书消息的前门,但这几条只有 ERP 认识 —— 不问的话,T-编号 那套就断了。
    返回 {'handled': bool, 'action', 'reply'};**问不通返回 None**,调用方要退回 LLM,
    不能因为委派失败就把群里那条消息吞掉。
    """
    try:
        d = post('/api/erp/harness/command', {'text': text, 'sender': sender or ''}, timeout=30)
    except Exception:
        return None
    return d if isinstance(d, dict) and d.get('success') else None


# ---- 事实 ----

def daily_facts():
    """ERP 侧确定性派工:rule 任务(按部门)、登记任务、AI 建议、数据缺块、负责人与 open_id。"""
    return get('/api/erp/harness/daily-tasks', {'ai': '0'}, timeout=600)


def _all_issues():
    d = get('/api/erp/quality-issues', timeout=120)
    return d.get('items') or []


def quality_issues():
    return [i for i in _all_issues() if i.get('status') != '关闭']


def quality_issue_by_no(issue_no):
    """按议题号找那条议题,**含已关闭的**。返回整行(含 uuid 的 id),没有返回 None。

    为什么不复用 quality_issues():那个只给未关闭的。指到一条已关闭的议题时要能说清
    "它已经关了、不能再挂",而不是含糊地回一句"没找到" —— 后者会让模型去翻
    get_quality_issues 的列表,那里也看不见已关闭的,于是卡在原地反复查(实测过这毛病)。

    为什么要先取 id 再调上传:上传口收的是议题的 **uuid**。拿议题号去拼 URL 会撞上
    Postgres 的 22P02(invalid input syntax for type uuid),那是直接 500 不是 404。
    """
    want = str(issue_no or '').strip()
    if not want:
        return None
    return next((i for i in _all_issues() if str(i.get('issue_no')) == want), None)


def quality_issue_attach(issue_id, filename, content, by='', mime=None):
    """把一份文件挂到品质议题的附件里(ERP 侧追加进 quality_issue.files)。

    **走 ERP 的现成口,不直接写库** —— 存哪个 bucket、files 数组什么形状是 ERP 的口径,
    coo 再实现一份迟早走岔(iqc_api 的 upload-file 才是唯一入口)。
    """
    import mimetypes
    r = requests.post(BASE + f'/api/erp/quality-issues/{issue_id}/upload-file',
                      headers=_h(json_body=False),
                      files={'file': (filename, content,
                                      mime or mimetypes.guess_type(filename or '')[0]
                                      or 'application/octet-stream')},
                      data={'by': by or ''}, timeout=300)
    try:
        return r.json()
    except ValueError:
        return {'success': False, 'error': f'HTTP {r.status_code}: {r.text[:200]}'}


def dossier(code):
    return get('/api/erp/ai/dossier', {'code': code}, timeout=180)


def techdoc_upload(fields, filename, content):
    """Submit original bytes to ERP's document center without changing its ownership or approval rules."""
    import mimetypes
    response=requests.post(BASE+'/api/erp/techdocs/upload',headers=_h(json_body=False),data=fields,
        files={'file':(filename,content,mimetypes.guess_type(filename)[0] or 'application/octet-stream')},timeout=300)
    response.raise_for_status()
    return response.json()


def subitem_application_options(params):
    """Read ERP product/category and duplicate candidates without granting approval rights."""
    return get('/api/erp/ai/subitem-applications/options', params, timeout=90)


def subitem_application_receipt(params):
    """Read one application by its server key, ID or complete material identity."""
    if any(key not in ('application_id', 'request_key') for key in params):
        return post('/api/erp/ai/subitem-applications/receipt', params, timeout=90)
    return get('/api/erp/ai/subitem-applications/receipt', params, timeout=90)


def subitem_application_submit(fields):
    """Submit only to ERP's pending-application endpoint; applicant identity comes from trusted headers."""
    return post('/api/erp/ai/subitem-applications', fields, timeout=120)


def planning():
    return get('/api/erp/delivery/planning', timeout=400)


def subcontract_balance():
    return get('/api/erp/subcontract/balance', timeout=300)


def roles_of(email):
    """邮箱 → 角色列表。**角色源只有 ERP 一个** —— role_member 表空时它有环境变量兜底
    (role_api.get_role),coo 自己读表会把兜底丢掉,在表还没 bootstrap 时把所有人判成非 admin。"""
    em = (email or '').strip().lower()
    if not em:
        return []
    d = get('/api/erp/roles', {'me': em}, timeout=60)
    if not d.get('success'):
        return []
    return [r for r, members in (d.get('roles') or {}).items() if em in (members or [])]


def directory():
    """飞书通讯录(姓名/邮箱/open_id)+ Supabase Auth 注册过的邮箱。身份还原与私聊送达都靠它。"""
    return get('/api/erp/roles/directory', timeout=60)


def loadtest_overview(run_key=None):
    """拉载测试总览。延时任务里"2 小时后拉一下今天的测试数据"就是调这个。

    注意:结局看 events 不看 status(见 loadtest_erp_view),这里原样透传,由模型按事实说。
    """
    p = {'run_key': run_key} if run_key else None
    return get('/api/erp/loadtest/overview', p, timeout=180)


def feishu_doc_text(url_or_token):
    """Read a typed Feishu link through ERP, preserving Wiki resolution and provider errors."""
    kind, tok = policy.doc_kind_of(url_or_token)
    if not tok or kind not in policy.DOC_ALLOW_KINDS:
        raise ValueError(f'不接受的文档链接(类型 {kind or "认不出"})')
    # Preserve the type: a Wiki node token is not the underlying document token.
    return get('/api/erp/ai/feishu-file', {'token': url_or_token}, timeout=300)


# ---- 任务 ----

def tasks(status='open'):
    return get('/api/erp/harness/tasks', {'status': status}, timeout=60).get('items') or []


def task_add(title, owner=None, dept=None, due_date=None, detail='', ref='', ref_url='', priority=2,
             source='chat', by='', status='open', ai_note='', scope_kind=None, product_code='', customer_code=''):
    body = {'title': title, 'owner': owner, 'dept': dept, 'due_date': due_date,
                                          'detail': detail, 'ref': ref, 'ref_url': ref_url, 'priority': priority,
                                          'source': source, 'by': by, 'status': status, 'ai_note': ai_note}
    if scope_kind is not None:
        body.update(scope_kind=scope_kind, product_code=product_code,
                    **({'customer_code': customer_code} if customer_code else {}))
    return post('/api/erp/harness/task', body)


def task_options():
    """Read the board's authoritative product catalog and business categories."""
    return get('/api/erp/harness/task-options')


def task_assignment(task_no, scope_kind, category, product_code='', customer_code=''):
    """Supplement the exact registered task without changing its owner or dates."""
    return post(f'/api/erp/harness/task/{task_no}/assignment',
                {'scope_kind': scope_kind, 'product_code': product_code, 'category': category,
                 **({'customer_code': customer_code} if customer_code else {})})


def task_parse_add(text, by=''):
    """交给 ERP 用 AI 解析一句话再入表(与 ERP 端同一套解析)。"""
    return post('/api/erp/harness/task', {'text': text, 'by': by})


def task_action(task_no, action, note='', by=''):
    return post(f'/api/erp/harness/task/{task_no}/{action}', {'note': note, 'by': by})


def task_reassign(task_nos, new_owner='', due_date='', note='', by=''):
    return post('/api/erp/harness/task/reassign', {
        'task_nos': task_nos,
        'new_owner': new_owner,
        'due_date': due_date,
        'note': note,
        'by': by,
    })


def evening_post(chat_id=None):
    return post('/api/erp/harness/evening/post', {'chat_id': chat_id} if chat_id else {})
