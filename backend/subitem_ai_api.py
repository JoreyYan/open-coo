"""Authenticated SOAI child-part applications through the existing pending-review flow."""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import mimetypes
import os
import re
import unicodedata
from urllib.parse import unquote
import uuid

import requests

from flask import Blueprint, jsonify, request

subitem_ai_bp = Blueprint('subitem_ai', __name__)
BUCKET = 'tech-docs'
KIND = 'soai_subitem_application'
VERSION = 1
MAX_PROOF_BYTES = 256 * 1024
IDENTITY_FIELDS = ('name', 'category', 'maker', 'maker_part_no', 'specification', 'apply_type',
                   'industry_name', 'ul_cert_no', 'other_cert_no')
MAX_ROWS = 20000
FEISHU_BASE = 'https://open.feishu.cn/open-apis'
ATTACHMENT_KIND = 'soai_subitem_attachment'


class ApplicationError(ValueError):
    """An explicit refusal or uncertain application receipt."""

    def __init__(self, message, status=400, effect_state='not_started', **details):
        super().__init__(message)
        self.status, self.effect_state, self.details = status, effect_state, details


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _actor():
    """Accept only authenticated COO user requests, then resolve employee identity in ERP."""
    expected = os.getenv('COO_KEY', '')
    if not expected or not hmac.compare_digest(expected, request.headers.get('X-COO-Key', '')):
        raise ApplicationError('SOAI服务认证失败', 401)
    surface = request.headers.get('X-Actor-Surface', '')
    email = unquote(request.headers.get('X-Actor-Email', '')).strip().lower()
    if surface not in ('feishu', 'erp') or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        raise ApplicationError('子件申请须保留已识别员工身份，不能以系统定时身份提交', 403)
    import role_api
    name = role_api.authoritative_name(email)
    if not name and not any(email in role_api.get_role(role) for role in role_api.ROLES):
        raise ApplicationError('ERP尚未核实该员工身份，请先关联工作账号', 403)
    return {'email': email, 'name': name or email, 'surface': surface}


def _text(value, key, maximum=2000, required=False):
    if value is None:
        value = ''
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value:
        raise ApplicationError(f'{key}须为不超过{maximum}字的文本')
    value = value.strip()
    if required and not value:
        raise ApplicationError(f'缺少{key}')
    return value


def _normal(value):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', value)).strip().casefold()


def _raw(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')


def identity(body):
    """Resolve material identity without guessing equivalent dimensions, units or revisions."""
    from tech_docs_api import CATEGORIES
    fields = {key: _text(body.get(key), key, 6000 if key == 'specification' else 500,
                         key in ('name', 'category', 'specification', 'apply_type')) for key in IDENTITY_FIELDS}
    if fields['category'] not in CATEGORIES:
        raise ApplicationError('category须使用ERP现有子件分类', categories=CATEGORIES)
    if fields['apply_type'] not in ('研发', '量产'):
        raise ApplicationError('apply_type须明确为研发或量产')
    canonical = {key: _normal(value) for key, value in fields.items()}
    key = hashlib.sha256(_raw(canonical)).hexdigest()
    if body.get('request_key') and body['request_key'] != key:
        raise ApplicationError('request_key与物料规格不一致，不能沿用另一份申请的键', 409)
    return fields, key, str(uuid.uuid5(uuid.NAMESPACE_URL, 'soai-subitem-application:' + key))


def _source(body, actor):
    value = body.get('source')
    if not isinstance(value, dict):
        raise ApplicationError('缺少原始交办来源')
    quote = _text(value.get('quote'), 'source.quote', 24000, True)
    surface = value.get('surface') or actor['surface']
    if surface != actor['surface']:
        raise ApplicationError('来源入口与可信操作者入口不一致')
    result = {'surface': surface, 'quote': quote}
    if surface == 'feishu':
        for key, prefix in [('message_id', 'om_'), ('chat_id', 'oc_')]:
            text = _text(value.get(key), 'source.' + key, 160, True)
            if not re.fullmatch(prefix + r'[A-Za-z0-9_-]+', text):
                raise ApplicationError('飞书来源编号格式不正确')
            result[key] = text
    else:
        session = _text(value.get('session_id'), 'source.session_id', 160, True)
        result['session_id'] = session
    if value.get('task_no'):
        task = _text(value['task_no'], 'source.task_no', 40)
        if not re.fullmatch(r'T-\d{8}-\d+', task):
            raise ApplicationError('来源任务号格式不正确')
        result['task_no'] = task
    return result


def _all(sb, table):
    rows = []
    while len(rows) < MAX_ROWS:
        part = sb.table(table).select('*').order('id').range(len(rows), len(rows) + 999).execute().data or []
        rows.extend(part)
        if len(part) < 1000:
            return rows
    raise ApplicationError('资料超过完整读取上限，尚未完成查重，未提交申请', 503)


def _masters(sb, table):
    import master_data
    if master_data.authority() != 'md':
        raise ApplicationError('子件AI提交要求ERP正式主数据已作为主库，未回落飞书建档', 503)
    return [r for r in _all(sb, table) if r.get('active') is True]


def _product_candidates(sb, code):
    code = _text(code, 'product_code', 100, True)
    matches = [{'code': code, 'id': row['id'], 'name': row['name'], 'status': row.get('status')}
               for row in _masters(sb, 'md_product') if row.get('part_no') == code
               and not row.get('disabled') and row.get('name') and row.get('id')]
    return code, matches


def _select_product(code, candidates, product_id=None):
    if product_id is not None:
        product_id = _text(product_id, 'product_id', 100, True)
        matches = [row for row in candidates if row['id'] == product_id]
    else:
        matches = candidates
    if len(matches) != 1:
        raise ApplicationError('产品料号对应的有效记录不唯一或指定产品不匹配，请核对候选后明确product_id', 409,
                               product_code=code, product_candidates=candidates,
                               requires_product_selection=bool(candidates))
    return matches[0]


def _product(sb, code, product_id=None):
    code, candidates = _product_candidates(sb, code)
    return _select_product(code, candidates, product_id)


def _metadata(row):
    return [entry for entry in row.get('files') or [] if isinstance(entry, dict) and entry.get('kind') == KIND]


def _application_note(product, fields, note):
    return f"产品：{product['code']} {product['name']}\n规格：{fields['specification']}" + ('\n' + note if note else '')


def _attachments(value):
    """Accept exact provider resources, never arbitrary URLs or local files."""
    from tech_docs_api import APPLY_FILE_SLOTS
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 8:
        raise ApplicationError('attachments须为不超过8项的来源附件数组')
    result = []
    fields = {'source_message_id', 'chat_id', 'file_key', 'file_name', 'doc_type'}
    for item in value:
        if not isinstance(item, dict) or set(item) != fields:
            raise ApplicationError('附件只能包含原消息、群、资源键、完整文件名及资料类型')
        entry = {key: _text(item.get(key), 'attachments.' + key, 500, True) for key in fields}
        if (not re.fullmatch(r'om_[A-Za-z0-9_-]+', entry['source_message_id'])
                or not re.fullmatch(r'oc_[A-Za-z0-9_-]+', entry['chat_id'])
                or not re.fullmatch(r'file_[A-Za-z0-9_-]+', entry['file_key'])
                or entry['doc_type'] not in set(APPLY_FILE_SLOTS.values())
                or '/' in entry['file_name'] or '\\' in entry['file_name']
                or any(ord(c) < 32 for c in entry['file_name'])):
            raise ApplicationError('附件来源、完整文件名或资料类型不受支持')
        if any(all(entry[key] == old[key] for key in fields - {'doc_type'}) for old in result):
            raise ApplicationError('附件来源重复，请只选择一次同一原文件')
        result.append(entry)
    return result


def _attachment_limit():
    try:
        limit = int(os.getenv('COO_ATTACHMENT_MAX_BYTES', str(50 * 1024 * 1024)))
        if limit <= 0:
            raise ValueError('not positive')
        return limit
    except ValueError:
        raise ApplicationError('COO_ATTACHMENT_MAX_BYTES须为正整数字节数', 503) from None


def _message_files(content):
    found = []
    if isinstance(content, dict):
        if content.get('file_key') and (content.get('file_name') or content.get('name')):
            found.append((content['file_key'], content.get('file_name') or content['name']))
        for value in content.values():
            if isinstance(value, (dict, list)):
                found.extend(_message_files(value))
    elif isinstance(content, list):
        for value in content:
            found.extend(_message_files(value))
    return found


def _download_attachment(reference, limit):
    """Verify the official message's chat and resource identity before a bounded download."""
    from tech_docs_api import _feishu_token
    try:
        token = _feishu_token()
        if not token:
            raise ValueError('飞书应用身份不可用')
        headers = {'Authorization': 'Bearer ' + token}
        response = requests.get(FEISHU_BASE + '/im/v1/messages/' + reference['source_message_id'],
                                headers=headers, timeout=30, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError('原消息读取未成功')
        payload = response.json()
        messages = (payload.get('data') or {}).get('items') or []
        if payload.get('code') != 0 or len(messages) != 1:
            raise ValueError('原消息未唯一匹配')
        message = messages[0]
        if (message.get('message_id') != reference['source_message_id']
                or message.get('chat_id') != reference['chat_id'] or message.get('deleted') is True):
            raise ValueError('原消息不属于指定会话或已删除')
        content = json.loads((message.get('body') or {}).get('content') or '{}')
        if (reference['file_key'], reference['file_name']) not in _message_files(content):
            raise ValueError('原消息的资源键和完整文件名不匹配')
        url = FEISHU_BASE + '/im/v1/messages/' + reference['source_message_id'] + '/resources/' + reference['file_key']
        with requests.get(url, headers=headers, params={'type': 'file'}, timeout=90,
                          stream=True, allow_redirects=False) as resource:
            if resource.status_code != 200:
                raise ValueError('原附件下载未成功')
            declared = resource.headers.get('Content-Length')
            if declared and int(declared) > limit:
                raise ValueError('原附件超过下载大小上限')
            data = bytearray()
            for chunk in resource.iter_content(65536):
                if len(data) + len(chunk) > limit:
                    raise ValueError('原附件超过下载大小上限')
                data.extend(chunk)
            if not data:
                raise ValueError('原附件为空')
            if declared and len(data) != int(declared):
                raise ValueError('原附件长度与下载声明不一致')
            return bytes(data)
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        raise ApplicationError('原附件的消息归属、完整文件名或下载内容未核实，未提交申请', 409) from None


def _save_attachments(sb, app_id, references):
    if not references:
        return []
    remaining = _attachment_limit()
    bucket = sb.storage.from_(BUCKET)
    files = []
    for reference in references:
        data = _download_attachment(reference, remaining)
        remaining -= len(data)
        extension = reference['file_name'].rsplit('.', 1)[-1].lower()
        suffix = '.' + extension if re.fullmatch(r'[a-z0-9]{1,12}', extension) else '.bin'
        path = f'application/{app_id}/soai-files/{uuid.uuid4().hex}{suffix}'
        digest = hashlib.sha256(data).hexdigest()
        try:
            bucket.upload(path, data, {'content-type': mimetypes.guess_type(reference['file_name'])[0]
                                      or 'application/octet-stream', 'upsert': 'false'})
            saved = bucket.download(path)
            if not isinstance(saved, bytes) or hashlib.sha256(saved).hexdigest() != digest:
                raise ValueError('附件上传摘要不一致')
        except Exception:
            raise ApplicationError('原附件保存未确认，未提交申请', 503) from None
        files.append({'kind': ATTACHMENT_KIND, 'doc_type': reference['doc_type'], 'title': reference['file_name'],
                      'source_message_id': reference['source_message_id'], 'source_chat_id': reference['chat_id'],
                      'file_key': reference['file_key'], 'sha256': digest, 'size_bytes': len(data),
                      'bucket': BUCKET, 'path': path, 'file_url': bucket.get_public_url(path)})
    return files


def _verify_attachments(sb, row, proof):
    expected = proof.get('attachments', [])
    if not isinstance(expected, list) or len(expected) > 8:
        raise ApplicationError('原申请附件依据格式不正确', 409)
    remaining = _attachment_limit() if expected else 0
    current = row.get('files') or []
    for entry in expected:
        if not isinstance(entry, dict) or entry not in current:
            raise ApplicationError('申请原件附件已缺失或变更，尚未核实资料齐全', 409, needs_attachment=True)
        prefix = f"application/{row['id']}/soai-files/"
        path = entry.get('path')
        size = entry.get('size_bytes')
        if (entry.get('kind') != ATTACHMENT_KIND or entry.get('bucket') != BUCKET
                or not isinstance(path, str) or not path.startswith(prefix)
                or not re.fullmatch(r'[a-f0-9]{32}\.[a-z0-9]{1,12}', path[len(prefix):])
                or type(size) is not int or not 0 < size <= remaining
                or not re.fullmatch(r'[a-f0-9]{64}', str(entry.get('sha256') or ''))):
            raise ApplicationError('原申请附件存储归属或摘要格式不正确', 409)
        try:
            data = sb.storage.from_(BUCKET).download(path)
        except Exception:
            raise ApplicationError('原申请附件暂时无法读取，尚未核实资料齐全', 503, needs_attachment=True) from None
        if (not isinstance(data, bytes) or len(data) != size
                or hashlib.sha256(data).hexdigest() != entry['sha256']):
            raise ApplicationError('原申请附件完整性校验失败，尚未核实资料齐全', 409, needs_attachment=True)
        remaining -= size
    return expected


def _candidates(sb, fields=None, query=''):
    """Find old applications and established materials without pretending they are equivalent specs."""
    matches = []
    needle = _normal(query)
    for table, prefix in [('subitem_application', 'application:'), ('md_subitem', 'master:')]:
        rows = _all(sb, table) if table == 'subitem_application' else _masters(sb, table)
        for row in rows:
            if row.get('status') == '已删除':
                continue
            name, part = _normal(str(row.get('name') or '')), _normal(str(row.get('maker_part_no') or ''))
            exact = bool(fields and ((name and name == _normal(fields['name']))
                         or (part and fields['maker_part_no'] and part == _normal(fields['maker_part_no']))))
            text = _normal(' '.join(str(row.get(key) or '') for key in ('name', 'maker', 'maker_part_no', 'note', 'zb_code')))
            if not (exact or (needle and needle in text)):
                continue
            matches.append({'candidate_id': prefix + str(row['id']), 'kind': prefix[:-1],
                            **{key: row.get(key) for key in ('id', 'name', 'category', 'maker', 'maker_part_no',
                                'note', 'status', 'zb_code', 'apply_type')},
                            'disabled': bool(row.get('disabled')),
                            'identity_verified': False})
    return matches


def _saved(sb, app_id):
    rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
    return rows[0] if rows else None


def _proof(sb, row):
    entries = _metadata(row)
    if len(entries) != 1:
        raise ApplicationError('申请缺少唯一SOAI来源依据，须按原申请人工核对', 409)
    meta = entries[0]
    path = meta.get('path')
    prefix = 'application/' + str(row['id']) + '/soai-source/'
    if (type(meta.get('schema_version')) is not int or meta.get('schema_version') != VERSION or meta.get('bucket') != BUCKET
            or not isinstance(path, str) or not path.startswith(prefix)
            or not re.fullmatch(r'[a-f0-9]{32}\.json', path[len(prefix):])
            or not re.fullmatch(r'[a-f0-9]{64}', str(meta.get('sha256') or ''))):
        raise ApplicationError('申请依据的存储归属或格式无效', 409)
    raw = sb.storage.from_(BUCKET).download(path)
    if not isinstance(raw, bytes) or len(raw) > MAX_PROOF_BYTES or hashlib.sha256(raw).hexdigest() != meta['sha256']:
        raise ApplicationError('申请依据完整性校验失败', 409)
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ApplicationError('申请依据不是有效JSON', 409) from None
    if (not isinstance(value, dict) or value.get('kind') != KIND or type(value.get('schema_version')) is not int
            or value.get('schema_version') != VERSION
            or value.get('application_id') != row['id'] or not isinstance(value.get('identity'), dict)
            or not isinstance(value.get('actor'), dict) or not value['actor'].get('email')
            or not isinstance(value.get('product'), dict) or not value['product'].get('code')
            or not value['product'].get('id') or not value['product'].get('name')
            or not isinstance(value.get('note'), str)):
        raise ApplicationError('申请依据的版本、身份或归属不一致', 409)
    fields, key, expected_id = identity(value['identity'])
    if key != value.get('request_key') or key != meta.get('request_key') or expected_id != row['id']:
        raise ApplicationError('申请依据的幂等键与物料身份不一致', 409)
    for field in IDENTITY_FIELDS:
        if field != 'specification' and _normal(str(row.get(field) or '')) != _normal(fields[field]):
            raise ApplicationError('申请字段已变更，与原提交依据不一致，请按原申请核对', 409)
    if row.get('applicant') != value['actor']['email']:
        raise ApplicationError('申请人已变更，与原操作者不一致', 409)
    if row.get('note') != _application_note(value['product'], fields, value['note']):
        raise ApplicationError('申请中显示的产品或规格备注已变更，与原提交依据不一致，请人工核对', 409)
    if meta.get('product_code') != value['product']['code']:
        raise ApplicationError('申请附件的产品索引与原提交依据不一致', 409)
    if 'product_id' in meta and meta['product_id'] != value['product']['id']:
        raise ApplicationError('申请附件的产品记录与原提交依据不一致', 409)
    _verify_attachments(sb, row, value)
    return value


def _receipt(sb, row, *, key=None, product=None, reused=True, requested_attachments=None):
    proof = _proof(sb, row)
    if key and key != proof['request_key']:
        raise ApplicationError('申请与请求物料规格不一致', 409)
    existing_attachments = proof.get('attachments', [])
    missing = [ref for ref in requested_attachments or [] if not any(
        entry.get('source_message_id') == ref['source_message_id'] and entry.get('source_chat_id') == ref['chat_id']
        and entry.get('file_key') == ref['file_key'] and entry.get('title') == ref['file_name']
        and entry.get('doc_type') == ref['doc_type'] for entry in existing_attachments)]
    if missing:
        raise ApplicationError('已有同规格申请未包含本次要求的原附件，请在原申请补资料，不能另建或假报已齐', 409,
                               needs_attachment=True, missing_attachments=missing,
                               request_key=proof['request_key'], application_id=row['id'])
    return {'success': True, 'found': True, 'verified': True, 'state': 'confirmed',
            'effect_state': 'confirmed', 'submitted': row.get('status') in ('待审', '已批准'),
            'request_key': proof['request_key'], 'identity': proof['identity'],
            'application': row, 'reused': reused,
            'attachment_count': len(existing_attachments), 'attachments_verified': True,
            'requested_product_code': product['code'] if product else proof['product']['code'],
            'requested_product_id': product['id'] if product else proof['product']['id'],
            'original_product_code': proof['product']['code'], 'original_actor': proof['actor'],
            'original_product_id': proof['product']['id'],
            'requested_product': product or proof['product'], 'original_product': proof['product'],
            'product_association_changed': False,
            'requested_product_is_original': not product or product['id'] == proof['product']['id'],
            'product_association_note': '复用既有物料申请不改写原产品归属；审批后仍须按实际产品维护BOM关联',
            'source': proof['source'], 'url': site_config.get('PUBLIC_SITE_URL') + '/erp/subitem-apply',
            'approval_required': row.get('status') != '已批准'}


def options(sb, product_code=None, query='', product_id=None):
    """Return authoritative product/category choices and duplicate candidates without a write."""
    from tech_docs_api import CATEGORIES
    product, products = None, []
    if product_code is not None or product_id is not None:
        code, products = _product_candidates(sb, product_code)
        if product_id is not None or len(products) <= 1:
            product = _select_product(code, products, product_id)
    query = _text(query, 'query', 500)
    return {'success': True, 'product': product, 'categories': CATEGORIES, 'apply_types': ['研发', '量产'],
            'product_candidates': products, 'requires_product_selection': len(products) > 1 and product is None,
            'candidates': _candidates(sb, query=query) if query else [],
            'writes_approval': False, 'zb_assigned_after_approval': True}


def receipt(sb, values):
    """Resolve a stable request by saved ID, material key or the original identity fields."""
    app_id = values.get('application_id')
    key = values.get('request_key')
    product = (_product(sb, values.get('product_code'), values.get('product_id'))
               if values.get('product_code') is not None or values.get('product_id') is not None else None)
    if app_id:
        try:
            app_id = str(uuid.UUID(app_id))
        except (ValueError, TypeError, AttributeError):
            raise ApplicationError('application_id须为UUID') from None
    elif key:
        if not isinstance(key, str) or not re.fullmatch(r'[a-f0-9]{64}', key):
            raise ApplicationError('request_key格式不正确')
        app_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'soai-subitem-application:' + key))
    else:
        _, key, app_id = identity(values)
    row = _saved(sb, app_id)
    if row:
        return _receipt(sb, row, key=key, product=product)
    return {'success': True, 'found': False, 'verified': True, 'state': 'absent',
            'effect_state': 'not_started', 'request_key': key, 'application_id': app_id}


def submit(sb, body, actor):
    """Create one pending application and verify its persisted fields; never approve or bind a BOM."""
    allowed = set(IDENTITY_FIELDS) | {'product_code', 'product_id', 'note', 'source', 'request_key', 'attachments',
                                    'acknowledge_candidate_ids', 'difference_note'}
    if set(body) - allowed:
        raise ApplicationError('请求包含不支持或不可由模型指定的字段', fields=sorted(set(body) - allowed))
    fields, key, app_id = identity(body)
    source = _source(body, actor)
    attachments = _attachments(body.get('attachments'))
    product = _product(sb, body.get('product_code'), body.get('product_id'))
    note = _text(body.get('note'), 'note', 6000)
    old = _saved(sb, app_id)
    if old:
        return _receipt(sb, old, key=key, product=product, requested_attachments=attachments)
    candidates = _candidates(sb, fields)
    if candidates:
        acknowledged = body.get('acknowledge_candidate_ids')
        difference = _text(body.get('difference_note'), 'difference_note', 3000)
        if (not isinstance(acknowledged, list) or any(not isinstance(v, str) for v in acknowledged)
                or set(acknowledged) != {c['candidate_id'] for c in candidates} or not difference):
            raise ApplicationError('存在同名或同厂家料号资料，请核对规格版本差异后再提交', 409,
                                   candidates=candidates, request_key=key, requires_duplicate_review=True)
    else:
        difference = _text(body.get('difference_note'), 'difference_note', 3000)
    document = {'kind': KIND, 'schema_version': VERSION, 'request_key': key, 'application_id': app_id,
                'identity': fields, 'product': product, 'source': source, 'actor': actor,
                'note': note, 'duplicate_candidates': candidates, 'difference_note': difference,
                'created_at': datetime.now(timezone.utc).isoformat(), 'attachments': []}
    if len(_raw(document)) > MAX_PROOF_BYTES:
        raise ApplicationError('申请来源与查重依据超过文件上限，未上传或提交申请，请缩小查重范围')
    document['attachments'] = _save_attachments(sb, app_id, attachments)
    raw = _raw(document)
    if len(raw) > MAX_PROOF_BYTES:
        raise ApplicationError('申请来源与查重依据超过文件上限，未上传或提交申请，请缩小查重范围')
    digest = hashlib.sha256(raw).hexdigest()
    path = f'application/{app_id}/soai-source/{uuid.uuid4().hex}.json'
    try:
        bucket = sb.storage.from_(BUCKET)
        bucket.upload(path, raw, {'content-type': 'application/json', 'upsert': 'false'})
        saved = bucket.download(path)
        if not isinstance(saved, bytes) or hashlib.sha256(saved).hexdigest() != digest:
            raise ValueError('申请来源上传后摘要不一致')
        file_url = bucket.get_public_url(path)
    except Exception:
        raise ApplicationError('申请依据保存尚未确认，未提交子件申请', 503) from None
    entry = {'doc_type': '其他', 'title': 'SOAI子件申请依据与规格.json', 'file_url': file_url,
             'kind': KIND, 'schema_version': VERSION, 'bucket': BUCKET, 'path': path, 'sha256': digest,
             'request_key': key, 'product_code': product['code'], 'product_id': product['id']}
    row = {field: fields[field] or None for field in IDENTITY_FIELDS if field != 'specification'}
    row.update({'id': app_id, 'applicant': actor['email'], 'status': '待审', 'files': [entry] + document['attachments'],
                'note': _application_note(product, fields, note)})
    try:
        sb.table('subitem_application').insert(row).execute()
    except Exception:
        try:
            existing = _saved(sb, app_id)
            if existing:
                return _receipt(sb, existing, key=key, product=product, requested_attachments=attachments)
        except ApplicationError as exc:
            if exc.details.get('needs_attachment'):
                raise
        except Exception:
            pass  # A failed reconciliation cannot establish whether the insert committed.
        raise ApplicationError('申请写入结果未确认，请按原物料只读核对，不能另起新申请', 503,
                               effect_state='unknown', request_key=key, application_id=app_id) from None
    try:
        current = _saved(sb, app_id)
        if not current:
            raise ValueError('insert not readable')
        return _receipt(sb, current, key=key, product=product, reused=False, requested_attachments=attachments)
    except Exception:
        raise ApplicationError('申请可能已提交，但读回核对未完成，请只读查询原回执', 503,
                               effect_state='unknown', request_key=key, application_id=app_id) from None


def _endpoint(action):
    try:
        actor = _actor()
        values = request.get_json(silent=True) if request.method == 'POST' else request.args.to_dict()
        if not isinstance(values, dict):
            raise ApplicationError('请求须为JSON对象')
        sb = _sb()
        if action == 'submit':
            result = submit(sb, values, actor)
        elif action == 'receipt':
            result = receipt(sb, values)
        else:
            result = options(sb, values.get('product_code'), values.get('query', ''), values.get('product_id'))
        return jsonify(result)
    except ApplicationError as exc:
        return jsonify(success=False, error=str(exc), effect_state=exc.effect_state, **exc.details), exc.status
    except Exception:
        import traceback
        traceback.print_exc()
        return jsonify(success=False, error='子件申请资料暂时无法核对，尚未确认新的提交', effect_state='not_started'), 503


@subitem_ai_bp.get('/api/erp/ai/subitem-applications/options')
def application_options():
    """SOAI查分类、产品候选及旧料；重码须显式product_id，须可信员工身份。"""
    return _endpoint('options')


@subitem_ai_bp.route('/api/erp/ai/subitem-applications/receipt', methods=['GET', 'POST'])
def application_receipt():
    """SOAI只读回执：GET查id/key，完整物料身份用POST JSON避免长规格URL；不自动重试写入。"""
    return _endpoint('receipt')


@subitem_ai_bp.post('/api/erp/ai/subitem-applications')
def application_submit():
    """SOAI创建待审子件申请，业务身份幂等、来源留存并读回；不审批、不发ZB号、不绑定BOM。"""
    return _endpoint('submit')
