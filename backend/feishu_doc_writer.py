# -*- coding: utf-8 -*-
"""往飞书云文档写正文。

后端原来只能建空文档(`/api/erp/admin/create-doc`),正文得人工贴。
规范/DFMEA/评审记录这类要成篇的东西必须能程序化写入,所以有了这个。

主路径:飞书 convert API 把 markdown 转成 block 结构 → descendant 一次性落盘。
兜底:convert 不可用时退回逐块写(标题/段落/列表/分割线),表格降级成缩进文本——
宁可样式差一点,也不要写不进去。
"""
from __future__ import annotations
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
_DOC_HOST = site_config.get('FEISHU_DOC_HOST')
import re
import requests as rq
from flask import Blueprint, jsonify, request

feishu_doc_bp = Blueprint('feishu_doc', __name__)

_BASE = 'https://open.feishu.cn/open-apis'
# 飞书 block_type: 2=正文 3~11=一级~九级标题 12=无序 13=有序 22=分割线
_HEADING = {1: 3, 2: 4, 3: 5, 4: 6, 5: 7, 6: 8}


def _token():
    from api import get_tenant_token
    return get_tenant_token()


def _H(tk):
    return {'Authorization': f'Bearer {tk}',
            'Content-Type': 'application/json; charset=utf-8'}


def _text_block(btype: int, text: str):
    """构造一个纯文字 block。飞书的文字都挂在 elements[].text_run 下。"""
    key = {2: 'text', 12: 'bullet', 13: 'ordered'}.get(btype)
    if key is None:                      # 标题类
        key = {v: f'heading{k}' for k, v in _HEADING.items()}[btype]
    return {'block_type': btype,
            key: {'elements': [{'text_run': {'content': text}}], 'style': {}}}


def _md_to_blocks(md: str):
    """兜底用:极简 markdown → 飞书 block 列表。表格降级为缩进文本行。"""
    blocks = []
    for raw in md.split('\n'):
        line = raw.rstrip()
        if not line.strip():
            continue
        if re.match(r'^\s*---+\s*$', line):
            blocks.append({'block_type': 22, 'divider': {}})
            continue
        m = re.match(r'^(#{1,6})\s+(.*)$', line)
        if m:
            blocks.append(_text_block(_HEADING[len(m.group(1))], m.group(2).strip()))
            continue
        m = re.match(r'^\s*[-*+]\s+(.*)$', line)
        if m:
            blocks.append(_text_block(12, m.group(1).strip()))
            continue
        m = re.match(r'^\s*\d+[.)]\s+(.*)$', line)
        if m:
            blocks.append(_text_block(13, m.group(1).strip()))
            continue
        if line.lstrip().startswith('|'):
            cells = [c.strip() for c in line.strip().strip('|').split('|')]
            if all(re.match(r'^:?-{2,}:?$', c) for c in cells if c):
                continue                 # 表格分隔行丢掉
            blocks.append(_text_block(2, '    ' + ' · '.join(c for c in cells if c)))
            continue
        blocks.append(_text_block(2, line.strip()))
    return blocks


def _write_via_convert(doc_id: str, md: str, tk: str):
    """让飞书自己把 markdown 转成 block(表格能原生保留),再一次性落盘。"""
    r = rq.post(f'{_BASE}/docx/v1/documents/blocks/convert',
                headers=_H(tk),
                json={'content_type': 'markdown', 'content': md}, timeout=120).json()
    if r.get('code') != 0:
        return False, f"convert 失败: {r.get('code')} {r.get('msg')}"
    d = r.get('data') or {}
    first = d.get('first_level_block_ids') or []
    desc = d.get('blocks') or d.get('descendants') or []
    if not first or not desc:
        return False, f'convert 返回结构不符预期: {list(d.keys())}'
    def _clean(b):
        """convert 的返回是「读取态」,直接回灌会被判 invalid param。要剥三样:
        ①page 根块(外层已过滤) ②parent_id:"" ③表格的 cells / merge_info ——
        这两个是读取时才有的输出字段,创建表格只认 property.row_size/column_size"""
        o = {k: v for k, v in b.items() if k != 'parent_id'}
        if o.get('block_type') == 31 and isinstance(o.get('table'), dict):
            prop = (o['table'].get('property') or {})
            o['table'] = {'property': {k: prop[k] for k in
                                       ('row_size', 'column_size', 'column_width')
                                       if k in prop}}
        return o

    desc = [_clean(b) for b in desc if b.get('block_type') != 1]
    by_id = {b.get('block_id'): b for b in desc}
    first = [i for i in first if i in by_id]

    def _pos():
        """追加位置:descendant 的 index 不接受 -1,要给真实下标"""
        g = rq.get(f'{_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children',
                   headers=_H(tk), params={'page_size': 500}, timeout=60).json()
        return len(((g.get('data') or {}).get('items')) or [])

    step = 30
    for i in range(0, len(first), step):
        ids = first[i:i + step]
        keep, stack = set(ids), list(ids)
        while stack:
            b = by_id.get(stack.pop())
            for c in ((b or {}).get('children') or []):
                if c in by_id and c not in keep:
                    keep.add(c)
                    stack.append(c)
        payload = {'children_id': ids, 'index': _pos(),
                   'descendants': [by_id[k] for k in keep]}
        w = rq.post(f'{_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/descendant',
                    headers=_H(tk), json=payload, timeout=180).json()
        if w.get('code') != 0:
            return False, (f"descendant 写入失败(第{i//step+1}批): "
                           f"{w.get('code')} {w.get('msg')}")
    return True, f'convert 路径写入 {len(first)} 个一级块(表格原生保留)'


def _write_via_blocks(doc_id: str, md: str, tk: str):
    blocks = _md_to_blocks(md)
    step = 45
    for i in range(0, len(blocks), step):
        w = rq.post(f'{_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children',
                    headers=_H(tk),
                    json={'children': blocks[i:i + step], 'index': -1}, timeout=120).json()
        if w.get('code') != 0:
            return False, f"逐块写入失败(第{i//step+1}批): {w.get('code')} {w.get('msg')}"
    return True, f'逐块路径写入 {len(blocks)} 块(表格已降级为文本)'


@feishu_doc_bp.route('/api/erp/feishu/doc-write', methods=['POST'])
def doc_write():
    """建飞书文档并写正文。
    body: {title, markdown, document_id?(续写已有文档), share?, folder_token?}
    share: tenant_readable(默认) / tenant_editable / anyone_readable
    """
    d = request.get_json() or {}
    md = str(d.get('markdown') or '')
    if not md.strip():
        return jsonify({'success': False, 'error': '缺 markdown 正文'}), 400
    tk = _token()
    if not tk:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    doc_id = str(d.get('document_id') or '').strip()
    created = False
    if not doc_id:
        body = {'title': str(d.get('title') or '未命名文档')}
        if d.get('folder_token'):
            body['folder_token'] = str(d['folder_token'])
        r = rq.post(f'{_BASE}/docx/v1/documents', headers=_H(tk), json=body, timeout=60).json()
        if r.get('code') != 0:
            return jsonify({'success': False, 'error': f"建文档失败: {r.get('msg')}"}), 500
        doc_id = (((r.get('data') or {}).get('document')) or {}).get('document_id')
        created = True

    if d.get('debug'):
        import json as _j
        cr = rq.post(f'{_BASE}/docx/v1/documents/blocks/convert', headers=_H(tk),
                     json={'content_type': 'markdown', 'content': md}, timeout=120).json()
        dd = cr.get('data') or {}
        return jsonify({'success': True, 'debug': True, 'code': cr.get('code'),
                        'msg': cr.get('msg'), 'data_keys': list(dd.keys()),
                        'first_level_count': len(dd.get('first_level_block_ids') or []),
                        'block_count': len(dd.get('blocks') or []),
                        'sample': _j.loads(_j.dumps((dd.get('blocks') or [])[:6]))})

    # 就地重写:先清空原有正文再写,文档 URL 不变。
    # 规范这类要反复改的文件,每改一版换个链接是灾难(引用它的地方全断)
    cleared = None
    if d.get('replace') and not created:
        g = rq.get(f'{_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children',
                   headers=_H(tk), params={'page_size': 500}, timeout=60).json()
        n = len(((g.get('data') or {}).get('items')) or [])
        if n:
            dl = rq.delete(f'{_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children/batch_delete',
                           headers=_H(tk),
                           json={'start_index': 0, 'end_index': n}, timeout=120).json()
            if dl.get('code') != 0:
                return jsonify({'success': False, 'document_id': doc_id,
                                'error': f"清空原有正文失败: {dl.get('code')} {dl.get('msg')}"}), 500
            cleared = n

    # 续写/重写已有文档时也允许改标题(replace 只清正文,标题是 page 块的属性)。
    # 规范升版时标题里的版本号必须跟着走,否则文档名和内容对不上
    if d.get('title') and not created:
        rq.patch(f'{_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}',
                 headers=_H(tk),
                 json={'update_text_elements': {'elements': [
                     {'text_run': {'content': str(d['title'])}}]}}, timeout=60)

    ok, msg = _write_via_convert(doc_id, md, tk)
    path = 'convert'
    if not ok:
        ok2, msg2 = _write_via_blocks(doc_id, md, tk)
        path = 'blocks'
        if not ok2:
            return jsonify({'success': False, 'document_id': doc_id,
                            'url': f'https://{_DOC_HOST}/docx/{doc_id}',
                            'error': f'两条路径都失败。convert: {msg} | 逐块: {msg2}'}), 500
        msg = f'{msg2}（convert 不可用: {msg}）'

    try:
        rq.patch(f'{_BASE}/drive/v1/permissions/{doc_id}/public?type=docx',
                 headers=_H(tk),
                 json={'link_share_entity': d.get('share') or 'tenant_editable'}, timeout=30)
    except Exception:
        pass
    return jsonify({'success': True, 'document_id': doc_id, 'created': created,
                    'cleared_blocks': cleared,
                    'url': f'https://{_DOC_HOST}/docx/{doc_id}',
                    'path': path, 'detail': msg})

# ---------------- 云盘 ----------------

@feishu_doc_bp.route('/api/erp/feishu/drive-ls', methods=['GET'])
def drive_ls():
    """列云盘某文件夹内容。?folder_token= 不传则从应用可见的根开始"""
    tk = _token()
    if not tk:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    ft = (request.args.get('folder_token') or '').strip()
    if not ft:
        m = rq.get(f'{_BASE}/drive/explorer/v2/root_folder/meta',
                   headers=_H(tk), timeout=30).json()
        if m.get('code') != 0:
            return jsonify({'success': False,
                            'error': f"取根目录失败: {m.get('code')} {m.get('msg')}"}), 200
        ft = ((m.get('data') or {}).get('token')) or ''
    items, page = [], None
    while True:
        p = {'folder_token': ft, 'page_size': 200}
        if page:
            p['page_token'] = page
        g = rq.get(f'{_BASE}/drive/v1/files', headers=_H(tk), params=p, timeout=60).json()
        if g.get('code') != 0:
            return jsonify({'success': False, 'folder_token': ft,
                            'error': f"{g.get('code')} {g.get('msg')}"}), 200
        dd = g.get('data') or {}
        items += dd.get('files') or []
        page = dd.get('next_page_token')
        if not dd.get('has_more'):
            break
    return jsonify({'success': True, 'folder_token': ft, 'count': len(items),
                    'items': [{'name': x.get('name'), 'type': x.get('type'),
                               'token': x.get('token'), 'url': x.get('url')}
                              for x in items]})


@feishu_doc_bp.route('/api/erp/feishu/drive-find', methods=['GET'])
def drive_find():
    """按名字递归找文件夹。?name=技术资料 &depth=4"""
    tk = _token()
    if not tk:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    name = (request.args.get('name') or '').strip()
    if not name:
        return jsonify({'success': False, 'error': '缺 name'}), 400
    depth = int(request.args.get('depth') or 4)
    m = rq.get(f'{_BASE}/drive/explorer/v2/root_folder/meta',
               headers=_H(tk), timeout=30).json()
    if m.get('code') != 0:
        return jsonify({'success': False,
                        'error': f"取根目录失败: {m.get('code')} {m.get('msg')}",
                        'hint': '应用可能看不到云盘根目录,直接把文件夹链接给我即可'}), 200

    def ls(ft):
        g = rq.get(f'{_BASE}/drive/v1/files', headers=_H(tk),
                   params={'folder_token': ft, 'page_size': 200}, timeout=60).json()
        return ((g.get('data') or {}).get('files')) or []

    root = ((m.get('data') or {}).get('token')) or ''
    hits, seen, frontier = [], set(), [(root, '', 0)]
    while frontier:
        ft, path, lv = frontier.pop(0)
        if lv > depth or ft in seen:
            continue
        seen.add(ft)
        for f in ls(ft):
            cur = f'{path}/{f.get("name")}'
            if f.get('type') == 'folder':
                if name in (f.get('name') or ''):
                    hits.append({'name': f.get('name'), 'token': f.get('token'),
                                 'path': cur})
                frontier.append((f.get('token'), cur, lv + 1))
    return jsonify({'success': True, 'root': root, 'hits': hits})


@feishu_doc_bp.route('/api/erp/feishu/drive-move', methods=['POST'])
def drive_move():
    """把文件/文档挪进指定文件夹。body: {token, folder_token, type(默认docx)}"""
    d = request.get_json() or {}
    tok = str(d.get('token') or '').strip()
    fold = str(d.get('folder_token') or '').strip()
    if not tok or not fold:
        return jsonify({'success': False, 'error': '缺 token/folder_token'}), 400
    tk = _token()
    r = rq.post(f'{_BASE}/drive/v1/files/{tok}/move', headers=_H(tk),
                json={'type': d.get('type') or 'docx', 'folder_token': fold},
                timeout=60).json()
    return jsonify({'success': r.get('code') == 0,
                    'error': None if r.get('code') == 0 else f"{r.get('code')} {r.get('msg')}",
                    'data': r.get('data')})

@feishu_doc_bp.route('/api/erp/feishu/drive-upload', methods=['POST'])
def drive_upload():
    """上传本地文件到飞书云盘文件夹(multipart)。
    form: folder_token, file_name?(默认取上传文件名)  file: 文件
    飞书 upload_all 单文件上限 20MB,超了要走分片,这里不做分片——
    超限直接报错,别静默截断。"""
    ft = str(request.form.get('folder_token') or '').strip()
    f = request.files.get('file')
    if not ft or not f:
        return jsonify({'success': False, 'error': '缺 folder_token 或 file'}), 400
    data = f.read()
    if len(data) > 20 * 1024 * 1024:
        return jsonify({'success': False,
                        'error': f'{len(data)/1024/1024:.1f}MB 超过 upload_all 的 20MB 上限,'
                                 f'需改走分片上传'}), 400
    name = str(request.form.get('file_name') or f.filename or 'file.bin')
    tk = _token()
    if not tk:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    r = rq.post(f'{_BASE}/drive/v1/files/upload_all',
                headers={'Authorization': f'Bearer {tk}'},
                data={'file_name': name, 'parent_type': 'explorer',
                      'parent_node': ft, 'size': str(len(data))},
                files={'file': (name, data)}, timeout=300).json()
    if r.get('code') != 0:
        return jsonify({'success': False,
                        'error': f"{r.get('code')} {r.get('msg')}"}), 200
    tok = ((r.get('data') or {}).get('file_token')) or ''
    return jsonify({'success': True, 'file_token': tok, 'name': name,
                    'bytes': len(data),
                    'url': f'https://{_DOC_HOST}/file/{tok}'})

@feishu_doc_bp.route('/api/erp/feishu/doc-image', methods=['POST'])
def doc_image():
    """往飞书文档末尾插一张图(multipart)。form: document_id, caption?; file: 图片
    飞书 docx 插图是三步:先建空图片块 → 以该块为 parent_node 上传素材 → 把素材 token 写回图片块。
    直接往 convert 里塞 markdown 图片是不行的,素材必须挂在块上。"""
    doc_id = str(request.form.get('document_id') or '').strip()
    f = request.files.get('file')
    if not doc_id or not f:
        return jsonify({'success': False, 'error': '缺 document_id 或 file'}), 400
    data = f.read()
    if len(data) > 20 * 1024 * 1024:
        return jsonify({'success': False, 'error': f'{len(data)/1024/1024:.1f}MB 超过 20MB 上限'}), 400
    name = str(request.form.get('file_name') or f.filename or 'image.png')
    tk = _token()
    if not tk:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    kids = f'{_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children'
    r = rq.post(kids, headers=_H(tk), json={'children': [{'block_type': 27, 'image': {}}], 'index': -1},
                timeout=60).json()
    if r.get('code') != 0:
        return jsonify({'success': False, 'error': f"建图片块失败 {r.get('code')} {r.get('msg')}"}), 500
    blk = (((r.get('data') or {}).get('children')) or [{}])[0].get('block_id')
    u = rq.post(f'{_BASE}/drive/v1/medias/upload_all',
                headers={'Authorization': f'Bearer {tk}'},
                data={'file_name': name, 'parent_type': 'docx_image', 'parent_node': blk, 'size': str(len(data))},
                files={'file': (name, data)}, timeout=300).json()
    if u.get('code') != 0:
        return jsonify({'success': False, 'block_id': blk,
                        'error': f"上传素材失败 {u.get('code')} {u.get('msg')}"}), 500
    ftok = ((u.get('data') or {}).get('file_token')) or ''
    w = rq.patch(f'{_BASE}/docx/v1/documents/{doc_id}/blocks/{blk}', headers=_H(tk),
                 json={'replace_image': {'token': ftok}}, timeout=60).json()
    if w.get('code') != 0:
        return jsonify({'success': False, 'block_id': blk, 'file_token': ftok,
                        'error': f"写回图片块失败 {w.get('code')} {w.get('msg')}"}), 500
    cap = str(request.form.get('caption') or '').strip()
    if cap:
        try:
            rq.post(kids, headers=_H(tk), json={'children': [_text_block(2, cap)], 'index': -1}, timeout=60)
        except Exception:
            pass
    return jsonify({'success': True, 'document_id': doc_id, 'block_id': blk, 'file_token': ftok,
                    'bytes': len(data), 'url': f'https://{_DOC_HOST}/docx/{doc_id}'})


@feishu_doc_bp.route('/api/erp/feishu/whoami', methods=['GET'])
def whoami():
    """后端是以哪个飞书应用的身份在调用。
    加文件夹协作者时要搜的是应用**显示名**,不是 app_id,所以得能查出来。"""
    import os
    tk = _token()
    if not tk:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    aid = os.getenv('FEISHU_APP_ID') or ''
    out = {'success': True, 'app_id': aid, 'app_name': None, 'source': None}
    b = rq.get(f'{_BASE}/bot/v3/info', headers=_H(tk), timeout=30).json()
    if b.get('code') == 0:
        bot = b.get('bot') or {}
        out['app_name'] = bot.get('app_name')
        out['open_id'] = bot.get('open_id')
        out['source'] = 'bot/v3/info'
    else:
        out['bot_error'] = f"{b.get('code')} {b.get('msg')}"
    if not out['app_name'] and aid:
        a = rq.get(f'{_BASE}/application/v6/applications/{aid}',
                   headers=_H(tk), params={'lang': 'zh_cn'}, timeout=30).json()
        if a.get('code') == 0:
            app = ((a.get('data') or {}).get('app')) or {}
            out['app_name'] = app.get('app_name')
            out['source'] = 'application/v6'
        else:
            out['app_error'] = f"{a.get('code')} {a.get('msg')}"
    return jsonify(out)

@feishu_doc_bp.route('/api/erp/feishu/drive-delete', methods=['POST'])
def drive_delete():
    """删除云盘文件/文档(进回收站,可在飞书里还原)。
    body: {token, type} type: docx / file / sheet / folder ..."""
    d = request.get_json() or {}
    tok = str(d.get('token') or '').strip()
    typ = str(d.get('type') or 'docx').strip()
    if not tok:
        return jsonify({'success': False, 'error': '缺 token'}), 400
    tk = _token()
    r = rq.delete(f'{_BASE}/drive/v1/files/{tok}', headers=_H(tk),
                  params={'type': typ}, timeout=60).json()
    return jsonify({'success': r.get('code') == 0,
                    'error': None if r.get('code') == 0 else f"{r.get('code')} {r.get('msg')}"})
