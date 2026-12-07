# -*- coding: utf-8 -*-
"""Isolated ERP code sandbox, hard safety gates, main-group confirmation, and auto-merge/rollback."""
from __future__ import annotations
import dsh_config  # 本公司配置(值在 coo/site_config.json)
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4

import requests
import erp
import feishu
from david_identity import autonomy_enabled

ALLOWED_PREFIXES = ('backend/', 'frontend/', 'docs/', 'coo/', 'dsh/skills/')
FORBIDDEN_EXACT_OR_PREFIX = (
    '.git', '.github', '.env', 'coo/Dockerfile', 'coo/Procfile', 'coo/railway.json',
    'backend/auth_gate.py', 'backend/role_api.py',
    'coo/identity.py', 'coo/policy.py', 'coo/kingdee_tools.py',
    'dsh/production.py', 'dsh/transport.py', 'dsh/worker.py', 'dsh/erp_evolver.py',
    'dsh/runtime/',
)
DESTRUCTIVE_RE = re.compile(
    r'(?:\bDROP\s+(?:TABLE|COLUMN|SCHEMA|DATABASE|INDEX)\b|'
    r'\bTRUNCATE\b|'
    r'\bALTER\s+TABLE\b[^;\n]*\bDROP\b|'
    r'\bDELETE\s+FROM\s+[A-Za-z_][A-Za-z0-9_]*\s*;|'
    r'/kapi/v2/[^\s"\']*/(?:save|submit|audit|unAudit|delete)\b)',
    re.IGNORECASE,
)
SECRET_FILE_RE = re.compile(r'(?:^|/)\.env(?:\.|$)|secret|credential|private_key|\.pem$|\.key$', re.IGNORECASE)

_APPROVE_TOKEN = r'(?:同意(?:升级|上线)?|批准(?:升级|上线)?|确认(?:升级|上线)?|可以(?:升级|上线|升|上)?|行|好的?|没问题|通过|上吧|升吧|升级吧?|上线吧?|合并吧?|允许升级|ok|lgtm)'
_APPROVE_SHORT_RE = re.compile(
    rf'^{_APPROVE_TOKEN}(?:[，,、。.\s]+{_APPROVE_TOKEN})*[！!。.,，\s]*$',
    re.IGNORECASE,
)
_NEGATION_OR_CHANGE_RE = re.compile(r'(?:不|别|暂缓|等等|等下|慢着|先别|改|加|删|补|换|缺|错|但是|不过|[？?])')
_CANCEL_RE = re.compile(r'^(?:取消|取消升级|不要升|不升了|别升了?|驳回|作废|关闭升级)[！!。.,，\s]*$')
_HOLD_RE = re.compile(r'^(?:等等|等一下|等下|先别升?|暂缓|暂停|暂停升级|慢着|hold|wait)[！!。.,，\s]*$', re.IGNORECASE)


def _auto_merge_delay_sec() -> int:
    """Default 5-minute (300s) silence window in MAIN_CHAT_ID before auto-merging an uncontested PR."""
    try:
        return max(30, int(os.getenv('SOAI_ERP_AUTO_MERGE_SEC', '300')))
    except ValueError:
        return 300


def _state_dir():
    return Path(os.environ.get('SOAI_DSH_STATE', '/data/soai-dsh')).resolve()


def _db_conn(state_dir=None):
    base = Path(state_dir) if state_dir else _state_dir()
    base.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(base / 'erp_upgrades.sqlite', timeout=15, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS erp_upgrades(
            upgrade_id TEXT PRIMARY KEY,
            pr_number INTEGER,
            pr_url TEXT,
            branch TEXT NOT NULL,
            head_sha TEXT NOT NULL,
            title TEXT NOT NULL,
            reason TEXT NOT NULL,
            impact_summary TEXT NOT NULL,
            files_json TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            confirm_message_id TEXT,
            state TEXT NOT NULL DEFAULT 'awaiting_reply',
            approved_by TEXT,
            merge_sha TEXT,
            error TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            auto_merge_after REAL
        );
        CREATE INDEX IF NOT EXISTS erp_upgrades_msg ON erp_upgrades(confirm_message_id);
    ''')
    cols = {r['name'] for r in db.execute('PRAGMA table_info(erp_upgrades)')}
    if 'auto_merge_after' not in cols:
        db.execute('ALTER TABLE erp_upgrades ADD COLUMN auto_merge_after REAL')
        db.commit()
    return db


def _github_repo():
    repo = (os.getenv('SOAI_GITHUB_REPO') or dsh_config.default('SOAI_GITHUB_REPO')).strip()
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise ValueError('Invalid SOAI_GITHUB_REPO')
    return repo


def _github_token():
    return (os.getenv('SOAI_GITHUB_TOKEN') or os.getenv('GITHUB_TOKEN') or '').strip()


def _internal_domains():
    raw = dsh_config.get('COO_INTERNAL_DOMAINS')
    return tuple(d.strip().lower() for d in raw.split(',') if d.strip())


def is_internal_colleague(user):
    """Verify the responder is an active company member and not an external guest email."""
    if not isinstance(user, dict) or not user.get('active') or not user.get('feishuOpenId'):
        return False
    emails = [str(e).strip().lower() for e in ([user.get('email')] + list(user.get('emails') or [])) if e and '@' in str(e)]
    if not emails:
        # Internal Feishu directory member without email is verified by feishu_people() active company roster.
        return True
    domains = _internal_domains()
    return any(any(em.rsplit('@', 1)[1] == d or em.rsplit('@', 1)[1].endswith('.' + d) for d in domains) for em in emails)


def classify_upgrade_reply(text):
    """Deterministically classify a parent-linked group reply as approve, cancel, hold, or revise."""
    cleaned = re.sub(r'@[^\s]+', '', str(text or '')).strip()
    if not cleaned:
        return 'ignore'
    if _CANCEL_RE.match(cleaned):
        return 'cancel'
    if _HOLD_RE.match(cleaned):
        return 'hold'
    if not _NEGATION_OR_CHANGE_RE.search(cleaned):
        if _APPROVE_SHORT_RE.match(cleaned):
            return 'approve'
    return 'revise'


def normalize_rel_path(raw_path):
    """Enforce relative POSIX repo paths within allowed directories and outside protected gates."""
    s = str(raw_path or '').strip().replace('\\', '/').lstrip('/')
    if not s or '..' in s.split('/'):
        raise ValueError(f'非法文件路径：{raw_path}')
    norm = str(PurePosixPath(s))
    if norm.startswith('../') or norm == '.' or SECRET_FILE_RE.search(norm):
        raise ValueError(f'禁止访问敏感或越界路径：{norm}')
    if not any(norm.startswith(prefix) for prefix in ALLOWED_PREFIXES):
        raise ValueError(f'路径不在允许修改范围内（仅允许 {ALLOWED_PREFIXES}）：{norm}')
    for bad in FORBIDDEN_EXACT_OR_PREFIX:
        if norm == bad or norm.startswith(bad.rstrip('/') + '/'):
            raise ValueError(f'安全门禁拦截：禁止修改受保护核心文件 {norm}')
    return norm


def validate_upgrade_changes(changes):
    """Validate structural, path, size, and non-destructive SQL invariants before touching git."""
    if not isinstance(changes, list) or not (1 <= len(changes) <= 8):
        raise ValueError('单次 ERP 升级须包含 1~8 个文件变更')
    total_chars = 0
    normalized = []
    seen_paths = set()
    for item in changes:
        if not isinstance(item, dict):
            raise ValueError('changes 每项必须是对象')
        path = normalize_rel_path(item.get('path'))
        if path in seen_paths:
            raise ValueError(f'同一文件请合并为一处修改：{path}')
        seen_paths.add(path)
        mode = str(item.get('mode') or 'edit').strip().lower()
        if mode not in ('edit', 'create'):
            raise ValueError(f'mode 仅支持 edit 或 create：{path}')
        if mode == 'create':
            content = str(item.get('content') or '')
            if not content.strip():
                raise ValueError(f'新建文件内容不能为空：{path}')
            if DESTRUCTIVE_RE.search(content):
                raise ValueError(f'安全门禁拦截：{path} 包含破坏性数据库或受限实账写入语句')
            total_chars += len(content)
            normalized.append({'path': path, 'mode': 'create', 'content': content, 'overwrite': bool(item.get('overwrite'))})
        else:
            edits = item.get('edits')
            if edits is None:
                edits = [{'target': item.get('target'), 'replacement': item.get('replacement')}]
            if not isinstance(edits, list) or not (1 <= len(edits) <= 12):
                raise ValueError(f'{path} 的 edits 须为 1~12 处替换')
            clean_edits = []
            for ed in edits:
                target = str((ed or {}).get('target') or '')
                replacement = str((ed or {}).get('replacement') if (ed or {}).get('replacement') is not None else '')
                if not target:
                    raise ValueError(f'{path} 的替换缺少非空 target 原文')
                if target == replacement:
                    raise ValueError(f'{path} 的 target 与 replacement 相同')
                if DESTRUCTIVE_RE.search(replacement):
                    raise ValueError(f'安全门禁拦截：{path} 包含破坏性数据库或受限实账写入语句')
                total_chars += len(replacement)
                clean_edits.append({'target': target, 'replacement': replacement})
            normalized.append({'path': path, 'mode': 'edit', 'edits': clean_edits})
    if total_chars > 120000:
        raise ValueError('单次变更代码量超过 120KB 上限，请拆分为小步安全升级')
    return normalized


def _git(args, cwd, token='', timeout=120):
    cmd = ['git']
    if token:
        basic = base64.b64encode(f'x-access-token:{token}'.encode('utf-8')).decode('ascii')
        cmd.extend(['-c', f'http.https://github.com/.extraheader=Authorization: Basic {basic}'])
    cmd.extend(args)
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0'}
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
    if proc.returncode != 0:
        err = re.sub(r'Basic\s+[A-Za-z0-9+/=]+', 'Basic [REDACTED]', (proc.stderr or proc.stdout or '').strip())
        raise RuntimeError(f"git {' '.join(args[:3])} 失败: {err[:500]}")
    return proc.stdout


def _ensure_repo(sandbox_root, repo_slug, token=''):
    repo_dir = Path(sandbox_root) / 'repo'
    url = f'https://github.com/{repo_slug}.git'
    if not (repo_dir / '.git').exists():
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        _git(['clone', '--depth', '30', '--branch', 'main', url, str(repo_dir)], cwd=repo_dir.parent, token=token, timeout=180)
    else:
        _git(['fetch', '--depth', '30', 'origin', 'main'], cwd=repo_dir, token=token, timeout=120)
    return repo_dir


def _local_fallback_root():
    """Allow read-only code inspection when local checkout exists or inside container /app."""
    here = Path(__file__).resolve().parent.parent
    return here


def inspect_code(args):
    """Read or search ERP/COO repository files safely inside allowed directories."""
    action = str(args.get('action') or 'read').strip().lower()
    token = _github_token()
    try:
        repo_dir = _ensure_repo(_state_dir() / 'erp-sandbox', _github_repo(), token=token)
    except Exception:
        repo_dir = _local_fallback_root()

    if action == 'tree':
        prefix = str(args.get('path') or 'backend').strip().replace('\\', '/').strip('/')
        if not any((prefix + '/').startswith(p) or p.startswith(prefix + '/') for p in ALLOWED_PREFIXES):
            raise ValueError(f'仅允许浏览 {ALLOWED_PREFIXES}')
        base = (repo_dir / prefix).resolve()
        if not base.exists():
            return {'ok': True, 'path': prefix, 'files': []}
        files = []
        for p in sorted(base.rglob('*')):
            if p.is_file() and 'node_modules' not in p.parts and '__pycache__' not in p.parts and '.next' not in p.parts:
                rel = p.relative_to(repo_dir).as_posix()
                if not SECRET_FILE_RE.search(rel):
                    files.append(rel)
                    if len(files) >= 250:
                        break
        return {'ok': True, 'path': prefix, 'files': files}

    if action == 'search':
        pattern = str(args.get('pattern') or '').strip()
        if not pattern or len(pattern) > 120:
            raise ValueError('search 需要提供 1~120 字符的 pattern')
        scope = str(args.get('path') or 'backend').strip().replace('\\', '/').strip('/')
        base = (repo_dir / scope).resolve()
        if not base.exists():
            return {'ok': True, 'matches': []}
        rx = re.compile(pattern, re.IGNORECASE)
        matches = []
        for p in sorted(base.rglob('*')):
            if not p.is_file() or p.suffix not in ('.py', '.ts', '.tsx', '.js', '.mjs', '.md', '.sql'):
                continue
            if any(part in ('node_modules', '__pycache__', '.next', '.git') for part in p.parts):
                continue
            rel = p.relative_to(repo_dir).as_posix()
            if SECRET_FILE_RE.search(rel):
                continue
            try:
                lines = p.read_text(encoding='utf-8', errors='replace').splitlines()
            except Exception:
                continue
            for idx, line in enumerate(lines, 1):
                if rx.search(line):
                    matches.append({'path': rel, 'line': idx, 'text': line[:220]})
                    if len(matches) >= 80:
                        return {'ok': True, 'matches': matches, 'truncated': True}
        return {'ok': True, 'matches': matches}

    if action == 'read':
        rel = normalize_rel_path(args.get('path'))
        target = (repo_dir / rel).resolve()
        if not target.is_file():
            raise ValueError(f'文件不存在：{rel}')
        lines = target.read_text(encoding='utf-8', errors='replace').splitlines()
        start = max(1, int(args.get('start_line') or 1))
        end = min(len(lines), int(args.get('end_line') or (start + 199)))
        snippet = '\n'.join(f'{i}: {lines[i - 1]}' for i in range(start, end + 1))
        return {'ok': True, 'path': rel, 'total_lines': len(lines), 'start_line': start, 'end_line': end, 'content': snippet[:40000]}

    raise ValueError('action 仅支持 tree / search / read')


def apply_and_verify_worktree(worktree_dir: Path, validated_changes: list[dict]) -> list[str]:
    """Apply validated changes inside an isolated directory and run compile/syntax checks."""
    touched = []
    for item in validated_changes:
        rel = item['path']
        fp = (worktree_dir / rel).resolve()
        if item['mode'] == 'create':
            if fp.exists() and not item.get('overwrite'):
                raise ValueError(f'文件已存在，若需覆盖请设 overwrite=true 或改用 mode="edit"：{rel}')
            fp.parent.mkdir(parents=True, exist_ok=True)
            with fp.open('w', encoding='utf-8', newline='\n') as fh:
                fh.write(item['content'])
        else:
            if not fp.is_file():
                raise ValueError(f'待修改文件不存在：{rel}')
            text = fp.read_text(encoding='utf-8')
            for ed in item['edits']:
                if ed['target'] not in text:
                    raise ValueError(f'{rel} 中未找到精确匹配的 target 原文，请先用 inspect_erp_code 读取最新行内容')
                text = text.replace(ed['target'], ed['replacement'], 1)
            with fp.open('w', encoding='utf-8', newline='\n') as fh:
                fh.write(text)
        touched.append(rel)

    # Gate 3: Syntax & compile verification on all touched code files
    py_files = [str(worktree_dir / r) for r in touched if r.endswith('.py')]
    if py_files:
        proc = subprocess.run([sys.executable, '-m', 'py_compile', *py_files], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise ValueError(f'Python 语法编译门禁未通过：{(proc.stderr or proc.stdout)[:800]}')

    js_files = [str(worktree_dir / r) for r in touched if r.endswith(('.mjs', '.js'))]
    for jf in js_files:
        proc = subprocess.run(['node', '--check', jf], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise ValueError(f'JS 语法门禁未通过：{(proc.stderr or proc.stdout)[:800]}')

    return touched


def _gh_api(method, path, token, payload=None):
    resp = requests.request(
        method,
        f'https://api.github.com/repos/{_github_repo()}{path}',
        headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
        },
        json=payload,
        timeout=45,
    )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 300:
        msg = data.get('message') if isinstance(data, dict) else str(data)
        raise RuntimeError(f'GitHub API {method} {path} HTTP {resp.status_code}: {msg}')
    return data


def _format_upgrade_post(upgrade_id, pr_number, pr_url, title, reason, impact_summary, touched, delay_sec=300):
    files_str = '、'.join(f'`{f}`' for f in touched[:6]) + (' 等' if len(touched) > 6 else '')
    mins = max(1, round(delay_sec / 60))
    return (
        f"**【ERP 自主改进待升级 · #{pr_number}】**\n"
        f"- **升级单号**：`{upgrade_id}`\n"
        f"- **改进内容**：{title}\n"
        f"- **触发原因**：{reason}\n"
        f"- **变更文件**：{files_str}\n"
        f"- **隔离与影响评估**：{impact_summary}（已通过沙盒安全门禁与语法自检）\n"
        f"- **代码变更 PR**：{pr_url}\n\n"
        f"⏱️ **公示 {mins} 分钟无异议将自动合并上线**（上线后自动做线上健康探活，异常自动回滚）。\n"
        f"💬 如需**立即上线**请引用回复「`同意升级`」；如需**暂停/取消/修改**，请在 {mins} 分钟内直接引用本条回复「`暂停`」、「`取消升级`」或具体修改意见。"
    )


def propose_upgrade(args, state_dir=None):
    """Build, verify, push branch, open GitHub PR, and post confirmation card in MAIN_CHAT_ID."""
    if not autonomy_enabled():
        raise ValueError('David 自主授权未开启，不能发起 ERP 自动升级')
    title = str(args.get('title') or '').strip()
    reason = str(args.get('reason') or '').strip()
    impact = str(args.get('impact_summary') or '').strip()
    if len(title) < 5 or len(reason) < 8 or len(impact) < 6:
        raise ValueError('title、reason、impact_summary 均需填写具体业务原因与影响范围评估')
    validated = validate_upgrade_changes(args.get('changes'))

    token = _github_token()
    if not token:
        raise RuntimeError('服务器尚未配置 SOAI_GITHUB_TOKEN，沙盒补丁已通过静态安全校验，但暂无法推送 GitHub PR。请在 Railway soai-coo 配置 SOAI_GITHUB_TOKEN。')

    chat_id = feishu.MAIN_CHAT_ID
    if not chat_id:
        raise RuntimeError('未配置飞书主群 MAIN_CHAT_ID')

    upgrade_id = str(args.get('upgrade_id') or '').strip() or ('UPG-' + time.strftime('%Y%m%d') + '-' + uuid4().hex[:6].upper())
    slug = re.sub(r'[^a-z0-9]+', '-', upgrade_id.lower()).strip('-')
    branch = f'david/{slug}'

    base = Path(state_dir) if state_dir else _state_dir()
    sandbox_root = base / 'erp-sandbox'
    repo_dir = _ensure_repo(sandbox_root, _github_repo(), token=token)
    wt_dir = sandbox_root / 'worktrees' / slug
    if wt_dir.exists():
        shutil.rmtree(wt_dir, ignore_errors=True)
    wt_dir.parent.mkdir(parents=True, exist_ok=True)

    try:
        _git(['worktree', 'prune'], cwd=repo_dir)
        _git(['worktree', 'add', '--detach', str(wt_dir), 'origin/main'], cwd=repo_dir)
        touched = apply_and_verify_worktree(wt_dir, validated)
        _git(['config', 'user.name', 'David Zhang (SOAI COO)'], cwd=wt_dir)
        _git(['config', 'user.email', dsh_config.get('SOAI_ERP_SERVICE_EMAIL')], cwd=wt_dir)
        _git(['add', '--', *touched], cwd=wt_dir)
        status_out = _git(['status', '--porcelain'], cwd=wt_dir).strip()
        if not status_out:
            raise ValueError('变更应用后无实际文件差异')
        _git(['commit', '-m', f'feat(erp-auto): {title} [{upgrade_id}]'], cwd=wt_dir)
        head_sha = _git(['rev-parse', 'HEAD'], cwd=wt_dir).strip()
        _git(['push', '--force', 'origin', f'HEAD:refs/heads/{branch}'], cwd=wt_dir, token=token, timeout=120)
    finally:
        try:
            _git(['worktree', 'remove', '--force', str(wt_dir)], cwd=repo_dir)
        except Exception:
            shutil.rmtree(wt_dir, ignore_errors=True)

    # Create or update PR
    db = _db_conn(base)
    try:
        existing = db.execute('SELECT * FROM erp_upgrades WHERE upgrade_id=?', (upgrade_id,)).fetchone()
        pr_body = (
            f"### 触发原因\n{reason}\n\n"
            f"### 变更文件\n" + '\n'.join(f'- `{f}`' for f in touched) + "\n\n"
            f"### 变更影响与隔离声明\n{impact}\n\n"
            f"*由 AI COO 张大飞沙盒自动生成并验证 (`{upgrade_id}`)，待飞书主群同事回复确认后合并。*"
        )
        if existing and existing['pr_number']:
            pr_number = int(existing['pr_number'])
            pr = _gh_api('PATCH', f'/pulls/{pr_number}', token, {'title': f'[COO自主改进] {title}', 'body': pr_body})
            pr_url = pr.get('html_url') or existing['pr_url']
        else:
            pr = _gh_api('POST', '/pulls', token, {
                'title': f'[COO自主改进] {title}',
                'head': branch,
                'base': 'main',
                'body': pr_body,
            })
            pr_number = int(pr['number'])
            pr_url = pr['html_url']

        delay_sec = _auto_merge_delay_sec()
        post_md = _format_upgrade_post(upgrade_id, pr_number, pr_url, title, reason, impact, touched, delay_sec=delay_sec)
        body = {
            'receive_id': chat_id,
            'msg_type': 'post',
            'content': json.dumps({'zh_cn': {'content': [[{'tag': 'md', 'text': post_md}]]}}, ensure_ascii=False),
            'uuid': hashlib.sha256(f'upg-card:{upgrade_id}:{head_sha[:12]}'.encode()).hexdigest()[:32],
        }
        resp = requests.post(
            feishu._FS + '/im/v1/messages',
            headers=feishu._h(),
            params={'receive_id_type': 'chat_id'},
            json=body,
            timeout=30,
        )
        resp.raise_for_status()
        val = resp.json()
        confirm_mid = (val.get('data') or {}).get('message_id')
        if val.get('code') != 0 or not confirm_mid:
            raise RuntimeError(f"主群升级确认帖发送失败: {val.get('msg') or val.get('code')}")

        now = time.time()
        auto_after = now + delay_sec
        with db:
            db.execute('''
                INSERT INTO erp_upgrades(upgrade_id,pr_number,pr_url,branch,head_sha,title,reason,impact_summary,files_json,chat_id,confirm_message_id,state,created_at,updated_at,auto_merge_after)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,'awaiting_reply',?,?,?)
                ON CONFLICT(upgrade_id) DO UPDATE SET
                    pr_number=excluded.pr_number, pr_url=excluded.pr_url, branch=excluded.branch,
                    head_sha=excluded.head_sha, title=excluded.title, reason=excluded.reason,
                    impact_summary=excluded.impact_summary, files_json=excluded.files_json,
                    confirm_message_id=excluded.confirm_message_id, state='awaiting_reply',
                    error=NULL, updated_at=excluded.updated_at, auto_merge_after=excluded.auto_merge_after
            ''', (upgrade_id, pr_number, pr_url, branch, head_sha, title, reason, impact,
                  json.dumps(touched, ensure_ascii=False), chat_id, confirm_mid, now, now, auto_after))
        return {
            'ok': True,
            'upgrade_id': upgrade_id,
            'pr_number': pr_number,
            'pr_url': pr_url,
            'branch': branch,
            'head_sha': head_sha,
            'confirm_message_id': confirm_mid,
            'state': 'awaiting_reply',
            'auto_merge_in_sec': delay_sec,
        }
    finally:
        db.close()


def list_upgrades(state_dir=None, limit=20):
    db = _db_conn(state_dir)
    try:
        rows = db.execute('SELECT * FROM erp_upgrades ORDER BY updated_at DESC LIMIT ?', (int(limit),)).fetchall()
        return {'ok': True, 'upgrades': [dict(r) for r in rows]}
    finally:
        db.close()


def _reply_in_thread(message_id, text, dedup_key):
    body = {
        'msg_type': 'post',
        'content': json.dumps({'zh_cn': {'content': [[{'tag': 'md', 'text': text}]]}}, ensure_ascii=False),
        'uuid': hashlib.sha256(dedup_key.encode('utf-8')).hexdigest()[:32],
    }
    resp = requests.post(feishu._FS + f'/im/v1/messages/{message_id}/reply', headers=feishu._h(), json=body, timeout=30)
    resp.raise_for_status()
    return (resp.json().get('data') or {}).get('message_id')


def _post_deploy_guard(upgrade_row, merge_sha, state_dir=None):
    """Wait ~110s for Railway rollout, probe ERP health, and auto-revert if 5xx occurs."""
    time.sleep(int(os.getenv('SOAI_UPGRADE_PROBE_DELAY_SEC', '110')))
    healthy = False
    last_err = ''
    for _ in range(3):
        try:
            res = erp.get('/api/erp/_catalog', timeout=25)
            if isinstance(res, dict) and res.get('success') is True:
                healthy = True
                break
            last_err = str(res.get('error') or 'catalog check failed')
        except Exception as exc:
            last_err = str(exc)
        time.sleep(15)

    db = _db_conn(state_dir)
    try:
        if healthy:
            with db:
                db.execute("UPDATE erp_upgrades SET state='deployed', updated_at=? WHERE upgrade_id=?",
                           (time.time(), upgrade_row['upgrade_id']))
            try:
                _reply_in_thread(
                    upgrade_row['confirm_message_id'],
                    f"✅ **ERP 升级已生效并通过线上健康探活**（单号 `{upgrade_row['upgrade_id']}`，PR #{upgrade_row['pr_number']}）。",
                    f"upg-ok:{upgrade_row['upgrade_id']}:{merge_sha[:12]}",
                )
            except Exception:
                pass
            return

        # Unhealthy after merge -> attempt automatic revert on main
        token = _github_token()
        revert_note = f'探活异常（{last_err[:160]}）'
        if token and merge_sha:
            try:
                commit_info = _gh_api('GET', f'/git/commits/{merge_sha}', token)
                parents = commit_info.get('parents') or []
                if parents:
                    parent_sha = parents[0]['sha']
                    parent_commit = _gh_api('GET', f'/git/commits/{parent_sha}', token)
                    revert_commit = _gh_api('POST', '/git/commits', token, {
                        'message': f"revert(erp-auto): auto-rollback {upgrade_row['upgrade_id']} after failed health probe",
                        'tree': parent_commit['tree']['sha'],
                        'parents': [merge_sha],
                    })
                    _gh_api('PATCH', '/git/refs/heads/main', token, {'sha': revert_commit['sha'], 'force': False})
                    revert_note += f"，已自动回滚 main 至前一健康快照 `{revert_commit['sha'][:8]}`"
            except Exception as rev_err:
                revert_note += f"，自动回滚未完成请人工检查：{str(rev_err)[:160]}"

        with db:
            db.execute("UPDATE erp_upgrades SET state='reverted', error=?, updated_at=? WHERE upgrade_id=?",
                       (revert_note, time.time(), upgrade_row['upgrade_id']))
        try:
            _reply_in_thread(
                upgrade_row['confirm_message_id'],
                f"⚠️ **ERP 升级后探活未通过**：{revert_note}（单号 `{upgrade_row['upgrade_id']}`）。",
                f"upg-rev:{upgrade_row['upgrade_id']}:{merge_sha[:12]}",
            )
        except Exception:
            pass
    finally:
        db.close()


def _execute_merge(db, row, state_dir, *, merged_notice_fn, dedup_suffix, fallback_state='held'):
    """Squash-merge an approved/due PR and launch post-deploy health probe; pause timer cleanly on conflict."""
    token = _github_token()
    try:
        merge_res = _gh_api('PUT', f"/pulls/{row['pr_number']}/merge", token, {
            'commit_title': f"feat(erp-auto): {row['title']} (#{row['pr_number']})",
            'sha': row['head_sha'],
            'merge_method': 'squash',
        })
        merge_sha = str(merge_res.get('sha') or '')
        with db:
            db.execute(
                "UPDATE erp_upgrades SET state='merged', merge_sha=?, auto_merge_after=NULL, updated_at=? WHERE upgrade_id=?",
                (merge_sha, time.time(), row['upgrade_id']),
            )
        _reply_in_thread(
            row['confirm_message_id'],
            merged_notice_fn(merge_sha),
            f"upg-merged:{row['upgrade_id']}:{dedup_suffix}",
        )
        threading.Thread(
            target=_post_deploy_guard,
            args=(dict(row), merge_sha, state_dir),
            daemon=True,
        ).start()
        return True
    except Exception as exc:
        with db:
            db.execute(
                "UPDATE erp_upgrades SET state=?, auto_merge_after=NULL, error=?, updated_at=? WHERE upgrade_id=?",
                (fallback_state, str(exc)[:500], time.time(), row['upgrade_id']),
            )
        try:
            _reply_in_thread(
                row['confirm_message_id'],
                f"⚠️ 自动合并 PR #{row['pr_number']} 未成功：{str(exc)[:300]}（已暂停自动合并倒计时，处理冲突后可引用回复「同意升级」或修改意见）。",
                f"upg-merge-err:{row['upgrade_id']}:{dedup_suffix}",
            )
        except Exception:
            pass
        return False


def _has_pending_human_reply(transport, row) -> bool:
    """Ensure no unprocessed or missed human reply exists on confirm_message_id before silent auto-merge."""
    confirm_mid = row['confirm_message_id']
    if not confirm_mid or not transport:
        return False
    try:
        with transport.lock:
            pending = transport.db.execute(
                "SELECT event FROM inbox WHERE state='pending' AND attempts<10"
            ).fetchall()
        for p in pending:
            ev = json.loads(p['event'] or '{}')
            m = ev.get('message') or {}
            if confirm_mid in (m.get('parent_id'), m.get('root_id')):
                return True
    except Exception:
        pass

    if getattr(transport, 'live_feedback', False) and row['chat_id']:
        try:
            resp = requests.get(
                f'{feishu._FS}/im/v1/messages',
                headers=feishu._h(),
                params={
                    'container_id_type': 'chat',
                    'container_id': row['chat_id'],
                    'start_time': max(1, int(float(row['updated_at'])) - 5),
                    'page_size': 50,
                    'sort_type': 'ByCreateTimeAsc',
                },
                timeout=8,
            )
            val = resp.json() if resp.status_code < 300 else {}
            if val.get('code') == 0:
                found_reply = False
                for item in (val.get('data') or {}).get('items') or []:
                    sender = item.get('sender') or {}
                    if sender.get('sender_type') != 'user':
                        continue
                    if confirm_mid not in (item.get('parent_id'), item.get('root_id')):
                        continue
                    norm_mentions = [
                        {'key': m.get('key'), 'name': m.get('name'),
                         'id': m.get('id') if isinstance(m.get('id'), dict) else {'open_id': str(m.get('id') or '')}}
                        for m in (item.get('mentions') or []) if isinstance(m, dict)
                    ]
                    ev = {
                        'sender': {'sender_type': 'user', 'sender_id': {'open_id': sender.get('id')}},
                        'message': {
                            'chat_id': row['chat_id'], 'chat_type': 'group',
                            'message_id': item['message_id'],
                            'message_type': item.get('msg_type'),
                            'content': (item.get('body') or {}).get('content') or '{}',
                            'create_time': item.get('create_time'),
                            'mentions': norm_mentions,
                            **{k: item[k] for k in ('parent_id', 'root_id') if item.get(k)},
                        },
                    }
                    transport.accept_event('upg-poll:' + item['message_id'], ev)
                    found_reply = True
                if found_reply:
                    return True
        except Exception:
            pass
    return False


def process_due_upgrades(state_dir=None, transport=None, now=None) -> int:
    """Auto-merge awaiting ERP upgrades after 5 minutes of silence in MAIN_CHAT_ID."""
    if not autonomy_enabled() or not _github_token():
        return 0
    ts = float(now if now is not None else time.time())
    root = Path(state_dir) if state_dir else (transport.state if transport else _state_dir())
    if not (root / 'erp_upgrades.sqlite').exists():
        return 0
    db = _db_conn(root)
    merged_count = 0
    try:
        due_rows = db.execute(
            "SELECT * FROM erp_upgrades WHERE state='awaiting_reply' AND auto_merge_after IS NOT NULL AND auto_merge_after <= ? ORDER BY auto_merge_after ASC LIMIT 5",
            (ts,),
        ).fetchall()
        for row in due_rows:
            if _has_pending_human_reply(transport, row):
                continue
            with db:
                claimed = db.execute(
                    "UPDATE erp_upgrades SET state='merging', approved_by='auto:silence-timeout', auto_merge_after=NULL, updated_at=? WHERE upgrade_id=? AND state='awaiting_reply'",
                    (ts, row['upgrade_id']),
                ).rowcount
            if not claimed:
                continue
            mins = max(1, round((ts - float(row['updated_at'])) / 60))
            ok = _execute_merge(
                db,
                row,
                root,
                merged_notice_fn=lambda sha, r=row, m=mins: (
                    f"⏱️ 主群公示满 {m} 分钟无异议，已自动合并 PR #{r['pr_number']}（`{sha[:8]}`）触发正式环境升级；约 2 分钟后自动探活汇报。"
                ),
                dedup_suffix=f"auto:{row['head_sha'][:10]}",
                fallback_state='held',
            )
            if ok:
                merged_count += 1
        return merged_count
    finally:
        db.close()


def _strip_event_mentions(text: str, msg: dict) -> str:
    out = str(text or '')
    for m in (msg.get('mentions') or []):
        if not isinstance(m, dict):
            continue
        k = m.get('key')
        nm = m.get('name')
        if k:
            out = out.replace(k, ' ')
        if nm:
            out = out.replace('@' + nm, ' ')
    return out.strip()


def handle_group_reply(transport, event_id, event, user):
    """Intercept parent-linked replies in MAIN_CHAT_ID to an active ERP upgrade confirmation card."""
    msg = event.get('message') or {}
    chat_id = msg.get('chat_id') or ''
    if msg.get('chat_type') != 'group' or chat_id != feishu.MAIN_CHAT_ID:
        return False
    parent_ids = [mid for mid in (msg.get('parent_id'), msg.get('root_id')) if mid]
    if not parent_ids:
        return False

    db = _db_conn(transport.state)
    try:
        placeholders = ','.join('?' for _ in parent_ids)
        row = db.execute(
            f"SELECT * FROM erp_upgrades WHERE chat_id=? AND confirm_message_id IN ({placeholders}) ORDER BY updated_at DESC LIMIT 1",
            (chat_id, *parent_ids),
        ).fetchone()
        if not row or row['state'] not in ('awaiting_reply', 'held', 'revising'):
            return False
        if not is_internal_colleague(user):
            return False

        from message_intake import normalized
        raw_text = (normalized(event, {user['feishuOpenId']: user['name']}).get('text') or '').strip()
        clean_text = _strip_event_mentions(raw_text, msg)
        action = classify_upgrade_reply(clean_text)
        if action == 'ignore':
            return False

        if action == 'cancel':
            with db:
                changed = db.execute(
                    "UPDATE erp_upgrades SET state='cancelled', approved_by=?, auto_merge_after=NULL, updated_at=? WHERE upgrade_id=? AND state IN ('awaiting_reply','held','revising')",
                    (user['name'], time.time(), row['upgrade_id']),
                ).rowcount
            if changed:
                token = _github_token()
                if token and row['pr_number']:
                    try:
                        _gh_api('PATCH', f"/pulls/{row['pr_number']}", token, {'state': 'closed'})
                    except Exception:
                        pass
                _reply_in_thread(
                    row['confirm_message_id'],
                    f"已按 @{user['name']} 回复取消本次升级（`{row['upgrade_id']}`，PR #{row['pr_number']} 已关闭）。",
                    f"upg-cancel:{row['upgrade_id']}:{event_id}",
                )
            return True

        if action == 'hold':
            with db:
                changed = db.execute(
                    "UPDATE erp_upgrades SET state='held', auto_merge_after=NULL, updated_at=? WHERE upgrade_id=? AND state='awaiting_reply'",
                    (time.time(), row['upgrade_id']),
                ).rowcount
            if changed:
                _reply_in_thread(
                    row['confirm_message_id'],
                    f"⏸️ 已按 @{user['name']} 回复暂停自动升级倒计时（`{row['upgrade_id']}`）。后续确认无误可随时引用原卡片回复「同意升级」，或直接回复具体修改意见 /「取消升级」。",
                    f"upg-hold:{row['upgrade_id']}:{event_id}",
                )
            return True

        if action == 'approve':
            with db:
                changed = db.execute(
                    "UPDATE erp_upgrades SET state='merging', approved_by=?, auto_merge_after=NULL, updated_at=? WHERE upgrade_id=? AND state IN ('awaiting_reply','held','revising')",
                    (user['name'], time.time(), row['upgrade_id']),
                ).rowcount
            if not changed:
                return True
            _execute_merge(
                db,
                row,
                transport.state,
                merged_notice_fn=lambda sha, r=row, uname=user['name']: (
                    f"收到 @{uname} 确认，已立即合并 PR #{r['pr_number']}（`{sha[:8]}`）触发正式环境升级；约 2 分钟后自动探活汇报。"
                ),
                dedup_suffix=event_id,
                fallback_state='held',
            )
            return True

        # action == 'revise': immediately pause 5-min silent auto-merge and route feedback to COO revision job
        with db:
            db.execute(
                "UPDATE erp_upgrades SET state='revising', auto_merge_after=NULL, updated_at=? WHERE upgrade_id=? AND state IN ('awaiting_reply','held')",
                (time.time(), row['upgrade_id']),
            )
        transport.call('POST', '/erp-upgrade-revise', user, 'feishu', {
            'event_id': event_id,
            'upgrade_id': row['upgrade_id'],
            'pr_number': row['pr_number'],
            'branch': row['branch'],
            'title': row['title'],
            'reason': row['reason'],
            'files': json.loads(row['files_json'] or '[]'),
            'speaker_name': user['name'],
            'feedback': clean_text[:3000],
            'chat_id': chat_id,
            'message_id': msg.get('message_id') or '',
        })
        return True
    finally:
        db.close()


def run(request):
    action = request.get('action')
    args = request.get('arguments') or {}
    if action == 'inspect':
        return inspect_code(args)
    if action == 'propose':
        return propose_upgrade(args)
    if action == 'list':
        return list_upgrades(limit=args.get('limit', 20))
    raise ValueError(f'Unknown erp_evolver action: {action}')
