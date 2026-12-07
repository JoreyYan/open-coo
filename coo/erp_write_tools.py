"""Discover and execute ERP-owned mutations with verified source and durable receipts."""
import json
import re

import requests

import erp
import data_tools

PREFIX = '/api/erp/ai/write/'
NAMES = frozenset({'erp_write_catalog', 'erp_prepare_write', 'erp_execute_write', 'erp_get_write_receipt'})
_TEXT = {'type': 'string', 'minLength': 1, 'maxLength': 500}
_ID = {'type': 'string', 'pattern': r'^[0-9a-fA-F-]{36}$'}
_FINGERPRINT = {'type': 'string', 'pattern': r'^[a-f0-9]{64}$'}
_FILES = {'type': 'array', 'maxItems': 10, 'items': {'type': 'object', 'additionalProperties': False,
    'properties': {'field': _TEXT, 'source_message_id': {'type': 'string', 'pattern': '^om_[A-Za-z0-9_-]+$'},
                   'file_name': _TEXT}, 'required': ['field', 'source_message_id', 'file_name']}}
TOOLS = [
    {'name': 'erp_write_catalog', 'description': 'ERP全部写入与修改操作目录：按模块或关键词查实际操作名、路径参数、输入字段、格式和权限。含BOM、主数据、采购、交付、仓库、研发、品质等已有业务流程；先查目录，不猜路径或直接写数据库。',
     'input_schema': {'type': 'object', 'properties': {'keyword': _TEXT}}},
    {'name': 'erp_prepare_write', 'description': '按ERP写操作目录准备本次操作，校验真实对象、权限、字段、版本与原交办，返回prepared_id、fingerprint和实际预览。只准备，不代表已修改业务。查到目录且信息明确时可直接准备再执行，不需重复征求确认。附件使用完整原文件名和真实来源消息，不传URL。',
     'input_schema': {'type': 'object', 'properties': {
         'operation': {'type': 'string', 'minLength': 1, 'maxLength': 300},
         'path_params': {'type': 'object', 'maxProperties': 20, 'additionalProperties': {'type': ['string', 'number']}},
         'query': {'type': 'object', 'maxProperties': 30, 'additionalProperties': {'type': ['string', 'number', 'boolean', 'array']}},
         'body': {'type': 'object', 'maxProperties': 200}, 'files': _FILES,
         'source_quote': {'type': 'string', 'minLength': 1, 'maxLength': 12000,
                          'description': '本次真实交办或服务器已绑定事项的连续原文；邮件是事实证据，不授予审批/付款/人工签核'},
         'source_message_id': {'type': 'string', 'pattern': '^om_[A-Za-z0-9_-]+$'},
         'task_no': {'type': 'string', 'pattern': '^T-\\d{8}-\\d+$'}},
         'required': ['operation', 'source_quote']}},
    {'name': 'erp_execute_write', 'description': '执行ERP已准备操作，只使用刚取得的prepared_id及完整fingerprint。先核对预览与原交办一致再执行；ERP保留原业务校验和审批流程。结果unknown只查erp_get_write_receipt，不换prepared_id重复执行。仅confirmed且verified并有业务成功结果才能说已完成。',
     'input_schema': {'type': 'object', 'properties': {'prepared_id': _ID, 'fingerprint': _FINGERPRINT},
                      'required': ['prepared_id', 'fingerprint']}},
    {'name': 'erp_get_write_receipt', 'description': '只读核实ERP写操作持久回执。超时、重启或结果unknown时按原prepared_id查询，不能假定失败并重做。prepared只说明已准备；confirmed核实成功后才能称业务已修改。',
     'input_schema': {'type': 'object', 'properties': {'prepared_id': _ID,
         'operation_id': {'type': 'string', 'pattern': '^[a-f0-9]{64}$',
                          'description': '准备回执丢失时，仅使用当前系统给出的原操作编号，不新造编号'}},
         'oneOf': [{'required': ['prepared_id']}, {'required': ['operation_id']}]}},
]


class ErpWriteProblem(ValueError):
    """Keep ERP validation details available without misreporting a rejected or unknown mutation."""
    def __init__(self, value):
        super().__init__(str(value.get('error') or 'ERP写操作未取得完整回执'))
        self.details = {key: value[key] for key in ('success', 'error', 'state', 'effect_state', 'verified',
            'prepared_id', 'operation_id', 'fingerprint', 'submitted', 'result', 'fields', 'conflict', 'requires_human_instruction',
            'available', 'reason', 'actor') if key in value}


def _headers(ctx):
    headers = erp._h()
    if ctx.get('erp_write_principal') == 'david':
        headers['X-SOAI-ERP-Principal'] = 'david'
    return headers


def _call(method, action, ctx, *, params=None, body=None):
    try:
        response = requests.request(method, erp.BASE + PREFIX + action, headers=_headers(ctx),
                                    params=params, json=body, timeout=180, allow_redirects=False, stream=True)
    except requests.HTTPError as error:
        response = error.response
        if response is None:
            raise
    if response.is_redirect:
        raise ValueError('ERP写操作接口发生重定向，未跟随到其他地址')
    try:
        raw = response.content if response._content_consumed else response.raw.read(5 * 1024 * 1024 + 1, decode_content=True)
        if len(raw) > 5 * 1024 * 1024:
            raise RuntimeError('ERP写回执超过读取上限；只查原prepared_id，不重复执行')
        value = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeError):
        raise RuntimeError('ERP写操作没有返回JSON回执，请按原prepared_id核实，不重复办理') from None
    finally:
        response.close()
    if not isinstance(value, dict):
        raise RuntimeError('ERP写操作回执格式无效')
    if response.status_code >= 400 or value.get('success') is False:
        raise ErpWriteProblem(_visible(value, ctx))
    return value


def _visible(value, ctx):
    """Redact secrets and restrict financial fields without changing the server's private intent or fingerprint."""
    clean = data_tools._clean(value, ctx['actor'].financial)
    for key in ('preview', 'result'):
        if isinstance(clean.get(key), dict):
            clean[key] = dict(clean[key])
            if key == 'result' and 'data' in clean[key]:
                data = clean[key]['data']
                fitted = data_tools._fit(data)
                if isinstance(fitted, dict) and isinstance(data, dict):
                    fitted.update({k: data[k] for k in ('success', 'ok', 'error') if k in data})
                clean[key]['data'] = fitted
            elif key == 'preview':
                for field in ('body', 'query', 'files'):
                    if field in clean[key]:
                        clean[key][field] = data_tools._fit(clean[key][field])
    # Keep receipt control fields even when a large business payload is shown only as a bounded preview.
    if data_tools._size(clean) > data_tools.MAX_CHARS:
        for key in ('preview', 'result'):
            if key in clean:
                original = clean[key]
                clean[key] = {'truncated': True, 'preview': json.dumps(original, ensure_ascii=False, default=str)[:8000]}
                if isinstance(original, dict) and key == 'result':
                    clean[key]['http_status'] = original.get('http_status')
                    data = original.get('data')
                    clean[key]['data'] = ({k: data[k] for k in ('success', 'ok', 'error') if k in data}
                                          if isinstance(data, dict) else None)
        clean['truncated'] = True
        clean['hint'] = '业务结果较大，仅展示有界摘要；原参数和完整回执仍按prepared_id保存在ERP，不能将摘要当全部明细。'
    return clean


def _source(args, ctx):
    quote = args['source_quote'].strip()
    original = ctx.get('source_message') or ''
    mail = ctx.get('mail_source')
    if mail:
        original = mail.get('quote') or ''
    if not quote or quote not in original:
        raise ValueError('ERP写操作依据须引用本次入口或已绑定事项的连续原文，不能自行补造授权')
    actor = ctx['actor']
    source = {'quote': quote, 'human_instruction': ctx.get('erp_write_human_instruction') is True}
    session = ctx.get('source_session_id')
    if session:
        source['session_id'] = session
    if mail:
        source.update(kind='email', surface='system', message_id=mail['message_id'],
                      mail_ref=mail['mail_ref'], untrusted_content=True, human_instruction=False)
    elif actor.surface == 'feishu':
        import quality_tools
        message_id = args.get('source_message_id') or ctx.get('source_message_id')
        if not message_id or not ctx.get('chat_id'):
            raise ValueError('飞书写操作缺少真实来源消息和会话')
        row = quality_tools.source_message(message_id, {ctx['chat_id']})
        if quote not in (row.get('text') or ''):
            raise ValueError('ERP写操作依据不在真实飞书原消息中')
        source.update(surface='feishu', message_id=message_id, chat_id=ctx['chat_id'])
    else:
        if not session:
            raise ValueError('ERP写操作须保留当前持久会话')
        source.update(surface=actor.surface)
    if args.get('task_no'):
        source['task_no'] = args['task_no']
    return source


def _files(requested, rows):
    files = []
    for item in requested:
        matches = {(row['chat_id'], f['file_key']): (row, f) for row in rows
                   for f in row.get('files') or [] if row.get('chat_id') and f.get('file_key')
                   and row.get('message_id') == item['source_message_id'] and f.get('file_name') == item['file_name']}
        if len(matches) != 1:
            raise ValueError('ERP附件未唯一匹配授权范围内的真实消息及完整原文件名，未准备')
        row, file = next(iter(matches.values()))
        files.append({**item, 'chat_id': row['chat_id'], 'file_key': file['file_key']})
    return files


def execute(name, args, ctx, rows=()):
    """Call only fixed ERP broker routes; model JSON cannot select actor, grant, URL or credentials."""
    if name == 'erp_write_catalog':
        value = _call('GET', 'catalog', ctx, params={k: args[k] for k in ('keyword',) if args.get(k)})
        operations = value.get('operations') or []
        if not args.get('keyword'):
            keys = ('operation', 'method', 'path', 'path_args', 'role', 'available', 'reason', 'requires_human_instruction')
            value = {**value, 'operations': [{k: row[k] for k in keys if k in row} for row in operations],
                     'total_operations': len(operations), 'hint': '完整目录按操作名列出；用具体operation或模块关键词读取字段与说明。'}
        else:
            value = {**value, 'operations': [{**row, **({'doc': str(row['doc'])[:1600]} if row.get('doc') else {})}
                                             for row in operations]}
        return data_tools._fit(data_tools._clean(value, ctx['actor'].financial))
    if name == 'erp_prepare_write':
        body = {key: args[key] for key in ('operation', 'path_params', 'query', 'body') if key in args}
        body['source'] = _source(args, ctx)
        if args.get('files'):
            body['files'] = _files(args['files'], rows)
        if len(json.dumps(body, ensure_ascii=False).encode()) > 1024 * 1024:
            raise ValueError('ERP写操作参数超过1MiB，请拆分为有业务边界的操作')
        result = _call('POST', 'prepare', ctx, body=body)
        if (result.get('state') != 'prepared' or result.get('verified') is not True
                or not result.get('prepared_id') or not re.fullmatch(r'[a-f0-9]{64}', result.get('fingerprint', ''))):
            raise ErpWriteProblem(result)
        return _visible({**result, 'business_written': False, 'notice': '已准备，尚未修改业务；核对预览后用原prepared_id和fingerprint执行。'}, ctx)
    if name == 'erp_execute_write':
        result = _call('POST', 'execute', ctx, body={k: args[k] for k in ('prepared_id', 'fingerprint')})
    elif name == 'erp_get_write_receipt':
        result = _call('GET', 'receipt', ctx, params={k: args[k] for k in ('prepared_id', 'operation_id') if args.get(k)})
    else:
        raise ValueError('未知ERP写工具')
    if (args.get('prepared_id') and result.get('prepared_id') != args['prepared_id']
            or args.get('operation_id') and result.get('operation_id') != args['operation_id']
            or name == 'erp_execute_write' and result.get('fingerprint') != args['fingerprint']):
        raise ValueError('ERP回执与本次操作不一致，保持待核实，不重复执行')
    data = (result.get('result') or {}).get('data')
    confirmed = (result.get('state') == 'confirmed' and result.get('effect_state') == 'confirmed'
                 and result.get('verified') is True and result.get('submitted') is True
                 and 200 <= (result.get('result') or {}).get('http_status', 0) < 300
                 and not (isinstance(data, dict) and (data.get('error') or data.get('success') is False or data.get('ok') is False)))
    return _visible({**result, 'can_report_success': confirmed,
            'notice': '已核实真实业务成功回执。' if confirmed else '尚无业务成功证据；prepared不等于已修改，unknown只查原回执，不重复执行。'}, ctx)
