"""Resolve original ERP files, technical documents, approved subitems, and session workspace files into owner-scoped, immutable mail attachments."""
import dsh_config  # 本公司配置(值在 coo/site_config.json)
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
import uuid

import requests

_SEARCH_ALIASES = [tuple(x) for x in json.loads(dsh_config.default('SEARCH_ALIASES') or '[]')]


def _applications(binding):
    from business import BusinessTools, identity, coo_agent
    import ingest
    tools = BusinessTools(binding)
    previous = identity.current()
    identity.set_current(tools.actor)
    try:
        result = coo_agent.erp.get('/api/erp/subitem-apply/list', timeout=60)
    finally:
        identity.set_current(previous)
    if result.get('success') is not True or not isinstance(result.get('items'), list):
        raise ValueError('ERP 未确认子件承认资料，不能猜测附件')
    return result['items']


def _erp_files_search(keyword, binding):
    """Query ERP File Library (`erp_file`) and effective `tech_doc` when live ERP binding is active."""
    if not isinstance(binding, dict) or not (os.getenv('COO_KEY') or os.getenv('ERP_BASE')):
        return []
    from business import BusinessTools, identity, coo_agent
    import ingest
    tools = BusinessTools(binding)
    previous = identity.current()
    identity.set_current(tools.actor)
    try:
        result = coo_agent.erp.get('/api/erp/ai/files/search', {'q': keyword}, timeout=60)
    except Exception:
        return []
    finally:
        identity.set_current(previous)
    if isinstance(result, dict) and result.get('success') is True and isinstance(result.get('files'), list):
        return result['files']
    return []


def _erp_file_bytes(params, expected_name, binding):
    if not isinstance(binding, dict):
        raise ValueError('缺少已核实的业务身份，无法读取ERP原件')
    from business import BusinessTools, identity, coo_agent
    import ingest
    tools = BusinessTools(binding)
    previous = identity.current()
    identity.set_current(tools.actor)
    try:
        headers = coo_agent.erp._h(json_body=False)
        url = coo_agent.erp.BASE + '/api/erp/ai/files/content'
        limit = int(os.getenv('COO_MAIL_ATTACHMENT_MAX_BYTES', str(20 * 1024 * 1024)))
        chunks, size = [], 0
        with requests.get(url, params=params, headers=headers, timeout=60, stream=True, allow_redirects=False) as response:
            if response.is_redirect:
                raise ValueError('ERP 原文件接口发生重定向，已拒绝跟随')
            if response.status_code != 200:
                try:
                    err = response.json().get('error') or f'HTTP {response.status_code}'
                except Exception:
                    err = f'HTTP {response.status_code}'
                raise ValueError(f'无法读取ERP原文件：{err}')
            server_name = unquote(response.headers.get('X-ERP-File-Name') or '').strip()
            if server_name and server_name != expected_name:
                raise ValueError(f'文件名与ERP登记原件不一致（原件名为 {server_name}），不能改名或替换附件')
            expected_sha = (response.headers.get('X-ERP-File-SHA256') or '').strip().lower()
            for chunk in response.iter_content(65536):
                size += len(chunk)
                if size > limit:
                    raise ValueError('附件超过邮件大小上限，尚未发送')
                chunks.append(chunk)
        data = b''.join(chunks)
        if expected_sha and hashlib.sha256(data).hexdigest() != expected_sha:
            raise ValueError('ERP 原文件哈希校验不一致，已停止准备')
        return data
    finally:
        identity.set_current(previous)


def _workspace_dir(session_id):
    state = os.getenv('SOAI_DSH_STATE') or os.getenv('COO_MAIL_STATE_DIR')
    if not state or not isinstance(session_id, str) or not session_id.strip():
        return None
    digest = hashlib.sha256(session_id.encode('utf-8')).hexdigest()[:24]
    slug = re.sub(r'[^A-Za-z0-9_-]', '', session_id)[:24] or 'session'
    root = (Path(state) / 'python-workspaces' / f'{slug}-{digest}').resolve()
    return root if root.is_dir() else None


def _feishu_chat_files_search(keyword, binding):
    """Search authorized Feishu group/DM file messages in `feishu_msg` when live storage is active."""
    sb_url = os.getenv('SUPABASE_URL', '').strip()
    sb_key = os.getenv('SUPABASE_SERVICE_ROLE_KEY', '').strip()
    if not isinstance(binding, dict) or not sb_url or not sb_key or sb_key == 'soai-sandbox':
        return []
    from business import BusinessTools, identity, coo_agent
    import ingest
    tools = BusinessTools(binding)
    previous = identity.current()
    identity.set_current(tools.actor)
    try:
        ok, _why, scope = coo_agent.policy.allowed('list_group_files', {}, tools.actor)
        if not ok:
            return []
        scoped_chat = (scope or {}).get('chat_id')
        if scoped_chat:
            chats = list(dict.fromkeys([c for c in (tools._context.get('chat_id'), scoped_chat) if c]))
        else:
            cur = tools._context.get('chat_id')
            chats = [cur, None] if cur else [None]
        seen, matches = set(), []
        for chat_id in chats:
            for row in coo_agent.store.group_files('', days=90, limit=100, chat_id=chat_id):
                mid = row.get('message_id')
                if not mid:
                    continue
                for f in row.get('files') or []:
                    fname = (f.get('file_name') or row.get('name') or '').strip()
                    if not fname or (mid, fname) in seen:
                        continue
                    hay = f"{fname} {row.get('name') or ''} {row.get('sender') or ''} {row.get('chat') or ''} {mid}"
                    if _matches(hay, keyword):
                        seen.add((mid, fname))
                        matches.append({
                            'source_kind': 'feishu_message',
                            'source_message_id': mid,
                            'file_name': fname,
                            'sender': row.get('sender'),
                            'at': row.get('at'),
                            'chat': row.get('chat') or '飞书会话',
                            'doc_type': '飞书会话原文件',
                            'status': '已接收',
                        })
        return matches
    except Exception:
        return []
    finally:
        identity.set_current(previous)


def _feishu_message_bytes(message_id, expected_name, binding):
    """Download an exact original file from an authorized Feishu group or private DM message."""
    if not isinstance(message_id, str) or not re.fullmatch(r'om_[A-Za-z0-9_-]+', message_id):
        raise ValueError('source_message_id 须为真实飞书消息编号（om_...）')
    if not isinstance(binding, dict):
        raise ValueError('缺少已核实的业务身份，无法读取飞书会话文件')
    from business import BusinessTools, identity, coo_agent
    import ingest
    tools = BusinessTools(binding)
    previous = identity.current()
    identity.set_current(tools.actor)
    try:
        ok, why, scope = coo_agent.policy.allowed('list_group_files', {}, tools.actor)
        if not ok:
            raise ValueError(why or '当前身份无权读取飞书附件')
        scoped_chat = (scope or {}).get('chat_id')
        allowed_chats = ({c for c in (tools._context.get('chat_id'), scoped_chat) if c}
                         if scoped_chat else None)
        resp = requests.get(f'{coo_agent.feishu._FS}/im/v1/messages/{message_id}',
                            headers=coo_agent.feishu._h(), timeout=30, allow_redirects=False)
        resp.raise_for_status()
        body = resp.json()
        if body.get('code') != 0:
            raise ValueError('无法读取飞书原文件消息：' + str(body.get('code')))
        message = next((m for m in (body.get('data') or {}).get('items') or []
                        if m.get('message_id') == message_id), None)
        if not message or message.get('deleted'):
            raise ValueError('飞书原文件消息不存在或已撤回')
        if allowed_chats is not None and message.get('chat_id') not in allowed_chats:
            raise ValueError('该飞书原文件不属于当前授权会话范围')
        normalized = ingest.normalize(message, message['chat_id'], None, {})
        files = [f for f in normalized.get('files') or [] if f.get('file_name') == expected_name and f.get('file_key')]
        if len(files) != 1:
            raise ValueError('该飞书消息中未唯一匹配完整原文件名，不能替换附件')
        file_info = files[0]
        limit = int(os.getenv('COO_MAIL_ATTACHMENT_MAX_BYTES', str(20 * 1024 * 1024)))
        cache_root = os.getenv('COO_ATTACHMENT_CACHE_DIR')
        if cache_root:
            cache_file = Path(cache_root) / hashlib.sha256((message_id + '\0' + file_info['file_key']).encode()).hexdigest()
            if cache_file.is_file() and 0 < cache_file.stat().st_size <= limit:
                return cache_file.read_bytes()
        data, err = coo_agent.feishu.download(message_id, file_info['file_key'],
                                              kind=file_info.get('kind') or 'file', max_bytes=limit)
        if not data:
            raise ValueError(f'飞书原文件下载失败：{err}')
        return data
    finally:
        identity.set_current(previous)


def _feishu_drive_bytes(drive_token, expected_name, binding):
    """Download a verified file from company Feishu Drive after matching its exact Drive title."""
    if not isinstance(drive_token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{6,128}', drive_token):
        raise ValueError('drive_file_token 格式无效')
    if not isinstance(binding, dict):
        raise ValueError('缺少已核实的业务身份，无法读取飞书云盘文件')
    from business import BusinessTools, identity, coo_agent
    import ingest
    tools = BusinessTools(binding)
    if tools.actor.anonymous:
        raise ValueError('读取飞书云盘原件需要先确认企业成员身份')
    previous = identity.current()
    identity.set_current(tools.actor)
    try:
        meta_resp = requests.post(
            f'{coo_agent.feishu._FS}/drive/v1/metas/batch_query',
            headers=coo_agent.feishu._h(),
            json={'request_docs': [{'doc_token': drive_token, 'doc_type': 'file'}]},
            timeout=30,
            allow_redirects=False,
        )
        meta_resp.raise_for_status()
        meta_json = meta_resp.json()
        if meta_json.get('code') != 0:
            raise ValueError('无法核实飞书云盘文件元数据：' + str(meta_json.get('code')))
        metas = (meta_json.get('data') or {}).get('metas') or []
        hit = next((m for m in metas if m.get('doc_token') == drive_token), None)
        if not hit:
            raise ValueError('飞书云盘中未找到该文件或应用无可见权限')
        real_title = str(hit.get('title') or '').strip()
        if real_title and real_title != expected_name:
            raise ValueError(f'文件名与飞书云盘原件不一致（原件名为 {real_title}），不能改名或替换附件')
        limit = int(os.getenv('COO_MAIL_ATTACHMENT_MAX_BYTES', str(20 * 1024 * 1024)))
        chunks, size = [], 0
        with requests.get(
            f'{coo_agent.feishu._FS}/drive/v1/medias/{drive_token}/download',
            headers={'Authorization': f'Bearer {coo_agent.feishu.token()}'},
            timeout=90,
            stream=True,
            allow_redirects=False,
        ) as dl:
            if dl.is_redirect:
                raise ValueError('飞书云盘下载发生重定向，已拒绝跟随')
            if dl.status_code != 200:
                raise ValueError(f'飞书云盘原文件下载失败 HTTP {dl.status_code}')
            for chunk in dl.iter_content(65536):
                size += len(chunk)
                if size > limit:
                    raise ValueError('飞书云盘文件超过邮件附件大小上限，尚未发送')
                chunks.append(chunk)
        return b''.join(chunks)
    finally:
        identity.set_current(previous)


def _term_variants(word):
    w = word.casefold()
    out = {w}
    for a, b in _SEARCH_ALIASES:      # 繁简、客户代号与本名……两个方向都换(私有配置 SEARCH_ALIASES)
        out.add(w.replace(a, b))
        out.add(w.replace(b, a))
    return out


def _matches(text, keyword):
    q = (keyword or '').strip()
    if not q:
        return True
    hay = (text or '').casefold()
    tokens = [t for t in re.split(r'\s+', q) if t]
    return all(any(v in hay for v in _term_variants(tok)) for tok in tokens)


def find(keyword, binding, *, session_id=None):
    """Return discoverable ERP files, effective tech docs, approved subitem files, and session workspace files without exposing storage URLs."""
    matches = []

    ws = _workspace_dir(session_id)
    if ws is not None:
        for entry in sorted(ws.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_file():
                continue
            if _matches(entry.name, keyword):
                matches.append({
                    'source_kind': 'workspace',
                    'workspace_file': True,
                    'file_name': entry.name,
                    'size': entry.stat().st_size,
                    'doc_type': '当前会话生成文件',
                    'status': '已生成',
                })

    for item in _feishu_chat_files_search(keyword, binding):
        matches.append(item)

    for item in _erp_files_search(keyword, binding):
        clean = {k: v for k, v in item.items() if k not in ('file_url', 'storage_path', 'url')}
        matches.append(clean)

    rows = _applications(binding)
    for row in rows:
        if row.get('status') != '已批准':
            continue
        for file in row.get('files') or []:
            text = ' '.join(str(row.get(k) or '') for k in ('name', 'maker', 'maker_part_no', 'zb_code')) + ' ' + str(file.get('title') or '')
            if _matches(text, keyword):
                matches.append({
                    'source_kind': 'subitem_apply',
                    'application_id': row['id'],
                    'zb_code': row.get('zb_code'),
                    'part_no': str(row.get('maker_part_no') or '').strip(),
                    'maker': row.get('maker'),
                    'file_name': file.get('title'),
                    'doc_type': file.get('doc_type'),
                    'status': row['status'],
                })

    return {
        'files': matches[:50],
        'matches_in_source': len(matches),
        'truncated': len(matches) > 50,
        'source_limit_reached': len(rows) >= 1000,
        'source': '飞书会话原文件、ERP文件库、有效技术资料、已批准子件承认申请及当前会话生成文件',
    }


def setup(db):
    db.execute('CREATE TABLE IF NOT EXISTS mail_attachment (ref TEXT PRIMARY KEY,owner TEXT NOT NULL,'
               'account TEXT NOT NULL,payload TEXT NOT NULL)')


def records(box, db, refs):
    """Only references owned by this mailbox can become outgoing attachments."""
    setup(db)
    output = []
    for ref in refs:
        row = db.execute('SELECT payload FROM mail_attachment WHERE ref=? AND owner=? AND account=?',
                         (ref, box.owner, box.account['address'])).fetchone()
        if row is None:
            raise ValueError('附件不属于当前已授权邮箱，请重新准备')
        output.append(json.loads(row['payload']))
    return output


def content(box, item):
    """Recheck owned cache location and original bytes immediately before sending."""
    root = box.path.parent / 'mail-attachments' / hashlib.sha256(box.owner.encode()).hexdigest()
    path = (root / item['sha256'] / item['name']).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError('原附件缓存已失效，请重新准备')
    limit = int(os.getenv('COO_MAIL_ATTACHMENT_MAX_BYTES', str(20 * 1024 * 1024)))
    if not 0 < path.stat().st_size <= limit:
        raise ValueError('附件大小超出当前邮件上限')
    data = path.read_bytes()
    if len(data) != item['size'] or hashlib.sha256(data).hexdigest() != item['sha256']:
        raise ValueError('附件内容已改变，发送已停止')
    return data


def _validate_filename(name):
    if not isinstance(name, str) or not name or name in ('.', '..') or any(c in name for c in '/\\\r\n\0'):
        raise ValueError('原文件名无效')
    return name


def _store_verified_attachment(box, db, name, data, meta):
    limit = int(os.getenv('COO_MAIL_ATTACHMENT_MAX_BYTES', str(20 * 1024 * 1024)))
    if not data or len(data) > limit:
        raise ValueError('附件为空或超过邮件大小上限，尚未发送')
    if name.lower().endswith('.pdf') and not data.startswith(b'%PDF-'):
        raise ValueError('ERP 原文件为空或PDF内容无效')
    size = len(data)
    digest = hashlib.sha256(data).hexdigest()
    root = box.path.parent / 'mail-attachments' / hashlib.sha256(box.owner.encode()).hexdigest() / digest
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    path = root / name
    path.write_bytes(data)
    path.chmod(0o600)
    ref = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([box.owner, box.account['address'], digest, name])).hex
    item = {'attachment_ref': ref, 'name': name, 'size': size, 'sha256': digest, **meta}
    setup(db)
    db.execute('INSERT OR IGNORE INTO mail_attachment VALUES (?,?,?,?)',
               (ref, box.owner, box.account['address'], json.dumps(item)))
    db.commit()
    return item


def prepare(box, db, args, binding, *, session_id=None):
    name = _validate_filename(args['file_name'])
    selectors = [
        key for key in ('application_id', 'file_token', 'doc_id', 'source_message_id', 'drive_file_token')
        if args.get(key)
    ] + (['workspace_file'] if args.get('workspace_file') is True else [])
    if len(selectors) != 1:
        raise ValueError('须唯一指定一个附件来源标识（source_message_id / drive_file_token / file_token / doc_id / application_id / workspace_file=true）')

    kind = selectors[0]
    if kind == 'source_message_id':
        msg_id = str(args['source_message_id']).strip()
        data = _feishu_message_bytes(msg_id, name, binding)
        return _store_verified_attachment(box, db, name, data, {
            'source_kind': 'feishu_message',
            'source_message_id': msg_id,
        })

    if kind == 'drive_file_token':
        dtok = str(args['drive_file_token']).strip()
        data = _feishu_drive_bytes(dtok, name, binding)
        return _store_verified_attachment(box, db, name, data, {
            'source_kind': 'feishu_drive',
            'drive_file_token': dtok,
        })

    if kind == 'application_id':
        rows = [r for r in _applications(binding) if r.get('id') == args['application_id'] and r.get('status') == '已批准']
        files = [f for row in rows for f in row.get('files') or [] if f.get('title') == name]
        if len(rows) != 1 or len(files) != 1:
            raise ValueError('未唯一找到已批准资料的原文件，不能替换或猜测附件')
        file = files[0]
        base = os.getenv('SUPABASE_URL', '').rstrip('/')
        url = file.get('file_url')
        if not base or not isinstance(url, str) or not url.startswith(base + '/storage/v1/object/public/tech-docs/') or '..' in unquote(urlsplit(url).path).split('/'):
            raise ValueError('原文件不在配置的ERP技术资料存储中')
        limit = int(os.getenv('COO_MAIL_ATTACHMENT_MAX_BYTES', str(20 * 1024 * 1024)))
        chunks, size = [], 0
        with requests.get(url, timeout=60, stream=True, allow_redirects=False) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError('ERP 原文件未直接返回内容')
            for chunk in response.iter_content(65536):
                size += len(chunk)
                if size > limit:
                    raise ValueError('附件超过邮件大小上限，尚未发送')
                chunks.append(chunk)
        data = b''.join(chunks)
        return _store_verified_attachment(box, db, name, data, {
            'source_kind': 'subitem_apply',
            'application_id': rows[0]['id'],
            'zb_code': rows[0].get('zb_code'),
            'part_no': str(rows[0].get('maker_part_no') or '').strip(),
        })

    if kind == 'file_token':
        token = str(args['file_token']).strip()
        data = _erp_file_bytes({'file_token': token}, name, binding)
        return _store_verified_attachment(box, db, name, data, {
            'source_kind': 'erp_file',
            'file_token': token,
        })

    if kind == 'doc_id':
        doc_id = str(args['doc_id']).strip()
        data = _erp_file_bytes({'doc_id': doc_id}, name, binding)
        return _store_verified_attachment(box, db, name, data, {
            'source_kind': 'tech_doc',
            'doc_id': doc_id,
        })

    ws = _workspace_dir(session_id)
    if ws is None:
        raise ValueError('当前会话无Python生成文件目录，无法读取工作区附件')
    candidate = ws / name
    if candidate.is_symlink():
        raise ValueError('工作区附件不能为符号链接')
    resolved = candidate.resolve()
    if not resolved.is_relative_to(ws) or not resolved.is_file():
        raise ValueError('当前会话工作区未找到该生成文件')
    limit = int(os.getenv('COO_MAIL_ATTACHMENT_MAX_BYTES', str(20 * 1024 * 1024)))
    if not 0 < resolved.stat().st_size <= limit:
        raise ValueError('工作区附件为空或超过邮件大小上限，尚未发送')
    return _store_verified_attachment(box, db, name, resolved.read_bytes(), {
        'source_kind': 'workspace',
    })
