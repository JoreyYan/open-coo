"""Model tools identify sources and original criteria; the service alone verifies outcomes."""
import json
import re
from datetime import datetime, timezone
import matter_service as service
import matter_store as repository
import matter_schema as schema
import matter_verifier as verifier
import store


def _tool(name, description, properties, required):
    return {'name': name, 'description': description, 'input_schema': {
        'type': 'object', 'additionalProperties': False, 'properties': properties, 'required': required}}


def _object(properties, required=None):
    return {'type': 'object', 'additionalProperties': False, 'properties': properties,
            'required': list(properties) if required is None else required}


def _array(items, minimum=0):
    return {'type': 'array', 'items': items, 'minItems': minimum, 'maxItems': 100}


def _text(maximum=2000):
    return {'type': 'string', 'minLength': 1, 'maxLength': maximum, 'pattern': r'\S'}


_TASK = {'type': 'string', 'pattern': r'^T-\d{8}-\d+$'}
_ID = _text(100)
_UUID = {'type': 'string', 'pattern': '^[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}$'}
_SOURCE_IDS = {'type': 'array', 'uniqueItems': True, 'minItems': 1, 'maxItems': 20, 'items': _UUID}
_POINTER = {'type': 'string', 'maxLength': 500, 'pattern': r'^(?:|/(?:[^~]|~[01])*)$',
            'description': 'RFC 6901 JSON Pointer，如 /status 或 /items/0/qty'}
_CHECK = _object({'path': _POINTER, 'operator': {'enum': ['eq', 'gte', 'lte', 'exists', 'in']},
                  'expected': {}}, ['path', 'operator'])
_CHECK['allOf'] = [
    {'if': {'properties': {'operator': {'enum': ['eq', 'gte', 'lte', 'in']}}}, 'then': {'required': ['expected']}},
    {'if': {'properties': {'operator': {'const': 'in'}}}, 'then': {'properties': {'expected': {'type': 'array'}}}},
    {'if': {'properties': {'operator': {'enum': ['gte', 'lte']}}}, 'then': {'properties': {'expected': {'type': 'number'}}}},
]
PLAN_SCHEMA = _object({
    'schema_version': {'type': 'integer', 'const': 1}, 'goal': _text(4000), 'scope': _text(8000),
    'objects': _array(_object({'id': _ID, 'kind': {'enum': ['erp', 'record', 'task', 'feishu']},
        'label': _text(500), 'locator': {'type': 'object', 'minProperties': 1,
            'description': '按 get_matter_context.planning_guide 的业务对象定位规则填写'}})),
    'criteria': _array(_object({'id': _ID, 'description': _text(), 'scope_quote': _text(),
        'object_id': _ID, 'select': _object({'path': _POINTER, 'match': {'type': 'object', 'minProperties': 1}}),
        'checks': _array(_CHECK, 1)}, ['id', 'description', 'scope_quote', 'object_id', 'checks']), 1),
    'roles': _array(_object({'party_id': _UUID,
        'role': {'enum': ['owner', 'requester', 'participant', 'reviewer', 'supplier', 'customer']}})),
    'dependencies': {**_array(_TASK), 'uniqueItems': True},
    'commitments': _array(_object({'id': _ID, 'party_id': _UUID, 'description': _text(),
        'source_event_id': _UUID, 'state': {'enum': ['open', 'fulfilled', 'cancelled']},
        'due_at': {'type': ['string', 'null'], 'maxLength': 80, 'description': '带时区的 ISO 8601 时间，未承诺可省略'}},
        ['id', 'party_id', 'description', 'source_event_id', 'state'])),
})
TOOLS = [
    _tool('get_matter_context', '读取原事项目标、人员关系、业务对象、履历和核验缺口。先读再行动；不要另加向David汇报或负责人再次确认的验收条件。默认精简重复的旧观测快照，如需全量历史传 full=true。',
          {'task_no': _TASK, 'event_offset': {'type': 'integer', 'minimum': 0},
           'full': {'type': 'boolean'}}, ['task_no']),
    _tool('list_people_matters', '按人或事项查看经营台账。来自已核身份和原ERP任务，不把沟通次数当作完成数量。',
          {'q': {'type': 'string'}, 'person': {'type': 'string'}}, []),
    _tool('save_matter_plan', '将原事项拆成可复核条件，保留原范围。plan v1含goal/scope/objects(id,kind:erp|record|task|feishu,label,locator)/criteria(id,description,scope_quote原文,object_id,select可选,checks(JSON Pointer path,operator:eq|gte|lte|exists|in,expected))/roles(party_id,role)/dependencies任务号/commitments。record定位为table/key/value/select可选，开放表见get_matter_context.planning_guide。ERP用准确只读接口；不能用接口存在、申请已提交、有人说正在做代替最终验收。不能增加原交办没有要求的口头确认；衍生问题另建关联事项。不得删掉尚未满足的原条件以关单。',
          {'task_no': _TASK, 'plan': PLAN_SCHEMA,
           'expected_revision': {'type': 'integer', 'minimum': 0},
           'expected_task_fingerprint': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}},
          ['task_no', 'plan', 'expected_revision', 'expected_task_fingerprint']),
    _tool('link_matter_source', '将消息或业务记录关联到原事项，引用原文并与已有证据对照。企微使用当前入口绑定的消息，邮件可用当前原信或本事项已定位的专属邮箱原件。关联后自动复核已登记的完成条件。',
          {'task_no': _TASK, 'channel': {'enum': ['feishu', 'email', 'wecom', 'inquiry', 'erp']},
           'source_id': {'type': 'string', 'minLength': 1}, 'quote': {'type': 'string', 'minLength': 1},
           'object_id': {'type': 'string'}, 'relationship': {'type': 'string', 'minLength': 1},
           'related_event_ids': {**_SOURCE_IDS,
               'description': '本事项已登记的原始证据事件ID。将新证据与它们对照，在relationship中归纳进展、差异和剩余条件。'}},
          ['task_no', 'channel', 'source_id', 'quote', 'relationship']),
    _tool('record_matter_summary', '汇总本事项已入账的多份原件，说明已发生什么、证据差异及剩余条件。相同原件已有相同结论时沿用。此记录只保存复盘，关单另走业务核验。',
          {'task_no': _TASK, 'summary': _text(4000), 'source_event_ids': {**_SOURCE_IDS, 'minItems': 2}},
          ['task_no', 'summary', 'source_event_ids']),
    _tool('verify_matter', '重读登记业务对象，核验全部原完成条件并保存证据。close=true时条件全部满足才原子关单；不需同事重复回复。缺条件或取数失败不会关单。',
          {'task_no': _TASK, 'close': {'type': 'boolean'}}, ['task_no']),
]
NAMES = {tool['name'] for tool in TOOLS}


def _occurred(row):
    for key in ('occurred_at', 'msg_time', 'sent_at', 'at', 'created_at'):
        value = row.get(key)
        if isinstance(value, str):
            try:
                return schema.timestamp(value)
            except schema.MatterError:
                continue
    return None


def source_record(args, ctx, current):
    """Retrieve exact stored sources; submitted quotes and sender names are never authoritative."""
    channel, source_id = args['channel'], args['source_id']
    if channel == 'erp':
        obj = next((o for o in (current['matter'].get('plan') or {}).get('objects', [])
                    if o['id'] == args.get('object_id') and o['kind'] in ('erp', 'record')), None)
        if not obj or source_id != obj['id']:
            raise schema.MatterError('ERP 来源必须是此事项已登记的业务对象编号')
        return verifier.read_object(obj, ctx['actor'])
    if channel in ('feishu', 'inquiry'):
        table, column = ('feishu_msg', 'message_id') if channel == 'feishu' else ('ai_inquiry', 'thread_no')
        if channel == 'feishu' and not source_id.startswith('om_'):
            raise schema.MatterError('需要真实飞书消息号')
        rows = store.select(table, {'select': '*', column: 'eq.' + source_id})
        if len(rows) != 1:
            raise schema.MatterError('没有找到唯一的原始来源')
        return rows[0]
    bound = ctx.get('matter_source')
    if channel == 'email' and (not bound or bound.get('source_id') != source_id):
        obj = next((o for o in (current['matter'].get('plan') or {}).get('objects', [])
                    if o['id'] == args.get('object_id') and o['kind'] == 'record'
                    and o['locator'].get('table') == 'mail_work_source'
                    and o['locator'].get('value') == source_id), None)
        if obj:
            return verifier.read_object(obj, ctx['actor'])
    if not bound or bound.get('channel') != channel or bound.get('source_id') != source_id:
        raise schema.MatterError('邮件/企微来源必须由真实入口绑定，不能由模型填写任意发件人或消息原文')
    return bound['record']


def _original_ids(task_no, values):
    ids = [schema.uuid(value) for value in values]
    originals = store.select('coo_matter_event', {'select': 'id', 'task_no': 'eq.' + schema.task_no(task_no),
        'kind': 'in.(message_received,source_linked,trusted_observation)', 'id': 'in.(' + ','.join(ids) + ')'})
    if sorted(item['id'] for item in originals) != sorted(ids):
        raise schema.MatterError('请从当前事项 get_matter_context.originals_on_page 选择原件事件号；新原件可先单独关联，省略可选的related_event_ids。')
    return ids


def record_summary(args, actor, key):
    ids = sorted(_original_ids(args['task_no'], args['source_event_ids']))
    payload = {'summary': args['summary'], 'source_event_ids': ids}
    author = service.actor_record(actor)
    event = {'schema_version': 1, 'kind': 'historical_review', 'occurred_at': None, 'payload': payload,
             'source': {'channel': 'system', 'source_id': service.operation_id('matter-summary', args['task_no'], author, payload)}}
    return repository.append_event(args['task_no'], event, author, service.operation_id('summary', key))


_ZERO_WIDTH_RE = re.compile(r'[\u200b\u200c\u200d\ufeff]')
_WHITESPACE_RE = re.compile(r'\s+')


def _norm_ws(text):
    return _WHITESPACE_RE.sub(' ', _ZERO_WIDTH_RE.sub('', text)).strip()


def _strip_ws(text):
    return _WHITESPACE_RE.sub('', _ZERO_WIDTH_RE.sub('', text))


def link(args, ctx, key):
    current = service.context(args['task_no'], ctx['actor'])
    row = source_record(args, ctx, current)
    serialized = json.dumps(row, ensure_ascii=False)
    # Mail readers display MIME CRLF, NBSP, full-width spaces, or soft wraps differently from raw MIME,
    # and Chinese multi-line or table quotes join lines without ASCII spaces.
    # Keep exact verbatim non-whitespace character order while tolerating whitespace/zero-width normalization.
    body = row.get('quote') if args['channel'] == 'email' else None
    mail_match = isinstance(body, str) and args['quote'].replace('\r\n', '\n') in body.replace('\r\n', '\n')
    nq = _norm_ws(args['quote'])
    norm_match = len(nq) >= 4 and any(isinstance(v, str) and nq in _norm_ws(v) for v in row.values())
    sq = _strip_ws(args['quote'])
    strip_match = len(sq) >= 6 and any(isinstance(v, str) and sq in _strip_ws(v) for v in row.values())
    if (not mail_match and not norm_match and not strip_match
            and args['quote'] not in serialized and not any(isinstance(v, str) and args['quote'] in v for v in row.values())):
        raise schema.MatterError('引用不在原始来源中，请保留原话，解释放在relationship')
    source = {'channel': args['channel'], 'source_id': args['source_id']}
    for src_key, dst_key in (('chat_id', 'chat_id'), ('sender_id', 'actor_id'), ('open_id', 'actor_id')):
        if row.get(src_key):
            source[dst_key] = row[src_key]
    event = {'schema_version': 1, 'kind': 'source_linked', 'occurred_at': _occurred(row), 'source': source,
             'payload': {'quote': args['quote'], 'relationship': args['relationship'], 'record': row}}
    if args.get('related_event_ids'):
        event['payload']['related_event_ids'] = _original_ids(args['task_no'], args['related_event_ids'])
    saved = repository.append_event(args['task_no'], event, service.actor_record(ctx['actor']),
                                    service.operation_id('source', key))
    checked = service.verify(args['task_no'], ctx['actor'], key + ':source-verify', close=True)
    return {'success': True, 'event': saved['event'], 'verification': checked}


def execute(name, args, ctx):
    actor = ctx['actor']
    service.authorize(actor)
    key = ctx.get('operation_id')
    if name == 'get_matter_context':
        result = service.context(args['task_no'], actor, event_offset=args.get('event_offset', 0))
        return result if args.get('full') is True else service.compact_context(result)
    if name == 'list_people_matters':
        return service.list_view(actor, args.get('q', ''), args.get('person', ''))
    if not key:
        raise schema.MatterError('事项写入必须有执行器生成的稳定操作编号')
    if name == 'save_matter_plan':
        return service.save_plan(args['task_no'], args['plan'], args['expected_revision'],
                                  args['expected_task_fingerprint'], actor, key)
    if name == 'link_matter_source':
        return link(args, ctx, key)
    if name == 'record_matter_summary':
        return record_summary(args, actor, key)
    if name == 'verify_matter':
        return service.verify(args['task_no'], actor, key, args.get('close', True))
    raise schema.MatterError('未知事项工具')
