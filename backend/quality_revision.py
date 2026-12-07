"""Revise the original quality description while preserving evidence and investigation sections."""
import json
import re
from datetime import datetime
from urllib.parse import unquote

import requests
from flask import Blueprint, jsonify, request

quality_revision_bp = Blueprint('quality_revision', __name__)
BASE = 'https://open.feishu.cn/open-apis'


def _text(block):
    return ''.join(e.get('text_run', {}).get('content', '') for value in block.values()
                   if isinstance(value, dict) for e in value.get('elements', []))


def _blocks(doc_id, headers):
    """Read every document block before locating the generated description section."""
    result, cursor = [], None
    while True:
        response = requests.get(f'{BASE}/docx/v1/documents/{doc_id}/blocks', headers=headers,
            params={'page_size':500, **({'page_token':cursor} if cursor else {})}, timeout=45)
        response.raise_for_status(); value = response.json()
        if value.get('code') != 0:
            raise ValueError('无法核对原文档')
        data = value.get('data') or {}; result.extend(data.get('items') or [])
        if not data.get('has_more'):
            return result
        cursor = data.get('page_token')
        if not cursor or len(result) > 5000:
            raise ValueError('文档未读完整，停止修订')


def _check(response):
    response.raise_for_status()
    if response.json().get('code') != 0:
        raise ValueError('飞书修订未确认：' + str(response.json().get('msg')))


def sync_document(issue, previous):
    """Update only generated description and object cells; retain all investigation and validation content."""
    from feishu_doc_writer import _token, _H
    match = re.fullmatch(r'https://[^/]+\.feishu\.cn/docx/([A-Za-z0-9]+)', issue.get('doc_url') or '')
    if not match:
        return {'verified':False, 'reason':'原文档地址未确认'}
    doc_id = match[1]; headers = _H(_token()); blocks = _blocks(doc_id, headers)
    lookup = {b['block_id']:b for b in blocks}
    root = lookup.get(doc_id)
    if not root:
        raise ValueError('文档根节点未读到')
    children = [lookup[i] for i in root.get('children', [])]
    start = next(i for i,b in enumerate(children) if _text(b).strip() == '三、问题描述') + 1
    end = next(i for i in range(start, len(children)) if _text(children[i]).strip() == '四、现象与证据')
    old = '\n'.join(_text(b) for b in children[start:end])
    normalized = lambda value: re.sub(r'\s+', '', value or '')
    accepted = [previous['description'], issue['description']] + [f['previous_description']
        for f in issue.get('files') or [] if f.get('kind') == 'source_evidence' and f.get('previous_description')]
    if normalized(old) not in [normalized(v) for v in accepted] or start == end:
        raise ValueError('文档描述已被另外编辑，保留现有内容待核对')
    written = {}
    def patch(block_id, value):
        _check(requests.patch(f'{BASE}/docx/v1/documents/{doc_id}/blocks/{block_id}', headers=headers,
            json={'update_text_elements':{'elements':[{'text_run':{'content':value}}]}}, timeout=45))
        written[block_id] = value
    if normalized(old) != normalized(issue['description']):
        patch(children[start]['block_id'], issue['description'])
        if end > start+1:
            _check(requests.delete(f'{BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children/batch_delete',
                headers=headers, json={'start_index':start+1, 'end_index':end}, timeout=45))
    object_start = next((i+1 for i,b in enumerate(children) if _text(b).strip() == '二、对象'), start-1)
    for table in (b for b in children[object_start:start-1] if b.get('block_type') == 31):
        cells = table.get('table', {}).get('cells', [])
        for left, right in zip(cells[::2], cells[1::2]):
            label = ''.join(_text(lookup[c]) for c in lookup[left].get('children', []))
            field = {'物料':'material', '料号':'material_code'}.get(label.strip())
            ids = lookup[right].get('children', [])
            if field and len(ids) == 1:
                current = _text(lookup[ids[0]]).strip()
                if current in ('—', previous.get(field) or '', issue.get(field) or ''):
                    patch(ids[0], issue.get(field) or '—')
    after = _blocks(doc_id, headers)
    after_lookup = {b['block_id']:b for b in after}
    if any(normalized(_text(after_lookup.get(id,{}))) != normalized(value) for id,value in written.items()):
        raise ValueError('文档对象或描述字段回读不一致')
    all_text = ''.join(_text(b) for b in after)
    if normalized(issue['description']) not in normalized(all_text):
        raise ValueError('文档修订回读不一致')
    return {'verified':True, 'url':issue['doc_url']}


def sync_notification(issue):
    """Edit the original generated notice when it remains in the application's message history."""
    from harness_api import _token, _H
    from quality_issue_doc import _chat_id, notice_text
    headers = _H(_token()); cursor = None
    created = datetime.fromisoformat(issue['created_at'].replace('Z', '+00:00')).timestamp()
    for _ in range(10):
        value = requests.get(BASE+'/im/v1/messages', headers=headers, params={
            'container_id_type':'chat', 'container_id':_chat_id(), 'page_size':50,
            'start_time':str(int(created)-60), 'sort_type':'ByCreateTimeDesc',
            **({'page_token':cursor} if cursor else {})}, timeout=30).json()
        if value.get('code') != 0:
            raise ValueError('无法查询原通知')
        data = value.get('data') or {}
        for item in data.get('items') or []:
            if item.get('msg_type') != 'text' or item.get('sender', {}).get('sender_type') != 'app':
                continue
            text = json.loads(item.get('body', {}).get('content') or '{}').get('text', '')
            if not re.match(r'^【品质议题】\s*'+re.escape(issue['issue_no'])+r'(?:\s|$)', text):
                continue
            content = notice_text(issue, issue.get('doc_url') or '')
            _check(requests.put(BASE+'/im/v1/messages/'+item['message_id'], headers=headers,
                json={'msg_type':'text','content':json.dumps({'text':content},ensure_ascii=False)}, timeout=30))
            check = requests.get(BASE+'/im/v1/messages/'+item['message_id'], headers=headers,timeout=30).json()
            verified = any(json.loads(m.get('body',{}).get('content') or '{}').get('text') == content
                           for m in check.get('data',{}).get('items', []))
            return {'verified':verified, 'message_id':item['message_id']}
        if not data.get('has_more'):
            break
        cursor = data.get('page_token')
        if not cursor:break
    return {'verified':False, 'reason':'未定位原通知，未新增重复通知'}


@quality_revision_bp.post('/api/erp/quality-issues/<issue_id>/revise-description')
def revise_description(issue_id):
    """Correct a source-linked report without modifying its status, quantities, files or investigation results."""
    from harness_api import _coo_key_ok
    roles = set(unquote(request.headers.get('X-Actor-Roles','')).split(','))
    if not _coo_key_ok() or not roles.intersection({'admin','quality'}):
        return jsonify(success=False,error='Quality identity required'),403
    if not re.fullmatch(r'[0-9a-fA-F-]{36}',issue_id):
        return jsonify(success=False,error='Invalid issue id'),400
    from iqc_api import _sb
    from quality_source import validate, save
    body = request.get_json() or {}
    try:
        source = validate(body.get('source_evidence'))
        desc = str(body.get('description') or '').strip()
        if len(desc)<20 or len(desc)>3000 or re.search(r'(?:om_|oc_|img_)[A-Za-z0-9_-]+|SOAI来源',desc):
            raise ValueError('正式描述不完整或包含内部编号')
        sb = _sb(); rows = sb.table('quality_issue').select('*').eq('id',issue_id).execute().data or []
        if not rows:return jsonify(success=False,error='议题不存在'),404
        prior = rows[0]; files = list(prior.get('files') or [])
        bound = any(f.get('source_message_id')==source['message_id'] for f in files)
        if not bound and '【SOAI来源:'+source['message_id']+'】' not in prior['description']:
            raise ValueError('原议题与来源消息不对应')
        if prior['description'] not in (body.get('expected_description'),desc):
            return jsonify(success=False,error='议题已被编辑，请重新核对'),409
        if not bound:files.append(save(sb,source,body.get('by') or '',previous_description=prior['description']))
        changes = {'description':desc,'files':files}
        for key in ('material','material_code','product_code'):
            if body.get(key):changes[key]=body[key]
        query = sb.table('quality_issue').update(changes).eq('id',issue_id).eq('description',prior['description'])
        query = query.is_('files','null') if prior.get('files') is None else query.eq('files',json.dumps(prior['files'],ensure_ascii=False))
        saved = query.execute().data
        if not saved:return jsonify(success=False,error='议题或附件已变化，请重新核对'),409
        issue = {**prior,**changes}
        result = {}
        for label, operation in [('document_sync',lambda:sync_document(issue,prior)),('notification_sync',lambda:sync_notification(issue))]:
            try:result[label]=operation()
            except (ValueError,KeyError,StopIteration,requests.RequestException) as error:
                result[label]={'verified':False,'reason':str(error)[:250]}
        return jsonify(success=True,**result)
    except ValueError as error:
        return jsonify(success=False,error=str(error)),400
