"""Embed original ERP images in Feishu documents with durable, content-verified receipts.

Uncertain creates and uploads remain pending instead of being sent twice. A known
image block can be read back after interruption; existing document blocks are never
deleted or overwritten unless they are this operation's empty image placeholder.
"""
import hashlib
import io
import ipaddress
import json
import os
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import unquote, urlsplit, urlunsplit
import warnings
import uuid

from PIL import Image, UnidentifiedImageError
import requests

import doc_tools
import feishu


NAMES = {'insert_feishu_doc_images', 'get_feishu_doc_images'}
MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000
_FORMATS = {'PNG': ('png', 'image/png'), 'JPEG': ('jpg', 'image/jpeg'),
            'GIF': ('gif', 'image/gif'), 'WEBP': ('webp', 'image/webp'), 'BMP': ('bmp', 'image/bmp')}
TOOLS = [{'name': 'insert_feishu_doc_images',
          'description': '把 ERP 原图真正嵌入飞书 docx/Wiki 正文，保留图注和原图来源链接。'
                         '仅支持公司 Supabase public 存储中的图片，每张不超过20MiB；不接受截图代替原图。'
                         'section 指定已有唯一标题，图片放在该节末尾；不填则放文末。'
                         '成功须读回图片并核对原文件 SHA-256。结果待核实时只读恢复，不重复插入。',
          'input_schema': {'type': 'object', 'additionalProperties': False, 'properties': {
              'url': {'type': 'string'}, 'section': {'type': 'string', 'maxLength': 200},
              'images': {'type': 'array', 'minItems': 1, 'maxItems': 10,
                         'items': {'type': 'object', 'additionalProperties': False, 'properties': {
                             'url': {'type': 'string'}, 'caption': {'type': 'string', 'maxLength': 1000}},
                             'required': ['url']}},
              'summary': {'type': 'string', 'minLength': 1, 'maxLength': 1000}},
              'required': ['url', 'images', 'summary']}}]
TOOLS.append({'name': 'get_feishu_doc_images',
              'description': '只读核验指定文档内这些 ERP 原图的持久回执、图片内容、章节位置与顺序。'
                             '图片待核或缺失返回 verified=false；不会创建、上传或改动飞书文档。',
              'input_schema': {'type': 'object', 'additionalProperties': False,
                               'properties': {key: value for key, value in TOOLS[0]['input_schema']['properties'].items() if key != 'summary'},
                               'required': ['url', 'images']}})


class DocImageError(RuntimeError):
    """Report whether a failed image operation may already have written remote data."""
    def __init__(self, message, effect_state='unknown'):
        super().__init__(message)
        self.effect_state = effect_state


def _source_url(value):
    """Accept only credential-free public objects at the configured HTTPS origin."""
    if not isinstance(value, str) or not value or re.search(r'[\x00-\x20\\]', value):
        raise ValueError('原图必须使用完整的 ERP public 存储链接')
    try:
        base = urlsplit(os.getenv('SUPABASE_URL', '').rstrip('/'))
        source = urlsplit(value)
        origin = (base.scheme, base.hostname, base.port or 443)
        actual = (source.scheme, source.hostname, source.port or 443)
    except ValueError:
        raise ValueError('原图或 SUPABASE_URL 地址无效') from None
    host = base.hostname or ''
    if (base.scheme != 'https' or not host or '.' not in host or host.endswith(('.localhost', '.local'))
            or base.username or base.password or base.query or base.fragment or base.path not in ('', '/')
            or origin[2] != 443):
        raise ValueError('SUPABASE_URL 必须配置为公网 HTTPS 存储地址')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ValueError('不接受本地或内网图片存储地址')
    if actual != origin or source.username or source.password or source.query or source.fragment:
        raise ValueError('原图仅允许公司 Supabase public 对象，不接受其他来源、签名参数或凭据')
    decoded = source.path
    for _ in range(5):
        previous, decoded = decoded, unquote(decoded)
        if decoded == previous:
            break
    prefix = '/storage/v1/object/public/'
    tail = decoded[len(prefix):] if decoded.startswith(prefix) else ''
    if (not tail or len(tail.split('/')) < 2 or any(part in ('', '.', '..') for part in tail.split('/'))
            or re.search(r'[\x00-\x1f\x7f\\%]', decoded)):
        raise ValueError('原图必须指向有效 public 存储对象，不能包含路径跳转')
    return urlunsplit(('https', host, source.path, '', ''))


def _bytes(response, label):
    """Bound streamed response data before any image decoder sees it."""
    if response.status_code != 200:
        raise RuntimeError(f'{label}未直接返回文件（HTTP {response.status_code}），不跟随重定向')
    length = response.headers.get('Content-Length', '')
    if length and (not str(length).isdigit() or int(length) > MAX_BYTES):
        raise ValueError(f'{label}超过20MiB或文件长度无效')
    content = bytearray()
    for chunk in response.iter_content(65536):
        if len(content) + len(chunk) > MAX_BYTES:
            raise ValueError(f'{label}超过20MiB')
        content.extend(chunk)
    if not content:
        raise ValueError(f'{label}为空')
    return bytes(content)


def _image(content):
    """Verify the original encoded bytes without transcoding or trusting MIME headers."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                fmt, dimensions = image.format, image.size
                if fmt not in _FORMATS or min(dimensions) <= 0 or dimensions[0] * dimensions[1] > MAX_PIXELS:
                    raise ValueError('图片格式或像素数量不受支持')
                image.verify()
            with Image.open(io.BytesIO(content)) as image:
                image.load()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError,
            Image.DecompressionBombWarning, ValueError):
        raise ValueError('原文件不是完整、可解码的受支持图片，未上传') from None
    ext, mime = _FORMATS[fmt]
    return {'sha256': hashlib.sha256(content).hexdigest(), 'size': len(content),
            'width': dimensions[0], 'height': dimensions[1], 'extension': ext, 'mime': mime}


def _download_source(url):
    try:
        with requests.get(url, stream=True, allow_redirects=False, timeout=(15, 90)) as response:
            content = _bytes(response, 'ERP原图')
    except requests.RequestException:
        raise RuntimeError('ERP原图下载失败，未上传；请稍后重新读取原图') from None
    return content, _image(content)


def _token(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', value):
        raise RuntimeError('飞书未返回有效图片块或素材编号，结果待核实')
    return value


def _media_digest(token):
    token = _token(token)
    try:
        with requests.get(feishu._FS + f'/drive/v1/medias/{token}/download',
                          headers={'Authorization': f'Bearer {feishu.token()}'},
                          stream=True, allow_redirects=False, timeout=(15, 90)) as response:
            content = _bytes(response, '飞书图片读回')
    except requests.RequestException:
        raise RuntimeError('飞书图片下载核对失败，保留已写状态，不重复插入') from None
    return hashlib.sha256(content).hexdigest()


def _upload(doc, block, content, metadata):
    filename = metadata['sha256'] + '.' + metadata['extension']
    try:
        response = requests.post(feishu._FS + '/drive/v1/medias/upload_all',
                                 headers={'Authorization': f'Bearer {feishu.token()}'},
                                 data={'file_name': filename, 'parent_type': 'docx_image',
                                       'parent_node': block, 'size': str(len(content)),
                                       'extra': json.dumps({'drive_route_token': doc})},
                                 files={'file': (filename, content, metadata['mime'])},
                                 timeout=(15, 180), allow_redirects=False)
        try:
            value = response.json()
        except ValueError:
            value = {}
        if response.status_code != 200 or value.get('code') != 0:
            raise RuntimeError('飞书图片素材上传未取得成功回执，结果待核实，不自动重传')
        return _token((value.get('data') or {}).get('file_token'))
    except requests.RequestException:
        raise RuntimeError('飞书图片素材上传结果未知，保留待核状态，不自动重传') from None


def _database():
    directory = os.getenv('SOAI_DSH_STATE') or os.getenv('COO_MAIL_STATE_DIR')
    if not directory:
        raise RuntimeError('图片嵌入需要配置持久状态目录，未执行业务写入')
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / 'doc-images.sqlite', timeout=30)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('''CREATE TABLE IF NOT EXISTS doc_image (
        document_id TEXT NOT NULL, source_url TEXT NOT NULL, sha256 TEXT NOT NULL,
        phase TEXT NOT NULL, section TEXT NOT NULL, block_id TEXT, caption_id TEXT, media_token TEXT,
        PRIMARY KEY(document_id, source_url))''')
    db.execute('CREATE TABLE IF NOT EXISTS doc_image_rate (id INTEGER PRIMARY KEY CHECK(id=1), next_at REAL NOT NULL)')
    db.commit()
    return db


def _change(db, row, phase, **fields):
    assignments = ', '.join(key + '=?' for key in fields)
    sql = 'UPDATE doc_image SET phase=?' + (', ' + assignments if assignments else '')
    cursor = db.execute(sql + ' WHERE document_id=? AND source_url=? AND sha256=? AND phase=?',
                        [phase, *fields.values(), row['document_id'], row['source_url'], row['sha256'], row['phase']])
    db.commit()
    if cursor.rowcount != 1:
        raise RuntimeError('该原图正由另一请求处理，请只读核对后重试')
    return {**dict(row), **fields, 'phase': phase}


def _index(blocks, section):
    if not section:
        return len(blocks)
    headings = [block for block in blocks if doc_tools._plain(doc_tools._heading_text(block)) == doc_tools._plain(section)]
    if len(headings) != 1:
        raise ValueError('指定章节不存在或标题重复，请先读取文档核对唯一标题')
    return doc_tools.section_range(blocks, section)[1]


def _pace_create(db):
    """Reserve creation slots across workers below Feishu's three-per-second limit."""
    db.execute('BEGIN IMMEDIATE')
    previous = db.execute('SELECT next_at FROM doc_image_rate WHERE id=1').fetchone()
    now = time.time()
    at = max(now, previous['next_at'] if previous else now)
    db.execute('INSERT OR REPLACE INTO doc_image_rate VALUES(1,?)', (at + 0.36,))
    db.commit()
    if at > now:
        time.sleep(at - now)


def _caption(source, caption):
    elements = []
    if caption:
        elements.append({'text_run': {'content': caption + '\n'}})
    elements.append({'text_run': {'content': '原始附件', 'text_element_style': {'link': {'url': source}}}})
    return {'block_type': 2, 'text': {'elements': elements}}


def _block(doc, block_id):
    value = doc_tools._call('GET', f'/docx/v1/documents/{doc}/blocks/{_token(block_id)}', allow_redirects=False)
    block = value.get('block') or {}
    if block.get('block_id') != block_id or block.get('block_type') != 27:
        raise RuntimeError('图片块已删除或变更，未覆盖现有文档，请核对')
    return block


def _revision(doc):
    document = doc_tools._call('GET', f'/docx/v1/documents/{doc}', allow_redirects=False).get('document') or {}
    revision = document.get('revision_id')
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise RuntimeError('飞书未返回可核对的文档版本，未提交图片块修改')
    return revision


def _verify(db, row):
    block = _block(row['document_id'], row['block_id'])
    actual = (block.get('image') or {}).get('token')
    if not actual:
        if row['phase'] == 'verified':
            raise RuntimeError('原图片块已清空，保留他人修改，不再声明验证通过')
        return None
    if row['media_token'] and actual != row['media_token']:
        raise RuntimeError('图片块素材已被更改，未覆盖他人修改')
    if _media_digest(actual) != row['sha256']:
        raise RuntimeError('飞书图片与 ERP 原图 SHA-256 不一致，不能宣称原图已嵌入')
    if row['phase'] not in ('content_verified', 'verified'):
        row = _change(db, row, 'content_verified', media_token=actual)
    return row


def _one(db, doc, source, caption, section):
    content, metadata = _download_source(source)
    row = db.execute('SELECT * FROM doc_image WHERE document_id=? AND source_url=?', (doc, source)).fetchone()
    reused = row is not None
    if row and row['sha256'] != metadata['sha256']:
        raise ValueError('同一来源链接的原图内容已经变化，保留原有图片；请使用新的原图链接明确新增')
    if row and row['section'] != section:
        raise ValueError('该原图已按其他章节位置登记，未移动或重复插入；请核对原章节')
    if row and row['block_id']:
        verified = _verify(db, row)
        if verified:
            row = verified
    if not row:
        _pace_create(db)
        revision = _revision(doc)
        index = _index(doc_tools._children(doc), section)
        try:
            db.execute('INSERT INTO doc_image(document_id,source_url,sha256,phase,section) VALUES(?,?,?,?,?)',
                       (doc, source, metadata['sha256'], 'creating', section))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            raise RuntimeError('该原图已开始处理，请只读核对后重试') from None
        row = {'document_id': doc, 'source_url': source, 'sha256': metadata['sha256'], 'phase': 'creating',
               'section': section, 'block_id': None, 'caption_id': None, 'media_token': None}
        client_token = str(uuid.uuid5(uuid.NAMESPACE_URL, doc + '\n' + source + '\n' + metadata['sha256']))
        value = doc_tools._call('POST', f'/docx/v1/documents/{doc}/blocks/{doc}/children?client_token={client_token}&document_revision_id={revision}',
                               json={'index': index, 'children': [{'block_type': 27, 'image': {}},
                                                                 _caption(source, caption)]},
                               allow_redirects=False)
        children = value.get('children') or []
        if len(children) != 2 or children[0].get('block_type') != 27 or children[1].get('block_type') != 2:
            raise RuntimeError('创建图片块没有取得完整回执，保留待核状态，不重复插入')
        row = _change(db, row, 'created', block_id=_token(children[0].get('block_id')),
                      caption_id=_token(children[1].get('block_id')))
    if row['phase'] == 'created':
        row = _change(db, row, 'uploading')
        media_token = _upload(doc, row['block_id'], content, metadata)
        row = _change(db, row, 'uploaded', media_token=media_token)
    if row['phase'] == 'uploaded':
        revision = _revision(doc)
        current = _block(doc, row['block_id'])
        if (current.get('image') or {}).get('token'):
            row = _verify(db, row)
        else:
            row = _change(db, row, 'replacing')
            client_token = str(uuid.uuid5(uuid.NAMESPACE_URL, doc + '\n' + row['block_id'] + '\n' + row['media_token']))
            doc_tools._call('PATCH', f"/docx/v1/documents/{doc}/blocks/{row['block_id']}?client_token={client_token}&document_revision_id={revision}",
                            json={'replace_image': {'token': row['media_token']}}, allow_redirects=False)
    if row['phase'] == 'replacing':
        row = _verify(db, row) or row
    if row['phase'] not in ('content_verified', 'verified'):
        raise RuntimeError('图片写入结果待核实（' + row['phase'] + '），未重复写入；请读取文档及持久回执核对')
    return {'source_url': source, 'block_id': row['block_id'], 'caption_id': row['caption_id'],
            'file_token': row['media_token'], 'sha256': metadata['sha256'], 'bytes': metadata['size'],
            'verified': True, 'reused': reused, 'caption': caption}


def _positions(doc, receipts, section):
    """Confirm each image and source caption remain together in the requested order and section."""
    blocks = doc_tools._children(doc)
    end = _index(blocks, section)
    start = doc_tools.section_range(blocks, section)[0] + 1 if section else 0
    previous = start - 1
    for receipt in receipts:
        positions = [i for i, block in enumerate(blocks) if block.get('block_id') == receipt['block_id']]
        if len(positions) != 1:
            raise RuntimeError('已上传图片不在原文档位置，未移动或重建图片')
        index = positions[0]
        if not start <= index < end - 1 or index <= previous or blocks[index + 1].get('block_id') != receipt['caption_id']:
            raise RuntimeError('图片或图注已被移动、顺序或章节不符，未改动他人内容')
        if (blocks[index].get('image') or {}).get('token') != receipt['file_token']:
            raise RuntimeError('最终核对发现图片素材已变化，不能声明验证通过')
        elements = (blocks[index + 1].get('text') or {}).get('elements') or []
        if not any((element.get('text_run') or {}).get('text_element_style', {}).get('link', {}).get('url') == receipt['source_url']
                   for element in elements):
            raise RuntimeError('图片原始附件链接已被修改，未覆盖图注')
        actual_caption = ''.join((element.get('text_run') or {}).get('content', '') for element in elements
                                 if (element.get('text_run') or {}).get('text_element_style', {}).get('link', {}).get('url') != receipt['source_url']).strip()
        if receipt.get('caption') is not None and receipt['caption'] != actual_caption:
            raise RuntimeError('图注内容与本次要求不符，未覆盖原图注')
        receipt['caption'] = actual_caption
        previous = index


def _confirm_positions(db, doc, receipts, section):
    _positions(doc, receipts, section)
    for receipt in receipts:
        row = db.execute('SELECT * FROM doc_image WHERE document_id=? AND source_url=?',
                         (doc, receipt['source_url'])).fetchone()
        if row['phase'] == 'content_verified':
            _change(db, row, 'verified')


def _preflight(args, require_summary=True):
    images = args.get('images')
    section, summary = args.get('section') or '', args.get('summary') or ''
    if (not isinstance(images, list) or not 1 <= len(images) <= 10 or not isinstance(section, str)
            or len(section) > 200 or not isinstance(summary, str) or (require_summary and not summary.strip()) or len(summary) > 1000):
        raise ValueError('需提供1至10张原图、有效章节和变更摘要')
    sources = []
    for image in images:
        if not isinstance(image, dict) or not isinstance(image.get('caption', ''), str) or len(image.get('caption', '')) > 1000:
            raise ValueError('图片图注无效')
        sources.append((_source_url(image.get('url')), image['caption'].strip() if 'caption' in image else None))
    if len({url for url, _caption_text in sources}) != len(sources):
        raise ValueError('同一次请求不能重复列入同一张原图')
    return sources, section.strip(), summary.strip()


def insert(args):
    """Append original images at a unique section's end; retries reuse verified blocks."""
    sources, section, summary = _preflight(args)
    with closing(_database()) as db:
        doc = None
        before = {}
        try:
            doc = doc_tools._document(args.get('url'))
            before = {source: db.execute('SELECT phase FROM doc_image WHERE document_id=? AND source_url=?',
                                         (doc, source)).fetchone() for source, _caption_text in sources}
            _index(doc_tools._children(doc), section)
            receipts = [_one(db, doc, source, caption, section) for source, caption in sources]
            _confirm_positions(db, doc, receipts, section)
        except Exception as error:
            uncertain = False
            if doc is not None:
                for source, _caption_text in sources:
                    rows = db.execute('SELECT phase FROM doc_image WHERE source_url=? AND document_id=?',
                                      (source, doc)).fetchall()
                    original = before.get(source)
                    if any(row['phase'] != 'verified' or not original or original['phase'] != 'verified' for row in rows):
                        uncertain = True
            raise DocImageError(str(error), effect_state='unknown' if uncertain else 'not_started') from None
    return {'ok': True, 'verified': True, 'url': args['url'], 'document_id': doc, 'section': section,
            'changed': '「' + section + '」一节末尾' if section else '文末',
            'images': receipts, 'summary': summary, 'note': doc_tools._NOTE}


def receipt(args):
    """Read original bytes and existing blocks only; a pending receipt never initiates a remote write."""
    sources, section, _summary = _preflight(args, require_summary=False)
    images, failures = [], []
    with closing(_database()) as db:
        doc = doc_tools._document(args.get('url'))
        for source, caption in sources:
            row = db.execute('SELECT * FROM doc_image WHERE document_id=? AND source_url=?', (doc, source)).fetchone()
            item = {'source_url': source, 'verified': False, 'caption': caption,
                    'sha256': row['sha256'] if row else None, 'block_id': row['block_id'] if row else None,
                    'caption_id': row['caption_id'] if row else None, 'file_token': row['media_token'] if row else None}
            try:
                _content, metadata = _download_source(source)
                item['sha256'] = metadata['sha256']
                if not row:
                    raise RuntimeError('尚无该原图的持久写入回执')
                if row['sha256'] != metadata['sha256'] or row['section'] != section:
                    raise RuntimeError('原图内容或登记章节与本次请求不同')
                if not row['block_id']:
                    raise RuntimeError('创建回执未知，需只读核对占位图片块')
                confirmed = _verify(db, row)
                if not confirmed:
                    raise RuntimeError('图片块尚无可核对的素材，未执行上传或替换')
                item.update(verified=True, file_token=confirmed['media_token'])
            except Exception as error:
                item['reason'] = str(error)
                failures.append(str(error))
            images.append(item)
        if not failures:
            try:
                _confirm_positions(db, doc, images, section)
            except Exception as error:
                failures.append(str(error))
    return {'ok': not failures, 'verified': not failures, 'state': 'pending' if failures else 'verified',
            'url': args['url'], 'document_id': doc, 'section': section, 'images': images,
            'reason': '；'.join(dict.fromkeys(failures))}


def execute(name, args, actor=None):
    """Dispatch the image-only document operation after the caller's policy checks."""
    if name == 'insert_feishu_doc_images':
        return insert(args)
    if name == 'get_feishu_doc_images':
        return receipt(args)
    raise ValueError('未知图片文档工具')
