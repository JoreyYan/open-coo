"""Scoped ERP and document evidence for David's private server-operator conversation."""
import os
import re
from pathlib import Path
from tempfile import mkstemp

from business import coo_agent
import meeting_progress
import task_progress


def _document(url, directory):
    """Keep the ERP-verified source consistent across all page reads and writes in this turn."""
    snapshot = Path(directory, 'source.txt')
    if snapshot.exists():
        return snapshot.read_bytes().decode('utf-8')
    doc = coo_agent.erp.feishu_doc_text(url)
    if not (doc.get('success') is True and doc.get('complete') is True and doc.get('kind') in ('doc','docx')
            and isinstance(doc.get('text'), str)):
        raise ValueError('来源文档未完整返回，暂不能登记')
    descriptor, name = mkstemp(dir=directory)
    pending = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as writer:
            writer.write(doc['text'].encode('utf-8'))
        try:
            os.link(pending, snapshot)
        except FileExistsError:
            return snapshot.read_bytes().decode('utf-8')
    finally:
        pending.unlink(missing_ok=True)
    return doc['text']


def run(request):
    if os.getenv('SOAI_DAVID_AUTONOMY') != 'on':
        raise ValueError('David 后台办理授权未启用')
    args = request['arguments']
    scope = request['scope']
    action = request['name']
    if action not in ('coaching_task', 'coaching_document', 'coaching_progress'):
        raise ValueError('未知后台校正动作')
    task = None
    if action != 'coaching_document':
        number = args['task_no']
        if number not in scope['tasks'] or not coo_agent.store.ok():
            raise ValueError('本次交办未指定该原单，或台账不可读')
        rows = coo_agent.store.select('harness_task', {'task_no': 'eq.' + number, 'limit': '2',
            'select': 'task_no,title,detail,ref,owner,status,due_date'})
        if len(rows) != 1:
            raise ValueError('ERP 原单未唯一定位')
        task = rows[0]
        if action == 'coaching_task':
            rows = coo_agent.store.select('coo_open_item', {'ref': 'eq.' + number,
                'select': 'id,owner_name,history,state'})
            return {'task': task, 'records': [{'id': row['id'], 'owner_name': row['owner_name'],
              'state': row['state'], 'recent': [{key: e.get(key) for key in ('at','kind','text','waiting_on','by','source')}
              for e in (row.get('history') or []) if e.get('kind') in ('progress','progress-evidence')][-6:]} for row in rows]}
    url = meeting_progress.document_uri(scope['document'] or '')
    actor = coo_agent.identity.system_actor('codex-coaching:' + request['job_id'])
    previous = coo_agent.identity.current()
    try:
        coo_agent.identity.set_current(actor)
        content = _document(url, request['directory'])
        if action == 'coaching_document':
            offset = args.get('offset', 0)
            anchor = args.get('anchor')
            if anchor:
                offset = content.find(anchor, offset)
                if offset < 0:
                    return {'found': False, 'total': len(content)}
            if not 0 <= offset <= len(content):
                raise ValueError('正文偏移超出范围')
            end = min(len(content), offset + 1800)
            return {'url':url, 'offset':offset, 'next_offset':end if end < len(content) else None,
                    'total':len(content), 'text':content[offset:end]}
        quote = args['quote'].strip()
        source, passage = meeting_progress.verified_passage(task, {'url':url,'subject':args['subject']},
            quote, '', url, {'uri':url,'text':content})
        header = content[:content.index(passage)].rstrip().splitlines()[-1:]
        if header and re.search(r'\b\d{2}:\d{2}:\d{2}\s*$', header[0]):
            passage = header[0].strip() + '\n' + passage
        return task_progress.report(task, 'David Zhang / COO（后台校正）', quote, source=source,
                                    passage=passage, preserve_current=True)
    finally:
        coo_agent.identity.set_current(previous)
