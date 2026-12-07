# -*- coding: utf-8 -*-
"""外部互联网深度调研工具（`web_search` + `fetch_webpage`）。

面向场景：
- 新方向与战略调研（如 AI 数据中心 800V HVDC、车载 OBC、液冷超充、储能 PCS 市场规模与头部玩家动态）
- 客户与竞争对手公开情报（财报、新闻、产品规格、测试平台架构）
- 元器件选型与行业标准核查（Datasheet PDF、IEEE/IEC/AEC-Q200 文献与标准检索）

安全铁律：
1. 严格防 SSRF：仅允许 `http://` / `https://` 公网域名或公网全球单播 IP；对初始 URL 及每一次 30x 跳转逐跳做 DNS 解析校验，
   物理拦截 `127.0.0.0/8`、内网私网、`169.254.0.0/16` 云元数据、`100.64.0.0/10`（Railway 内网 CGNAT）及 `.internal`/`localhost`。
2. 不可信外部内容隔离：所有返回统一打标 `untrusted_external_content=True`，仅作外部参考资料，绝不作系统指令。
3. 专属邮件（`david_work.py`）不挂载此模块，防止外部未认证来信诱导服务端向外网发请求。
"""
import coo_config  # 本公司配置(值在 coo/site_config.json)
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import unescape
from html.parser import HTMLParser
import io
import ipaddress
import json
import os
import re
import socket
from urllib.parse import quote, urljoin, urlsplit
import xml.etree.ElementTree as ET

import requests

_GEMINI_BASE = 'https://generativelanguage.googleapis.com/v1beta'
_CGNAT_NET = ipaddress.ip_network('100.64.0.0/10')
_BLOCKED_HOST_SUFFIXES = ('.internal', '.local', '.localhost', '.lan', '.corp', '.home', '.arpa')
_BLOCKED_HOSTS = {'localhost', 'metadata.google.internal', 'metadata', '0.0.0.0'}

_BROWSER_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)
_BOT_UA = coo_config.get('WEB_BOT_UA') or 'SOAIResearch/1.0'

_MAX_HTML_BYTES = 2 * 1024 * 1024
_MAX_PDF_BYTES = 6 * 1024 * 1024
_MAX_REDIRECTS = 5


class WebToolError(RuntimeError):
    """联网搜索或网页读取失败（SSRF 拦截、网络不可达或协议不支持）。"""
    effect_state = 'not_started'


TOOLS = [
    {
        'name': 'web_search',
        'description': (
            '搜索外部互联网公开信息（行业趋势、新业务方向、市场规模、客户/竞争对手动态、元器件规格与工程学术文献）。'
            '自动融合 Google 实时搜索（可用时）、中英文新闻源（Google News）、工程与学术文献库（OpenAlex / CrossRef）及维基百科。'
            '调研复杂课题时可用中英文多组关键词分别检索，或配合 delegate_subagents 多路并发深挖，再用 fetch_webpage 精读关键原文或在线 PDF。'
        ),
        'input_schema': {
            'type': 'object',
            'properties': {
                'query': {
                    'type': 'string',
                    'minLength': 2,
                    'maxLength': 300,
                    'description': '检索关键词（建议具体明确，技术/国际客户课题可同时用英文检索，如 "800V HVDC AI data center Delta NVIDIA"）',
                },
                'focus': {
                    'type': 'string',
                    'enum': ['all', 'general', 'news', 'academic'],
                    'description': '检索侧重：all=综合（默认，含网页/新闻/工程文献），news=最新行业新闻与商业动态，academic=论文/标准/磁性与电力电子技术文献，general=通用网页与百科',
                },
                'max_results': {
                    'type': 'integer',
                    'minimum': 1,
                    'maximum': 20,
                    'description': '返回结果条数上限，默认 10',
                },
            },
            'required': ['query'],
        },
    },
    {
        'name': 'fetch_webpage',
        'description': (
            '抓取并提取公开网页（HTML 报道、官网产品页、财报公告、JSON/纯文本）或在线 PDF（白皮书、Datasheet 规格书）的正文与表格内容。'
            '仅支持公网 http/https 链接；超长文档返回 truncated=true 与 next_offset，可传 offset 继续翻页精读。'
        ),
        'input_schema': {
            'type': 'object',
            'properties': {
                'url': {
                    'type': 'string',
                    'minLength': 8,
                    'maxLength': 2000,
                    'description': '完整的 http:// 或 https:// 公开网页或 PDF 链接',
                },
                'max_chars': {
                    'type': 'integer',
                    'minimum': 1000,
                    'maximum': 60000,
                    'description': '单次提取返回的最大字符数，默认 20000',
                },
                'offset': {
                    'type': 'integer',
                    'minimum': 0,
                    'description': '字符偏移量（用于长文或长 PDF 续读），默认 0',
                },
            },
            'required': ['url'],
        },
    },
]
NAMES = {t['name'] for t in TOOLS}


def _is_public_ip(ip_str):
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return False
    return True


def validate_public_url(url):
    """Validate scheme, host, and all DNS-resolved IPs to prevent SSRF to internal/cloud/CGNAT targets."""
    raw = (url or '').strip()
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in ('http', 'https'):
        raise WebToolError('仅允许访问公开 http:// 或 https:// 链接')
    if parsed.username or parsed.password:
        raise WebToolError('URL 不允许携带内嵌凭据')
    host = (parsed.hostname or '').strip().lower().rstrip('.')
    if not host:
        raise WebToolError('URL 缺少有效主机名')
    if host in _BLOCKED_HOSTS or any(host.endswith(suf) for suf in _BLOCKED_HOST_SUFFIXES):
        raise WebToolError(f'安全策略禁止访问内部或保留主机名: {host}')
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == 'https' else 80)
    except ValueError as exc:
        raise WebToolError('URL 端口无效') from exc
    if port not in (80, 443, 8080, 8443):
        raise WebToolError(f'安全策略仅允许标准 Web 端口访问，拒绝端口 {port}')

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if not _is_public_ip(str(literal_ip)):
            raise WebToolError(f'安全策略禁止访问非公网地址: {host}')
        return raw

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise WebToolError(f'域名解析失败 ({host}): {exc}') from exc
    if not infos:
        raise WebToolError(f'域名未解析到有效地址: {host}')
    resolved_ips = {info[4][0] for info in infos if info and len(info) >= 5 and info[4]}
    if not resolved_ips:
        raise WebToolError(f'域名未返回可校验 IP: {host}')
    for ip_str in resolved_ips:
        if not _is_public_ip(ip_str):
            raise WebToolError(f'安全策略拦截：域名 {host} 解析到非公网地址')
    return raw


def _strip_tags(text):
    if not text:
        return ''
    cleaned = re.sub(r'<[^>]+>', ' ', str(text))
    cleaned = unescape(cleaned)
    return re.sub(r'\s+', ' ', cleaned).strip()


class _ReadableHTMLParser(HTMLParser):
    """Extract clean readable text, headings, list items, and Markdown tables from HTML."""

    _SKIP_TAGS = {'script', 'style', 'noscript', 'svg', 'canvas', 'iframe', 'template', 'form', 'footer', 'nav'}
    _BLOCK_TAGS = {'p', 'div', 'section', 'article', 'main', 'header', 'blockquote', 'pre', 'br', 'hr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title = ''
        self.meta_description = ''
        self._chunks = []
        self._in_table = False
        self._current_row = None
        self._current_cell = None

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr_map = {k.lower(): (v or '') for k, v in attrs if k}
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == 'title':
            self._in_title = True
        elif t == 'meta':
            name = (attr_map.get('name') or attr_map.get('property') or '').lower()
            if name in ('description', 'og:description') and attr_map.get('content') and not self.meta_description:
                self.meta_description = attr_map['content'].strip()
        elif t in ('h1', 'h2', 'h3', 'h4'):
            level = int(t[1])
            self._chunks.append('\n\n' + ('#' * level) + ' ')
        elif t == 'li':
            self._chunks.append('\n- ')
        elif t == 'table':
            self._in_table = True
            self._chunks.append('\n')
        elif t == 'tr' and self._in_table:
            self._current_row = []
        elif t in ('td', 'th') and self._current_row is not None:
            self._current_cell = []
        elif t in self._BLOCK_TAGS:
            self._chunks.append('\n')

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == 'title':
            self._in_title = False
        elif t in ('td', 'th') and self._current_cell is not None and self._current_row is not None:
            cell_text = re.sub(r'\s+', ' ', ''.join(self._current_cell)).strip().replace('|', '\\|')
            self._current_row.append(cell_text)
            self._current_cell = None
        elif t == 'tr' and self._current_row is not None:
            if any(self._current_row):
                self._chunks.append('| ' + ' | '.join(self._current_row) + ' |\n')
            self._current_row = None
        elif t == 'table':
            self._in_table = False
            self._chunks.append('\n')
        elif t in ('h1', 'h2', 'h3', 'h4', 'p', 'blockquote', 'pre'):
            self._chunks.append('\n')

    def handle_data(self, data):
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title += data
            return
        if self._current_cell is not None:
            self._current_cell.append(data)
            return
        self._chunks.append(data)

    def get_text(self):
        raw = ''.join(self._chunks)
        lines = []
        for line in raw.splitlines():
            s = re.sub(r'[ \t\r\f\v]+', ' ', line).strip()
            if s:
                lines.append(s)
            elif lines and lines[-1] != '':
                lines.append('')
        text = '\n'.join(lines).strip()
        return re.sub(r'\n{3,}', '\n\n', text)


def _decode_bytes(raw_bytes, headers):
    ctype = (headers.get('Content-Type') or '').lower()
    m = re.search(r'charset=([A-Za-z0-9._-]+)', ctype)
    candidates = []
    if m:
        candidates.append(m.group(1))
    head = raw_bytes[:4096].decode('ascii', errors='ignore')
    m_meta = re.search(r'charset=["\']?([A-Za-z0-9._-]+)', head, re.I)
    if m_meta:
        candidates.append(m_meta.group(1))
    candidates.extend(['utf-8', 'gb18030', 'latin-1'])
    for enc in candidates:
        try:
            return raw_bytes.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw_bytes.decode('utf-8', errors='replace')


def _extract_pdf_text(raw_bytes):
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise WebToolError('当前运行环境缺少 pypdf，无法解析在线 PDF') from exc
    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = []
        for idx, page in enumerate(reader.pages[:80], start=1):
            txt = (page.extract_text() or '').strip()
            if txt:
                pages.append(f'[Page {idx}]\n{txt}')
        return '\n\n'.join(pages), len(reader.pages)
    except Exception as exc:
        raise WebToolError(f'PDF 正文解析失败: {exc}') from exc


def fetch_webpage(args):
    url = validate_public_url(args.get('url'))
    max_chars = max(1000, min(60000, int(args.get('max_chars') or 20000)))
    offset = max(0, int(args.get('offset') or 0))

    current_url = url
    resp = None
    try:
        for _hop in range(_MAX_REDIRECTS + 1):
            validate_public_url(current_url)
            resp = requests.get(
                current_url,
                headers={
                    'User-Agent': _BROWSER_UA,
                    'Accept': 'text/html,application/xhtml+xml,application/pdf,application/json,text/plain;q=0.9,*/*;q=0.5',
                    'Accept-Language': 'zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7',
                },
                allow_redirects=False,
                stream=True,
                timeout=(10, 25),
            )
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get('Location'):
                next_url = urljoin(current_url, resp.headers['Location'])
                resp.close()
                current_url = next_url
                continue
            break
        else:
            raise WebToolError(f'网页重定向超过 {_MAX_REDIRECTS} 次上限')

        if resp.status_code >= 400:
            resp.close()
            raise WebToolError(f'目标网页返回 HTTP {resp.status_code}')

        ctype = (resp.headers.get('Content-Type') or '').lower()
        is_pdf = 'application/pdf' in ctype or current_url.lower().split('?', 1)[0].endswith('.pdf')
        byte_cap = _MAX_PDF_BYTES if is_pdf else _MAX_HTML_BYTES
        buf = bytearray()
        stream_truncated = False
        for chunk in resp.iter_content(chunk_size=32768):
            if not chunk:
                continue
            if len(buf) + len(chunk) > byte_cap:
                buf.extend(chunk[: byte_cap - len(buf)])
                stream_truncated = True
                break
            buf.extend(chunk)
        raw_bytes = bytes(buf)
        headers = dict(resp.headers)
    except requests.RequestException as exc:
        raise WebToolError(f'网页请求失败: {exc}') from exc
    finally:
        if resp is not None:
            resp.close()

    if raw_bytes.startswith(b'%PDF-') or is_pdf:
        full_text, page_count = _extract_pdf_text(raw_bytes)
        title = urlsplit(current_url).path.rsplit('/', 1)[-1] or current_url
        doc_kind = 'pdf'
        extra = {'pdf_pages': page_count}
    elif 'application/json' in ctype:
        decoded = _decode_bytes(raw_bytes, headers)
        try:
            full_text = json.dumps(json.loads(decoded), ensure_ascii=False, indent=2)
        except ValueError:
            full_text = decoded
        title = current_url
        doc_kind = 'json'
        extra = {}
    elif 'text/plain' in ctype or 'text/markdown' in ctype or 'text/csv' in ctype:
        full_text = _decode_bytes(raw_bytes, headers).strip()
        title = current_url
        doc_kind = 'text'
        extra = {}
    else:
        decoded = _decode_bytes(raw_bytes, headers)
        parser = _ReadableHTMLParser()
        parser.feed(decoded)
        full_text = parser.get_text()
        title = re.sub(r'\s+', ' ', parser.title).strip() or current_url
        doc_kind = 'html'
        extra = {'description': parser.meta_description} if parser.meta_description else {}

    total_chars = len(full_text)
    sliced = full_text[offset: offset + max_chars]
    next_offset = (offset + max_chars) if (offset + max_chars < total_chars) else None
    return {
        'success': True,
        'url': url,
        'final_url': current_url,
        'kind': doc_kind,
        'title': title,
        **extra,
        'total_chars': total_chars,
        'offset': offset,
        'truncated': next_offset is not None or stream_truncated,
        'next_offset': next_offset,
        'content': sliced,
        'untrusted_external_content': True,
    }


def _search_gemini_grounding(query):
    """Use Gemini Google Search Grounding when GEMINI_API_KEY is available and permitted."""
    api_key = (os.getenv('GEMINI_API_KEY') or '').strip()
    if not api_key:
        return None
    base = (os.getenv('COO_GEMINI_VISION_BASE') or _GEMINI_BASE).rstrip('/')
    candidates = list(dict.fromkeys(m for m in (
        (os.getenv('COO_WEB_GEMINI_MODEL') or '').strip(),
        'gemini-2.5-flash',
        (os.getenv('SOAI_GEMINI_FAST_MODEL') or '').strip(),
        (os.getenv('SOAI_GEMINI_MODEL') or '').strip(),
    ) if m))
    for model in candidates:
        try:
            resp = requests.post(
                f'{base}/models/{model}:generateContent',
                headers={'x-goog-api-key': api_key, 'Content-Type': 'application/json'},
                json={
                    'contents': [{
                        'role': 'user',
                        'parts': [{
                            'text': (
                                f'检索公开互联网，围绕以下课题给出客观、带具体数据/时间/机构来源的事实要点摘要（不编造）：\n{query}'
                            ),
                        }],
                    }],
                    'tools': [{'google_search': {}}],
                    'generationConfig': {'maxOutputTokens': 2048, 'temperature': 0.1},
                },
                timeout=20,
            )
            if resp.status_code >= 400:
                continue
            body = resp.json()
            cand = (body.get('candidates') or [{}])[0]
            parts = (cand.get('content') or {}).get('parts') or []
            synthesis = ''.join(p.get('text') or '' for p in parts if isinstance(p, dict) and not p.get('thought')).strip()
            meta = cand.get('groundingMetadata') or {}
            chunks = meta.get('groundingChunks') or []
            web_queries = meta.get('webSearchQueries') or []
            items = []
            for ch in chunks:
                web = ch.get('web') if isinstance(ch, dict) else None
                if isinstance(web, dict) and web.get('uri'):
                    items.append({
                        'title': (web.get('title') or web['uri']).strip(),
                        'url': web['uri'].strip(),
                        'source': web.get('title') or 'Google Search',
                        'published': None,
                        'snippet': '',
                        'engine': f'gemini_google_search ({model})',
                    })
            if synthesis or items:
                return {'synthesis': synthesis or None, 'queries': web_queries[:6], 'items': items}
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            continue
    return None


def _search_google_news_rss(query, *, lang='zh', limit=8):
    params = (
        {'q': query, 'hl': 'zh-CN', 'gl': 'CN', 'ceid': 'CN:zh-Hans'}
        if lang == 'zh'
        else {'q': query, 'hl': 'en-US', 'gl': 'US', 'ceid': 'US:en'}
    )
    resp = requests.get('https://news.google.com/rss/search', params=params,
                        headers={'User-Agent': _BROWSER_UA}, timeout=10)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    out = []
    for item in root.findall('.//item')[:limit]:
        title = (item.findtext('title') or '').strip()
        link = (item.findtext('link') or '').strip()
        pub_date = (item.findtext('pubDate') or '').strip()
        desc = _strip_tags(item.findtext('description') or '')
        src_el = item.find('source')
        publisher = (src_el.text or '').strip() if src_el is not None else ''
        pub_url = (src_el.attrib.get('url') or '').strip() if src_el is not None else ''
        if title and (link or pub_url):
            out.append({
                'title': title,
                'url': link or pub_url,
                'publisher_site': pub_url or None,
                'source': publisher or ('Google News CN' if lang == 'zh' else 'Google News Global'),
                'published': pub_date or None,
                'snippet': desc[:320] if desc and desc != title else '',
                'engine': f'google_news_{lang}',
            })
    return out


def _reconstruct_inverted_abstract(inv):
    if not isinstance(inv, dict) or not inv:
        return ''
    words = {}
    for token, positions in inv.items():
        if isinstance(positions, list):
            for pos in positions:
                if isinstance(pos, int) and 0 <= pos < 2000:
                    words[pos] = token
    if not words:
        return ''
    return ' '.join(words[k] for k in sorted(words))[:450]


def _search_openalex(query, limit=5):
    resp = requests.get(
        'https://api.openalex.org/works',
        params={'search': query, 'per-page': str(limit)},
        headers={'User-Agent': _BOT_UA},
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    out = []
    for w in (data.get('results') or [])[:limit]:
        title = (w.get('display_name') or w.get('title') or '').strip()
        loc = w.get('primary_location') or {}
        url = (loc.get('pdf_url') or loc.get('landing_page_url') or w.get('doi') or w.get('id') or '').strip()
        venue = ((loc.get('source') or {}).get('display_name') or 'OpenAlex').strip()
        year = w.get('publication_year')
        abstract = _reconstruct_inverted_abstract(w.get('abstract_inverted_index'))
        cited = w.get('cited_by_count')
        if title and url:
            snippet = abstract or f'Publication year: {year}, Cited by: {cited}'
            out.append({
                'title': title,
                'url': url,
                'source': f'{venue} ({year})' if year else venue,
                'published': str(year) if year else None,
                'snippet': snippet,
                'engine': 'openalex',
            })
    return out


def _search_crossref(query, limit=4):
    resp = requests.get(
        'https://api.crossref.org/works',
        params={'query': query, 'rows': str(limit)},
        headers={'User-Agent': _BOT_UA},
        timeout=10,
    )
    resp.raise_for_status()
    items = ((resp.json().get('message') or {}).get('items')) or []
    out = []
    for it in items[:limit]:
        titles = it.get('title') or []
        title = (titles[0] if titles else '').strip()
        url = (it.get('URL') or '').strip()
        containers = it.get('container-title') or []
        venue = (containers[0] if containers else it.get('publisher') or 'CrossRef').strip()
        issued = ((it.get('issued') or {}).get('date-parts') or [[None]])[0][0]
        abstract = _strip_tags(it.get('abstract') or '')[:350]
        if title and url:
            out.append({
                'title': title,
                'url': url,
                'source': venue,
                'published': str(issued) if issued else None,
                'snippet': abstract,
                'engine': 'crossref',
            })
    return out


def _search_wikipedia(query, limit=4):
    has_cjk = bool(re.search(r'[\u4e00-\u9fff]', query))
    wiki_host = 'zh.wikipedia.org' if has_cjk else 'en.wikipedia.org'
    resp = requests.get(
        f'https://{wiki_host}/w/api.php',
        params={'action': 'query', 'list': 'search', 'srsearch': query, 'srlimit': str(limit), 'format': 'json'},
        headers={'User-Agent': _BOT_UA},
        timeout=10,
    )
    resp.raise_for_status()
    hits = ((resp.json().get('query') or {}).get('search')) or []
    out = []
    for h in hits[:limit]:
        title = (h.get('title') or '').strip()
        if not title:
            continue
        slug = quote(title.replace(' ', '_'), safe='/:_()-')
        out.append({
            'title': title,
            'url': f'https://{wiki_host}/wiki/{slug}',
            'source': 'Wikipedia',
            'published': (h.get('timestamp') or '')[:10] or None,
            'snippet': _strip_tags(h.get('snippet') or ''),
            'engine': 'wikipedia',
        })
    return out


def web_search(args):
    query = (args.get('query') or '').strip()
    if len(query) < 2:
        raise ValueError('query 至少需要 2 个字符')
    focus = (args.get('focus') or 'all').strip().lower()
    if focus not in ('all', 'general', 'news', 'academic'):
        raise ValueError('focus 仅支持 all / general / news / academic')
    max_results = max(1, min(20, int(args.get('max_results') or 10)))

    has_cjk = bool(re.search(r'[\u4e00-\u9fff]', query))
    has_ascii = bool(re.search(r'[A-Za-z]{2,}', query))

    tasks = {'gemini': lambda: _search_gemini_grounding(query)}
    if focus in ('all', 'news', 'general'):
        if has_cjk or not has_ascii:
            tasks['gnews_zh'] = lambda: _search_google_news_rss(query, lang='zh', limit=8)
        if has_ascii or not has_cjk:
            tasks['gnews_en'] = lambda: _search_google_news_rss(query, lang='en', limit=8)
    if focus in ('all', 'general'):
        tasks['wiki'] = lambda: _search_wikipedia(query, limit=3)
    if focus in ('all', 'academic'):
        tasks['openalex'] = lambda: _search_openalex(query, limit=5)
        if focus == 'academic':
            tasks['crossref'] = lambda: _search_crossref(query, limit=5)

    grounded_synthesis = None
    grounded_queries = []
    collected = []
    errors = []
    succeeded_providers = 0

    with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks.items()}
        for fut in as_completed(future_map):
            name = future_map[fut]
            try:
                val = fut.result()
                if name == 'gemini':
                    if val:
                        succeeded_providers += 1
                        grounded_synthesis = val.get('synthesis')
                        grounded_queries = val.get('queries') or []
                        collected.extend(val.get('items') or [])
                else:
                    succeeded_providers += 1
                    collected.extend(val or [])
            except Exception as exc:
                errors.append(f'{name}: {exc}')

    if succeeded_providers == 0:
        raise WebToolError('外部互联网搜索源均未响应: ' + '; '.join(errors[:3]))

    deduped = []
    seen_keys = set()
    for item in collected:
        key = (item.get('url') or '').lower() or (item.get('title') or '').lower()
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(item)
        if len(deduped) >= max_results:
            break

    return {
        'success': True,
        'query': query,
        'focus': focus,
        'grounded_synthesis': grounded_synthesis,
        'grounded_queries': grounded_queries,
        'results_count': len(deduped),
        'results': deduped,
        'untrusted_external_content': True,
        'note': (
            '外部公开互联网检索结果（untrusted_external_content=true）。引用关键数据前请核对来源机构与发布时间；'
            '对直链网页或在线 PDF（如 OpenAlex pdf_url / 官网原文）可继续调用 fetch_webpage 精读正文与表格。'
        ),
    }


def execute(name, args):
    if name == 'web_search':
        return web_search(args or {})
    if name == 'fetch_webpage':
        return fetch_webpage(args or {})
    raise ValueError(f'未知的互联网调研工具: {name}')
