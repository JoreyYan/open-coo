"""Read exact, same-conversation Feishu resources, including encrypted SOP workbooks and image text."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
import hashlib
import json
import os
import posixpath
import re
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZipFile
import requests
import feishu
import ingest


def ocr(data):
    """Recognize image annotations locally; an unavailable reader is an explicit failure."""
    from PIL import Image
    with Image.open(BytesIO(data)) as image:
        if image.width * image.height > 40000000:
            raise ValueError('图片像素过大，请提供较小的原图')
        image.load()
        if max(image.size) < 1600:
            image = image.resize((image.width * 3, image.height * 3))
        image.thumbnail((3000, 3000))
        with tempfile.TemporaryDirectory(prefix='soai-ocr-') as folder:
            path = Path(folder, 'source.png')
            image.convert('RGB').save(path)
            try:
                value = subprocess.run([os.getenv('COO_OCR_COMMAND', 'tesseract'), str(path), 'stdout',
                    '-l', os.getenv('COO_OCR_LANG', 'chi_sim+chi_tra+eng'), '--psm', '11'],
                    capture_output=True, timeout=90, check=True)
            except (OSError, subprocess.SubprocessError) as error:
                raise ValueError('图片文字识别失败，尚未读取图片内容：' + type(error).__name__) from error
    return value.stdout.decode('utf-8').strip()


def sheet_drawings(archive):
    """Resolve worksheet drawing parts, including editable SOP annotation text."""
    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
          'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
    def relationships(part):
        path = posixpath.join(posixpath.dirname(part), '_rels', posixpath.basename(part) + '.rels')
        if path not in archive.namelist():
            return {}
        return {r.attrib['Id']: posixpath.normpath(posixpath.join(posixpath.dirname(part), r.attrib['Target']))
                if not r.attrib['Target'].startswith('/') else r.attrib['Target'].lstrip('/')
                for r in ET.fromstring(archive.read(path)) if r.attrib.get('TargetMode') != 'External'}
    sheets = relationships('xl/workbook.xml')
    drawings = {}
    for sheet in ET.fromstring(archive.read('xl/workbook.xml')).findall('s:sheets/s:sheet', ns):
        part = sheets[sheet.attrib['{' + ns['r'] + '}id']]
        drawings[sheet.attrib['name']] = [p for p in relationships(part).values() if '/drawings/' in p]
    return drawings, relationships


def image_locations(archive):
    """Map workbook images to sheet names through the Office relationship graph."""
    drawings, relationships = sheet_drawings(archive)
    locations = {}
    for name, parts in drawings.items():
        for drawing in parts:
            for resource in relationships(drawing).values():
                if resource.startswith('xl/media/'):
                    locations.setdefault(resource, []).append(name)
    return locations


OLE2 = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'


def matching(lines, query):
    """Keep the lines around each query hit (two above, two below); without a query keep everything."""
    if not query:
        return lines
    hits = [i for i, line in enumerate(lines) if query.casefold() in line.casefold()]
    return [lines[j] for j in sorted({j for i in hits for j in range(max(0, i-2), min(len(lines), i+3))})]


def workbook_kind(data):
    """A file named .xls may hold an Excel 97-2003 workbook or a newer (possibly encrypted) one."""
    if data.startswith(b'PK'):
        return '.xlsx'
    if not data.startswith(OLE2):
        raise ValueError('文件扩展名是.xls，但内容不是Excel工作簿（可能是网页或文本导出），请上传者另存为.xlsx后重新发送')
    import msoffcrypto
    try:
        office = msoffcrypto.OfficeFile(BytesIO(data))
    except Exception as error:
        raise ValueError('无法识别该.xls工作簿：' + type(error).__name__) from error
    return '.xls' if getattr(office, 'format', '') == 'xls97' else '.xlsx'


def document_kind(data):
    """A file named .doc may hold an OOXML .docx (plain or encrypted) or a legacy Word 97-2003 document."""
    if data.startswith(b'PK'):
        return '.docx'
    if data.startswith(OLE2):
        import msoffcrypto
        try:
            office = msoffcrypto.OfficeFile(BytesIO(data))
        except Exception:
            office = None
        if getattr(office, 'format', '') == 'ooxml':
            return '.docx'
    raise ValueError('暂不支持旧版.doc（Word 97-2003或网页导出）格式，请上传者另存为.docx或PDF后重新发送')


def _docx_elements(node, target_tag):
    """Yield logical child elements matching target_tag, unwrapping content controls and tracked insertions."""
    for child in node:
        tag = child.tag.rsplit('}', 1)[-1]
        if tag == 'del':
            continue
        if tag == target_tag:
            yield child
        elif tag in ('sdt', 'sdtContent', 'ins', 'customXml', 'smartTag'):
            yield from _docx_elements(child, target_tag)


def _docx_inline(node, boxes, table_no):
    """Extract rendered inline text from a Word paragraph while skipping field instructions and deleted runs."""
    tag = node.tag.rsplit('}', 1)[-1]
    if tag in ('del', 'instrText', 'delText', 'pPr', 'tblPr', 'trPr', 'tcPr'):
        return ''
    if tag == 'txbxContent':
        boxes.extend(_docx_blocks(node, table_no))
        return ''
    if tag == 'AlternateContent':
        choice = next((c for c in node if c.tag.rsplit('}', 1)[-1] == 'Choice'), None)
        target = choice if choice is not None else next((c for c in node if c.tag.rsplit('}', 1)[-1] == 'Fallback'), None)
        return _docx_inline(target, boxes, table_no) if target is not None else ''
    if tag == 't':
        return node.text or ''
    if tag == 'tab':
        return '\t'
    if tag in ('br', 'cr'):
        return '\n'
    return ''.join(_docx_inline(child, boxes, table_no) for child in node)


def _docx_blocks(container, table_no):
    """Walk Word block elements in exact reading order (paragraphs, tables, content controls, textboxes)."""
    w_ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    lines = []
    for child in container:
        tag = child.tag.rsplit('}', 1)[-1]
        if tag == 'del':
            continue
        if tag == 'p':
            boxes = []
            raw = _docx_inline(child, boxes, table_no)
            for line in raw.splitlines():
                cleaned = line.strip()
                if cleaned:
                    lines.append(cleaned)
            lines.extend(boxes)
        elif tag == 'tbl':
            table_no[0] += 1
            tno = table_no[0]
            rno = 0
            for tr in _docx_elements(child, 'tr'):
                if tr.find(f'{w_ns}trPr/{w_ns}del') is not None:
                    continue
                rno += 1
                cells = [' ; '.join(_docx_blocks(tc, table_no)) for tc in _docx_elements(tr, 'tc')]
                if any(c.strip() for c in cells):
                    lines.append(f'表格{tno}行{rno}: ' + ' | '.join(cells))
        elif tag == 'AlternateContent':
            choice = next((c for c in child if c.tag.rsplit('}', 1)[-1] == 'Choice'), None)
            target = choice if choice is not None else next((c for c in child if c.tag.rsplit('}', 1)[-1] == 'Fallback'), None)
            if target is not None:
                lines.extend(_docx_blocks(target, table_no))
        elif tag in ('sdt', 'sdtContent', 'ins', 'customXml', 'smartTag', 'body', 'hdr', 'ftr'):
            lines.extend(_docx_blocks(child, table_no))
    return lines


def docx_lines(archive):
    """Extract deduplicated headers, ordered body blocks, notes/comments, and footers from a .docx archive."""
    w_ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    names = set(archive.namelist())
    if 'word/document.xml' not in names:
        raise ValueError('无法识别该.docx文档：缺少正文部件')
    lines = []
    seen_headers = set()
    for part in sorted(n for n in names if re.fullmatch(r'word/header\d+\.xml', n)):
        for line in _docx_blocks(ET.fromstring(archive.read(part)), [0]):
            if line not in seen_headers:
                seen_headers.add(line)
                lines.append('页眉: ' + line)
    doc_root = ET.fromstring(archive.read('word/document.xml'))
    body = doc_root.find(f'{w_ns}body')
    table_no = [0]
    lines.extend(_docx_blocks(body if body is not None else doc_root, table_no))
    for part, label in (('word/footnotes.xml', '脚注'), ('word/endnotes.xml', '尾注'), ('word/comments.xml', '批注')):
        if part not in names:
            continue
        for note in ET.fromstring(archive.read(part)):
            if note.attrib.get(f'{w_ns}type') in ('separator', 'continuationSeparator'):
                continue
            text = ' ; '.join(_docx_blocks(note, table_no)).strip()
            if text:
                lines.append(f'{label}: {text}')
    seen_footers = set()
    for part in sorted(n for n in names if re.fullmatch(r'word/footer\d+\.xml', n)):
        for line in _docx_blocks(ET.fromstring(archive.read(part)), [0]):
            if line not in seen_footers:
                seen_footers.add(line)
                lines.append('页脚: ' + line)
    return lines


def format_sections(code):
    """Split an Excel number format into its ;-separated sections (positive;negative;zero;text)."""
    sections, current, quoted, escaped = [], '', False, False
    for ch in code:
        if escaped:
            escaped = False
        elif ch == '\\':
            escaped = True
        elif ch == '"':
            quoted = not quoted
        elif ch == ';' and not quoted:
            sections.append(current); current = ''
            continue
        current += ch
    return sections + [current]


def formatted_number(code, value):
    """Show a number the way its Excel number format does: decimal places, thousands, %, E, literal text.

    Returns None for formats this does not cover (General, conditions, fractions, text), so the caller
    falls back to the plain value rather than guessing.
    """
    if not code.strip() or 'general' in code.lower():
        return None
    sections = format_sections(code)
    section, sign = sections[0], ''
    if value < 0 and len(sections) > 1:
        section, value = sections[1], -value
    elif value == 0 and len(sections) > 2:
        section = sections[2]
    elif value < 0:
        sign, value = '-', -value
    before, pattern, after, percents, i = [], '', [], 0, 0
    out = before
    while i < len(section):
        ch = section[i]
        number = ch in '0#?.,' or (ch in 'Ee' and pattern and section[i + 1:i + 2] in ('+', '-'))
        if pattern and not number:
            out = after
        if ch == '"':
            end = section.find('"', i + 1)
            if end < 0:
                return None
            out.append(section[i + 1:end]); i = end + 1
        elif ch == '\\':
            out.append(section[i + 1:i + 2]); i += 2
        elif ch in '_*':  # padding and fill characters only align columns
            i += 2
        elif ch == '[':
            end = section.find(']', i)
            if end < 0 or section[i + 1:i + 2] in ('<', '>', '='):
                return None
            if section[i + 1:i + 2] == '$':  # currency such as [$¥-804]
                out.append(section[i + 2:end].split('-')[0])
            i = end + 1
        elif number:
            if out is after and ch in '0#?.':  # a second number block, e.g. a fraction or phone format
                return None
            if out is after:
                out.append(ch); i += 1; continue
            step = 2 if ch in 'Ee' else 1
            pattern += section[i:i + step]; i += step
        elif ch == '@':
            return None
        else:
            if ch == '%':
                percents += 1
            out.append(ch); i += 1
    if not pattern:
        return sign + ''.join(before) if section else ''
    value *= 100 ** percents
    mantissa, _, exponent = pattern.upper().partition('E')
    whole_part, _, fraction = mantissa.partition('.')
    stripped = whole_part.rstrip(',')
    value /= 1000 ** (len(whole_part) - len(stripped))  # trailing commas scale by thousands
    digits, places = re.sub('[^0#?]', '', stripped), re.sub('[^0#?]', '', fraction)
    if exponent:
        text = f'{value:.{len(places)}E}'
        if exponent.startswith('-'):
            text = text.replace('E+', 'E')
    else:
        try:
            text = str(Decimal(repr(value)).quantize(Decimal(1).scaleb(-len(places)), ROUND_HALF_UP))
        except InvalidOperation:
            return None
        whole, _, decimals = text.partition('.')
        decimals = decimals.rstrip('0').ljust(len(places.rstrip('#?')), '0')
        if whole == '0' and '0' not in digits:
            whole = ''
        elif ',' in stripped:
            whole = f'{int(whole):,}'
        else:
            whole = whole.zfill(digits.count('0'))
        text = whole + ('.' + decimals if decimals else '')
    return sign + ''.join(before) + text + ''.join(after)


def cell_text(book, cell):
    """Show an Excel 97-2003 cell the way the sheet displays it: number formats, dates and error values."""
    import xlrd
    kind, value = cell.ctype, cell.value
    if kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return ''
    if kind == xlrd.XL_CELL_TEXT:
        return value
    if kind == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(value, '#ERROR')
    if kind == xlrd.XL_CELL_BOOLEAN:
        return 'TRUE' if value else 'FALSE'
    if kind == xlrd.XL_CELL_DATE:
        try:
            moment = xlrd.xldate_as_datetime(value, book.datemode)
        except (ValueError, OverflowError, xlrd.xldate.XLDateError):
            return str(value)
        return moment.date().isoformat() if not (moment.hour or moment.minute or moment.second) else moment.isoformat(sep=' ')
    style = book.format_map.get(book.xf_list[cell.xf_index].format_key) if cell.xf_index is not None else None
    code = style.format_str if style else ''
    shown = formatted_number(code, value) if code else None
    if shown is not None:
        return shown
    if '%' in code:
        return f'{value * 100:.2f}%'
    return str(int(value)) if float(value).is_integer() else str(round(value, 10))


def legacy_drawings(data):
    """True when an Excel 97-2003 workbook holds pictures, charts or shapes.

    Excel writes them as MsoDrawingGroup/MsoDrawing records (0x00EB/0x00EC); older writers use IMDATA (0x007F).
    """
    import olefile
    with olefile.OleFileIO(BytesIO(data)) as ole:
        stream = ole.openstream('Workbook').read() if ole.exists('Workbook') else b''
    position = 0
    while position + 4 <= len(stream):
        record, size = struct.unpack_from('<HH', stream, position)
        if record in (0x00EB, 0x00EC, 0x007F):
            return True
        position += 4 + size
    return False


def legacy_sheets(data, password, query, sheet_name):
    """Read every cell of an Excel 97-2003 workbook, decrypting it first when it is password protected."""
    import xlrd
    decrypted = False
    # xlrd itself reports encryption; only then is msoffcrypto needed (its own check misreads some plain files).
    try:
        book = xlrd.open_workbook(file_contents=data, formatting_info=True, on_demand=True)
    except xlrd.XLRDError as error:
        if 'encrypted' not in str(error).lower():
            raise ValueError('无法读取该.xls工作簿：' + str(error)) from error
        if not password:
            raise ValueError('工作簿需要密码，请读取同群上下文或向上传同事核实') from error
        import msoffcrypto
        office = msoffcrypto.OfficeFile(BytesIO(data))
        try:
            office.load_key(password=password)
        except msoffcrypto.exceptions.InvalidKeyError as wrong:
            raise ValueError('工作簿密码不正确，请向上传同事核实') from wrong
        output = BytesIO()
        office.decrypt(output)
        data, decrypted = output.getvalue(), True
        book = xlrd.open_workbook(file_contents=data, formatting_info=True, on_demand=True)
    try:
        names = book.sheet_names()
        if sheet_name and sheet_name not in names:
            raise ValueError('工作表不存在：' + sheet_name)
        parts = []
        for name in names:
            if sheet_name and name != sheet_name:
                continue
            sheet = book.sheet_by_name(name)
            lines = []
            for row in range(sheet.nrows):
                values = [v for v in (cell_text(book, sheet.cell(row, col)) for col in range(sheet.ncols)) if v != '']
                lines.append(f'单元格行{row+1}: ' + ' / '.join(values) if values else '')
            lines = matching(lines, query)
            if any(lines):
                parts.append({'sheet': name, 'text': '\n'.join(line for line in lines if line)})
            book.unload_sheet(name)
    finally:
        book.release_resources()
    return names, parts, decrypted, legacy_drawings(data)


def extract(data, filename, password='', image_offset=0, text_offset=0, query='', sheet_name='', ocr_images=True):
    """Return text and paged image OCR, preserving incompleteness instead of claiming an unread file is understood."""
    result = {'file_name': filename, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}
    limit = int(os.getenv('COO_ATTACHMENT_TEXT_CHARS', '60000'))
    if limit < 1000 or text_offset < 0 or image_offset < 0:
        raise ValueError('读取上限或分页位置不正确')
    suffix = Path(filename).suffix.lower()
    if suffix == '.xls':
        suffix = workbook_kind(data)
    elif suffix == '.doc':
        suffix = document_kind(data)
    if suffix == '.xls':
        names, parts, decrypted, drawings = legacy_sheets(data, password, query, sheet_name)
        if decrypted:
            result['decrypted'] = True
        if drawings:
            result.update(images_unread=True,
                          image_note='该.xls含图片、图表或图形，只读取了单元格文字，图上的内容未读；需要时请上传者另存为.xlsx。')
        result.update(sheets=parts, sheet_names=names, query=query or None, sheet_name=sheet_name or None,
                      image_count=0, image_text=[], next_image_offset=None)
    elif suffix == '.xlsx':
        import msoffcrypto
        import openpyxl
        if not data.startswith(b'PK'):
            office = msoffcrypto.OfficeFile(BytesIO(data))
            if not password:
                raise ValueError('工作簿需要密码，请读取同群上下文或向上传同事核实')
            office.load_key(password=password, verify_password=True)
            decrypted = BytesIO()
            office.decrypt(decrypted)
            data = decrypted.getvalue()
            result['decrypted'] = True
        with ZipFile(BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > int(os.getenv('COO_ATTACHMENT_EXPANDED_BYTES', '536870912')):
                raise ValueError('工作簿解压后超过读取上限')
            book = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True)
            parts = []
            names = book.sheetnames
            drawings, _ = sheet_drawings(archive)
            if sheet_name and sheet_name not in names:
                book.close()
                raise ValueError('工作表不存在：' + sheet_name)
            try:
                for sheet in book:
                    if sheet_name and sheet.title != sheet_name:
                        continue
                    lines = [f'单元格行{i+1}: '+ ' / '.join(str(v) for v in row if v is not None)
                             if any(v is not None for v in row) else '' for i,row in enumerate(sheet.iter_rows(values_only=True))]
                    for drawing in drawings.get(sheet.title, []):
                        root = ET.fromstring(archive.read(drawing))
                        annotations = [''.join(p.itertext()) for p in root.iter()
                                       if p.tag in ('{http://schemas.openxmlformats.org/drawingml/2006/main}p',
                                                    '{http://www.w3.org/1999/xhtml}div')]
                        lines.extend(f'图示段{i+1}: '+a for i,a in enumerate(annotations) if a.strip())
                    lines = matching(lines, query)
                    if any(lines):
                        parts.append({'sheet': sheet.title, 'text': '\n'.join(line for line in lines if line)})
            finally:
                book.close()
            images = sorted(n for n in archive.namelist() if n.startswith('xl/media/') and Path(n).suffix.lower() in ('.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff'))
            locations = image_locations(archive)
            matched_sheets = {p['sheet'] for p in parts}
            if sheet_name or query:
                images = [n for n in images if any(s in matched_sheets or s == sheet_name for s in locations.get(n, []))]
            page = int(os.getenv('COO_ATTACHMENT_OCR_PAGE_SIZE', '8'))
            if page < 1 or page > 32:
                raise ValueError('COO_ATTACHMENT_OCR_PAGE_SIZE must be between 1 and 32')
            selected = images[image_offset:image_offset+page] if ocr_images else []
            result.update(sheets=parts, sheet_names=names, query=query or None, sheet_name=sheet_name or None,
                          image_count=len(images), image_text=[{'resource': n, 'sheets': locations.get(n, []), 'text': ocr(archive.read(n))} for n in selected],
                          next_image_offset=image_offset+len(selected) if image_offset+len(selected)<len(images) else None)
    elif suffix == '.docx':
        import msoffcrypto
        if not data.startswith(b'PK'):
            if not data.startswith(OLE2):
                raise ValueError('无法识别该.docx文档：文件内容不是有效的Word文档')
            if not password:
                raise ValueError('文档需要密码，请读取同群上下文或向上传同事核实')
            office = msoffcrypto.OfficeFile(BytesIO(data))
            try:
                office.load_key(password=password, verify_password=True)
                decrypted = BytesIO()
                office.decrypt(decrypted)
            except msoffcrypto.exceptions.InvalidKeyError as wrong:
                raise ValueError('文档密码不正确，请向上传同事核实') from wrong
            data = decrypted.getvalue()
            result['decrypted'] = True
        with ZipFile(BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > int(os.getenv('COO_ATTACHMENT_EXPANDED_BYTES', '536870912')):
                raise ValueError('文档解压后超过读取上限')
            lines = matching(docx_lines(archive), query)
            raster_exts = ('.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff')
            media = sorted(n for n in archive.namelist() if n.startswith('word/media/') and not n.endswith('/'))
            images = [n for n in media if Path(n).suffix.lower() in raster_exts]
            unsupported_media = [n for n in media if Path(n).suffix.lower() not in raster_exts]
            page = int(os.getenv('COO_ATTACHMENT_OCR_PAGE_SIZE', '8'))
            if page < 1 or page > 32:
                raise ValueError('COO_ATTACHMENT_OCR_PAGE_SIZE must be between 1 and 32')
            selected = images[image_offset:image_offset+page] if ocr_images else []
            if unsupported_media:
                result.update(images_unread=True,
                              image_note='该.docx含矢量图或嵌入式对象（如EMF/WMF），只读取了正文、表格与位图OCR，矢量图内文字未读；需要时请另存为PDF。')
            result.update(text='\n'.join(line for line in lines if line), query=query or None,
                          image_count=len(images),
                          image_text=[{'resource': n, 'text': ocr(archive.read(n))} for n in selected],
                          next_image_offset=image_offset+len(selected) if image_offset+len(selected)<len(images) else None)
    elif suffix in ('.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff'):
        try:
            result['text'] = ocr(data)
        except ValueError as error:
            result.update(text='', ocr_error=str(error))
        result.update(method='ocr', visual_complete=False,
                      visual_instruction='OCR只读取文字，不能判断照片中的损伤、固定状态或电气性能。')
    elif suffix == '.pdf':
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(password):
            raise ValueError('PDF密码不正确或未提供')
        result['text'] = '\n'.join(page.extract_text() or '' for page in reader.pages)
        result['image_only_pages'] = [i+1 for i,p in enumerate(reader.pages) if not (p.extract_text() or '').strip()]
    elif suffix in ('.txt', '.csv', '.md'):
        result['text'] = data.decode('utf-8-sig')
    else:
        raise ValueError('尚未支持该附件格式，不能声称已经阅读')
    # Text and image cursors are independent: reading image pages must not silently skip text.
    texts = result.get('sheets', [{'text': result.get('text', '')}])
    total = sum(len(p['text']) for p in texts)
    remaining, skip = limit // 2, text_offset
    for part in texts:
        text = part['text']
        start = min(skip, len(text)); skip -= start
        part['text'] = text[start:start+remaining]
        remaining -= len(part['text'])
    if 'sheets' not in result:
        result['text'] = texts[0]['text']
    consumed = limit // 2 - remaining
    result['text_chars'] = total
    result['next_text_offset'] = text_offset + consumed if text_offset + consumed < total else None
    result['complete'] = (result['next_text_offset'] is None and result.get('next_image_offset') is None
                          and not result.get('image_only_pages') and not result.get('images_unread'))
    result['coverage'] = 'matching_sections' if query or sheet_name else 'whole_attachment'
    result['instruction'] = '按next_text_offset和next_image_offset分别续读；query只覆盖匹配文字及相关工作表图片，不代表全附件已读。'
    return result


def read(args, chat_ids):
    """Resolve resources from Feishu itself, retaining exact message and group authorization when indexing lagged."""
    response = requests.get(feishu._FS + '/im/v1/messages/' + args['message_id'], headers=feishu._h(), timeout=30)
    response.raise_for_status()
    value = response.json()
    if value.get('code') != 0:
        raise ValueError('无法读取原文件消息：' + str(value.get('code')))
    message = next((m for m in (value.get('data') or {}).get('items', []) if m.get('message_id') == args['message_id']), None)
    if not message or message.get('deleted') or message.get('chat_id') not in chat_ids:
        raise ValueError('附件不存在、已撤回或不属于当前允许的群')
    row = ingest.normalize(message, message['chat_id'], None, {})
    files = [f for f in row['files'] if (not args.get('resource_key') or f['file_key'] == args['resource_key'])
             and (not args.get('file_name') or f['file_name'] == args['file_name'])]
    if len(files) != 1:
        return {'message_id': args['message_id'], 'resources': row['files'], 'complete': False,
                'instruction': '指定准确resource_key读取其中一个附件'}
    file = files[0]
    maximum = int(os.getenv('COO_ATTACHMENT_READ_MAX_BYTES', '104857600'))
    if maximum <= 0:
        raise ValueError('COO_ATTACHMENT_READ_MAX_BYTES must be positive')
    cache_root = os.getenv('COO_ATTACHMENT_CACHE_DIR')
    cache = None
    if cache_root:
        folder = Path(cache_root); folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        cache = folder / hashlib.sha256((args['message_id']+'\0'+file['file_key']).encode()).hexdigest()
    data = cache.read_bytes() if cache and cache.exists() and cache.stat().st_size <= maximum else None
    error = None
    if data is None:
        data, error = feishu.download(args['message_id'], file['file_key'], kind=file['kind'], max_bytes=maximum)
        if data is not None and cache:
            # Revalidated group access above is required even for a cached file.
            capacity = int(os.getenv('COO_ATTACHMENT_CACHE_BYTES', '536870912'))
            entries = sorted((p for p in cache.parent.iterdir() if p.is_file() and len(p.name) == 64
                              and all(c in '0123456789abcdef' for c in p.name)), key=lambda p: p.stat().st_mtime)
            total = sum(p.stat().st_size for p in entries)
            for entry in entries:
                if total + len(data) <= capacity:
                    break
                total -= entry.stat().st_size; entry.unlink(missing_ok=True)
            if len(data) > capacity:
                cache = None
        if data is not None and cache:
            with tempfile.NamedTemporaryFile(dir=cache.parent, delete=False) as output:
                output.write(data); temporary = Path(output.name)
            temporary.chmod(0o600); temporary.replace(cache)
    if data is None:
        raise ValueError('原附件下载失败，尚未读取：' + str(error))
    result = extract(data, file['file_name'], args.get('password') or '', args.get('image_offset') or 0,
                      args.get('text_offset') or 0, args.get('query') or '', args.get('sheet_name') or '',
                      args.get('ocr_images', not bool(args.get('query'))))
    if file['kind'] == 'image':
        import image_reader
        from PIL import Image
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > 40000000:
                raise ValueError('图片像素过大')
            image.thumbnail((2400, 2400))
            output = BytesIO()
            image.convert('RGB').save(output, format='JPEG', quality=95)
        visual = image_reader.inspect(output.getvalue(), question=args.get('question'))
        result['visual'] = visual
        result['visual_complete'] = visual.get('visual_complete') is True
        result['instruction'] += ' 图片视觉与OCR分别核实；visual_complete=false时不能声称看懂图片，但用户原文已交办的异常应先登记并交品质核实。'
    return {'message_id': args['message_id'], 'chat_id': message['chat_id'], **result}
