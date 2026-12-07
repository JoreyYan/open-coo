# -*- coding: utf-8 -*-
"""SOAI writes Feishu docs: create one, or change a section / append / rewrite an existing doc (Wiki pages too).

SOAI has full edit rights on company docs: it edits on its own judgement and then tells people what it changed.
Text writes use Feishu's markdown convert API and text readback; inline images use doc_images instead.
New content is inserted before the old is deleted, so a failed write never loses the original text.
"""
import json
import coo_config  # 本公司配置(值在 coo/site_config.json)
from datetime import datetime, timezone, timedelta
import os
import re

import requests

import feishu
import policy

_CN_TZ = timezone(timedelta(hours=8))
_PROTECTED_BASES = {coo_config.get('ERP_APP_TOKEN').strip()}

NAMES = {'create_feishu_doc', 'edit_feishu_doc', 'create_feishu_sheet', 'edit_feishu_sheet', 'write_feishu_bitable'}
_NOTE = '改完在回复里告诉相关的人：改了哪份文档、哪一节、改了什么，附上链接。'
TOOLS = [
    {'name': 'create_feishu_doc',
     'description': '新建一份飞书文档并写入正文（markdown：标题、段落、列表、表格）。公司内的人凭链接可阅读和评论，'
                    '发起人是可管理的协作者。图片须建好文档后用 insert_feishu_doc_images 嵌入，不要用 markdown 图片语法。'
                    '建好后在回复里给出链接、说明写了什么。',
     'input_schema': {'type': 'object', 'properties': {
         'title': {'type': 'string'}, 'markdown': {'type': 'string'},
         'folder_url': {'type': 'string', 'description': '可选：放进哪个飞书文件夹（文件夹链接）；不填放在 SOAI 自己的空间'}},
         'required': ['title', 'markdown']}},
    {'name': 'create_feishu_sheet',
     'description': '新建一份飞书在线电子表格（Sheets）并写入二维表格数据（rows，第一行通常为表头）。'
                    '公司内的人凭链接可阅读与编辑，发起人是可管理的协作者。适合把图片/测试数据/台账整理成在线电子表格发群并关联到其他文档或研发进度。'
                    '建好后在回复里给出表格链接与行数说明。',
     'input_schema': {'type': 'object', 'properties': {
         'title': {'type': 'string', 'minLength': 1, 'maxLength': 200},
         'rows': {'type': 'array', 'minItems': 1, 'maxItems': 5000,
                  'items': {'type': 'array', 'maxItems': 100,
                            'items': {'type': ['string', 'number', 'boolean', 'null']}}},
         'sheet_title': {'type': 'string', 'minLength': 1, 'maxLength': 100, 'description': '可选：第一个工作表名称'},
         'folder_url': {'type': 'string', 'description': '可选：放进哪个飞书文件夹（文件夹链接）；不填放在 SOAI 自己的空间'}},
         'required': ['title', 'rows']}},
    {'name': 'edit_feishu_sheet',
     'description': '直接修改已有的飞书在线电子表格（Sheets，含 Wiki 表格页面）：可按起始单元格覆盖写入二维数组（如 A1），或 append=true 在末尾追加新行。'
                    '改前先用 read_feishu_doc 读取确认现有列结构；改完附上表格链接和修改说明。'
                    '只覆盖要改的那几格（start_cell 指到具体单元格，rows 只含要改的区域），'
                    '不要整块覆盖含公式的合计行/合计列，否则公式会被写成死数字。',
     'input_schema': {'type': 'object', 'properties': {
         'url': {'type': 'string', 'minLength': 10, 'maxLength': 1000, 'description': '飞书电子表格或 Wiki 完整链接'},
         'rows': {'type': 'array', 'minItems': 1, 'maxItems': 5000,
                  'items': {'type': 'array', 'maxItems': 100,
                            'items': {'type': ['string', 'number', 'boolean', 'null']}}},
         'sheet_title': {'type': 'string', 'minLength': 1, 'maxLength': 100, 'description': '可选：指定工作表名称；不填默认第一个工作表'},
         'start_cell': {'type': 'string', 'pattern': '^[A-Za-z]{1,3}[1-9][0-9]{0,5}$', 'description': '可选：覆盖写入起始单元格（默认 A1）'},
         'append': {'type': 'boolean', 'description': '设为 true 时在现有工作表最后一行下方追加 rows，不覆盖已有行'},
         'summary': {'type': 'string', 'minLength': 1, 'maxLength': 300, 'description': '一句话说明改了什么'}},
         'required': ['url', 'rows', 'summary']}},
    {'name': 'write_feishu_bitable',
     'description': '直接写入或修改飞书多维表格（Bitable，链接形如 /base/…）：支持批量更新已有行（updates）、批量新增行（creates）、'
                    '按需补充缺失列（add_fields）及清理空白占位行（delete_record_ids）。'
                    '使用前先用 feishu_tables 与 feishu_records 查清准确 table_id、列名与已有 record_id；日期列可直接传 "2026-12-08" 或 "2026/12/8"（自动转毫秒时间戳）。'
                    '写完会自动读回核验，回复时告诉同事改了哪张表、几条记录并附链接。'
                    '同事说的是"电子表格/置顶的表格"时不要默认是多维表格：先用 list_group_tables 找准是哪一份；'
                    '已有对应行时改原行（updates），不要把同样的内容再新增一遍。',
     'input_schema': {'type': 'object', 'properties': {
         'base': {'type': 'string', 'minLength': 8, 'maxLength': 1000,
                  'description': '多维表格完整链接（https://.../base/xxx 或 wiki 链接）或 app_token（如 XCcUbrvh0aWBQUs1Y4Ac4ecfnyb）'},
         'table_id': {'type': 'string', 'minLength': 5, 'maxLength': 40, 'description': '目标数据表 table_id（tbl 开头的 16 位编号）'},
         'add_fields': {'type': 'array', 'maxItems': 20, 'items': {'type': 'object', 'properties': {
             'field_name': {'type': 'string', 'minLength': 1, 'maxLength': 100},
             'type': {'type': 'string', 'enum': ['text', 'number', 'single_select', 'date']}},
             'required': ['field_name', 'type']}},
         'updates': {'type': 'array', 'maxItems': 500, 'items': {'type': 'object', 'properties': {
             'record_id': {'type': 'string', 'minLength': 5, 'maxLength': 40},
             'fields_json': {'type': 'string', 'minLength': 2, 'maxLength': 8000,
                             'description': 'JSON 对象字符串，键为准确列名，如 \'{"最新进展":"12/8到262","排程终点":"2026-12-08","数量":62}\''}},
             'required': ['record_id', 'fields_json']}},
         'creates': {'type': 'array', 'maxItems': 500, 'items': {'type': 'object', 'properties': {
             'fields_json': {'type': 'string', 'minLength': 2, 'maxLength': 8000,
                             'description': '新记录的 JSON 对象字符串，键为准确列名，如 \'{"产品":"CMCDMC","产品料号":"ZZ-H2500031","事项":"...","排程终点":"2026-12-08","数量":62}\''}},
             'required': ['fields_json']}},
         'delete_record_ids': {'type': 'array', 'maxItems': 50, 'items': {'type': 'string', 'minLength': 5, 'maxLength': 40}},
         'summary': {'type': 'string', 'minLength': 1, 'maxLength': 300, 'description': '一句话说明改了什么'}},
         'required': ['base', 'table_id', 'summary']}},
    {'name': 'edit_feishu_doc',
     'description': 'SOAI 对公司的飞书文档有完全编辑权，需要更新文档时直接改，不用等人明确要求。先用 read_feishu_doc 读一遍再改。'
                    'mode=section：把标题为 section 的那一节（到下一个同级或更高级标题之前）换成 markdown，'
                    'markdown 不带标题行时保留原标题；文档里没有这一节就加在文末。mode=append：在文末追加。'
                    'mode=replace_all：整篇正文重写（文档标题不变）。支持新版文档和 Wiki 页面。'
                    '正文图片用 insert_feishu_doc_images 嵌入；markdown 图片只会生成空块，因此拒绝写入。'
                    '改完必须在回复里告诉相关的人：改了哪份文档、哪一节、改了什么，附上链接。'
                    '失败后重试 append 前，先读文档确认有没有已经写进去。',
     'input_schema': {'type': 'object', 'properties': {
         'url': {'type': 'string'}, 'mode': {'type': 'string', 'enum': ['section', 'append', 'replace_all']},
         'section': {'type': 'string', 'description': 'mode=section 时要替换的那一节的标题文字'},
         'markdown': {'type': 'string'},
         'summary': {'type': 'string', 'description': '一句话说明改了什么'}},
         'required': ['url', 'mode', 'markdown', 'summary']}},
]

# docx block_type 3..11 are heading1..heading9.
_LEVEL = {t: t - 2 for t in range(3, 12)}


def _call(method, path, **kwargs):
    kwargs.setdefault('allow_redirects', False)
    response = requests.request(method, feishu._FS + path, headers=feishu._h(), timeout=kwargs.pop('timeout', 60), **kwargs)
    try:
        value = response.json()
    except ValueError:
        value = {}
    if response.status_code >= 300 or value.get('code') != 0:
        raise RuntimeError(f"飞书文档接口失败 {path.split('?')[0]}: {value.get('code')} {value.get('msg') or response.status_code}")
    return value.get('data') or {}


def _document(url):
    """A docx token from a doc or Wiki link; anything else is refused before any write."""
    why = policy._doc_denied(url)
    if why:
        raise ValueError(why)
    kind, token = policy.doc_kind_of(url)
    if kind == 'wiki':
        node = _call('GET', f'/wiki/v2/spaces/get_node?token={token}').get('node') or {}
        kind, token = node.get('obj_type'), node.get('obj_token')
    if kind != 'docx' or not token:
        raise ValueError(f'只能编辑新版飞书文档（docx）或其中的 Wiki 页面，这个链接是 {kind or "未知类型"}')
    return token


def _children(doc):
    items, page = [], None
    while True:
        data = _call('GET', f'/docx/v1/documents/{doc}/blocks/{doc}/children?page_size=500' + (f'&page_token={page}' if page else ''))
        items += data.get('items') or []
        page = data.get('page_token')
        if not data.get('has_more'):
            return items


def _heading_text(block):
    level = _LEVEL.get(block.get('block_type'))
    elements = (block.get(f'heading{level}') or {}).get('elements') or [] if level else []
    return ''.join((e.get('text_run') or {}).get('content', '') for e in elements).strip()


def _plain(text):
    return re.sub(r'\s+', '', text or '')


def section_range(blocks, title):
    """(start, end, level) of the section headed `title`: up to the next heading of the same or a higher level."""
    for i, block in enumerate(blocks):
        level = _LEVEL.get(block.get('block_type'))
        if level and _plain(_heading_text(block)) == _plain(title):
            end = next((j for j in range(i + 1, len(blocks))
                        if _LEVEL.get(blocks[j].get('block_type')) and _LEVEL[blocks[j]['block_type']] <= level), len(blocks))
            return i, end, level
    return None


def _insert(doc, markdown, index):
    """Insert markdown as top-level blocks at `index`; returns how many top-level blocks were written."""
    data = _call('POST', '/docx/v1/documents/blocks/convert', json={'content_type': 'markdown', 'content': markdown}, timeout=120)
    first = data.get('first_level_block_ids') or []
    blocks = data.get('blocks') or data.get('descendants') or []
    if any(block.get('block_type') == 27 for block in blocks):
        raise ValueError('Markdown 图片不能直接显示；请先写文字，再用 insert_feishu_doc_images 上传并嵌入原图')

    def clean(block):
        # Convert returns read-side fields: no parent_id, and tables keep only their size properties.
        out = {k: v for k, v in block.items() if k != 'parent_id'}
        if out.get('block_type') == 31 and isinstance(out.get('table'), dict):
            prop = out['table'].get('property') or {}
            out['table'] = {'property': {k: prop[k] for k in ('row_size', 'column_size', 'column_width') if k in prop}}
        return out

    by_id = {b.get('block_id'): clean(b) for b in blocks if b.get('block_type') != 1}
    first = [i for i in first if i in by_id]
    if not first:
        raise RuntimeError('要写入的内容是空的，或飞书没能转换这段 markdown')
    written = 0
    for i in range(0, len(first), 30):
        ids = first[i:i + 30]
        keep, stack = set(ids), list(ids)
        while stack:
            for child in (by_id.get(stack.pop()) or {}).get('children') or []:
                if child in by_id and child not in keep:
                    keep.add(child)
                    stack.append(child)
        _call('POST', f'/docx/v1/documents/{doc}/blocks/{doc}/descendant', timeout=180,
              json={'children_id': ids, 'index': index + written, 'descendants': [by_id[k] for k in keep]})
        written += len(ids)
    return written


def _delete(doc, start, end):
    if end > start:
        _call('DELETE', f'/docx/v1/documents/{doc}/blocks/{doc}/children/batch_delete', json={'start_index': start, 'end_index': end}, timeout=120)


def _norm(text):
    """Compare text the way it survives markdown conversion: no whitespace or emphasis characters."""
    return re.sub(r'[\s*_`~]', '', text or '')


def _probe(markdown):
    """The longest prose line of the new content (tables skipped, link text kept), to confirm the write on read-back."""
    lines = []
    for line in markdown.splitlines():
        line = line.strip()
        if not line or line.startswith('|') or re.fullmatch(r'[-:\s|]+', line):
            continue
        line = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', line)
        line = re.sub(r'^(#{1,9}|[-*+>]|\d+[.)])\s+', '', line).strip()
        if _norm(line):
            lines.append(line)
    return _norm(max(lines, key=lambda l: len(_norm(l))))[:40] if lines else ''


def _verify(doc, markdown):
    text = _call('GET', f'/docx/v1/documents/{doc}/raw_content').get('content') or ''
    probe = _probe(markdown)
    if probe and probe not in _norm(text):
        raise RuntimeError('写入后读回没有找到新内容，请先 read_feishu_doc 核对再决定是否重试')


def _title(doc):
    return ((_call('GET', f'/docx/v1/documents/{doc}').get('document')) or {}).get('title') or ''


def edit(args):
    doc = _document(args['url'])
    markdown = args['markdown'].strip()
    blocks = _children(doc)
    mode, section = args['mode'], (args.get('section') or '').strip()
    where = '文末'
    if mode == 'section':
        if not section:
            raise ValueError('mode=section 需要 section：要替换的那一节的标题')
        found = section_range(blocks, section)
        if found:
            start, end, level = found
            if not re.match(r'^#{1,9}\s', markdown):
                # Keep the heading exactly as the doc has it, not as the caller spelled it.
                markdown = '#' * level + ' ' + _heading_text(blocks[start]) + '\n\n' + markdown
            # New content first, then the old range: a failed insert leaves the original intact.
            written = _insert(doc, markdown, end)
            _delete(doc, start, end)
            where = f'「{_heading_text(blocks[start])}」一节'
        else:
            if not re.match(r'^#{1,9}\s', markdown):
                markdown = '## ' + section + '\n\n' + markdown
            written = _insert(doc, markdown, len(blocks))
            where = f'文末新增「{section}」一节'
    elif mode == 'append':
        written = _insert(doc, markdown, len(blocks))
    else:
        written = _insert(doc, markdown, len(blocks))
        _delete(doc, 0, len(blocks))
        where = '整篇正文'
    _verify(doc, markdown)
    return {'ok': True, 'url': args['url'], 'title': _title(doc), 'changed': where, 'blocks_written': written,
            'summary': args['summary'], 'note': _NOTE}


def create(args, actor):
    body = {'title': args['title'][:800]}
    if args.get('folder_url'):
        match = re.search(r'/drive/folder/([A-Za-z0-9]+)', args['folder_url'])
        if not match:
            raise ValueError('folder_url 不像飞书文件夹链接（形如 https://xxx.feishu.cn/drive/folder/…）')
        body['folder_token'] = match.group(1)
    doc = (_call('POST', '/docx/v1/documents', json=body).get('document') or {}).get('document_id')
    if not doc:
        raise RuntimeError('飞书没有返回新文档编号')
    written = _insert(doc, args['markdown'].strip(), 0)
    _call('PATCH', f'/drive/v1/permissions/{doc}/public?type=docx', timeout=30,
          json={'link_share_entity': 'tenant_readable', 'comment_entity': 'anyone_can_view'})
    if getattr(actor, 'email', ''):
        try:
            _call('POST', f'/drive/v1/permissions/{doc}/members?type=docx&need_notification=false', timeout=30,
                  json={'member_type': 'email', 'member_id': actor.email, 'perm': 'full_access'})
        except RuntimeError:
            pass  # The doc stays readable by link; adding the requester as a manager is a convenience.
    _verify(doc, args['markdown'])
    metas = _call('POST', '/drive/v1/metas/batch_query', json={'request_docs': [{'doc_token': doc, 'doc_type': 'docx'}], 'with_url': True})
    url = ((metas.get('metas') or [{}])[0]).get('url') or ''
    return {'ok': True, 'url': url, 'title': args['title'], 'blocks_written': written, 'note': _NOTE}


def _col_letter(n):
    """1-based column index -> Excel column letters (1->A, 27->AA)."""
    out = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(65 + rem))
    return ''.join(reversed(out)) or 'A'


def create_sheet(args, actor):
    rows = args.get('rows') or []
    if not isinstance(rows, list) or not rows or not all(isinstance(r, list) for r in rows):
        raise ValueError('rows 必须是非空二维数组（每行是一个单元格列表）')
    cols = max((len(r) for r in rows), default=0)
    if cols <= 0 or cols > 100:
        raise ValueError('电子表格列数须在 1 到 100 之间')
    norm_rows = [[('' if c is None else c) for c in r] + [''] * (cols - len(r)) for r in rows]
    body = {'title': args['title'][:800]}
    if args.get('folder_url'):
        match = re.search(r'/drive/folder/([A-Za-z0-9]+)', args['folder_url'])
        if not match:
            raise ValueError('folder_url 不像飞书文件夹链接（形如 https://xxx.feishu.cn/drive/folder/…）')
        body['folder_token'] = match.group(1)
    created = _call('POST', '/sheets/v3/spreadsheets', json=body).get('spreadsheet') or {}
    token = created.get('spreadsheet_token')
    if not token:
        raise RuntimeError('飞书没有返回新电子表格编号')
    sheets = (_call('GET', f'/sheets/v3/spreadsheets/{token}/sheets/query').get('sheets')) or []
    sheet_id = (sheets[0] or {}).get('sheet_id') if sheets else None
    if not sheet_id:
        raise RuntimeError('飞书电子表格未返回默认工作表编号')
    if args.get('sheet_title'):
        try:
            _call('POST', f'/sheets/v2/spreadsheets/{token}/sheets_batch_update', timeout=30,
                  json={'requests': [{'updateSheet': {'properties': {'sheetId': sheet_id,
                                                                     'title': args['sheet_title'][:100]}}}]})
        except RuntimeError:
            pass
    end_col = _col_letter(cols)
    for start in range(0, len(norm_rows), 500):
        chunk = norm_rows[start:start + 500]
        r1, r2 = start + 1, start + len(chunk)
        _call('PUT', f'/sheets/v2/spreadsheets/{token}/values', timeout=120,
              json={'valueRange': {'range': f'{sheet_id}!A{r1}:{end_col}{r2}', 'values': chunk}})
    try:
        _call('PATCH', f'/drive/v1/permissions/{token}/public?type=sheet', timeout=30,
              json={'link_share_entity': 'tenant_editable', 'comment_entity': 'anyone_can_view'})
    except RuntimeError:
        _call('PATCH', f'/drive/v1/permissions/{token}/public?type=sheet', timeout=30,
              json={'link_share_entity': 'tenant_readable', 'comment_entity': 'anyone_can_view'})
    if getattr(actor, 'email', ''):
        try:
            _call('POST', f'/drive/v1/permissions/{token}/members?type=sheet&need_notification=false', timeout=30,
                  json={'member_type': 'email', 'member_id': actor.email, 'perm': 'full_access'})
        except RuntimeError:
            pass
    url = created.get('url') or ''
    if not url:
        metas = _call('POST', '/drive/v1/metas/batch_query',
                      json={'request_docs': [{'doc_token': token, 'doc_type': 'sheet'}], 'with_url': True})
        url = ((metas.get('metas') or [{}])[0]).get('url') or ''
    return {'ok': True, 'url': url, 'spreadsheet_token': token, 'sheet_id': sheet_id,
            'title': args['title'], 'rows_written': len(norm_rows), 'cols_written': cols,
            'note': '电子表格已建好并写入数据。回复时请附上链接、行列数，以及任何标记 [待核] 的条目。'}


def _col_index(letters):
    """Excel column letters -> 1-based column index (A->1, AA->27)."""
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return max(1, n)


def _sheet_token(url):
    why = policy._doc_denied(url)
    if why:
        raise ValueError(why)
    kind, token = policy.doc_kind_of(url)
    if kind == 'wiki':
        node = _call('GET', f'/wiki/v2/spaces/get_node?token={token}').get('node') or {}
        kind, token = node.get('obj_type'), node.get('obj_token')
    if kind not in ('sheets', 'sheet') or not token:
        raise ValueError(f'该链接不是飞书电子表格（sheets），实际类型：{kind or "未知"}；多维表格请用 write_feishu_bitable')
    return token


def edit_sheet(args):
    import json as _json
    token = _sheet_token(args['url'])
    rows = args.get('rows') or []
    if not isinstance(rows, list) or not rows or not all(isinstance(r, list) for r in rows):
        raise ValueError('rows 必须是非空二维数组')
    cols = max((len(r) for r in rows), default=0)
    if cols <= 0 or cols > 100:
        raise ValueError('电子表格列数须在 1 到 100 之间')
    norm_rows = [[('' if c is None else c) for c in r] + [''] * (cols - len(r)) for r in rows]
    sheets = (_call('GET', f'/sheets/v3/spreadsheets/{token}/sheets/query').get('sheets')) or []
    if not sheets:
        raise RuntimeError('未读取到该电子表格的工作表列表')
    want_title = (args.get('sheet_title') or '').strip()
    target = next((s for s in sheets if want_title and (s.get('title') or '').strip() == want_title), None)
    if want_title and not target:
        avail = [s.get('title') for s in sheets]
        raise ValueError(f'找不到名为「{want_title}」的工作表，现有工作表：{_json.dumps(avail, ensure_ascii=False)}')
    target = target or sheets[0]
    sheet_id = target.get('sheet_id')
    if bool(args.get('append')):
        end_col = _col_letter(cols)
        _call('POST', f'/sheets/v2/spreadsheets/{token}/values_append?insertDataOption=INSERT_ROWS', timeout=120,
              json={'valueRange': {'range': f'{sheet_id}!A1:{end_col}{len(norm_rows)}', 'values': norm_rows}})
        where = f"工作表「{target.get('title') or sheet_id}」末尾追加 {len(norm_rows)} 行"
    else:
        cell = (args.get('start_cell') or 'A1').strip().upper()
        m = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,5})', cell)
        start_col_idx = _col_index(m.group(1)) if m else 1
        start_row = int(m.group(2)) if m else 1
        start_col = _col_letter(start_col_idx)
        end_col = _col_letter(start_col_idx + cols - 1)
        for offset in range(0, len(norm_rows), 500):
            chunk = norm_rows[offset:offset + 500]
            r1 = start_row + offset
            r2 = r1 + len(chunk) - 1
            _call('PUT', f'/sheets/v2/spreadsheets/{token}/values', timeout=120,
                  json={'valueRange': {'range': f'{sheet_id}!{start_col}{r1}:{end_col}{r2}', 'values': chunk}})
        where = f"工作表「{target.get('title') or sheet_id}」{start_col}{start_row} 起写入 {len(norm_rows)} 行"
    return {'ok': True, 'url': args['url'], 'spreadsheet_token': token, 'sheet_id': sheet_id,
            'sheet_title': target.get('title') or '', 'changed': where, 'rows_written': len(norm_rows),
            'summary': args['summary'], 'note': _NOTE}


def _bitable_token(base_or_url):
    raw = str(base_or_url or '').strip()
    if re.fullmatch(r'[A-Za-z0-9]{15,40}', raw):
        token = raw
    else:
        why = policy._doc_denied(raw)
        if why:
            raise ValueError(why)
        kind, token = policy.doc_kind_of(raw)
        if kind == 'wiki':
            node = _call('GET', f'/wiki/v2/spaces/get_node?token={token}').get('node') or {}
            kind, token = node.get('obj_type'), node.get('obj_token')
        if kind not in ('base', 'bitable') or not token:
            raise ValueError(f'该链接不是飞书多维表格（base），实际类型：{kind or "未知"}；电子表格请用 edit_feishu_sheet')
    if token in _PROTECTED_BASES:
        raise PermissionError('历史 ERP 镜像多维表格只读保护，禁止直接改写；请修改业务跟进多维表格或使用 ERP 正式接口')
    return token


def _coerce_bitable_date_ms(val):
    if val is None or val == '':
        return None
    if isinstance(val, (int, float)):
        n = int(val)
        return n * 1000 if 0 < n < 10_000_000_000 else n
    s = str(val).strip()
    if not s:
        return None
    if re.fullmatch(r'\d{10,13}', s):
        n = int(s)
        return n * 1000 if len(s) == 10 else n
    norm = s.replace('/', '-').replace('.', '-')
    m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T\s](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?', norm)
    if m:
        dt = datetime(
            int(m.group(1)), int(m.group(2)), int(m.group(3)),
            int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0),
            tzinfo=_CN_TZ,
        )
        return int(dt.timestamp() * 1000)
    raise ValueError(f'日期字段值无法解析为有效日期：{val!r}（请用 YYYY-MM-DD 格式，如 2026-12-08）')


def _coerce_bitable_fields(raw_fields, field_types):
    import json as _json
    if isinstance(raw_fields, str):
        parsed = _json.loads(raw_fields)
    elif isinstance(raw_fields, dict):
        parsed = raw_fields
    else:
        raise ValueError('fields_json 必须是合法的 JSON 对象字符串')
    if not isinstance(parsed, dict) or not parsed:
        raise ValueError('fields_json 不能为空对象')
    out = {}
    unknown = [k for k in parsed if k not in field_types]
    if unknown:
        raise ValueError(f'多维表格不存在列名：{unknown}；当前表可用列：{sorted(field_types.keys())}（如需加列请传 add_fields）')
    for col, val in parsed.items():
        ftype = field_types[col]
        if val is None:
            out[col] = None
        elif ftype == 5:  # DateTime
            out[col] = _coerce_bitable_date_ms(val)
        elif ftype == 2:  # Number
            if val == '':
                out[col] = None
            elif isinstance(val, (int, float)):
                out[col] = val
            else:
                num_s = str(val).replace(',', '').strip()
                out[col] = int(num_s) if re.fullmatch(r'-?\d+', num_s) else float(num_s)
        elif ftype in (1, 3):  # Text or SingleSelect
            out[col] = str(val)
        elif ftype == 4:  # MultiSelect
            out[col] = [str(x) for x in val] if isinstance(val, list) else [str(val)]
        elif ftype == 7:  # Checkbox
            out[col] = bool(val)
        else:
            out[col] = val
    return out


def write_bitable(args):
    app_token = _bitable_token(args['base'])
    table_id = str(args['table_id'] or '').strip()
    if not re.fullmatch(r'tbl[A-Za-z0-9_-]{4,36}', table_id):
        raise ValueError('table_id 格式无效（应形如 tbl...，请先调用 feishu_tables 查询）')

    add_fields = args.get('add_fields') or []
    updates = args.get('updates') or []
    creates = args.get('creates') or []
    deletes = args.get('delete_record_ids') or []
    if not (add_fields or updates or creates or deletes):
        raise ValueError('请至少提供 updates、creates、add_fields 或 delete_record_ids 中的一项')

    type_map = {'text': 1, 'number': 2, 'single_select': 3, 'date': 5}
    existing_items = _call('GET', f'/bitable/v1/apps/{app_token}/tables/{table_id}/fields?page_size=100').get('items') or []
    field_types = {f['field_name']: f.get('type') for f in existing_items if f.get('field_name')}

    added_cols = []
    for fdef in add_fields:
        fname = str(fdef['field_name']).strip()
        if fname in field_types:
            continue
        fcode = type_map[fdef['type']]
        _call('POST', f'/bitable/v1/apps/{app_token}/tables/{table_id}/fields',
              json={'field_name': fname, 'type': fcode})
        field_types[fname] = fcode
        added_cols.append(fname)

    updated_ids = []
    if updates:
        norm_updates = [
            {'record_id': str(u['record_id']).strip(), 'fields': _coerce_bitable_fields(u.get('fields_json') or u.get('fields'), field_types)}
            for u in updates
        ]
        for i in range(0, len(norm_updates), 500):
            batch = norm_updates[i:i + 500]
            res = _call('POST', f'/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_update',
                        json={'records': batch}, timeout=60)
            updated_ids.extend(r.get('record_id') for r in (res.get('records') or []) if r.get('record_id'))

    created_ids = []
    if creates:
        norm_creates = [
            {'fields': _coerce_bitable_fields(c.get('fields_json') or c.get('fields'), field_types)}
            for c in creates
        ]
        for i in range(0, len(norm_creates), 500):
            batch = norm_creates[i:i + 500]
            res = _call('POST', f'/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_create',
                        json={'records': batch}, timeout=60)
            created_ids.extend(r.get('record_id') for r in (res.get('records') or []) if r.get('record_id'))

    deleted_ids = []
    if deletes:
        clean_del = [str(rid).strip() for rid in deletes if str(rid).strip()]
        res = _call('POST', f'/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_delete',
                    json={'records': clean_del}, timeout=60)
        deleted_ids = [r.get('record_id') for r in (res.get('records') or []) if r.get('deleted')]

    # Read-back spot check to confirm persistence
    sample_id = (updated_ids + created_ids)[0] if (updated_ids or created_ids) else None
    verified = True
    if sample_id:
        rb = _call('GET', f'/bitable/v1/apps/{app_token}/tables/{table_id}/records/{sample_id}', timeout=30)
        verified = bool((rb.get('record') or {}).get('record_id') == sample_id)

    url = args['base'] if str(args['base']).startswith('https://') else f'https://{coo_config.get("FEISHU_DOC_HOST")}/base/{app_token}?table={table_id}'
    return {
        'ok': True,
        'verified': verified,
        'url': url,
        'app_token': app_token,
        'table_id': table_id,
        'added_fields': added_cols,
        'updated_count': len(updated_ids),
        'updated_record_ids': updated_ids[:30],
        'created_count': len(created_ids),
        'created_record_ids': created_ids[:30],
        'deleted_count': len(deleted_ids),
        'summary': args['summary'],
        'note': _NOTE,
    }


def execute(name, args, actor):
    if name == 'edit_feishu_doc':
        return edit(args)
    if name == 'create_feishu_doc':
        return create(args, actor)
    if name == 'create_feishu_sheet':
        return create_sheet(args, actor)
    if name == 'edit_feishu_sheet':
        return edit_sheet(args)
    if name == 'write_feishu_bitable':
        return write_bitable(args)
    return {'error': f'未知工具 {name}'}
