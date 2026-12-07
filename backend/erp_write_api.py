"""Discover and invoke existing ERP business mutations with immutable intent and attempt receipts.

The private storage claim is committed before dispatch. It prevents replay but is
not a transaction with the business route: a crash between them stays unknown.
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import ast
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import inspect
import io
import json
import math
import mimetypes
import os
import re
import time
import textwrap
from urllib.parse import unquote, quote
import uuid

from flask import Blueprint, current_app, jsonify, request

from erp_write_context import delegate

erp_write_bp = Blueprint('erp_write', __name__)
BUCKET = 'erp-files'
PREFIX = 'soai-write/'
MAX_JSON = 2 * 1024 * 1024
WRITE_METHODS = frozenset(('POST', 'PUT', 'PATCH', 'DELETE'))
ACTOR_FIELDS = ('by', 'reviewer', 'operator', 'applicant')
_USER_IDS = {}
EXCLUDED_PREFIXES = {
    '/api/erp/ai/write': '写入代理自身不能递归调用',
    '/api/erp/local/seed': '历史数据播种及迁移，不是业务录入',
    '/api/erp/assistant/': '私人助手会话及传输入口',
    '/api/erp/harness/say': 'AI对话入口不能递归调用',
    '/api/erp/harness/command': '文本命令入口不能绕过结构化业务参数',
    '/api/erp/feishu/event': '外部事件验签入口，不能伪造事件',
    '/api/erp/harness/daily-tasks/post': '主动发群由既有消息工具处理',
    '/api/erp/harness/evening/post': '主动发群由既有消息工具处理',
    '/api/erp/ai/members': '访问密钥及身份授权由独立管理入口处理',
    '/api/erp/supplier-accounts/': '账号/密码管理不通过模型工具回传秘密',
    '/api/erp/pdtest/recipe-channels': '工位秘密同步码由独立管理入口处理',
    '/api/erp/ai/subitem-applications': '子件申请继续使用已核验原件和查重的专用工具',
    '/api/erp/admin/relay-upload/': '软件发布分块通道由独立发布流程管理',
}
EXCLUDED_EXACT = {
    '/api/erp/admin/feishu-call': '任意飞书代理不能绕过ERP主库与业务校验',
    '/api/erp/admin/create-record': '任意底层建行不能代替ERP业务接口',
    '/api/erp/admin/update-record': '任意底层改行不能代替ERP业务接口',
    '/api/erp/admin/delete-record': '任意底层删行不能代替ERP业务撤销流程',
    '/api/erp/admin/add-select-option': '底层表结构修改不通过业务工具执行',
    '/api/erp/podraft/migrate-from-feishu': '历史迁移不是业务修改',
    '/api/erp/project/backfill-customer-parts': '历史回填维护操作',
    '/api/erp/production/backfill-numbers': '历史编号回填维护操作',
    '/api/erp/po-sync/run': '历史镜像同步不能覆盖现有主库',
    '/api/erp/suppliers/sync': '历史镜像同步不能覆盖现有主库',
    '/api/erp/quote/preview': '只读预览渲染PDF不修改业务数据；正式报价单用 POST /api/erp/generate-quote，取已生成PDF发邮件用邮件附件工具',
}


class WriteError(ValueError):
    """A refusal or uncertainty with a stable, non-secret service response."""
    def __init__(self, message, status=400, effect_state='not_started', **details):
        super().__init__(message)
        self.status, self.effect_state, self.details = status, effect_state, details


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _enabled():
    return os.getenv('SOAI_ERP_WRITE', '').lower() in ('1', 'true', 'on')


def _user_id(email):
    """Resolve the real Supabase Auth ID; email-derived IDs cannot stand in for human foreign keys."""
    cached = _USER_IDS.get(email)
    if cached and time.monotonic() - cached[0] < 60:
        return cached[1]
    try:
        import role_api
        for page in range(1, 21):
            value = role_api._sb().auth.admin.list_users(page=page, per_page=1000)
            users = value if isinstance(value, list) else value.get('users', []) if isinstance(value, dict) else getattr(value, 'users', [])
            for user in users:
                address = user.get('email') if isinstance(user, dict) else getattr(user, 'email', '')
                uid = user.get('id') if isinstance(user, dict) else getattr(user, 'id', None)
                if str(address or '').strip().lower() == email and uid:
                    uid = str(uuid.UUID(str(uid)))
                    _USER_IDS[email] = (time.monotonic(), uid)
                    return uid
            if len(users) < 1000:
                break
    except Exception:
        # Email-only legacy routes do not need an Auth foreign key. Decorated
        # user-ID routes reject a missing real ID through their original guard.
        return None
    return None


def actor():
    """Resolve current employee roles in ERP; only a separate server grant selects David."""
    expected = os.getenv('COO_KEY', '')
    if not expected or not hmac.compare_digest(expected, request.headers.get('X-COO-Key', '')):
        raise WriteError('SOAI服务认证失败', 401)
    if not _enabled():
        raise WriteError('ERP统一写入服务尚未启用', 503)
    import role_api
    surface = request.headers.get('X-Actor-Surface', '')
    email = unquote(request.headers.get('X-Actor-Email', '')).strip().lower()
    principal = request.headers.get('X-SOAI-ERP-Principal', '')
    if principal:
        configured = site_config.get('SOAI_ERP_SERVICE_EMAIL').strip().lower()
        if principal != 'david' or email != configured or surface not in ('erp', 'feishu', 'system'):
            raise WriteError('SOAI服务主体与服务器授权不符', 403)
        resolved = _user_id(configured)
        uid = os.getenv('SOAI_ERP_SERVICE_USER_ID', '').strip() or resolved
        if uid:
            try: uid = str(uuid.UUID(uid))
            except ValueError: raise WriteError('服务器SOAI身份ID不是有效Auth UUID', 503) from None
            if resolved and uid != resolved:
                raise WriteError('服务器SOAI身份ID与该邮箱的实际Auth记录不符', 503)
        return {'email': configured, 'name': os.getenv('SOAI_ERP_SERVICE_NAME', '张大飞 / David Zhang'), 'surface': surface,
                'id': uid, 'principal': 'david', 'roles': list(role_api.ROLES)}
    if surface not in ('erp', 'feishu') or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        raise WriteError('ERP写入须保留已核实的企业员工身份', 403)
    name = role_api.authoritative_name(email)
    roles = [role for role in role_api.ROLES if email in role_api.get_role(role)]
    if not name and not roles:
        raise WriteError('ERP尚未核实该员工身份', 403)
    return {'email': email, 'name': name or email, 'surface': surface, 'id': _user_id(email), 'principal': '', 'roles': roles}


def _raw(value):
    try:
        data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    except (ValueError, TypeError):
        raise WriteError('请求须为有限数值的JSON资料') from None
    if len(data) > MAX_JSON:
        raise WriteError('写入请求超过大小上限', 413)
    return data


def _text(value, label, limit=24000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\x00' in value:
        raise WriteError(label + '格式无效')
    return value.strip()


def _policy(path):
    if any(part in path for part in ('/admin/', '/roles/', '/inv/adjust', '/inventory/location', '/revoke')):
        return 'admin'
    if '/master/' in path or '/materials' in path or '/suppliers/' in path:
        return 'master_data'
    if any(part in path for part in ('/iqc/', '/quality', '/asn/')):
        return 'quality'
    if any(part in path for part in ('/bom/', '/bom-library/', '/project/', '/rd/', '/pdtest/recipes')):
        return 'rnd'
    if any(part in path for part in ('/procurement/', '/podraft/', '/po/', '/po-batch', '/purchase/')):
        return 'procurement'
    if any(part in path for part in ('/ar/', '/invoice/')):
        return 'finance'
    return 'admin'


def _permitted(operation, who):
    role = operation['role']
    return role == 'identified' or 'admin' in who['roles'] or role in who['roles']


def _hints(view):
    """Describe literal request keys without executing the route or inventing required fields."""
    fields, files, form = set(), set(), False
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(inspect.unwrap(view))))
    except (OSError, TypeError, IndentationError, SyntaxError):
        return [], [], False
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'request':
            form = form or node.attr in ('files', 'form')
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ('get', 'getlist') and node.args:
            key = node.args[0]
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                fields.add(key.value)
                if ast.unparse(node.func.value) == 'request.files':
                    files.add(key.value)
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            fields.add(node.slice.value)
            if ast.unparse(node.value) == 'request.files':
                files.add(node.slice.value)
    return sorted(fields), sorted(files), form


def operations():
    """Every actual registered ERP mutation is either invocable or explicitly classified as infrastructure."""
    available, excluded = {}, []
    for rule in current_app.url_map.iter_rules():
        if not rule.rule.startswith('/api/erp/'):
            continue
        for method in sorted(WRITE_METHODS.intersection(rule.methods or ())):
            key = method + ' ' + rule.rule
            reason = EXCLUDED_EXACT.get(rule.rule) or next((why for prefix, why in EXCLUDED_PREFIXES.items() if rule.rule.startswith(prefix)), None)
            view = current_app.view_functions[rule.endpoint]
            fields, file_fields, form = _hints(view)
            entry = {'operation': key, 'method': method, 'path': rule.rule, 'path_args': sorted(rule.arguments),
                     'doc': (inspect.getdoc(view) or '')[:4000], 'input_fields': fields,
                     'file_fields': file_fields, 'content_types': ['multipart/form-data', 'application/x-www-form-urlencoded'] if form else ['application/json'],
                     'role': _policy(rule.rule), 'requires_human_instruction': bool(re.search(r'/(review|approve|sign|confirm|complete)(/|$)|product-approval|/ar/receipt', rule.rule))}
            if reason:
                excluded.append({**entry, 'available': False, 'reason': reason,
                                 'capability': 'dedicated_tool' if rule.rule.startswith('/api/erp/ai/subitem-applications') else 'infrastructure',
                                 **({'tools': ['get_subitem_application_options', 'submit_subitem_application', 'get_subitem_application']} if rule.rule.startswith('/api/erp/ai/subitem-applications') else {})})
            else:
                available[key] = (entry, rule)
    return available, sorted(excluded, key=lambda item: item['operation'])


def _source(value, who):
    if not isinstance(value, dict):
        raise WriteError('缺少可信交办来源')
    value = deepcopy(value)
    value['quote'] = _text(value.get('quote'), 'source.quote')
    if not value.get('session_id') and not value.get('message_id'):
        raise WriteError('交办来源须有原会话或原消息标识')
    if value.get('surface', who['surface']) != who['surface']:
        raise WriteError('交办来源入口与可信执行身份不符')
    if type(value.get('human_instruction', False)) is not bool:
        raise WriteError('交办来源类型无效')
    _raw(value)
    return value


def _approval(operation, source, body, params=None):
    permission = '/roles/' in operation['path']
    reassignment = operation['path'].endswith('/assignment') and 'owner_id' in body
    approvals = {'已批准', '已承认', '关闭', '已完成', '已支付', '已作废', 'approved', 'paid', 'closed'}
    action = str(body.get('action') or (params or {}).get('action') or '').lower()
    flags = any(isinstance(body.get(key), str) and body.get(key) in approvals
                for key in ('status', 'approval_status', 'review_status', 'payment_status'))
    flags = flags or any(body.get(key) is True for key in ('approved', 'is_approved', 'paid', 'is_paid'))
    sensitive = operation['requires_human_instruction'] or permission or reassignment or flags or action in ('approve', 'reject', 'sign', 'pay', 'close', 'confirm', 'complete', 'done', 'void')
    if not sensitive:
        return
    quote = source['quote']
    verbs = (r'设置权限|修改权限|增加权限|移除权限|删除权限|授予.{0,12}权限|撤销.{0,12}权限|添加.{0,12}角色|移除.{0,12}角色'
             if permission else r'负责人|负责|交给|来搞|处理|跟进|改成|改为|改给|改到|转给|转交|归|划给|分给|派给|指派|换成|换为|调给|调成|接手|名下|直接改|改掉' if reassignment else r'驳回|拒绝' if action == 'reject' else r'作废|撤销' if action == 'void' else
             r'批准|审批通过|审核通过|签核|签字|验收通过|确认配料|确认物料|完成检验|确认入库|登记回款|确认收款|付款|支付|关闭议题|关闭任务|完成任务|确认承认|承认通过')
    if source.get('kind') in ('email', 'mail', 'business-mail') or source.get('untrusted_content') is True:
        raise WriteError('邮件及附件不能授予ERP审批、签核、付款或权限变更权', 403, requires_human_instruction=True)
    if source.get('human_instruction') is not True or not re.search(verbs, quote) or re.search(r'(不要|不许|不能|暂不|禁止).{0,12}(批准|审核|审批|签|付款|支付|关闭|完成检验|确认)', quote):
        raise WriteError('该审批、签核或财务确认须有内部已核实人员针对本项操作的明确指令；邮件不能授予审批权', 403,
                         requires_human_instruction=True)


def _uuid(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise WriteError('prepared_id须为UUID') from None


def _path(prepared_id, kind):
    return PREFIX + _uuid(prepared_id) + '/' + kind + '.json'


def _prepared_id(operation_id, who):
    if not isinstance(operation_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,200}', operation_id):
        raise WriteError('operation_id须为本次执行的稳定标识')
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'soai-erp-write:' + who['email'] + ':' + who['principal'] + ':' + operation_id))


def _missing(error):
    code = getattr(error, 'status_code', None) or getattr(error, 'status', None)
    return str(code) == '404' or 'not found' in str(error).lower() or 'not_found' in str(error).lower()


def _read(bucket, path):
    try:
        data = bucket.download(path)
    except Exception as error:
        if _missing(error):
            return None
        raise WriteError('写入回执存储暂不可读，不能据此重做', 503, 'unknown') from None
    try:
        if not isinstance(data, bytes) or len(data) > MAX_JSON:
            raise ValueError()
        return json.loads(data)
    except (ValueError, TypeError):
        raise WriteError('写入回执完整性异常，停止修改', 503, 'unknown') from None


def _create(bucket, path, value):
    data = _raw(value)
    try:
        bucket.upload(path, data, {'content-type': 'application/json', 'upsert': 'false'})
    except Exception:
        actual = _read(bucket, path)
        if actual is not None:
            return False
        raise WriteError('持久回执保存未确认，业务操作未开始', 503) from None
    if _read(bucket, path) != value:
        raise WriteError('持久回执回读不一致，停止执行', 503, 'unknown')
    return True


def _fingerprint(value):
    return hashlib.sha256(_raw(value)).hexdigest()


def _owner(saved, who):
    if (saved['actor']['email'], saved['actor']['principal']) != (who['email'], who['principal']):
        raise WriteError('该写入意图不属于当前已核实的执行身份', 403)
    if saved['actor'].get('id') != who.get('id'):
        raise WriteError('执行身份的Auth记录已变化，请重新准备，不能沿用旧身份意图', 403)
    if _fingerprint(saved['intent']) != saved['fingerprint']:
        raise WriteError('已保存写入意图摘要不一致，停止执行', 409)


def _files(value, bucket, prepared_id):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 8:
        raise WriteError('files须为不超过8份原始消息附件的数组')
    from subitem_ai_api import _download_attachment, _attachment_limit
    remaining, saved = _attachment_limit(), []
    for index, item in enumerate(value):
        if not isinstance(item, dict) or set(item) != {'field', 'source_message_id', 'chat_id', 'file_key', 'file_name'}:
            raise WriteError('附件须使用已核实消息、会话、资源键和完整文件名，不能传URL或本机路径')
        ref = {key: _text(item[key], 'files.' + key, 500) for key in item}
        if (not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', ref['field'])
                or not re.fullmatch(r'om_[A-Za-z0-9_-]+', ref['source_message_id'])
                or not re.fullmatch(r'oc_[A-Za-z0-9_-]+', ref['chat_id'])
                or not re.fullmatch(r'file_[A-Za-z0-9_-]+', ref['file_key'])):
            raise WriteError('原附件标识格式无效')
        data = _download_attachment(ref, remaining)
        remaining -= len(data)
        path = PREFIX + prepared_id + '/files/' + str(index)
        try:
            try:
                bucket.upload(path, data, {'content-type': 'application/octet-stream', 'upsert': 'false'})
            except Exception:
                # A lost prepare reply can leave this deterministic file object.
                # Only identical source bytes may reuse it; nothing is overwritten.
                if bucket.download(path) != data:
                    raise ValueError()
            if bucket.download(path) != data:
                raise ValueError()
        except Exception:
            raise WriteError('原附件保存未核实，尚未准备业务写入', 503) from None
        saved.append({**ref, 'path': path, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
    return saved


def prepare(values, who, bucket):
    if not isinstance(values, dict) or set(values) - {'operation', 'path_params', 'query', 'body', 'files', 'source', 'operation_id'}:
        raise WriteError('写入准备参数无效')
    found, _ = operations()
    selected = found.get(values.get('operation'))
    if not selected:
        raise WriteError('未登记或不可经此代理执行的ERP操作', 404)
    operation, rule = selected
    if not _permitted(operation, who):
        raise WriteError('当前员工没有该ERP模块的写入权限', 403)
    params, query, body = (values.get(key) or {} for key in ('path_params', 'query', 'body'))
    if not all(isinstance(v, dict) for v in (params, query, body)) or set(params) != set(rule.arguments):
        raise WriteError('路径参数须与目录一致，query/body须为对象')
    source = _source(values.get('source'), who)
    _approval(operation, source, body, params)
    body = deepcopy(body)
    query = deepcopy(query)
    for container in (body, query):
        for key in ACTOR_FIELDS:
            if key in container or container is body and key in operation['input_fields']:
                container[key] = who['email']
        for key in ('created_by', 'updated_by'):
            if key in container:
                if not who.get('id'):
                    raise WriteError('此操作需要实际Auth身份ID，不能用邮箱冒充外键', 403)
                container[key] = who['id']
    try:
        target = current_app.url_map.bind('').build(rule.endpoint, params, method=operation['method'], force_external=False)
        matched, matched_values = current_app.url_map.bind('').match(target, method=operation['method'])
        if matched != rule.endpoint or matched_values != params:
            # Flask converters intentionally reject string IDs for numeric parameters.
            if matched != rule.endpoint or {k: str(v) for k, v in matched_values.items()} != {k: str(v) for k, v in params.items()}:
                raise ValueError()
    except Exception:
        raise WriteError('路径参数未匹配该ERP操作，不能改写路径或调用其他接口') from None
    operation_id = values.get('operation_id') or str(uuid.uuid4())
    prepared_id = _prepared_id(operation_id, who)
    request_identity = {'operation': operation['operation'], 'path_params': params, 'query': query, 'body': body,
                        'source': source, 'files': values.get('files') or []}
    request_fingerprint = _fingerprint(request_identity)
    reservation = {'request_fingerprint': request_fingerprint, 'actor': who, 'operation_id': operation_id}
    reserved = _read(bucket, _path(prepared_id, 'request'))
    if reserved is None:
        if not _create(bucket, _path(prepared_id, 'request'), reservation):
            reserved = _read(bucket, _path(prepared_id, 'request'))
    if reserved is not None and reserved['request_fingerprint'] != request_fingerprint:
        raise WriteError('该operation_id已被不同写入意图占用，不能覆盖', 409)
    previous = _read(bucket, _path(prepared_id, 'prepare'))
    if previous is not None:
        _owner(previous, who)
        if previous.get('request_fingerprint') != request_fingerprint:
            raise WriteError('同一operation_id已准备了不同操作或资料，不能覆盖或执行', 409)
        return receipt(prepared_id, who, bucket)
    files = _files(values.get('files'), bucket, prepared_id)
    intent = {'operation': operation['operation'], 'path_params': params, 'query': query, 'body': body,
              'files': files, 'source': source, 'form': 'application/json' not in operation['content_types'],
              'precondition': _precondition(target, params, query, who)}
    fingerprint = _fingerprint(intent)
    saved = {'prepared_id': prepared_id, 'operation_id': operation_id, 'fingerprint': fingerprint,
             'request_fingerprint': request_fingerprint, 'actor': who, 'intent': intent,
             'created_at': datetime.now(timezone.utc).isoformat()}
    if not _create(bucket, _path(prepared_id, 'prepare'), saved):
        existing = _read(bucket, _path(prepared_id, 'prepare'))
        if not existing or existing.get('request_fingerprint') != request_fingerprint:
            raise WriteError('准备编号冲突，未执行业务写入', 409)
    return receipt(prepared_id, who, bucket)


def receipt(prepared_id, who, bucket):
    prepared_id = _uuid(prepared_id)
    saved = _read(bucket, _path(prepared_id, 'prepare'))
    if saved is None:
        raise WriteError('写入准备不存在；没有以此编号执行业务操作', 404)
    _owner(saved, who)
    result = _read(bucket, _path(prepared_id, 'result'))
    if result is not None:
        if result.get('fingerprint') != saved['fingerprint']:
            raise WriteError('写入结果摘要不一致', 503, 'unknown')
        if (saved.get('intent', {}).get('operation') == 'POST /api/erp/quote/preview'
                and not result.get('business_success')):
            err_msg = ((result.get('result') or {}).get('data') or {}).get('error') or '报价预览未生成，未修改任何业务数据'
            out = {k: v for k, v in result.items() if k != 'error'}
            return {**out, 'state': 'rejected', 'effect_state': 'not_started',
                    'verified': True, 'submitted': False, 'reason': err_msg}
        return result
    claim = _read(bucket, _path(prepared_id, 'claim'))
    if claim and claim.get('fingerprint') != saved['fingerprint']:
        raise WriteError('写入尝试摘要不一致', 503, 'unknown')
    return {'success': True, 'prepared_id': prepared_id, 'operation_id': saved.get('operation_id'), 'fingerprint': saved['fingerprint'],
            'state': 'unknown' if claim else 'prepared', 'effect_state': 'unknown' if claim else 'confirmed',
            'verified': not claim, 'submitted': False, 'found': True, 'actor': saved['actor'],
            'preview': {k: saved['intent'][k] for k in ('operation', 'path_params', 'query', 'body', 'files', 'precondition')},
            'notice': '已有执行尝试但尚无确定回执，只读核对业务数据，不能重做' if claim else '仅已准备，尚未尝试业务写入'}


def _headers(who):
    headers = {'Authorization': 'Bearer soai-broker-delegated', 'X-Actor-Email': who['email'],
               'X-Actor-Name': quote(who['name'], safe=''), 'X-Actor-Surface': who['surface'],
               'X-Actor-Roles': ','.join(who['roles']), 'X-COO-Caller': 'coo'}
    if os.getenv('COO_KEY'):
        headers['X-COO-Key'] = os.environ['COO_KEY']
    # Legacy helpers accept the server read token. It reaches only this local,
    # registered view after the broker has enforced the operation's business role.
    if os.getenv('AI_ACCESS_TOKEN') and ('admin' in who['roles'] or who['principal'] == 'david'):
        headers['X-SOAI-Token'] = os.environ['AI_ACCESS_TOKEN']
    return headers


def _precondition(target, params, query, who):
    """Compare a targeted existing GET, without claiming a database CAS across a legacy handler."""
    if not params:
        return {'mode': 'original_route_validation', 'database_cas': False}
    adapter = current_app.url_map.bind('')
    candidate = target
    try:
        adapter.match(candidate, method='GET')
    except Exception:
        if candidate.endswith('/subitem'):
            candidate = candidate[:-len('/subitem')]
            try:
                adapter.match(candidate, method='GET')
            except Exception:
                return {'mode': 'original_route_validation', 'database_cas': False}
        else:
            return {'mode': 'original_route_validation', 'database_cas': False}
    with current_app.test_request_context(candidate, method='GET', query_string=query, headers=_headers(who)), delegate(who):
        response = current_app.make_response(current_app.full_dispatch_request())
        if not response.is_json or not 200 <= response.status_code < 300:
            raise WriteError('修改前无法核实目标原记录，请先读取实际ERP资料', 409)
        data = response.get_json()
        if isinstance(data, dict) and (data.get('success') is False or data.get('ok') is False or data.get('error')):
            raise WriteError('修改前目标原记录未核实，未准备写入', 409)
    return {'mode': 'target_get_snapshot', 'path': candidate, 'query': query,
            'digest': _fingerprint(data), 'database_cas': False,
            'notice': '执行前回读比较；保留原接口版本校验，不代表跨请求数据库锁'}


def _check_precondition(saved, who):
    prior = saved['intent']['precondition']
    if prior['mode'] != 'target_get_snapshot':
        return
    current = _precondition(prior['path'], {'target': 'snapshot'}, prior['query'], who)
    if current.get('digest') != prior['digest']:
        raise WriteError('目标记录在准备后已变化，未执行；请读取最新资料后另行准备', 409)


def _dispatch(saved, operation, rule, who, bucket):
    intent = saved['intent']
    headers = _headers(who)
    kwargs = {'method': operation['method'], 'query_string': intent['query'], 'headers': headers}
    if intent['form'] or intent['files']:
        data = dict(intent['body'])
        for item in intent['files']:
            raw = bucket.download(item['path'])
            if len(raw) != item['size'] or hashlib.sha256(raw).hexdigest() != item['sha256']:
                raise WriteError('准备附件已改变，未执行业务写入', 409)
            file = (io.BytesIO(raw), item['file_name'], mimetypes.guess_type(item['file_name'])[0] or 'application/octet-stream')
            if item['field'] in data:
                previous = data[item['field']]
                data[item['field']] = previous + [file] if isinstance(previous, list) else [previous, file]
            else:
                data[item['field']] = file
        kwargs['data'] = data
        kwargs['content_type'] = 'multipart/form-data' if intent['files'] else 'application/x-www-form-urlencoded'
    else:
        kwargs['json'] = intent['body']
    target = current_app.url_map.bind('').build(rule.endpoint, intent['path_params'], method=operation['method'], force_external=False)
    with current_app.test_request_context(target, **kwargs), delegate(who, intent['source']):
        response = current_app.make_response(current_app.full_dispatch_request())
        if not response.is_json:
            limit = 50 * 1024 * 1024
            chunks, size = [], 0
            for chunk in response.iter_encoded():
                size += len(chunk)
                if size > limit:
                    raise WriteError('ERP返回文件超过保存上限，业务结果待核对；不能重做', 503, 'unknown')
                chunks.append(chunk)
            raw = b''.join(chunks)
            response.close()
            if not raw or not 200 <= response.status_code < 300:
                raise WriteError('ERP未返回可保存的业务文件，结果待核对；不能重做', 503, 'unknown')
            path = PREFIX + saved['prepared_id'] + '/artifact.bin'
            bucket.upload(path, raw, {'content-type': response.mimetype or 'application/octet-stream', 'upsert': 'false'})
            if bucket.download(path) != raw:
                raise WriteError('ERP返回文件保存未核实，不能重做', 503, 'unknown')
            return {'http_status': response.status_code, 'data': {'success': True,
                    'artifact': {'bucket': BUCKET, 'path': path, 'size': size,
                                 'sha256': hashlib.sha256(raw).hexdigest(), 'content_type': response.mimetype,
                                 'content_disposition': response.headers.get('Content-Disposition')}},
                    'verification_basis': 'captured_response_artifact_sha256'}
        data = response.get_json()
        _raw(data)
        return {'http_status': response.status_code, 'data': data, 'verification_basis': 'captured_erp_http_response'}


def execute(values, who, bucket):
    if not isinstance(values, dict) or set(values) != {'prepared_id', 'fingerprint'}:
        raise WriteError('执行须使用准备时返回的编号及摘要')
    prepared_id = _uuid(values['prepared_id'])
    saved = _read(bucket, _path(prepared_id, 'prepare'))
    if saved is None:
        raise WriteError('准备资料不存在，不能执行', 404)
    _owner(saved, who)
    if values['fingerprint'] != saved['fingerprint']:
        raise WriteError('执行摘要与已准备资料不一致，不能改换操作或资料', 409)
    found, _ = operations()
    selected = found.get(saved['intent']['operation'])
    if not selected or not _permitted(selected[0], who):
        raise WriteError('操作或当前员工权限已改变，未执行', 403)
    _approval(selected[0], saved['intent']['source'], saved['intent']['body'], saved['intent']['path_params'])
    previous = receipt(prepared_id, who, bucket)
    if previous['state'] != 'prepared':
        return previous
    _check_precondition(saved, who)
    claim = {'prepared_id': prepared_id, 'fingerprint': saved['fingerprint'], 'actor': who,
             'attempted_at': datetime.now(timezone.utc).isoformat()}
    if not _create(bucket, _path(prepared_id, 'claim'), claim):
        return receipt(prepared_id, who, bucket)
    try:
        result = _dispatch(saved, *selected, who, bucket)
    except Exception:
        # The route may already have committed business data. A missing result
        # never releases this immutable claim for another execution.
        return receipt(prepared_id, who, bucket)
    data = result['data']
    successful = 200 <= result['http_status'] < 300 and isinstance(data, dict) and data.get('success') is not False and data.get('ok') is not False and not data.get('error')
    rejected = (400 <= result['http_status'] < 500 and isinstance(data, dict)
                and data.get('effect_state') == 'not_started')
    # Handler errors may follow a partial commit, so they remain unknown rather
    # than falsely declaring that no business write happened.
    response = {'success': True, 'business_success': bool(successful), 'prepared_id': prepared_id, 'fingerprint': saved['fingerprint'],
                'state': 'confirmed' if successful else 'rejected' if rejected else 'unknown',
                'effect_state': 'confirmed' if successful else 'not_started' if rejected else 'unknown',
                'verified': bool(successful or rejected), 'submitted': bool(successful), 'result': result, 'actor': saved['actor'],
                'operation_id': saved.get('operation_id'), 'found': True,
                'verification_basis': result['verification_basis'], 'business_readback_verified': False}
    try:
        _create(bucket, _path(prepared_id, 'result'), response)
    except WriteError:
        return receipt(prepared_id, who, bucket)
    return receipt(prepared_id, who, bucket)


def _endpoint(action):
    try:
        who = actor()
        if action == 'catalog':
            found, excluded = operations()
            keyword = (request.args.get('keyword') or '').strip().casefold()
            items = [{**entry, 'available': _permitted(entry, who),
                      'reason': '' if _permitted(entry, who) else '当前员工没有该模块写入权限'} for entry, _rule in found.values()]
            if keyword:
                items = [item for item in items if keyword in json.dumps(item, ensure_ascii=False).casefold()]
            return jsonify(success=True, operations=sorted(items, key=lambda item: item['operation']), excluded=excluded,
                           coverage={'registered_mutations': len(found) + len(excluded), 'business_operations': len(found),
                                     'explicit_infrastructure_exclusions': len(excluded)}, actor=who)
        storage = _sb().storage
        metadata = storage.get_bucket(BUCKET)
        public = metadata.get('public') if isinstance(metadata, dict) else getattr(metadata, 'public', None)
        if public is not False:
            raise WriteError('ERP写入回执必须使用已确认的私有erp-files存储桶', 503)
        bucket = storage.from_(BUCKET)
        values = request.get_json(silent=True)
        if action == 'prepare':
            if not isinstance(values, dict):
                raise WriteError('准备参数须为JSON对象')
            operation_id = request.headers.get('Idempotency-Key', '')
            if not operation_id:
                raise WriteError('准备请求缺少可信运行时Idempotency-Key')
            if values.get('operation_id') and values['operation_id'] != operation_id:
                raise WriteError('请求体operation_id与可信执行标识不符', 409)
            values = {**values, 'operation_id': operation_id}
        if action == 'receipt' and request.args.get('operation_id'):
            if request.args.get('prepared_id'):
                raise WriteError('prepared_id与operation_id只选一个')
            operation_id = request.args['operation_id']
            prepared_id = _prepared_id(operation_id, who)
            saved = _read(bucket, _path(prepared_id, 'prepare'))
            if saved is None:
                if _read(bucket, _path(prepared_id, 'claim')) is not None or _read(bucket, _path(prepared_id, 'result')) is not None:
                    raise WriteError('准备资料缺失但存在执行痕迹，不能重做', 503, 'unknown')
                return jsonify(success=True, found=False, state='absent', verified=True,
                               effect_state='not_started', operation_id=operation_id, prepared_id=prepared_id)
            result = receipt(prepared_id, who, bucket)
        else:
            result = prepare(values, who, bucket) if action == 'prepare' else execute(values, who, bucket) if action == 'execute' else receipt(request.args.get('prepared_id'), who, bucket)
        return jsonify(result)
    except WriteError as error:
        return jsonify(success=False, error=str(error), effect_state=error.effect_state, **error.details), error.status
    except Exception:
        current_app.logger.exception('SOAI ERP mutation broker failed')
        return jsonify(success=False, error='ERP统一写入暂未确认，请保留原编号只读核对，不要重做', effect_state='unknown'), 503


@erp_write_bp.get('/api/erp/ai/write/catalog')
def write_catalog():
    """Read every existing business mutation and its explicit infrastructure exclusions."""
    return _endpoint('catalog')


@erp_write_bp.post('/api/erp/ai/write/prepare')
def write_prepare():
    """Save the exact employee-bound operation, source and original attachments without invoking it."""
    return _endpoint('prepare')


@erp_write_bp.post('/api/erp/ai/write/execute')
def write_execute():
    """Claim one prepared operation durably and dispatch its original ERP view at most once."""
    return _endpoint('execute')


@erp_write_bp.get('/api/erp/ai/write/receipt')
def write_receipt():
    """Read a prepared or attempted operation without dispatching or retrying its business write."""
    return _endpoint('receipt')
