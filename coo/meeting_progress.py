"""Verify a meeting passage against a shared document and the original task before recording progress."""
import hashlib
import re
from html import unescape
from urllib.parse import urlsplit

import policy
import store


def document_uri(url):
    kind, token = policy.doc_kind_of(url)
    parts = urlsplit(url)
    if kind not in ('docs', 'docx', 'wiki') or parts.username or parts.password or parts.port:
        raise ValueError('会议进展需要飞书文档或 Wiki 原始链接')
    return f'https://{parts.hostname}/{kind}/{token}'


def shared_documents(text):
    links = set()
    for url in re.findall(r"""https://[^\s<>"'，。；、）】]+""", unescape(text or '')):
        try:
            links.add(document_uri(url.rstrip(').,;]')))
        except ValueError:
            continue
    return links


def supplier_labels():
    """Read registered names only. Recognize full names and unambiguous short trading names."""
    if not store.ok():
        raise ValueError('供应商主档不可读，暂不能核对纪要进展归属')
    result, offset = {}, 0
    while True:
        rows = store.select('md_supplier', {'select': 'id,name,full_name', 'order': 'id.asc',
                                            'offset': str(offset), 'limit': '500'})
        for row in rows:
            for name in filter(None, (row.get('name'), row.get('full_name'))):
                labels = {name}
                stem = re.sub(r'(?:股份有限公司|有限责任公司|有限公司)$', '', name)
                stem = re.sub(r'(?:(?:电子|科技|电路板|技术|电器|电气|电子元件|实业|材料|制造|工业))+$', '', stem)
                labels.add(stem)
                if len(stem) >= 4 and re.fullmatch(r'[\u4e00-\u9fff]+', stem):
                    labels.add(stem[-2:])
                for label in labels:
                    if len(label) >= 2:
                        result.setdefault(label, set()).add(row['id'])
        if len(rows) < 500:
            if not result:
                raise ValueError('供应商主档缺少可核对的名称')
            return result
        offset += len(rows)


def verified_passage(task, evidence, note, waiting, message, document, message_id=None, chat_id=None):
    uri = document_uri(evidence['url'])
    if uri not in shared_documents(message):
        raise ValueError('该文档未出现在本次分享的原消息中')
    if not document or document.get('uri') != uri or not isinstance(document.get('text'), str):
        raise ValueError('请先用 read_feishu_doc 读取这份纪要正文，再按原文登记')
    lines = [line.strip() for line in document['text'].splitlines() if note in line]
    if not note.strip() or len(lines) != 1:
        raise ValueError('请引用纪要中能唯一定位议题的一段连续原文')
    line = lines[0]
    if waiting and waiting not in line:
        raise ValueError('等待对象必须来自该条纪要原文')
    detail = re.split(r'\n(?:邮件来源|原始邮件|来源)[:：]', str(task.get('detail') or ''), maxsplit=1)[0]
    scope = '\n'.join([str(task.get('task_no') or ''), str(task.get('title') or ''), detail, str(task.get('ref') or '')])
    subject = evidence['subject'].strip()
    if (len(subject) < 2 or subject in {'已完成', '已确认', '已验收', '进行中', '已更新', '进度', '进展', '问题', '跟进', '确认', '完成', '产品', '项目', '供应商'}
            or subject not in line or subject not in scope
            or set(re.findall(r'\bT-\d{8}-\d+\b', line, flags=re.ASCII)) - {task['task_no']}):
        raise ValueError('纪要和原任务需指向同一具体业务对象，请核对原单及该段原文')
    labels = supplier_labels()
    # A sentence about a named supplier cannot establish another supplier's progress.
    # Full paragraph context preserves the supplier even when the quoted clause omits it.
    if subject in labels:
        raise ValueError('请用供应商以外的工艺、产品或单号定位原任务')
    def parties(text):
        parties = set()
        for label in sorted(labels, key=len, reverse=True):
            if label in text:
                ids = labels[label]
                if len(ids) != 1:
                    raise ValueError('供应商简称不唯一，请核对纪要及原单的供应商全称')
                parties.update(ids)
                text = text.replace(label, ' ')
        return parties
    mentioned = parties(line)
    if mentioned and mentioned - parties(scope):
        raise ValueError('纪要段落中的供应商与原任务归属不符，请核对对应供应商的原事项')
    digest = hashlib.sha256((uri + '\n' + line).encode()).hexdigest()
    source = {'channel': 'feishu', 'source_id': 'doc-passage:' + digest, 'uri': uri}
    if message_id:
        source['message_id'] = message_id
    if chat_id:
        source['chat_id'] = chat_id
    return source, line
