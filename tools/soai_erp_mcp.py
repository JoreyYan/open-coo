#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SOAI ERP 的 MCP Server —— 让本地 Codex / Claude Code 直接连公司 ERP 与飞书。

**刻意零依赖**：只用 Python 标准库，不需要 pip install 任何东西。
同事装这个的门槛只有"电脑上有 Python 3"，多一步都可能让人放弃。

两种用法：
  1) MCP 模式（默认）：Codex/Claude 通过 stdio 调用，自动获得一组工具
  2) 命令行模式：直接跑，方便手工试和写脚本
     python soai_erp_mcp.py progress --summary "核算了窗口高度" --status 进行中
     python soai_erp_mcp.py dossier ZZ-H260029A

配置（环境变量，写在 Codex 的 config.toml 里）：
  SOAI_REPORTER   你的名字（必填，汇报时用）
  SOAI_ROLE       你的角色：研发 / 工艺 / 品质 / 结构 / 采购
  SOAI_PROJECT    当前项目名（可选，汇报时自动带上）
  SOAI_ERP_URL    ERP 地址（默认已填好，一般不用改）
  SOAI_TOKEN      访问令牌（公司统一发，没设就留空）
"""
import json
import mimetypes
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

# 身份与令牌:~/.soai/config.json 为准,env 覆盖(与 soai_notify.py 同一份配置)
CFG_PATH = os.path.join(os.path.expanduser('~'), '.soai', 'config.json')
try:
    with open(CFG_PATH, 'r', encoding='utf-8') as _f:
        CFG = json.load(_f) or {}
except Exception:
    CFG = {}


def _cfg(env_key, cfg_key, default=''):
    v = os.environ.get(env_key, '').strip()
    return v if v else str(CFG.get(cfg_key) or default).strip()


BASE = _cfg('SOAI_ERP_URL', 'erp_url', '<API_BASE_URL>').rstrip('/')
REPORTER = _cfg('SOAI_REPORTER', 'reporter')
ROLE = _cfg('SOAI_ROLE', 'role')
PROJECT = _cfg('SOAI_PROJECT', 'project')
TOKEN = _cfg('SOAI_TOKEN', 'token')
HOST = os.environ.get('COMPUTERNAME') or os.environ.get('HOSTNAME') or ''

_CTX = ssl.create_default_context()


def _req(method, path, params=None, body=None, files=None, timeout=300):
    url = BASE + path
    if params:
        url += '?' + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    headers = {'Accept': 'application/json'}
    if TOKEN:
        headers['Authorization'] = 'Bearer ' + TOKEN
        headers['X-SOAI-Token'] = TOKEN
    data = None
    if files:
        boundary = '----soai' + uuid.uuid4().hex
        parts = []
        for k, v in (body or {}).items():
            if v is None:
                continue
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, path_ in files.items():
            name = os.path.basename(path_)
            ctype = mimetypes.guess_type(name)[0] or 'application/octet-stream'
            with open(path_, 'rb') as fh:
                content = fh.read()
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                f'Content-Type: {ctype}\r\n\r\n'.encode() + content + b'\r\n')
        parts.append(f'--{boundary}--\r\n'.encode())
        data = b''.join(parts)
        headers['Content-Type'] = f'multipart/form-data; boundary={boundary}'
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json; charset=utf-8'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
            raw = r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
    except Exception as e:
        return {'success': False, 'error': f'{type(e).__name__}: {e}'}
    try:
        return json.loads(raw)
    except ValueError:
        return {'success': False, 'error': '返回不是 JSON', 'raw': raw[:800]}


# ---------------- 工具实现 ----------------

def t_dossier(a):
    """产品资料包"""
    return _req('GET', '/api/erp/ai/dossier', {'code': a.get('code')})


def t_feishu_file(a):
    """读飞书文件/文档正文"""
    return _req('GET', '/api/erp/ai/feishu-file', {'token': a.get('token_or_url')})


def t_quality_issues(a):
    return _req('GET', '/api/erp/quality-issues')


def t_report_progress(a):
    who = (a.get('reporter') or REPORTER).strip()
    if not who:
        return {'success': False,
                'error': '不知道你是谁。请在 Codex 配置里设 SOAI_REPORTER，或调用时传 reporter'}
    body = {
        'reporter': who,
        'reporter_role': a.get('reporter_role') or ROLE or None,
        'project': a.get('project') or PROJECT or None,
        'part_no': a.get('part_no'),
        'summary': a.get('summary'),
        'detail': a.get('detail'),
        'category': a.get('category'),
        'status': a.get('status') or '进行中',
        'blocked_by': a.get('blocked_by'),
        'next_step': a.get('next_step'),
        'artifacts': a.get('artifacts') or [],
        'dfmea_refs': a.get('dfmea_refs'),
        'spec_refs': a.get('spec_refs'),
        'task_refs': a.get('task_refs'),
        'source': 'codex',
        'source_host': HOST or None,
    }
    return _req('POST', '/api/erp/ai/progress', body=body)


def t_my_progress(a):
    return _req('GET', '/api/erp/ai/progress',
                {'reporter': a.get('reporter') or REPORTER, 'days': a.get('days') or 7})


def t_digest(a):
    return _req('GET', '/api/erp/ai/progress/digest', {'days': a.get('days') or 1})


def t_upload_doc(a):
    path = a.get('file_path') or ''
    if not os.path.isfile(path):
        return {'success': False, 'error': f'文件不存在：{path}'}
    return _req('POST', '/api/erp/techdocs/upload',
                body={'owner_type': a.get('owner_type') or 'product',
                      'owner_key': a.get('owner_key'),
                      'doc_type': a.get('doc_type'),
                      'rev': a.get('rev'),
                      'title': a.get('title'),
                      'note': a.get('note'),
                      'uploaded_by': a.get('uploaded_by') or REPORTER},
                files={'file': path})


def t_members(a):
    return _req('GET', '/api/erp/ai/members')


TOOLS = [
    {
        'name': 'erp_report_progress',
        'description': (
            '把刚做完的一段工作汇报到公司 ERP。**完成一个阶段、产出一份东西、'
            '或者被什么卡住时，都要调用这个工具**——这是公司了解研发进展的唯一途径，'
            '不汇报等于这段工作没发生过。summary 写一句话说清做了什么，'
            '被卡住时填 blocked_by。'),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'summary': {'type': 'string', 'description': '一句话：这段做了什么（必填）'},
                'detail': {'type': 'string', 'description': '展开说明，可含数据与结论'},
                'status': {'type': 'string', 'enum': ['进行中', '已完成', '已阻塞', '已取消']},
                'category': {'type': 'string',
                             'description': '设计/仿真/试验/制样/工艺验证/文档/对外沟通/其他'},
                'project': {'type': 'string', 'description': '项目名，不填用配置里的默认值'},
                'part_no': {'type': 'string', 'description': '料号，如 ZZ-H260029A'},
                'blocked_by': {'type': 'string', 'description': '卡在什么上：等参数/等审批/等来料/等他人'},
                'next_step': {'type': 'string', 'description': '下一步打算做什么'},
                'artifacts': {'type': 'array', 'description': '产出物 [{kind,title,url}]',
                              'items': {'type': 'object'}},
                'dfmea_refs': {'type': 'array', 'items': {'type': 'string'},
                               'description': '关联的 DFMEA 编号，如 ["L1","L2"]'},
                'spec_refs': {'type': 'array', 'items': {'type': 'string'},
                              'description': '关联的规范条款，如 ["SOAI-QS-001 §8.1"]'},
                'reporter': {'type': 'string', 'description': '汇报人，一般由配置自动带入'},
            },
            'required': ['summary'],
        },
        'fn': t_report_progress,
    },
    {
        'name': 'erp_dossier',
        'description': (
            '凭料号取该产品在 ERP 里的全部资料：产品档案、BOM 三层结构、子件类别与承认状态、'
            '技术文档清单、全部历史品质议题、以及 gaps（这个产品缺什么）。'
            '**开始任何设计或分析工作前先调这个**，别凭空想。'
            '返回的 gaps 字段务必逐条读完——它列的是没有的东西，不要编造。'),
        'inputSchema': {'type': 'object',
                        'properties': {'code': {'type': 'string', 'description': '产品料号，如 ZZ-H260029A'}},
                        'required': ['code']},
        'fn': t_dossier,
    },
    {
        'name': 'erp_feishu_file',
        'description': (
            '读飞书云盘文件或飞书文档的正文（PDF/docx/xlsx 自动转文本）。'
            '飞书私有文件外网打不开，必须通过这个工具读。'
            '传文件 token 或整条链接都行。'),
        'inputSchema': {'type': 'object',
                        'properties': {'token_or_url': {'type': 'string',
                                                        'description': '飞书链接或其中的 token'}},
                        'required': ['token_or_url']},
        'fn': t_feishu_file,
    },
    {
        'name': 'erp_quality_issues',
        'description': '查公司全部历史品质议题。做设计、DFMEA、失效分析前必看——同类问题公司可能已经踩过。',
        'inputSchema': {'type': 'object', 'properties': {}},
        'fn': t_quality_issues,
    },
    {
        'name': 'erp_upload_doc',
        'description': (
            '把本地文件传进 ERP 技术文档中心（承认书/图纸/报告/DFMEA 等）。'
            '注意：同一个 owner_key + doc_type 只能有一份「有效」版，'
            '已有有效版时属于升版，必须填 note（变更内容）和新的 rev。'
            '图纸多时按类别分开传，别全塞进「其他」。'),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'file_path': {'type': 'string', 'description': '本地文件绝对路径'},
                'owner_key': {'type': 'string', 'description': '产品名（不是料号）或子件 ZB 编码'},
                'owner_type': {'type': 'string', 'enum': ['product', 'subitem']},
                'doc_type': {'type': 'string',
                             'description': '整体承认书/3D图/结构图纸/零件图纸/CAD源文件/设计变更影响分析/规格书/DFMEA/试产报告/测试报告/其他'},
                'rev': {'type': 'string', 'description': '版本号'},
                'title': {'type': 'string'},
                'note': {'type': 'string', 'description': '升版时必填：改了什么'},
            },
            'required': ['file_path', 'owner_key', 'doc_type'],
        },
        'fn': t_upload_doc,
    },
    {
        'name': 'erp_my_progress',
        'description': '查自己最近汇报过什么，避免重复汇报或漏掉后续。',
        'inputSchema': {'type': 'object',
                        'properties': {'days': {'type': 'integer', 'description': '最近几天，默认 7'}}},
        'fn': t_my_progress,
    },
    {
        'name': 'erp_team_digest',
        'description': '取全团队的进度汇总（按人归集，含阻塞项），返回可直接发群的文本。',
        'inputSchema': {'type': 'object',
                        'properties': {'days': {'type': 'integer', 'description': '最近几天，默认 1'}}},
        'fn': t_digest,
    },
    {
        'name': 'erp_members',
        'description': '取公司人员名册（姓名与角色）。汇报前可用它核对名字写法，避免同一个人被记成几种叫法。',
        'inputSchema': {'type': 'object', 'properties': {}},
        'fn': t_members,
    },
]
BY_NAME = {t['name']: t for t in TOOLS}


# ---------------- MCP（stdio / JSON-RPC 2.0） ----------------

def _send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def serve():
    """最小 MCP 实现：只处理 Codex 实际会发的那几个方法。
    自己实现协议是为了不依赖 mcp 包——少一个 pip install 就少一个装不上的理由。"""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid, method = msg.get('id'), msg.get('method')

        if method == 'initialize':
            ver = (msg.get('params') or {}).get('protocolVersion') or '2024-11-05'
            _send({'jsonrpc': '2.0', 'id': mid, 'result': {
                'protocolVersion': ver,
                'capabilities': {'tools': {}},
                'serverInfo': {'name': 'soai-erp', 'version': '1.0.0'},
                'instructions': (
                    'SOAI ERP 连接器。开始工作前用 erp_dossier 取产品资料、'
                    'erp_quality_issues 看历史教训；'
                    '**每完成一个阶段或被卡住，必须用 erp_report_progress 汇报**。'),
            }})
        elif method in ('notifications/initialized', 'initialized'):
            pass                                   # 通知类没有 id，不能回
        elif method == 'ping':
            _send({'jsonrpc': '2.0', 'id': mid, 'result': {}})
        elif method == 'tools/list':
            _send({'jsonrpc': '2.0', 'id': mid, 'result': {
                'tools': [{k: t[k] for k in ('name', 'description', 'inputSchema')} for t in TOOLS]}})
        elif method == 'tools/call':
            p = msg.get('params') or {}
            tool = BY_NAME.get(p.get('name'))
            if not tool:
                _send({'jsonrpc': '2.0', 'id': mid,
                       'error': {'code': -32602, 'message': f"没有这个工具：{p.get('name')}"}})
                continue
            try:
                out = tool['fn'](p.get('arguments') or {})
                is_err = isinstance(out, dict) and out.get('success') is False
            except Exception as e:
                out, is_err = {'success': False, 'error': f'{type(e).__name__}: {e}'}, True
            _send({'jsonrpc': '2.0', 'id': mid, 'result': {
                'content': [{'type': 'text',
                             'text': json.dumps(out, ensure_ascii=False, indent=1)[:120000]}],
                'isError': bool(is_err)}})
        elif mid is not None:
            _send({'jsonrpc': '2.0', 'id': mid,
                   'error': {'code': -32601, 'message': f'不支持的方法：{method}'}})


# ---------------- 命令行模式 ----------------

def cli(argv):
    cmd = argv[0]
    args = {}
    i = 1
    while i < len(argv):
        if argv[i].startswith('--'):
            k = argv[i][2:]
            v = argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith('--') else 'true'
            args[k] = v
            i += 2 if v != 'true' else 1
        else:
            args.setdefault('_', argv[i])
            i += 1
    m = {'progress': t_report_progress, 'dossier': t_dossier, 'file': t_feishu_file,
         'issues': t_quality_issues, 'mine': t_my_progress, 'digest': t_digest,
         'members': t_members, 'upload': t_upload_doc}
    if cmd not in m:
        print('可用命令：' + '、'.join(m) + '\n例：python soai_erp_mcp.py dossier --code ZZ-H260029A')
        return 1
    if '_' in args:
        args.setdefault({'dossier': 'code', 'file': 'token_or_url'}.get(cmd, 'summary'), args.pop('_'))
    out = m[cmd](args)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get('success') is not False else 1


if __name__ == '__main__':
    if len(sys.argv) > 1:
        sys.exit(cli(sys.argv[1:]))
    serve()
