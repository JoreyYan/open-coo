# -*- coding: utf-8 -*-
"""Isolated ERP & Dafei (COO/DSH) code sandbox, hard safety gates, main-group confirmation, self-deploy, and auto-rollback."""
from __future__ import annotations
import dsh_config  # 本公司配置(值在 coo/site_config.json)
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import threading
import time
from uuid import uuid4

import requests
import erp
import feishu
from david_identity import autonomy_enabled

ALLOWED_PREFIXES = ('backend/', 'frontend/', 'docs/', 'coo/', 'dsh/', 'tools/')
FORBIDDEN_EXACT_OR_PREFIX = (
    '.git', '.github', '.env',
    'coo/Dockerfile', 'coo/Procfile', 'coo/railway.json',
    'coo/site_config.json', 'backend/site_config.json', 'frontend/soai-frontend/site_config.json',
    'backend/auth_gate.py', 'backend/role_api.py',
    'coo/identity.py', 'coo/policy.py', 'coo/kingdee_tools.py',
    'dsh/production.py', 'dsh/transport.py', 'dsh/erp_evolver.py',
    'dsh/infra_mcp_hub.py', 'dsh/package_release.py', 'dsh/release.json',
    'dsh/runtime/business.mjs', 'dsh/runtime/production-gateway.mjs',
    'dsh/runtime/gateway.mjs', 'dsh/runtime/python-exec.mjs',
    'dsh/node_modules/', 'dsh/.sandbox', 'dsh/.venv-dsh/', 'dsh/acceptance/',
    'tools/opensource/', 'tools/deploy/',
)
READ_FORBIDDEN_EXACT_OR_PREFIX = (
    '.git', '.env',
    'coo/site_config.json', 'backend/site_config.json', 'frontend/soai-frontend/site_config.json',
    'dsh/node_modules/', 'dsh/.sandbox', 'dsh/.venv-dsh/',
    'tools/opensource/private_terms.json',
)
DESTRUCTIVE_RE = re.compile(
    r'(?:\bDROP\s+(?:TABLE|COLUMN|SCHEMA|DATABASE|INDEX)\b|'
    r'\bTRUNCATE\b|'
    r'\bALTER\s+TABLE\b[^;\n]*\bDROP\b|'
    r'\bDELETE\s+FROM\s+[A-Za-z_][A-Za-z0-9_]*\s*;|'
    r'/kapi/v2/[^\s"\']*/(?:save|submit|audit|unAudit|delete)\b)',
    re.IGNORECASE,
)
SECRET_EXFIL_RE = re.compile(
    r'(?:SOAI_GITHUB_TOKEN|SOAI_RAILWAY_TOKEN|SOAI_SUPABASE_PAT|SOAI_VERCEL_TOKEN|'
    r'SUPABASE_SERVICE_ROLE_KEY|FEISHU_APP_SECRET|KINGDEE_CLIENT_SECRET)',
)
SECRET_FILE_RE = re.compile(
    r'(?:^|/)\.env(?:\.|$)|secret|credential|private_key|site_config\.json$|private_terms\.json$|\.pem$|\.key$|\.sqlite',
    re.IGNORECASE,
)
_LAST_SELF_DEPLOY_POLL: dict[str, float] = {}

_APPROVE_TOKEN = r'(?:同意(?:升级|上线)?|批准(?:升级|上线)?|确认(?:升级|上线)?|可以(?:升级|上线|升|上)?|行|好的?|没问题|通过|上吧|升吧|升级吧?|上线吧?|合并吧?|允许升级|ok|lgtm)'
_APPROVE_SHORT_RE = re.compile(
    rf'^{_APPROVE_TOKEN}(?:[，,、。.\s]+{_APPROVE_TOKEN})*[！!。.,，\s]*$',
    re.IGNORECASE,
)
_NEGATION_OR_CHANGE_RE = re.compile(r'(?:不|别|暂缓|等等|等下|慢着|先别|改|加|删|补|换|缺|错|但是|不过|[？?])')
_CANCEL_RE = re.compile(r'^(?:取消|取消升级|不要升|不升了|别升了?|驳回|作废|关闭升级)[！!。.,，\s]*$')
_HOLD_RE = re.compile(r'^(?:等等|等一下|等下|先别升?|暂缓|暂停|暂停升级|慢着|hold|wait)[！!。.,，\s]*$', re.IGNORECASE)


def _auto_merge_delay_sec() -> int:
    """Default 5-minute (300s) silence window in the dedicated upgrade group before auto-merging an uncontested PR."""
    try:
        return max(30, int(os.getenv('SOAI_ERP_AUTO_MERGE_SEC', '300')))
    except ValueError:
        return 300


def upgrade_chat_id() -> str:
    """Dedicated Feishu group chat_id for upgrade confirmation cards; falls back to MAIN_CHAT_ID only if unconfigured."""
    return (os.getenv('SOAI_UPGRADE_CHAT_ID') or dsh_config.default('SOAI_UPGRADE_CHAT_ID') or feishu.MAIN_CHAT_ID or '').strip()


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
    for col_name, col_ddl in (
        ('auto_merge_after', 'REAL'),
        ('target_scope', "TEXT NOT NULL DEFAULT 'erp'"),
        ('railway_deployment_id', 'TEXT'),
        ('gap_id', 'INTEGER'),
    ):
        if col_name not in cols:
            db.execute(f'ALTER TABLE erp_upgrades ADD COLUMN {col_name} {col_ddl}')
    db.commit()
    return db


def classify_target_scope(touched: list[str]) -> str:
    """Classify an upgrade into 'dafei' (coo/ or dsh/), 'erp' (backend/, frontend/, docs/, tools/), or 'both'."""
    has_dafei = any(p.startswith(('dsh/', 'coo/')) for p in touched)
    has_erp = any(p.startswith(('backend/', 'frontend/', 'tools/')) for p in touched)
    if has_dafei and has_erp:
        return 'both'
    if has_dafei:
        return 'dafei'
    return 'erp'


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


def normalize_rel_path(raw_path, *, for_read: bool = False):
    """Enforce relative POSIX repo paths within allowed directories and outside protected gates."""
    s = str(raw_path or '').strip().replace('\\', '/').lstrip('/')
    if not s or '..' in s.split('/'):
        raise ValueError(f'非法文件路径：{raw_path}')
    norm = str(PurePosixPath(s))
    if norm.startswith('../') or norm == '.' or SECRET_FILE_RE.search(norm):
        raise ValueError(f'禁止访问敏感或越界路径：{norm}')
    if not any(norm.startswith(prefix) for prefix in ALLOWED_PREFIXES):
        raise ValueError(f'路径不在允许范围内（仅允许 {ALLOWED_PREFIXES}）：{norm}')
    forbidden_list = READ_FORBIDDEN_EXACT_OR_PREFIX if for_read else FORBIDDEN_EXACT_OR_PREFIX
    for bad in forbidden_list:
        if norm == bad or norm.startswith(bad.rstrip('/') + '/'):
            raise ValueError(f'安全门禁拦截：禁止{"读取" if for_read else "修改"}受保护核心文件 {norm}')
    return norm


def _assert_snippet_safe(path: str, text: str):
    if DESTRUCTIVE_RE.search(text):
        raise ValueError(f'安全门禁拦截：{path} 包含破坏性数据库或受限实账写入语句')
    if path.startswith(('dsh/', 'coo/')) and SECRET_EXFIL_RE.search(text):
        raise ValueError(f'安全门禁拦截：{path} 禁止直接读取或引用底层高敏凭据变量')


def validate_upgrade_changes(changes):
    """Validate structural, path, size, and non-destructive SQL/secret invariants before touching git."""
    if not isinstance(changes, list) or not (1 <= len(changes) <= 8):
        raise ValueError('单次自主升级须包含 1~8 个文件变更')
    total_chars = 0
    normalized = []
    seen_paths = set()
    for item in changes:
        if not isinstance(item, dict):
            raise ValueError('changes 每项必须是对象')
        path = normalize_rel_path(item.get('path'), for_read=False)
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
            _assert_snippet_safe(path, content)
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
                _assert_snippet_safe(path, replacement)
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


def _git_bytes(args, cwd, timeout=60) -> bytes:
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0'}
    proc = subprocess.run(['git', *args], cwd=str(cwd), env=env, capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        err = (proc.stderr or b'').decode('utf-8', errors='replace').strip()
        raise RuntimeError(f"git {' '.join(args[:3])} 失败: {err[:400]}")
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
    """Read or search ERP / Dafei (coo + dsh) repository files safely inside allowed directories."""
    action = str(args.get('action') or 'read').strip().lower()
    token = _github_token()
    try:
        repo_dir = _ensure_repo(_state_dir() / 'erp-sandbox', _github_repo(), token=token)
    except Exception:
        repo_dir = _local_fallback_root()

    if action == 'tree':
        prefix = str(args.get('path') or 'dsh').strip().replace('\\', '/').strip('/')
        if not any((prefix + '/').startswith(p) or p.startswith(prefix + '/') for p in ALLOWED_PREFIXES):
            raise ValueError(f'仅允许浏览 {ALLOWED_PREFIXES}')
        base = (repo_dir / prefix).resolve()
        if not base.exists():
            return {'ok': True, 'path': prefix, 'files': []}
        files = []
        for p in sorted(base.rglob('*')):
            if p.is_file() and not any(part in ('node_modules', '__pycache__', '.next', '.git', '.venv-dsh') for part in p.parts):
                rel = p.relative_to(repo_dir).as_posix()
                if not SECRET_FILE_RE.search(rel) and not any(rel == bad or rel.startswith(bad.rstrip('/') + '/') for bad in READ_FORBIDDEN_EXACT_OR_PREFIX):
                    files.append(rel)
                    if len(files) >= 250:
                        break
        return {'ok': True, 'path': prefix, 'files': files}

    if action == 'search':
        pattern = str(args.get('pattern') or '').strip()
        if not pattern or len(pattern) > 120:
            raise ValueError('search 需要提供 1~120 字符的 pattern')
        scope = str(args.get('path') or 'dsh').strip().replace('\\', '/').strip('/')
        if not any((scope + '/').startswith(p) or p.startswith(scope + '/') for p in ALLOWED_PREFIXES):
            raise ValueError(f'仅允许检索 {ALLOWED_PREFIXES}')
        base = (repo_dir / scope).resolve()
        if not base.exists():
            return {'ok': True, 'matches': []}
        rx = re.compile(pattern, re.IGNORECASE)
        matches = []
        for p in sorted(base.rglob('*')):
            if not p.is_file() or p.suffix not in ('.py', '.ts', '.tsx', '.js', '.mjs', '.md', '.sql'):
                continue
            if any(part in ('node_modules', '__pycache__', '.next', '.git', '.venv-dsh') for part in p.parts):
                continue
            rel = p.relative_to(repo_dir).as_posix()
            if SECRET_FILE_RE.search(rel) or any(rel == bad or rel.startswith(bad.rstrip('/') + '/') for bad in READ_FORBIDDEN_EXACT_OR_PREFIX):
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
        rel = normalize_rel_path(args.get('path'), for_read=True)
        target = (repo_dir / rel).resolve()
        if not target.is_file():
            raise ValueError(f'文件不存在：{rel}')
        lines = target.read_text(encoding='utf-8', errors='replace').splitlines()
        start = max(1, int(args.get('start_line') or 1))
        end = min(len(lines), int(args.get('end_line') or (start + 199)))
        snippet = '\n'.join(f'{i}: {lines[i - 1]}' for i in range(start, end + 1))
        protected_edit = any(rel == bad or rel.startswith(bad.rstrip('/') + '/') for bad in FORBIDDEN_EXACT_OR_PREFIX)
        return {
            'ok': True,
            'path': rel,
            'read_only_protected': protected_edit,
            'total_lines': len(lines),
            'start_line': start,
            'end_line': end,
            'content': snippet[:40000],
        }

    raise ValueError('action 仅支持 tree / search / read')


def apply_and_verify_worktree(worktree_dir: Path, validated_changes: list[dict]) -> list[str]:
    """Apply validated changes inside an isolated directory and run compile/syntax/hygiene checks."""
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

    # Gate 4: Open-source sensitive-term & shape hygiene check on non-redacted source files
    scan_py = worktree_dir / 'tools' / 'opensource' / 'scan.py'
    non_redacted = [Path(r) for r in touched if not r.startswith(('dsh/skills/', 'backend/sql/', 'docs/', 'tools/'))]
    if scan_py.is_file() and non_redacted:
        import importlib.util
        spec = importlib.util.spec_from_file_location('_soai_os_scan', str(scan_py))
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            terms = mod.load_private_terms(worktree_dir / 'tools' / 'opensource' / 'private_terms.json')
            rules = mod.compile_rules(terms)
            hits = mod.scan_files(non_redacted, worktree_dir, rules)
            if hits:
                raise ValueError(
                    '开源脱敏门禁拦截（源码中请通过 dsh_config / site_config 读取或参数化，勿硬编码飞书 ID / 私有名称；技能提示词可写进 dsh/skills/**）：\n'
                    + mod.detail(hits)[:500]
                )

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


def _format_upgrade_post(upgrade_id, pr_number, pr_url, title, reason, impact_summary, touched, delay_sec=300, target_scope='erp'):
    files_str = '、'.join(f'`{f}`' for f in touched[:6]) + (' 等' if len(touched) > 6 else '')
    mins = max(1, round(delay_sec / 60))
    if target_scope == 'dafei':
        header = f"**【张大飞自身进化待升级 · #{pr_number}】**"
        rollout_note = (
            f"⏱️ **公示 {mins} 分钟无异议将自动合并并打包重部署张大飞服务**（新实例启动后自动执行运行态自检；若构建或启动失败，线上保留原健康实例并自动回滚代码）。"
        )
    elif target_scope == 'both':
        header = f"**【张大飞 + ERP 协同进化待升级 · #{pr_number}】**"
        rollout_note = (
            f"⏱️ **公示 {mins} 分钟无异议将自动合并并同步升级张大飞与 ERP 服务**（上线后双端自动探活自检，异常自动回滚）。"
        )
    else:
        header = f"**【ERP 自主改进待升级 · #{pr_number}】**"
        rollout_note = (
            f"⏱️ **公示 {mins} 分钟无异议将自动合并上线**（上线后自动做线上健康探活，异常自动回滚）。"
        )
    return (
        f"{header}\n"
        f"- **升级单号**：`{upgrade_id}`\n"
        f"- **改进内容**：{title}\n"
        f"- **触发原因**：{reason}\n"
        f"- **变更文件**：{files_str}\n"
        f"- **隔离与影响评估**：{impact_summary}（已通过沙盒安全门禁与语法自检）\n"
        f"- **代码变更 PR**：{pr_url}\n\n"
        f"{rollout_note}\n"
        f"💬 如需**立即上线**请引用回复「`同意升级`」；如需**暂停/取消/修改**，请在 {mins} 分钟内直接引用本条回复「`暂停`」、「`取消升级`」或具体修改意见。"
    )


def _commit_and_pr_prefix(target_scope: str) -> tuple[str, str]:
    if target_scope == 'dafei':
        return 'feat(dafei-auto)', '[张大飞自主进化]'
    if target_scope == 'both':
        return 'feat(co-evolve)', '[张大飞+ERP协同进化]'
    return 'feat(erp-auto)', '[COO自主改进]'


def propose_upgrade(args, state_dir=None):
    """Build, verify, push branch, open GitHub PR, and post confirmation card in the dedicated upgrade group."""
    if not autonomy_enabled():
        raise ValueError('David 自主授权未开启，不能发起自动升级')
    title = str(args.get('title') or '').strip()
    reason = str(args.get('reason') or '').strip()
    impact = str(args.get('impact_summary') or '').strip()
    gap_id = int(args['gap_id']) if args.get('gap_id') is not None and str(args.get('gap_id')).isdigit() else None
    if len(title) < 5 or len(reason) < 8 or len(impact) < 6:
        raise ValueError('title、reason、impact_summary 均需填写具体问题原因与影响范围评估')
    validated = validate_upgrade_changes(args.get('changes'))

    token = _github_token()
    if not token:
        raise RuntimeError('服务器尚未配置 SOAI_GITHUB_TOKEN，沙盒补丁已通过静态安全校验，但暂无法推送 GitHub PR。请在 Railway soai-coo 配置 SOAI_GITHUB_TOKEN。')

    chat_id = upgrade_chat_id()
    if not chat_id:
        raise RuntimeError('未配置飞书升级审批群 SOAI_UPGRADE_CHAT_ID（或主群 MAIN_CHAT_ID）')

    tentative_scope = classify_target_scope([c['path'] for c in validated])
    id_prefix = 'DF-' if tentative_scope == 'dafei' else 'UPG-'
    upgrade_id = str(args.get('upgrade_id') or '').strip() or (id_prefix + time.strftime('%Y%m%d') + '-' + uuid4().hex[:6].upper())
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
        target_scope = classify_target_scope(touched)
        commit_prefix, pr_prefix = _commit_and_pr_prefix(target_scope)
        _git(['config', 'user.name', 'David Zhang (SOAI COO)'], cwd=wt_dir)
        _git(['config', 'user.email', dsh_config.get('SOAI_ERP_SERVICE_EMAIL')], cwd=wt_dir)
        _git(['add', '--', *touched], cwd=wt_dir)
        status_out = _git(['status', '--porcelain'], cwd=wt_dir).strip()
        if not status_out:
            raise ValueError('变更应用后无实际文件差异')
        _git(['commit', '-m', f'{commit_prefix}: {title} [{upgrade_id}]'], cwd=wt_dir)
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
        scope_label = '张大飞自身能力进化' if target_scope == 'dafei' else ('张大飞 + ERP 协同进化' if target_scope == 'both' else 'ERP 业务系统改进')
        pr_body = (
            f"### 升级类型\n`{scope_label}` (`{target_scope}`)\n\n"
            f"### 触发原因\n{reason}\n\n"
            f"### 变更文件\n" + '\n'.join(f'- `{f}`' for f in touched) + "\n\n"
            f"### 变更影响与隔离声明\n{impact}\n\n"
            f"*由 AI COO 张大飞沙盒自动生成并验证 (`{upgrade_id}`)，飞书升级审批群公示无异议后自动合并且上线自检。*"
        )
        if existing and existing['pr_number']:
            pr_number = int(existing['pr_number'])
            pr = _gh_api('PATCH', f'/pulls/{pr_number}', token, {'title': f'{pr_prefix} {title}', 'body': pr_body})
            pr_url = pr.get('html_url') or existing['pr_url']
        else:
            pr = _gh_api('POST', '/pulls', token, {
                'title': f'{pr_prefix} {title}',
                'head': branch,
                'base': 'main',
                'body': pr_body,
            })
            pr_number = int(pr['number'])
            pr_url = pr['html_url']

        delay_sec = _auto_merge_delay_sec()
        post_md = _format_upgrade_post(
            upgrade_id, pr_number, pr_url, title, reason, impact, touched,
            delay_sec=delay_sec, target_scope=target_scope,
        )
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
            raise RuntimeError(f"升级审批群确认帖发送失败: {val.get('msg') or val.get('code')}")

        now = time.time()
        auto_after = now + delay_sec
        with db:
            db.execute('''
                INSERT INTO erp_upgrades(upgrade_id,pr_number,pr_url,branch,head_sha,title,reason,impact_summary,files_json,chat_id,confirm_message_id,state,created_at,updated_at,auto_merge_after,target_scope,gap_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,'awaiting_reply',?,?,?,?,?)
                ON CONFLICT(upgrade_id) DO UPDATE SET
                    pr_number=excluded.pr_number, pr_url=excluded.pr_url, branch=excluded.branch,
                    head_sha=excluded.head_sha, title=excluded.title, reason=excluded.reason,
                    impact_summary=excluded.impact_summary, files_json=excluded.files_json,
                    chat_id=excluded.chat_id, confirm_message_id=excluded.confirm_message_id, state='awaiting_reply',
                    error=NULL, updated_at=excluded.updated_at, auto_merge_after=excluded.auto_merge_after,
                    target_scope=excluded.target_scope, gap_id=COALESCE(excluded.gap_id, erp_upgrades.gap_id)
            ''', (upgrade_id, pr_number, pr_url, branch, head_sha, title, reason, impact,
                  json.dumps(touched, ensure_ascii=False), chat_id, confirm_mid, now, now, auto_after, target_scope, gap_id))
        return {
            'ok': True,
            'upgrade_id': upgrade_id,
            'target_scope': target_scope,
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


def _railway_coo_target() -> tuple[str, str, str, str]:
    token = (os.getenv('SOAI_RAILWAY_TOKEN') or '').strip()
    project_id = (os.getenv('SOAI_RAILWAY_PROJECT_ID') or dsh_config.default('SOAI_RAILWAY_PROJECT_ID')).strip()
    env_id = (os.getenv('SOAI_RAILWAY_ENV_ID') or dsh_config.default('SOAI_RAILWAY_ENV_ID')).strip()
    services = json.loads(dsh_config.default('SOAI_RAILWAY_SERVICES') or '{}')
    service_id = (os.getenv('SOAI_RAILWAY_COO_SERVICE_ID') or services.get('soai-coo') or services.get('coo') or '').strip()
    if not token or not project_id or not env_id or not service_id:
        raise RuntimeError('未配齐 SOAI_RAILWAY_TOKEN 或 soai-coo 服务部署标识，无法自动触发张大飞自身重部署')
    return token, project_id, env_id, service_id


def build_dafei_release_tarball(repo_dir: Path, revision: str) -> tuple[bytes, dict]:
    """Package committed coo/ + dsh/ + .dockerignore from revision into an in-memory .tar.gz matching package_release.py."""
    commit = _git(['rev-parse', '--verify', '--end-of-options', f'{revision}^{{commit}}'], cwd=repo_dir).strip()
    tree = _git(['rev-parse', f'{commit}^{{tree}}'], cwd=repo_dir).strip()
    names = [n.strip() for n in _git(['ls-tree', '-r', '--name-only', commit, '--', 'coo', 'dsh', '.dockerignore'], cwd=repo_dir).splitlines() if n.strip()]
    if not names:
        raise ValueError(f'提交 {commit[:8]} 中未找到 coo/ 或 dsh/ 发布文件')

    coo_railway_bytes = None
    buf = io.BytesIO()
    # Fresh mtime per archive prevents Railway V3 Builder's (mtime, size) snapshot cache
    # from skipping fixed-length files like dsh/release.json or equal-length code edits.
    now_mtime = max(int(time.time()), 1700000001)
    now_ns = time.time_ns()

    def _add_bytes(tar: tarfile.TarFile, arcname: str, data: bytes):
        info = tarfile.TarInfo(name=arcname)
        info.size = len(data)
        info.mtime = now_mtime
        info.mode = 0o755 if arcname.endswith('.sh') else 0o644
        tar.addfile(info, io.BytesIO(data))

    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for name in names:
            parts = PurePosixPath(name).parts
            if any(p.startswith(('.env', '.sandbox')) or p in ('node_modules', '__pycache__', '.venv-dsh') for p in parts):
                raise ValueError('Private or generated source cannot enter a release: ' + name)
            if name == 'dsh/release.json':
                continue
            blob = _git_bytes(['show', f'{commit}:{name}'], cwd=repo_dir)
            if name == 'coo/railway.json':
                coo_railway_bytes = blob
            _add_bytes(tar, name, blob)

        if not coo_railway_bytes:
            raise ValueError('coo/railway.json missing from committed tree')
        cfg = json.loads(coo_railway_bytes.decode('utf-8'))
        if (cfg.get('build') or {}).get('dockerfilePath') != 'coo/Dockerfile':
            raise ValueError('Release contains the wrong service configuration')
        _add_bytes(tar, 'railway.json', coo_railway_bytes)

        manifest = {
            'source_commit': commit,
            'source_tree': tree,
            'distribution': 'coo-and-dsh-only',
            'packaged_at_ns': now_ns,
        }
        _add_bytes(tar, 'dsh/release.json', (json.dumps(manifest, indent=2) + '\n').encode('utf-8'))

    return buf.getvalue(), {**manifest, 'source_files': len(names)}


def trigger_dafei_railway_deploy(state_dir: Path, merge_sha: str) -> str:
    """Fetch merge_sha into sandbox git repo, build clean coo+dsh tarball, and upload to Railway soai-coo."""
    rw_token, project_id, env_id, service_id = _railway_coo_target()
    gh_token = _github_token()
    repo_dir = _ensure_repo(Path(state_dir) / 'erp-sandbox', _github_repo(), token=gh_token)
    try:
        _git(['rev-parse', '--verify', f'{merge_sha}^{{commit}}'], cwd=repo_dir)
    except Exception:
        _git(['fetch', '--depth', '30', 'origin', 'main'], cwd=repo_dir, token=gh_token, timeout=120)

    tar_bytes, _manifest = build_dafei_release_tarball(repo_dir, merge_sha)
    resp = requests.post(
        f'https://backboard.railway.com/project/{project_id}/environment/{env_id}/up?serviceId={service_id}',
        headers={'Authorization': f'Bearer {rw_token}', 'Content-Type': 'application/gzip'},
        data=tar_bytes,
        timeout=120,
    )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 300:
        raise RuntimeError(f'Railway 打包上传 HTTP {resp.status_code}: {str(data)[:240]}')
    dep_id = str(data.get('deploymentId') or '').strip()
    if not dep_id:
        raise RuntimeError(f'Railway 未返回 deploymentId: {str(data)[:240]}')
    return dep_id


def current_running_commit() -> str:
    """Return the source_commit embedded in dsh/release.json of the currently running soai-coo container."""
    override = (os.getenv('SOAI_RUNNING_COMMIT') or '').strip()
    if override:
        return override
    rel_file = Path(__file__).resolve().parent / 'release.json'
    if not rel_file.is_file():
        return ''
    try:
        return str((json.loads(rel_file.read_text(encoding='utf-8')) or {}).get('source_commit') or '').strip()
    except Exception:
        return ''


def current_running_deployment_id() -> str:
    """Return the Railway deployment UUID injected into the currently running container."""
    return (os.getenv('SOAI_RUNNING_DEPLOYMENT_ID') or os.getenv('RAILWAY_DEPLOYMENT_ID') or '').strip()


def _query_railway_deployment_status(deployment_id: str) -> str:
    """Query the status of a specific soai-coo deployment via Railway GraphQL."""
    if not deployment_id:
        return ''
    rw_token, project_id, env_id, service_id = _railway_coo_target()
    q = '''
    query($projectId: String!, $serviceId: String!, $environmentId: String!, $first: Int!) {
      deployments(first: $first, input: {projectId: $projectId, serviceId: $serviceId, environmentId: $environmentId}) {
        edges { node { id status } }
      }
    }'''
    r = requests.post(
        'https://backboard.railway.com/graphql/v2',
        headers={'Authorization': f'Bearer {rw_token}', 'Content-Type': 'application/json'},
        json={'query': q, 'variables': {'projectId': project_id, 'serviceId': service_id, 'environmentId': env_id, 'first': 8}},
        timeout=25,
    )
    data = r.json() if r.content else {}
    if r.status_code >= 300 or data.get('errors'):
        return ''
    edges = (((data.get('data') or {}).get('deployments') or {}).get('edges')) or []
    for edge in edges:
        node = edge.get('node') or {}
        if node.get('id') == deployment_id:
            return str(node.get('status') or '').upper()
    return ''


def _auto_revert_main(merge_sha: str, upgrade_id: str, scope_tag: str = 'erp-auto') -> tuple[str, str]:
    """Create a clean revert commit on GitHub main restoring merge_sha's parent tree. Returns (revert_sha, note)."""
    token = _github_token()
    if not token or not merge_sha:
        return '', '未配置 GitHub 凭据，未执行自动回滚'
    try:
        commit_info = _gh_api('GET', f'/git/commits/{merge_sha}', token)
        parents = commit_info.get('parents') or []
        if not parents:
            return '', '未找到父提交，跳过自动回滚'
        parent_sha = parents[0]['sha']
        parent_commit = _gh_api('GET', f'/git/commits/{parent_sha}', token)
        revert_commit = _gh_api('POST', '/git/commits', token, {
            'message': f"revert({scope_tag}): auto-rollback {upgrade_id} after failed health probe",
            'tree': parent_commit['tree']['sha'],
            'parents': [merge_sha],
        })
        rev_sha = str(revert_commit.get('sha') or '')
        _gh_api('PATCH', '/git/refs/heads/main', token, {'sha': rev_sha, 'force': False})
        return rev_sha, f"已自动回滚 main 至前一健康快照 `{rev_sha[:8]}`"
    except Exception as rev_err:
        return '', f"自动回滚未完成请人工检查：{str(rev_err)[:160]}"


def _post_deploy_guard(upgrade_row, merge_sha, state_dir=None):
    """Wait ~110s for Railway ERP rollout, probe ERP health, and auto-revert if 5xx occurs."""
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

        _rev_sha, rev_msg = _auto_revert_main(merge_sha, upgrade_row['upgrade_id'], scope_tag='erp-auto')
        revert_note = f'探活异常（{last_err[:160]}），{rev_msg}'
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


def _running_includes_merge(state_dir: Path, running_sha: str, merge_sha: str) -> bool:
    """True when running_sha equals merge_sha or is a fast-forward descendant containing merge_sha."""
    if not running_sha or not merge_sha:
        return False
    if running_sha == merge_sha:
        return True
    repo_dir = Path(state_dir) / 'erp-sandbox' / 'repo'
    if not (repo_dir / '.git').exists():
        return False
    try:
        _git(['merge-base', '--is-ancestor', merge_sha, running_sha], cwd=repo_dir, timeout=15)
        return True
    except Exception:
        try:
            _git(['fetch', '--depth', '30', 'origin', 'main'], cwd=repo_dir, token=_github_token(), timeout=45)
            _git(['merge-base', '--is-ancestor', merge_sha, running_sha], cwd=repo_dir, timeout=15)
            return True
        except Exception:
            return False


def reconcile_self_upgrades(state_dir=None, transport=None, now=None) -> int:
    """Verify cutover of deploying_self upgrades across container restart, or auto-revert if Railway build/boot fails."""
    ts = float(now if now is not None else time.time())
    root = Path(state_dir) if state_dir else (transport.state if transport else _state_dir())
    if not (root / 'erp_upgrades.sqlite').exists():
        return 0
    db = _db_conn(root)
    settled = 0
    try:
        rows = db.execute(
            "SELECT * FROM erp_upgrades WHERE state='deploying_self' ORDER BY updated_at ASC LIMIT 5"
        ).fetchall()
        if not rows:
            return 0
        running_sha = current_running_commit()
        running_dep_id = current_running_deployment_id()
        max_wait_sec = int(os.getenv('SOAI_SELF_DEPLOY_TIMEOUT_SEC', '480'))
        for row in rows:
            uid = row['upgrade_id']
            merge_sha = str(row['merge_sha'] or '').strip()
            expected_dep_id = str(row['railway_deployment_id'] or '').strip()
            scope = str(row['target_scope'] or 'dafei')
            elapsed = ts - float(row['updated_at'] or ts)

            dep_matched = bool(expected_dep_id and running_dep_id and running_dep_id == expected_dep_id)
            sha_matched = _running_includes_merge(root, running_sha, merge_sha)

            # Case 1: New container has booted (verified by Railway deployment UUID or release.json commit)!
            if dep_matched or sha_matched:
                if transport is not None:
                    try:
                        rt_health = transport.call('GET', '/health')
                        if not (isinstance(rt_health, dict) and rt_health.get('ok') is True):
                            continue
                    except Exception:
                        continue
                erp_failed_err = ''
                if scope == 'both':
                    try:
                        erp_res = erp.get('/api/erp/_catalog', timeout=20)
                        if not (isinstance(erp_res, dict) and erp_res.get('success') is True):
                            if elapsed < 240:
                                continue
                            erp_failed_err = str((erp_res or {}).get('error') or 'ERP catalog check failed')
                    except Exception as erp_exc:
                        if elapsed < 240:
                            continue
                        erp_failed_err = str(erp_exc)
                if erp_failed_err:
                    rev_sha, rev_msg = _auto_revert_main(merge_sha, uid, scope_tag='co-evolve-auto')
                    redep_note = ''
                    if rev_sha:
                        try:
                            redep_id = trigger_dafei_railway_deploy(root, rev_sha)
                            redep_note = f'，并已同步重部署张大飞回退实例 `{redep_id[:8]}`'
                        except Exception:
                            pass
                    revert_note = f'ERP 协同升级探活未通过（{erp_failed_err[:140]}），{rev_msg}{redep_note}'
                    with db:
                        changed = db.execute(
                            "UPDATE erp_upgrades SET state='reverted', error=?, updated_at=? WHERE upgrade_id=? AND state='deploying_self'",
                            (revert_note, ts, uid),
                        ).rowcount
                    if changed:
                        _LAST_SELF_DEPLOY_POLL.pop(uid, None)
                        settled += 1
                        try:
                            _reply_in_thread(
                                row['confirm_message_id'],
                                f"⚠️ **张大飞 + ERP 协同升级探活未通过**：{revert_note}（单号 `{uid}`）。",
                                f"upg-self-rev:{uid}:{(merge_sha or 'none')[:12]}",
                            )
                        except Exception:
                            pass
                    continue
                with db:
                    changed = db.execute(
                        "UPDATE erp_upgrades SET state='deployed', error=NULL, updated_at=? WHERE upgrade_id=? AND state='deploying_self'",
                        (ts, uid),
                    ).rowcount
                if changed:
                    _LAST_SELF_DEPLOY_POLL.pop(uid, None)
                    settled += 1
                    label = '张大飞 + ERP 协同进化' if scope == 'both' else '张大飞自主升级'
                    ver_tag = (merge_sha if (dep_matched and merge_sha) else running_sha)[:8]
                    try:
                        _reply_in_thread(
                            row['confirm_message_id'],
                            f"✅ **{label}已上线并通过新容器启动自检**（单号 `{uid}`，PR #{row['pr_number']}，当前运行版本 `{ver_tag}`）。",
                            f"upg-self-ok:{uid}:{merge_sha[:12]}",
                        )
                    except Exception:
                        pass
                continue

            # Case 2: Old container is still running — throttle Railway deployment status checks to once per 20s
            last_poll = _LAST_SELF_DEPLOY_POLL.get(uid, 0.0)
            if ts - last_poll < 20.0 and elapsed <= max_wait_sec:
                continue
            _LAST_SELF_DEPLOY_POLL[uid] = ts

            dep_status = ''
            try:
                dep_status = _query_railway_deployment_status(expected_dep_id)
            except Exception:
                dep_status = ''

            failed_terminal = dep_status in ('FAILED', 'CRASHED', 'REMOVED', 'SKIPPED')
            active_rollout = dep_status in ('QUEUED', 'INITIALIZING', 'BUILDING', 'DEPLOYING')
            effective_timeout = max(max_wait_sec, 720) if active_rollout else max_wait_sec
            timed_out = elapsed > effective_timeout
            if not failed_terminal and not timed_out:
                continue

            reason_tag = (
                f'Railway 部署状态 `{dep_status}`'
                if failed_terminal
                else f'等待新实例切换超时（>{effective_timeout}s，Railway 状态 `{dep_status or "UNKNOWN"}`）'
            )
            _rev_sha, rev_msg = _auto_revert_main(merge_sha, uid, scope_tag='dafei-auto')
            revert_note = f'{reason_tag}，{rev_msg}'
            with db:
                changed = db.execute(
                    "UPDATE erp_upgrades SET state='reverted', error=?, updated_at=? WHERE upgrade_id=? AND state='deploying_self'",
                    (revert_note, ts, uid),
                ).rowcount
            if changed:
                _LAST_SELF_DEPLOY_POLL.pop(uid, None)
                settled += 1
                stay_note = f'线上保持原健康实例 `{running_sha[:8]}` 持续服务，' if running_sha else ''
                try:
                    _reply_in_thread(
                        row['confirm_message_id'],
                        f"⚠️ **张大飞自主升级构建或启动自检未通过**：{revert_note}（{stay_note}单号 `{uid}`）。",
                        f"upg-self-rev:{uid}:{(merge_sha or 'none')[:12]}",
                    )
                except Exception:
                    pass
        return settled
    finally:
        db.close()


def _execute_merge(db, row, state_dir, *, merged_notice_fn, dedup_suffix, fallback_state='held'):
    """Squash-merge an approved/due PR and trigger either Railway soai-coo self-deploy or ERP post-deploy probe."""
    token = _github_token()
    scope = str(row['target_scope'] if 'target_scope' in row.keys() and row['target_scope'] else 'erp')
    commit_prefix, _pr_prefix = _commit_and_pr_prefix(scope)
    try:
        merge_res = _gh_api('PUT', f"/pulls/{row['pr_number']}/merge", token, {
            'commit_title': f"{commit_prefix}: {row['title']} (#{row['pr_number']})",
            'sha': row['head_sha'],
            'merge_method': 'squash',
        })
        merge_sha = str(merge_res.get('sha') or '')

        if scope in ('dafei', 'both'):
            try:
                dep_id = trigger_dafei_railway_deploy(Path(state_dir), merge_sha)
            except Exception as dep_exc:
                _rev_sha, rev_msg = _auto_revert_main(merge_sha, row['upgrade_id'], scope_tag='dafei-auto')
                err_note = f'触发张大飞线上打包重部署失败（{str(dep_exc)[:220]}），{rev_msg}'
                with db:
                    db.execute(
                        "UPDATE erp_upgrades SET state='reverted', merge_sha=?, auto_merge_after=NULL, error=?, updated_at=? WHERE upgrade_id=?",
                        (merge_sha, err_note, time.time(), row['upgrade_id']),
                    )
                try:
                    _reply_in_thread(
                        row['confirm_message_id'],
                        f"⚠️ PR #{row['pr_number']} 合入后{err_note}。",
                        f"upg-self-dep-err:{row['upgrade_id']}:{dedup_suffix}",
                    )
                except Exception:
                    pass
                return False

            with db:
                db.execute(
                    "UPDATE erp_upgrades SET state='deploying_self', merge_sha=?, railway_deployment_id=?, auto_merge_after=NULL, updated_at=? WHERE upgrade_id=?",
                    (merge_sha, dep_id, time.time(), row['upgrade_id']),
                )
            _reply_in_thread(
                row['confirm_message_id'],
                merged_notice_fn(merge_sha, dep_id),
                f"upg-merged:{row['upgrade_id']}:{dedup_suffix}",
            )
            return True

        with db:
            db.execute(
                "UPDATE erp_upgrades SET state='merged', merge_sha=?, auto_merge_after=NULL, updated_at=? WHERE upgrade_id=?",
                (merge_sha, time.time(), row['upgrade_id']),
            )
        _reply_in_thread(
            row['confirm_message_id'],
            merged_notice_fn(merge_sha, ''),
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


def _merged_thread_notice(prefix_text: str, pr_number: int, sha: str, scope: str, dep_id: str) -> str:
    if scope in ('dafei', 'both'):
        dep_hint = f"，已触发张大飞服务镜像打包重部署（部署单 `{dep_id[:8]}`）" if dep_id else "，已触发张大飞服务打包重部署"
        return f"{prefix_text}，已合并 PR #{pr_number}（`{sha[:8]}`）{dep_hint}；新实例启动自检通过后将自动在本帖汇报。"
    return f"{prefix_text}，已合并 PR #{pr_number}（`{sha[:8]}`）触发正式环境升级；约 2 分钟后自动探活汇报。"


def process_due_upgrades(state_dir=None, transport=None, now=None) -> int:
    """Reconcile in-flight self-deployments and auto-merge awaiting upgrades after 5 minutes of silence in the upgrade group."""
    if not autonomy_enabled() or not _github_token():
        return 0
    ts = float(now if now is not None else time.time())
    root = Path(state_dir) if state_dir else (transport.state if transport else _state_dir())
    if not (root / 'erp_upgrades.sqlite').exists():
        return 0
    reconcile_self_upgrades(root, transport=transport, now=ts)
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
            scope = str(row['target_scope'] or 'erp')
            ok = _execute_merge(
                db,
                row,
                root,
                merged_notice_fn=lambda sha, dep_id='', r=row, m=mins, sc=scope: _merged_thread_notice(
                    f"⏱️ 升级群公示满 {m} 分钟无异议", r['pr_number'], sha, sc, dep_id,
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
    """Intercept parent-linked replies in the upgrade approval group (or legacy MAIN_CHAT_ID) to an active upgrade card."""
    msg = event.get('message') or {}
    chat_id = msg.get('chat_id') or ''
    allowed_upgrade_chats = {c for c in (upgrade_chat_id(), feishu.MAIN_CHAT_ID) if c}
    if msg.get('chat_type') != 'group' or chat_id not in allowed_upgrade_chats:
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
            scope = str(row['target_scope'] or 'erp')
            _execute_merge(
                db,
                row,
                transport.state,
                merged_notice_fn=lambda sha, dep_id='', r=row, uname=user['name'], sc=scope: _merged_thread_notice(
                    f"收到 @{uname} 确认", r['pr_number'], sha, sc, dep_id,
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
            'target_scope': str(row['target_scope'] or 'erp'),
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
