# -*- coding: utf-8 -*-
"""AI 访问层：让外部 AI 凭料号自取资料。

ERP 当认证代理——飞书私有文件外部 AI 打不开(点进去是登录页),
但 ERP 后端握着 tenant token,可以代取并转成纯文本吐出来。

两个口:
  /api/erp/ai/feishu-file?token=  取飞书云空间文件正文
  /api/erp/ai/dossier?code=       凭料号取该产品全部资料

设计原则:**明确报告缺什么**(gaps 字段)。喂 AI 做 DFMEA 时,
"没有数据"必须说出来,否则它会编出看着专业但无实证的 O/D 值。
"""
from __future__ import annotations
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import io
import os
import re
from flask import Blueprint, jsonify, request
from feishu_document_reader import DocumentReader, DocumentReadError

ai_access_bp = Blueprint('ai_access', __name__)

_PRODUCT_T = site_config.get('PRODUCT_TABLE_ID')


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _token():
    from api import get_tenant_token
    return get_tenant_token()


def _txt(v):
    if isinstance(v, list):
        return ' '.join(_txt(x) for x in v)
    if isinstance(v, dict):
        return str(v.get('text') or v.get('name') or v.get('link') or '')
    return str(v or '')


# ---------------- 飞书云空间文件 ----------------

def _extract_text(data: bytes, name: str):
    """PDF/docx/xlsx/纯文本 → 文字。取不出来就老实说取不出来。"""
    low = (name or '').lower()
    try:
        if low.endswith('.pdf'):
            from pypdf import PdfReader
            rd = PdfReader(io.BytesIO(data))
            pages = [(p.extract_text() or '') for p in rd.pages]
            body = '\n\n'.join(f'--- 第{i+1}页 ---\n{t}' for i, t in enumerate(pages) if t.strip())
            return body, len(rd.pages), ('扫描件或无文字层' if not body.strip() else '')
        if low.endswith('.docx'):
            import docx
            d = docx.Document(io.BytesIO(data))
            parts = [p.text for p in d.paragraphs if p.text.strip()]
            for t in d.tables:
                for row in t.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        parts.append(' | '.join(cells))
            return '\n'.join(parts), None, ''
        if low.endswith(('.xlsx', '.xlsm')):
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
            parts = []
            for ws in wb.worksheets:
                parts.append(f'=== [{ws.title}] ===')
                for row in ws.iter_rows(values_only=True):
                    line = ' | '.join(str(c).strip() for c in row if c is not None and str(c).strip())
                    if line:
                        parts.append(line)
            return '\n'.join(parts), None, ''
        if low.endswith(('.txt', '.md', '.csv')):
            return data.decode('utf-8', errors='replace'), None, ''
    except Exception as e:
        return '', None, f'解析失败: {e}'
    return '', None, f'不支持的格式({name})'


@ai_access_bp.route('/api/erp/ai/feishu-file', methods=['GET'])
def feishu_file():
    """Read typed Feishu links, resolving Wiki objects and preserving full body and resource references."""
    import requests as rq
    ft = (request.args.get('token') or '').strip()
    if not ft:
        return jsonify({'success': False, 'error': '缺 token'}), 400
    # 允许直接贴整条链接
    m = re.search(r'/(file|docx|docs|sheets|wiki|base)/([A-Za-z0-9]+)', ft)
    kind = m.group(1) if m else request.args.get('type')
    if m:
        ft = m.group(2)
    tk = _token()
    if not tk:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    H = {'Authorization': f'Bearer {tk}'}

    reader = DocumentReader(H)
    try:
        ft, kind, source = reader.resolve(ft, kind)
        if kind and kind != 'file':
            return jsonify(reader.read(ft, kind, source))
    except DocumentReadError as error:
        return jsonify({'success': False, 'complete': False, 'stage': error.stage,
                        'provider_code': error.code, 'error': str(error),
                        'hint': '保留飞书实际错误；权限不足时须给 soai 应用相应知识库或文档阅读权限。'}), 200
    except (rq.RequestException, ValueError) as error:
        return jsonify({'success': False, 'complete': False, 'stage': 'feishu_read',
                        'error': type(error).__name__ + ': ' + str(error)}), 502

    # Untyped historical file references first try native document content.
    raw_url = (request.args.get('token') or '')
    if not kind and '/' not in raw_url:
        dr = rq.get(f'https://open.feishu.cn/open-apis/docx/v1/documents/{ft}/raw_content',
                    headers=H, params={'lang': 0}, timeout=120).json()
        if dr.get('code') == 0:
            txt = ((dr.get('data') or {}).get('content')) or ''
            ti = rq.get(f'https://open.feishu.cn/open-apis/docx/v1/documents/{ft}',
                        headers=H, timeout=60).json()
            title = ((((ti.get('data') or {}).get('document')) or {}).get('title')) or ft
            return jsonify({'success': True, 'kind': 'docx', 'name': title,
                            'text': txt, 'text_len': len(txt)})

    meta = {}
    try:
        mr = rq.post('https://open.feishu.cn/open-apis/drive/v1/metas/batch_query',
                     headers={**H, 'Content-Type': 'application/json; charset=utf-8'},
                     json={'request_docs': [{'doc_token': ft, 'doc_type': 'file'}],
                           'with_url': True}, timeout=30).json()
        if mr.get('code') == 0:
            docs = (mr.get('data') or {}).get('metas') or []
            if docs:
                meta = docs[0]
        else:
            meta = {'_meta_error': f"{mr.get('code')} {mr.get('msg')}"}
    except Exception as e:
        meta = {'_meta_error': str(e)}

    try:
        r = rq.get(f'https://open.feishu.cn/open-apis/drive/v1/files/{ft}/download',
                   headers=H, timeout=120)
    except Exception as e:
        return jsonify({'success': False, 'error': f'下载异常: {e}', 'meta': meta}), 500
    if r.status_code != 200:
        body = ''
        try:
            body = r.json().get('msg') or ''
        except Exception:
            body = r.text[:200]
        return jsonify({'success': False, 'stage': 'download',
                        'http': r.status_code, 'error': body, 'meta': meta,
                        'hint': ('403/权限类错误通常是两件事之一:'
                                 '①应用没发布带 drive:drive:readonly 的新版本;'
                                 '②文件没有把应用加为协作者(建议把承认书统一放一个文件夹,'
                                 '给该文件夹加应用为可阅读)')}), 200

    name = meta.get('title') or ''
    if not name:
        cd = r.headers.get('Content-Disposition') or ''
        mm = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
        name = mm.group(1) if mm else ft
    data = r.content
    if request.args.get('raw') == '1':
        return jsonify({'success': True, 'meta': meta, 'name': name, 'bytes': len(data)})
    text, pages, warn = _extract_text(data, name)
    return jsonify({'success': True, 'name': name, 'bytes': len(data),
                    'pages': pages, 'warning': warn, 'meta': meta,
                    'text': text, 'text_len': len(text)})


# ---------------- 产品资料包 ----------------

def _find_product(code: str):
    """飞书产品表里按料号找。返回 fields dict"""
    import requests as rq
    tk = _token()
    if not tk:
        return None
    app_token = site_config.get('ERP_APP_TOKEN')
    out, page = [], None
    while True:
        p = {'page_size': 500}
        if page:
            p['page_token'] = page
        d = rq.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{_PRODUCT_T}/records',
                   headers={'Authorization': f'Bearer {tk}'}, params=p, timeout=30).json()
        dd = d.get('data') or {}
        out += dd.get('items') or []
        page = dd.get('page_token')
        if not dd.get('has_more'):
            break
    key = code.strip().upper()
    for r in out:
        f = r.get('fields') or {}
        for fld in ('产品料号', '自动料号', '手动料号'):
            if _txt(f.get(fld)).strip().upper() == key:
                return {k: _txt(v).strip() for k, v in f.items() if _txt(v).strip()}
    return None


def _match_bom(product_name: str):
    """产品表的名字和 BOM 里的 product_name 不一定一样(4kvPD 高压电源半成品
    vs 乐马15kW 4kvPD 高压LLC变压器),精确匹配不到就按关键词模糊配,
    并把匹配把握度报出来——不能悄悄猜。"""
    sb = _sb()
    names = sorted({r['product_name'] for r in
                    (sb.table('bom_position').select('product_name').execute().data or [])
                    if r.get('product_name')})
    if product_name in names:
        return product_name, 'exact', names
    toks = [t for t in re.split(r'[\s（）()]+', product_name) if len(t) >= 3]
    best, score = None, 0
    for n in names:
        s = sum(1 for t in toks if t.lower() in n.lower())
        if s > score:
            best, score = n, s
    return (best, 'fuzzy' if best else 'none', names)


@ai_access_bp.route('/api/erp/ai/dossier', methods=['GET'])
def dossier():
    """凭料号取该产品全部资料。?code=ZZ-H260029A"""
    code = (request.args.get('code') or '').strip()
    if not code:
        return jsonify({'success': False, 'error': '缺 code(产品料号)'}), 400
    try:
        sb = _sb()
        prod = _find_product(code)
        if not prod:
            return jsonify({'success': False, 'error': f'产品表里找不到料号 {code}'}), 404
        pname = prod.get('产品名称', '')

        bom_name, how, all_names = _match_bom(pname)
        bom = []
        if bom_name:
            pos = sb.table('bom_position').select('*').eq('product_name', bom_name).execute().data or []
            ids = [p['id'] for p in pos]
            subs = (sb.table('bom_position_subitem').select('*').in_('position_id', ids)
                    .execute().data or []) if ids else []
            zbs = [s['subitem_code'] for s in subs]
            profs = {}
            if zbs:
                for r in sb.table('subitem_profile').select('*').in_('zb_code', zbs).execute().data or []:
                    profs[r['zb_code']] = r
            for p in pos:
                ss = [s for s in subs if s['position_id'] == p['id']]
                bom.append({
                    'position': p.get('position_name') or p.get('position'),
                    'subitems': [{
                        'zb_code': s['subitem_code'], 'name': s.get('subitem_name'),
                        'qty': s.get('qty'),
                        'category': (profs.get(s['subitem_code']) or {}).get('category'),
                        'approval_no': s.get('approval_no'), 'approval_url': s.get('approval_url'),
                        'profile': profs.get(s['subitem_code']),
                    } for s in ss]})

        # 技术文档(承认书等)——owner_key 用产品表的名字
        docs = []
        for r in (sb.table('tech_doc').select('*').eq('owner_type', 'product')
                  .eq('owner_key', pname).order('created_at', desc=True).execute().data or []):
            docs.append({'doc_type': r['doc_type'], 'title': r.get('title'), 'rev': r.get('rev'),
                         'status': r['status'], 'note': r.get('note'),
                         'url': r.get('link_url') or r.get('file_url'),
                         'feishu_token': (re.search(r'/(?:file|docx)/([A-Za-z0-9]+)',
                                                    r.get('link_url') or '') or [None, None])[1]})

        # 测试数据与工位规格(本品有没有实测证据)
        def _page(build):
            out, st = [], 0
            while True:
                d = build().range(st, st + 999).execute().data or []
                out += d
                if len(d) < 1000:
                    break
                st += 1000
            return out
        codes = {code, pname}
        trs = _page(lambda: sb.table('test_records')
                    .select('product_code,station,company,overall').order('id'))
        mine = [t for t in trs if (t.get('product_code') or '') in codes]
        specs = sb.table('product_specs').select('product_code,product_name').execute().data or []
        my_specs = [s for s in specs if (s.get('product_code') or '') in codes]

        # 品质议题:全公司的都给——失效经验跨产品可用,这是本品最主要的失效证据来源
        issues = sb.table('quality_issue').select(
            'issue_no,severity,status,description,resolution,material,material_code,'
            'supplier_name,qty_involved,source,created_at').order('issue_no').execute().data or []

        gaps = []
        if not mine:
            gaps.append(f'本品({code})没有任何测试记录——发生度O/探测度D 无法用本品数据计算,'
                        f'只能从同工艺产品迁移,且必须在DFMEA里标注为"迁移值,待本品数据回填"')
        if not my_specs:
            gaps.append('本品没有工位规格配置(上下限)——设计要求只能从承认书提取')
        if how == 'fuzzy':
            gaps.append(f'BOM 是模糊匹配到「{bom_name}」的(产品表叫「{pname}」),用前请人工确认')
        if how == 'none':
            gaps.append(f'BOM 里找不到对应产品(产品表叫「{pname}」),现有BOM产品名: {all_names}')
        no_text = [d['title'] for d in docs if d['status'] == '有效' and d.get('feishu_token')]
        if no_text:
            gaps.append(f'承认书是飞书链接,正文需另调 /api/erp/ai/feishu-file?token= 取,'
                        f'待取: {no_text}')

        return jsonify({
            'success': True, 'code': code,
            'product': prod,
            'bom': {'matched_name': bom_name, 'match': how, 'positions': bom},
            'documents': docs,
            'evidence': {
                'test_records': len(mine),
                'has_station_spec': bool(my_specs),
                'quality_issues_company_wide': len(issues),
            },
            'quality_issues': issues,
            'gaps': gaps,
            'note': ('gaps 里列的是本资料包**没有**的东西。做 DFMEA 时,'
                     '凡 gaps 涉及的评分必须标注为估计值并说明依据,不得凭空给数。'),
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
