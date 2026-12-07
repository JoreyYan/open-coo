# -*- coding: utf-8 -*-
"""COO-authenticated read-only discovery and byte retrieval for ERP files & effective tech docs.

Used strictly by server-side mail attachment preparation (`dsh/mail_attachments.py`) so
verified employees and David COO can attach ERP-generated documents (quotations, invoices,
packing lists, warehouse slips) and effective technical documents without exposing raw
storage URLs or bypassing financial role checks.
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
# 搜文件时互相替换的别名(繁简、客户代号与本名等),配置里是 [[甲, 乙], …]
_SITE_ALIASES = [tuple(x) for x in site_config.get_json('SEARCH_ALIASES', [])]
import hashlib
import hmac
import mimetypes
import os
import re
import uuid
from datetime import datetime
from urllib.parse import quote, unquote, urlsplit

from flask import Blueprint, Response, jsonify, request

import erp_local
import erp_local_files as F

ai_files_bp = Blueprint('ai_files', __name__)

FINANCIAL_ROLES = frozenset({'admin', 'procurement', 'finance'})
_FINANCIAL_FILE_RE = re.compile(
    r'ZZ-Q-|报价|quote|quotation|(?<![A-Za-z])inv(?:oice)?[_-]|发票|对账|statement|采购单|(?<![A-Za-z])po[_-]|合同|成本|cost|price',
    re.I,
)
_QUOTE_TABLE = site_config.get('QUOTE_TABLE_ID')
_TECH_DOC_BUCKET = 'tech-docs'


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _actor():
    expected = os.getenv('COO_KEY', '')
    if not expected or not hmac.compare_digest(expected, request.headers.get('X-COO-Key', '')):
        return None, (jsonify({'success': False, 'error': 'SOAI服务认证失败'}), 401)
    surface = (request.headers.get('X-Actor-Surface') or '').strip()
    email = unquote(request.headers.get('X-Actor-Email') or '').strip().lower()
    header_roles = {r.strip() for r in (request.headers.get('X-Actor-Roles') or '').split(',') if r.strip()}
    autonomy = os.getenv('SOAI_DAVID_AUTONOMY', '').lower() in ('1', 'true', 'on')
    david_email = site_config.get('SOAI_ERP_SERVICE_EMAIL').strip().lower()
    if surface == 'system' or (email and email == david_email):
        if autonomy and 'admin' in header_roles:
            return {'surface': surface or 'system', 'email': email, 'roles': frozenset({'admin'}), 'financial': True}, None
        return None, (jsonify({'success': False, 'error': '系统自动任务未获原件读取授权'}), 403)
    if surface not in ('erp', 'feishu') or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        return None, (jsonify({'success': False, 'error': '读取ERP原件须保留已核实的企业员工身份'}), 403)
    import role_api
    name = role_api.authoritative_name(email)
    roles = frozenset(role for role in role_api.ROLES if email in role_api.get_role(role))
    if not name and not roles and not header_roles:
        return None, (jsonify({'success': False, 'error': 'ERP尚未核实该员工身份'}), 403)
    return {
        'surface': surface,
        'email': email,
        'roles': roles,
        'financial': bool(roles & FINANCIAL_ROLES),
    }, None


def _is_financial_file(name: str, extra_text: str = '') -> bool:
    return bool(_FINANCIAL_FILE_RE.search(f'{name or ""} {extra_text or ""}'))


def _doc_category(name: str) -> str:
    n = str(name or '')
    if n.startswith('ZZ-Q-') or '报价' in n:
        return '报价单PDF'
    if re.match(r'^INVOICE[_-]', n, re.I) or '发票' in n:
        return '商业发票PDF'
    if re.match(r'^PL[_-]', n, re.I) or '装箱' in n:
        return '装箱单PDF'
    if '入库单' in n:
        return '入库单PDF'
    if '出库单' in n:
        return '出库单PDF'
    return 'ERP文件库原件'


def _text_val(val) -> str:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        parts = []
        for item in val:
            if isinstance(item, dict):
                t = item.get('text') or item.get('name') or ''
                if t:
                    parts.append(str(t))
            elif isinstance(item, str):
                parts.append(item)
        return ', '.join(parts).strip()
    return str(val or '').strip()


def _quote_index_by_token(sb) -> dict:
    """Enrich erp_file rows linked to 报价记录表 with quote number, customer, parts, and date."""
    out = {}
    try:
        rows = (sb.table('erp_record')
                .select('record_id,fields')
                .eq('table_id', _QUOTE_TABLE)
                .is_('deleted_at', 'null')
                .limit(500)
                .execute().data or [])
        for r in rows:
            f = r.get('fields') or {}
            pdfs = f.get('PDF附件') or []
            if not isinstance(pdfs, list) or not pdfs:
                continue
            tok = (pdfs[0] or {}).get('file_token') if isinstance(pdfs[0], dict) else ''
            if not tok:
                continue
            qms = f.get('报价日期')
            qdate = datetime.fromtimestamp(qms / 1000).strftime('%Y-%m-%d') if isinstance(qms, (int, float)) and qms else ''
            out[tok] = {
                'record_id': r.get('record_id'),
                'quote_number': _text_val(f.get('报价编号')) or _text_val(f.get('报价单号')),
                'customer': _text_val(f.get('客户')),
                'product': _text_val(f.get('报价产品')),
                'part_number': _text_val(f.get('产品料号')),
                'quote_date': qdate,
            }
    except Exception:
        pass
    return out


def _term_variants(word: str):
    w = word.casefold()
    variants = {w}
    pairs = [*_SITE_ALIASES, ('辅源', '輔源'), ('变压器', '變壓器'), ('电感', '電感')]
    for a, b in pairs:
        if a in w:
            variants.add(w.replace(a, b))
        if b in w:
            variants.add(w.replace(b, a))
    return variants


def _matches_query(haystack: str, keyword: str) -> bool:
    q = (keyword or '').strip()
    if not q:
        return True
    hay = (haystack or '').casefold()
    tokens = [t for t in re.split(r'\s+', q) if t]
    return all(any(v in hay for v in _term_variants(tok)) for tok in tokens)


def _safe_filename(raw_name: str, fallback_ext: str = '') -> str:
    clean = re.sub(r'[/\\\r\n\x00]+', '_', str(raw_name or '').strip())
    if not clean or clean in ('.', '..'):
        clean = 'attachment' + (fallback_ext or '.bin')
    elif fallback_ext and not os.path.splitext(clean)[1]:
        clean = clean + fallback_ext
    return clean


def _tech_doc_storage_path(file_url: str):
    base = os.getenv('SUPABASE_URL', '').rstrip('/')
    prefix = base + f'/storage/v1/object/public/{_TECH_DOC_BUCKET}/'
    if not base or not isinstance(file_url, str) or not file_url.startswith(prefix):
        return None
    rel = unquote(urlsplit(file_url).path[len(f'/storage/v1/object/public/{_TECH_DOC_BUCKET}/'):])
    if not rel or rel.startswith('/') or '..' in rel.split('/'):
        return None
    return rel


@ai_files_bp.get('/api/erp/ai/files/search')
def search_ai_files():
    """Search ERP File Library (`erp_file`) and effective Technical Documents (`tech_doc`)."""
    who, err = _actor()
    if err:
        return err
    keyword = (request.args.get('q') or '').strip()
    sb = _sb()
    quote_map = _quote_index_by_token(sb)
    items = []

    erp_rows = (sb.table('erp_file')
                .select('file_token,name,size,mime,bucket,storage_path,created_at')
                .order('created_at', desc=True)
                .limit(1000)
                .execute().data or [])
    for row in erp_rows:
        token = row.get('file_token') or ''
        name = _safe_filename(row.get('name') or '')
        if not token or row.get('bucket') not in F.PRIVATE_BUCKETS or not row.get('storage_path'):
            continue
        qmeta = quote_map.get(token) or {}
        extra_text = ' '.join(str(qmeta.get(k) or '') for k in ('quote_number', 'customer', 'product', 'part_number', 'quote_date'))
        if _is_financial_file(name, extra_text) and not who['financial']:
            continue
        haystack = f"{name} {token} {_doc_category(name)} {extra_text}"
        if not _matches_query(haystack, keyword):
            continue
        entry = {
            'source_kind': 'erp_file',
            'file_token': token,
            'file_name': name,
            'size': row.get('size'),
            'mime': row.get('mime') or mimetypes.guess_type(name)[0] or 'application/octet-stream',
            'doc_type': '报价单PDF' if qmeta else _doc_category(name),
            'created_at': row.get('created_at'),
            'status': '已生成',
        }
        if qmeta:
            entry.update({k: v for k, v in qmeta.items() if v})
        items.append(entry)

    tech_rows = (sb.table('tech_doc')
                 .select('id,owner_type,owner_key,doc_type,title,rev,file_url,status,created_at')
                 .eq('status', '有效')
                 .order('created_at', desc=True)
                 .limit(1000)
                 .execute().data or [])
    for row in tech_rows:
        rel = _tech_doc_storage_path(row.get('file_url') or '')
        if not rel:
            continue
        ext = os.path.splitext(rel)[1]
        fname = _safe_filename(row.get('title') or row.get('doc_type') or 'tech_doc', fallback_ext=ext)
        haystack = ' '.join(str(row.get(k) or '') for k in ('owner_type', 'owner_key', 'doc_type', 'title', 'rev')) + f' {fname}'
        if not _matches_query(haystack, keyword):
            continue
        items.append({
            'source_kind': 'tech_doc',
            'doc_id': str(row['id']),
            'owner_type': row.get('owner_type'),
            'owner_key': row.get('owner_key'),
            'zb_code': row.get('owner_key') if row.get('owner_type') == 'subitem' else None,
            'product_code': row.get('owner_key') if row.get('owner_type') == 'product' else None,
            'doc_type': row.get('doc_type'),
            'rev': row.get('rev') or '',
            'file_name': fname,
            'created_at': row.get('created_at'),
            'status': '有效',
        })

    return jsonify({
        'success': True,
        'files': items[:50],
        'matches_in_source': len(items),
        'truncated': len(items) > 50,
    })


@ai_files_bp.get('/api/erp/ai/files/content')
def download_ai_file_content():
    """Return verified raw bytes for an exact `file_token` or effective `doc_id`."""
    who, err = _actor()
    if err:
        return err
    file_token = (request.args.get('file_token') or '').strip()
    doc_id = (request.args.get('doc_id') or '').strip()
    if bool(file_token) == bool(doc_id):
        return jsonify({'success': False, 'error': 'file_token 与 doc_id 须二选一'}), 400

    sb = _sb()
    if file_token:
        store = erp_local.Store(sb)
        row = store.files([file_token]).get(file_token)
        if not row:
            return jsonify({'success': False, 'error': '未找到该ERP文件记录'}), 404
        name = _safe_filename(row.get('name') or '')
        qmeta = _quote_index_by_token(sb).get(file_token) or {}
        extra_text = ' '.join(str(qmeta.get(k) or '') for k in ('quote_number', 'customer', 'product', 'part_number'))
        if _is_financial_file(name, extra_text) and not who['financial']:
            return jsonify({'success': False, 'error': '报价单、发票等财务相关原件仅限管理员、采购或财务读取'}), 403
        try:
            data, mime = F.download_attachment(store, file_token)
        except F.AttachmentError as exc:
            return jsonify({'success': False, 'error': str(exc)}), 404
        return Response(
            data,
            status=200,
            mimetype=mime or mimetypes.guess_type(name)[0] or 'application/octet-stream',
            headers={
                'X-ERP-File-Name': quote(name, safe=''),
                'X-ERP-File-SHA256': hashlib.sha256(data).hexdigest(),
                'Cache-Control': 'no-store',
            },
        )

    try:
        doc_uuid = str(uuid.UUID(doc_id))
    except ValueError:
        return jsonify({'success': False, 'error': 'doc_id 格式无效'}), 400
    rows = (sb.table('tech_doc')
            .select('id,title,doc_type,file_url,status')
            .eq('id', doc_uuid)
            .eq('status', '有效')
            .limit(1)
            .execute().data or [])
    if not rows:
        return jsonify({'success': False, 'error': '未找到该有效技术资料'}), 404
    row = rows[0]
    rel = _tech_doc_storage_path(row.get('file_url') or '')
    if not rel:
        return jsonify({'success': False, 'error': '技术资料原文件不在受控存储桶中'}), 404
    ext = os.path.splitext(rel)[1]
    name = _safe_filename(row.get('title') or row.get('doc_type') or 'tech_doc', fallback_ext=ext)
    data = sb.storage.from_(_TECH_DOC_BUCKET).download(rel)
    if not isinstance(data, bytes) or not data:
        return jsonify({'success': False, 'error': '技术资料原文件内容为空'}), 404
    mime = mimetypes.guess_type(name)[0] or 'application/octet-stream'
    return Response(
        data,
        status=200,
        mimetype=mime,
        headers={
            'X-ERP-File-Name': quote(name, safe=''),
            'X-ERP-File-SHA256': hashlib.sha256(data).hexdigest(),
            'Cache-Control': 'no-store',
        },
    )
