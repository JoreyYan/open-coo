"""Read authorized Feishu document bodies and complete table pages via fixed API routes."""
import json
from urllib.parse import quote

import requests


class DocumentReadError(RuntimeError):
    """A provider failure whose stage and error code must remain visible to the caller."""

    def __init__(self, stage, code, message):
        self.stage, self.code = stage, code
        super().__init__(message)


class DocumentReader:
    """Use the application's existing Feishu permissions; never alter sharing settings."""

    def __init__(self, headers):
        self.headers = headers

    def get(self, path, params=None):
        """Return successful API data, preserving provider errors instead of empty content."""
        response = requests.get('https://open.feishu.cn/open-apis/' + path,
                                headers=self.headers, params=params, timeout=(10, 120))
        payload = response.json()
        if response.status_code != 200 or payload.get('code') != 0:
            raise DocumentReadError(path, payload.get('code', response.status_code),
                                    payload.get('msg') or '飞书读取失败')
        data = payload.get('data')
        if not isinstance(data, dict):
            raise DocumentReadError(path, 'invalid_data', '飞书返回的数据不完整')
        return data

    def pages(self, path, key='items', params=None):
        """Exhaust provider pagination or reject missing and repeated continuation tokens."""
        args, out, seen = dict(params or {}, page_size=100), [], set()
        while True:
            data = self.get(path, args)
            if not isinstance(data.get(key), list) or type(data.get('has_more')) is not bool:
                raise DocumentReadError(path, 'invalid_page', '飞书分页格式异常，未读全')
            out.extend(data[key])
            if not data['has_more']:
                return out
            page = data.get('page_token')
            if not isinstance(page, str) or not page or page in seen:
                raise DocumentReadError(path, 'invalid_page', '飞书分页游标异常，未读全')
            args['page_token'] = page
            seen.add(page)

    def resolve(self, token, kind):
        """Resolve one Wiki node to its actual object, without enumerating unrelated spaces."""
        if kind != 'wiki':
            return token, {'docs': 'doc', 'base': 'bitable', 'sheets': 'sheet'}.get(kind, kind), {}
        node = self.get('wiki/v2/spaces/get_node', {'token': token}).get('node') or {}
        if not node.get('obj_token') or not node.get('obj_type'):
            raise DocumentReadError('wiki', 'invalid_node', '知识库节点缺少实际文档编号或类型')
        return node['obj_token'], node['obj_type'], {
            'wiki_token': token, 'space_id': node.get('space_id'),
            'title': node.get('title'), 'has_child': node.get('has_child', False)}

    def read(self, token, kind, source=None):
        """Read the full object body; non-text document resources are listed explicitly."""
        source = source or {}
        title, resources, links = source.get('title') or token, [], []
        if kind == 'docx':
            data = self.get(f'docx/v1/documents/{token}/raw_content', {'lang': 0})
            if not isinstance(data.get('content'), str):
                raise DocumentReadError('raw_content', 'invalid_content', '文档正文缺失')
            text = data['content']
            meta = self.get(f'docx/v1/documents/{token}').get('document') or {}
            title = meta.get('title') or title
            blocks = self.pages(f'docx/v1/documents/{token}/blocks', params={'document_revision_id': -1})
            for block in blocks:
                links.extend(document_links(block))
                for resource_kind in ('image', 'file', 'sheet', 'bitable', 'whiteboard', 'iframe'):
                    if resource_kind in block:
                        resources.append({'kind': resource_kind, 'block_id': block.get('block_id'),
                                          'reference': block[resource_kind]})
        elif kind == 'doc':
            data = self.get(f'docs-api/documents/{token}/raw_content')
            if not isinstance(data.get('content'), str):
                raise DocumentReadError('raw_content', 'invalid_content', '旧版文档正文缺失')
            text = data['content']
        elif kind == 'sheet':
            title = (self.get(f'sheets/v3/spreadsheets/{token}').get('spreadsheet') or {}).get('title') or title
            sheets = self.get(f'sheets/v3/spreadsheets/{token}/sheets/query').get('sheets')
            if not isinstance(sheets, list):
                raise DocumentReadError('sheets', 'invalid_sheets', '工作表列表缺失')
            parts = []
            for sheet in sheets:
                props = sheet.get('grid_properties') or {}
                rows, columns = props.get('row_count'), props.get('column_count')
                if type(rows) is not int or type(columns) is not int or rows < 0 or columns < 0:
                    raise DocumentReadError('sheets', 'invalid_grid', '工作表行列范围缺失')
                parts.append('=== ' + sheet.get('title', sheet['sheet_id']) + ' ===')
                # API limits each range to 5000 rows and 100 columns.
                for col_start in range(1, columns + 1, 100):
                    for row_start in range(1, rows + 1, 500):
                        area = (f"{sheet['sheet_id']}!{column_name(col_start)}{row_start}:"
                                f"{column_name(min(col_start + 99, columns))}{min(row_start + 499, rows)}")
                        value = self.get(f'sheets/v2/spreadsheets/{token}/values/{quote(area, safe="!:")}',
                                         {'valueRenderOption': 'ToString'})
                        values = (value.get('valueRange') or {}).get('values')
                        if not isinstance(values, list):
                            raise DocumentReadError('values', 'invalid_values', '工作表区域数据缺失')
                        parts.append(area + '\n' + json.dumps(values, ensure_ascii=False))
            text = '\n'.join(parts)
        elif kind == 'bitable':
            parts = []
            for table in self.pages(f'bitable/v1/apps/{token}/tables'):
                table_id = table['table_id']
                records = self.pages(f'bitable/v1/apps/{token}/tables/{table_id}/records')
                parts.append('=== ' + table.get('name', table_id) + ' ===\n' +
                             json.dumps(records, ensure_ascii=False))
            text = '\n'.join(parts)
        else:
            raise DocumentReadError('object_type', kind, '暂未实现的飞书对象类型：' + str(kind))
        return {'success': True, 'complete': True, 'kind': kind, 'name': title, 'text': text,
                'text_len': len(text), 'source': source, 'resources': resources,
                'links': list(dict.fromkeys(links)),
                'warning': ('正文已读全；列出的图片、附件及嵌入对象不等于已识别其内容，须继续读取。'
                            if resources else '')}


def column_name(number):
    """Convert a positive one-based spreadsheet column to A1 notation."""
    name = ''
    while number:
        number, remainder = divmod(number - 1, 26)
        name = chr(65 + remainder) + name
    return name


def document_links(value):
    """Retain linked references that the plain-text body omits."""
    if isinstance(value, list):
        return [link for item in value for link in document_links(item)]
    if not isinstance(value, dict):
        return []
    links = []
    link = value.get('link')
    if isinstance(link, dict) and isinstance(link.get('url'), str):
        links.append(link['url'])
    for item in value.values():
        links.extend(document_links(item))
    return links
