"""Submit source-linked subitem applications through ERP and verify their pending approval receipt."""
import re
import unicodedata
import requests

import erp


IDENTITY_FIELDS = ('name', 'category', 'maker', 'maker_part_no', 'specification', 'apply_type',
                   'industry_name', 'ul_cert_no', 'other_cert_no')
LOOKUP_FIELDS = ('product_code',) + IDENTITY_FIELDS
_TEXT = {'type': 'string', 'minLength': 1}
_PROPERTIES = {
    'product_code': {**_TEXT, 'maxLength': 100, 'description': '已在ERP核实的产品料号'},
    'product_id': {**_TEXT, 'maxLength': 100,
                   'description': 'options返回的真实产品记录ID；同一产品料号有多个有效候选时必须核对名称与来源后明确选择，不能猜测'},
    'name': {**_TEXT, 'maxLength': 300, 'description': '申请子件名称，不能将规格号或图纸列标误作型号'},
    'category': {**_TEXT, 'maxLength': 100, 'description': '使用get_subitem_application_options返回的分类'},
    'maker': {'type': 'string', 'maxLength': 300, 'description': '装配体制造商；未确定就省略，不能把单个组成件厂商当作整件制造商'},
    'maker_part_no': {'type': 'string', 'maxLength': 300, 'description': '已核实的厂牌料号，不从图纸列标猜测'},
    'specification': {**_TEXT, 'maxLength': 6000,
                      'description': '依据原规格书的版本、材料及尺寸；不同测量基准并列保存，不擅自换算、合并或填写待定阈值'},
    'apply_type': {'enum': ['研发', '量产'], 'description': '仅选择承认申请流程，不是批准或直接建档'},
    'industry_name': {'type': 'string', 'maxLength': 300},
    'ul_cert_no': {'type': 'string', 'maxLength': 300},
    'other_cert_no': {'type': 'string', 'maxLength': 300},
}
_REQUIRED = ['product_code', 'name', 'category', 'specification', 'apply_type']
_LOOKUP_SCHEMA = {'type': 'object', 'additionalProperties': False,
                  'properties': _PROPERTIES, 'required': _REQUIRED}
_SOURCE_FILES = {'type': 'array', 'maxItems': 8, 'uniqueItems': True, 'items': {
    'type': 'object', 'additionalProperties': False, 'required': ['source_message_id', 'file_name', 'doc_type'],
    'properties': {'source_message_id': {'type': 'string', 'pattern': '^om_[A-Za-z0-9_-]+$'},
                   'file_name': {**_TEXT, 'maxLength': 500, 'description': 'list_group_files返回的完整原文件名'},
                   'doc_type': {**_TEXT, 'maxLength': 100, 'description': '真实文件类型，如图纸或DataSheet'}}}}


class SubitemProblem(ValueError):
    """Keep ERP's duplicate-review evidence visible without turning a rejection into a confirmed write."""
    def __init__(self, value):
        message = str(value.get('error') or '回执不完整')
        super().__init__(message if message.startswith('ERP子件申请：') else 'ERP子件申请：' + message)
        self.details = {key: value[key] for key in ('success', 'error', 'effect_state', 'candidates',
            'request_key', 'application_id', 'requires_duplicate_review', 'categories', 'fields',
            'needs_attachment', 'missing_attachments', 'product_code', 'product_candidates',
            'requires_product_selection') if key in value}


def _call(function, *args):
    try:
        value = function(*args)
    except requests.HTTPError as error:
        try:
            body = error.response.json()
        except (ValueError, AttributeError):
            raise error
        if isinstance(body, dict) and body.get('success') is False:
            raise SubitemProblem(body) from error
        raise
    if value.get('success') is False:
        raise SubitemProblem(value)
    return value

TOOLS = [
    {'name': 'get_subitem_application_options',
     'description': '创建子件承认申请前查ERP产品、允许分类、已有正式子件与申请候选；核对同名、厂牌料号和版本尺寸，不把旧版子件自动当成本次新版本。只读，不建档。',
     'input_schema': {'type': 'object', 'properties': {
         'product_code': _PROPERTIES['product_code'], 'product_id': _PROPERTIES['product_id'],
         'query': {'type': 'string', 'maxLength': 300}}}},
    {'name': 'get_subitem_application',
     'description': '按申请ID、request_key或原提交完整lookup读取真实申请及依据回执。写入结果不明时用相同lookup核对，不能重建。待审不等于批准，正式ZB仅以ERP已批准后的真实zb_code为准。',
     'input_schema': {'type': 'object', 'properties': {
         'application_id': {**_TEXT, 'maxLength': 100},
         'request_key': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}, 'lookup': _LOOKUP_SCHEMA,
         'source_files': _SOURCE_FILES},
         'oneOf': [{'required': ['application_id']}, {'required': ['request_key']}, {'required': ['lookup']}]}},
    {'name': 'submit_subitem_application',
     'description': '按用户明确交办创建并提交子件承认申请，沿用ERP待审流程，不代品质批准、不直接改BOM或生成正式ZB。先查候选并读原规格附件，准确保存型号、版本、尺寸基准和待定项。重复同一规格复用原申请；不同规格但有近似候选时必须逐条确认候选ID并说明真实差异。提交后读回verified回执才称已提交，未知结果仅查询不盲目重复。',
     'input_schema': {'type': 'object', 'properties': {**_PROPERTIES,
         'note': {'type': 'string', 'maxLength': 6000, 'description': '用户给出的用途、承认计划及原文件依据，不将计划写成批准或完成'},
         'source_message_id': {'type': 'string', 'pattern': '^om_[A-Za-z0-9_-]+$',
                               'description': '飞书入口使用当前绑定或上下文明确引用的真实原消息编号'},
         'source_quote': {**_TEXT, 'maxLength': 12000, 'description': '原消息连续原文，ERP入口须引用本次用户原话'},
         'task_no': {'type': 'string', 'pattern': '^T-\\d{8}-\\d+$'},
         'acknowledge_candidate_ids': {'type': 'array', 'items': _TEXT, 'uniqueItems': True,
                                       'description': '只使用options/ERP冲突返回的真实候选ID，不能猜测或忽略候选'},
         'difference_note': {'type': 'string', 'maxLength': 6000,
                             'description': '新旧版本或尺寸基准的已核实区别，不编造制造商或测试规格'},
         'source_files': {**_SOURCE_FILES, 'description': '同时附原图纸或规格书，只填真实消息、完整文件名和类型，不传URL、file_key或chat_id'}},
         'required': _REQUIRED + ['source_quote']}}
]


def lookup_of(args):
    """Keep the complete material identity; ERP alone calculates its stable request key."""
    result = {key: str(args.get(key) or '').strip() for key in LOOKUP_FIELDS}
    if args.get('product_id'):
        result['product_id'] = str(args['product_id']).strip()
    return result


def _normalized(value):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', str(value or ''))).strip().casefold()


def options(args):
    """Query fixed ERP discovery routes before deciding whether a material is new."""
    result = _call(erp.subitem_application_options, args)
    if result.get('success') is not True:
        raise ValueError('ERP子件候选查询失败：' + str(result.get('error') or '回执不完整'))
    return result


def _verified(result, lookup=None):
    if result.get('success') is not True or result.get('verified') is not True:
        raise ValueError('ERP子件申请回读未核实：' + str(result.get('error') or '回执不完整'))
    if result.get('found') is False and result.get('state') == 'absent':
        return {**result, **({'lookup': lookup} if lookup else {})}
    application = result.get('application') or {}
    identity = result.get('identity') or {}
    if (result.get('found') is not True or result.get('state') != 'confirmed'
            or not application.get('id') or not application.get('status') or not result.get('request_key')):
        raise ValueError('ERP未返回已保存的真实子件申请，不能声称已提交或已取得ZB')
    if lookup:
        for key in IDENTITY_FIELDS:
            if _normalized(identity.get(key)) != _normalized(lookup.get(key)):
                raise ValueError('ERP读回申请的规格身份与本次不一致，保留结果待核实，不能重复创建')
        if result.get('requested_product_code') != lookup['product_code']:
            raise ValueError('ERP读回申请的请求产品与本次不一致')
        if lookup.get('product_id') and result.get('requested_product_id') != lookup['product_id']:
            raise ValueError('ERP读回申请的请求产品记录与本次不一致')
    active = result.get('submitted') is True and application.get('status') in ('待审', '已批准')
    return {**result, **({'lookup': lookup} if lookup else {}), 'can_report_submitted': active,
            'approval_note': ('当前申请已进入待审或已批准流程；提交不等于品质批准，正式ZB以ERP实际zb_code为准。' if active else
                              '已核实原申请存在，但当前不是有效待审或已批准状态，不能声称本次已提交；不自动重开驳回或删除记录。')}


def read(args):
    """A complete lookup can verify a timed-out submission without a second mutation."""
    lookup = lookup_of(args['lookup']) if args.get('lookup') else None
    params = lookup or {key: args[key] for key in ('application_id', 'request_key') if args.get(key)}
    result = _verified(_call(erp.subitem_application_receipt, params), lookup)
    requested = args.get('source_files') or []
    if result.get('found') and requested:
        missing = _missing_files(result, requested)
        result.update(attachments_complete=not missing, missing_attachments=missing)
    return result


def _missing_files(result, requested):
    files = (result.get('application') or {}).get('files') or []
    return [file for file in requested if result.get('attachments_verified') is not True or not any(
        row.get('kind') == 'soai_subitem_attachment' and row.get('title') == file['file_name']
        and row.get('source_message_id') == file['source_message_id'] and row.get('doc_type') == file['doc_type']
        and row.get('file_url') and row.get('sha256') for row in files)]


def _attachments(requested, rows):
    attachments = []
    for item in requested:
        matches = [(row, file) for row in rows for file in row.get('files') or []
                   if row.get('message_id') == item['source_message_id'] and file.get('file_name') == item['file_name']
                   and file.get('file_key') and file.get('kind', 'file') == 'file' and row.get('chat_id')]
        unique = {(row['chat_id'], file['file_key']): (row, file) for row, file in matches}
        if len(unique) != 1:
            raise ValueError('原附件未在当前授权范围唯一匹配真实消息、完整文件名和资源键，未提交')
        row, file = next(iter(unique.values()))
        attachments.append({**item, 'chat_id': row['chat_id'], 'file_key': file['file_key']})
    return attachments


def _source(args, ctx):
    quote = args['source_quote'].strip()
    if ctx['actor'].surface == 'feishu':
        message_id = args.get('source_message_id') or ctx.get('source_message_id')
        if not message_id or not ctx.get('chat_id'):
            raise ValueError('提交子件申请需要当前飞书原消息和会话，不能编造来源')
        import quality_tools
        row = quality_tools.source_message(message_id, {ctx['chat_id']})
        if quote not in (row.get('text') or ''):
            raise ValueError('子件申请来源必须引用原消息连续原文')
        source = {'message_id': message_id, 'chat_id': ctx['chat_id'], 'quote': quote}
    else:
        session = ctx.get('source_session_id')
        original = ctx.get('source_message') or ''
        if not session or not original or quote not in original:
            raise ValueError('提交子件申请需要入口绑定的真实会话及本次用户原话')
        source = {'session_id': session, 'quote': quote}
    if args.get('task_no'):
        source['task_no'] = args['task_no']
    return source


def submit(args, ctx, rows=None):
    """Create at most one pending application and confirm it by a separate authoritative read."""
    lookup = lookup_of(args)
    source = _source(args, ctx)
    requested = args.get('source_files') or []
    attachments = _attachments(requested, rows or [])
    read_args = {'lookup': lookup, **({'source_files': requested} if requested else {})}
    prior = read(read_args)
    if prior.get('found'):
        if requested and not prior.get('attachments_complete'):
            raise SubitemProblem({'success': False, 'error': '原申请已存在，但缺少本次指定原附件；不能重建或声称资料已齐',
                'effect_state': 'not_started', 'needs_attachment': True,
                'missing_attachments': prior.get('missing_attachments'),
                'application_id': prior['application']['id'], 'request_key': prior['request_key']})
        return {**prior, 'reused': True}
    payload = {**lookup, 'source': source}
    if attachments:
        payload['attachments'] = attachments
    for key in ('note', 'acknowledge_candidate_ids', 'difference_note'):
        if key in args:
            payload[key] = args[key]
    try:
        result = _call(erp.subitem_application_submit, payload)
    except Exception as error:
        if isinstance(error, SubitemProblem) and error.details.get('effect_state') == 'not_started':
            raise
        current = read(read_args)
        if current.get('found') and (not requested or current.get('attachments_complete')):
            return {**current, 'reused': True}
        raise
    if result.get('success') is not True:
        raise ValueError('ERP子件申请未提交：' + str(result.get('error') or '回执不完整'))
    current = read(read_args)
    if (not current.get('found') or current.get('request_key') != result.get('request_key')
            or (requested and not current.get('attachments_complete'))):
        raise ValueError('ERP子件申请提交回执与读回不一致，尚未核实，不能重复创建')
    return {**current, 'reused': bool(result.get('reused'))}
