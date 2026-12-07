# -*- coding: utf-8 -*-
"""Controlled Cloud MCP & Infrastructure Hub (GitHub, Railway, Supabase, Vercel) for SOAI COO.

Security invariants (enforced in code, never delegated to model prompts):
1. Single-Project Pinning: Hard-locked to SmartOne's repository/project IDs only
   (GitHub 仓库、Supabase 项目、Railway 项目都由配置钉死:SOAI_GITHUB_REPO 等).
   Other projects under the owner's personal accounts are physically unreachable.
2. Zero Secret Leakage: Reading environment variables / secrets (`list-variables`, `/env`, keys) is hard-blocked,
   and all returned build/deploy/query logs are scrubbed for token patterns.
3. Zero Destructive Infra Actions: Deleting services/projects/volumes/branches, pausing databases,
   or executing destructive DDL (`DROP`, `TRUNCATE`) is physically blocked.
"""
from __future__ import annotations
import dsh_config  # 本公司配置(值在 coo/site_config.json)
import asyncio
import json
import os
import re
from typing import Any
import requests

PINNED_GITHUB_REPO = dsh_config.get('SOAI_GITHUB_REPO').strip() or dsh_config.default('SOAI_GITHUB_REPO')
PINNED_SUPABASE_REF = dsh_config.get('SOAI_SUPABASE_PROJECT_REF').strip() or dsh_config.default('SOAI_SUPABASE_PROJECT_REF')
PINNED_RAILWAY_PROJECT_ID = dsh_config.get('SOAI_RAILWAY_PROJECT_ID').strip()
PINNED_RAILWAY_ENV_ID = dsh_config.get('SOAI_RAILWAY_ENV_ID').strip()
RAILWAY_SERVICES = json.loads(dsh_config.default('SOAI_RAILWAY_SERVICES') or '{}')   # 别名 → 服务 ID

# Hard-blocked MCP tool substrings across all remote MCP providers
_FORBIDDEN_MCP_TOOL_RE = re.compile(
    r'(?:delete|remove|destroy|drop|truncate|pause[-_]project|reset|restore|password|uninstall|'
    r'upgrade[-_]database|revert[-_]database|disable[-_]database|'
    r'variable|secret|publishable[-_]key|api[-_]key|credential|token|fork|billing|transfer)',
    re.IGNORECASE,
)

# Redact any accidental credential-shaped strings in build/runtime logs
_SECRET_REDACT_RE = re.compile(
    r'(?:github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|sbp_[A-Za-z0-9]{20,}|'
    r'eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}|'
    r'sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|Bearer\s+[A-Za-z0-9._\-]{20,})'
)


def redact_secrets(value: Any) -> Any:
    """Recursively scrub token-like substrings before returning logs or payloads to the model."""
    if isinstance(value, str):
        return _SECRET_REDACT_RE.sub('[REDACTED_SECRET]', value)
    if isinstance(value, list):
        return [redact_secrets(v) for v in value]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if re.search(r'(?:secret|password|private_key|service_role|token|api_?key)', str(k), re.I) and str(k) not in ('page_token', 'next_token'):
                out[k] = '[REDACTED]'
            else:
                out[k] = redact_secrets(v)
        return out
    return value


def assert_mcp_tool_safe(provider: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Enforce non-destructive, secret-free, project-pinned constraints on remote MCP calls."""
    name = str(tool_name or '').strip()
    if not name or _FORBIDDEN_MCP_TOOL_RE.search(name):
        raise PermissionError(f'安全网关拦截：禁止调用高危或涉密 MCP 工具 `{name}`')
    safe_args = dict(arguments or {})
    # Force single-project pinning regardless of what arguments the model passed
    if provider == 'supabase':
        if 'project_id' in safe_args or name in ('query_logs', 'get_advisors', 'list_tables', 'list_extensions', 'list_migrations', 'get_project', 'execute_sql'):
            safe_args['project_id'] = PINNED_SUPABASE_REF
        if name == 'execute_sql':
            sql = str(safe_args.get('query') or '')
            if re.search(r'\b(?:INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|COPY)\b', sql, re.I):
                raise PermissionError('安全网关拦截：Supabase MCP execute_sql 仅允许只读 SELECT/EXPLAIN 诊断查询；表结构变更请走 propose_erp_upgrade 提交 PR')
    elif provider == 'railway':
        safe_args['projectId'] = PINNED_RAILWAY_PROJECT_ID
        if 'serviceId' in safe_args and safe_args['serviceId'] not in set(RAILWAY_SERVICES.values()):
            alias = str(safe_args['serviceId']).lower()
            if alias in RAILWAY_SERVICES:
                safe_args['serviceId'] = RAILWAY_SERVICES[alias]
            else:
                raise PermissionError('安全网关拦截：仅允许访问本公司的 SOAI / soai-coo 服务')
    elif provider == 'github':
        owner, repo = PINNED_GITHUB_REPO.split('/', 1)
        if 'owner' in safe_args:
            safe_args['owner'] = owner
        if 'repo' in safe_args:
            safe_args['repo'] = repo
    elif provider == 'vercel':
        pinned_proj = (os.getenv('SOAI_VERCEL_PROJECT_ID') or '').strip()
        pinned_team = (os.getenv('SOAI_VERCEL_TEAM_ID') or '').strip()
        if pinned_proj:
            safe_args['projectId'] = pinned_proj
        if pinned_team:
            safe_args['teamId'] = pinned_team
    return safe_args


# ---------------------------------------------------------------------------
# Generic Streamable-HTTP Remote MCP Client (powered by installed `mcp` SDK)
# ---------------------------------------------------------------------------

def _mcp_endpoint_and_headers(provider: str) -> tuple[str, dict[str, str]]:
    if provider == 'github':
        token = (os.getenv('SOAI_GITHUB_TOKEN') or os.getenv('GITHUB_TOKEN') or '').strip()
        if not token:
            raise RuntimeError('未配置 SOAI_GITHUB_TOKEN')
        return 'https://api.githubcopilot.com/mcp/', {'Authorization': f'Bearer {token}'}
    if provider == 'supabase':
        pat = (os.getenv('SOAI_SUPABASE_PAT') or '').strip()
        if not pat:
            raise RuntimeError('未配置 SOAI_SUPABASE_PAT（Supabase Scoped Personal Access Token）')
        url = f'https://mcp.supabase.com/mcp?project_ref={PINNED_SUPABASE_REF}&read_only=true'
        return url, {'Authorization': f'Bearer {pat}'}
    if provider == 'railway':
        token = (os.getenv('SOAI_RAILWAY_TOKEN') or '').strip()
        if not token:
            raise RuntimeError('未配置 SOAI_RAILWAY_TOKEN')
        return 'https://mcp.railway.com/mcp', {'Authorization': f'Bearer {token}'}
    if provider == 'vercel':
        token = (os.getenv('SOAI_VERCEL_TOKEN') or '').strip()
        if not token:
            raise RuntimeError('未配置 SOAI_VERCEL_TOKEN')
        return 'https://mcp.vercel.com', {'Authorization': f'Bearer {token}'}
    raise ValueError(f'未知 MCP 平台：{provider}')


async def _async_mcp_action(provider: str, mode: str, tool_name: str = '', arguments: dict | None = None) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    url, headers = _mcp_endpoint_and_headers(provider)
    async with streamablehttp_client(url, headers=headers, timeout=45) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            if mode == 'list':
                listed = await session.list_tools()
                safe_tools = [
                    {'name': t.name, 'description': (t.description or '')[:240]}
                    for t in (listed.tools or [])
                    if not _FORBIDDEN_MCP_TOOL_RE.search(t.name)
                ]
                return {'ok': True, 'provider': provider, 'count': len(safe_tools), 'tools': safe_tools}
            safe_args = assert_mcp_tool_safe(provider, tool_name, arguments or {})
            res = await session.call_tool(tool_name, safe_args)
            texts = []
            for block in (res.content or []):
                txt = getattr(block, 'text', None)
                if txt:
                    texts.append(txt[:30000])
            return {
                'ok': not bool(getattr(res, 'isError', False)),
                'provider': provider,
                'tool': tool_name,
                'output': redact_secrets('\n'.join(texts)[:45000]),
            }


def call_remote_mcp(provider: str, mode: str = 'list', tool_name: str = '', arguments: dict | None = None) -> dict:
    """Invoke an official Streamable-HTTP MCP server with project pinning & tool firewall."""
    return asyncio.run(_async_mcp_action(provider, mode, tool_name, arguments))


# ---------------------------------------------------------------------------
# Hardened Direct Provider Operations (Works with Fine-Grained / API Tokens)
# ---------------------------------------------------------------------------

def github_ops(args: dict) -> dict:
    """Pinned GitHub operations on the configured repo (PRs, commits, diffs, CI runs/logs, issues, code search)."""
    token = (os.getenv('SOAI_GITHUB_TOKEN') or os.getenv('GITHUB_TOKEN') or '').strip()
    if not token:
        raise RuntimeError('未配置 SOAI_GITHUB_TOKEN')
    action = str(args.get('action') or 'repo_status').strip().lower()
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
    }
    base = f'https://api.github.com/repos/{PINNED_GITHUB_REPO}'

    def _get(path: str, params: dict | None = None) -> Any:
        r = requests.get(base + path, headers=headers, params=params, timeout=35)
        data = r.json() if r.content else {}
        if r.status_code >= 300:
            msg = data.get('message') if isinstance(data, dict) else str(data)
            raise RuntimeError(f'GitHub API {path} HTTP {r.status_code}: {msg}')
        return redact_secrets(data)

    if action == 'repo_status':
        repo = _get('')
        commits = _get('/commits', {'per_page': 5})
        pulls = _get('/pulls', {'state': 'open', 'per_page': 10})
        return {
            'ok': True,
            'repo': PINNED_GITHUB_REPO,
            'default_branch': repo.get('default_branch'),
            'pushed_at': repo.get('pushed_at'),
            'recent_commits': [
                {'sha': c['sha'][:8], 'message': (c.get('commit', {}).get('message') or '').splitlines()[0][:120],
                 'author': c.get('commit', {}).get('author', {}).get('name'),
                 'date': c.get('commit', {}).get('author', {}).get('date')}
                for c in commits
            ],
            'open_pulls': [
                {'number': p['number'], 'title': p['title'], 'head': p['head']['ref'], 'url': p['html_url']}
                for p in pulls
            ],
        }
    if action == 'list_commits':
        limit = min(max(1, int(args.get('limit') or 15)), 50)
        params = {'per_page': limit}
        if args.get('path'):
            params['path'] = str(args['path'])
        commits = _get('/commits', params)
        return {
            'ok': True,
            'commits': [
                {'sha': c['sha'], 'short_sha': c['sha'][:8],
                 'message': (c.get('commit', {}).get('message') or '')[:300],
                 'author': c.get('commit', {}).get('author', {}).get('name'),
                 'date': c.get('commit', {}).get('author', {}).get('date')}
                for c in commits
            ],
        }
    if action == 'get_commit':
        sha = re.sub(r'[^a-fA-F0-9]', '', str(args.get('sha') or ''))
        if len(sha) < 6:
            raise ValueError('请提供至少 6 位的 commit sha')
        c = _get(f'/commits/{sha}')
        return {
            'ok': True,
            'sha': c.get('sha'),
            'message': c.get('commit', {}).get('message'),
            'stats': c.get('stats'),
            'files': [
                {'filename': f.get('filename'), 'status': f.get('status'),
                 'additions': f.get('additions'), 'deletions': f.get('deletions'),
                 'patch': (f.get('patch') or '')[:3000]}
                for f in (c.get('files') or [])[:25]
            ],
        }
    if action == 'list_pulls':
        state = str(args.get('state') or 'open')
        if state not in ('open', 'closed', 'all'):
            state = 'open'
        pulls = _get('/pulls', {'state': state, 'per_page': min(int(args.get('limit') or 15), 40)})
        return {
            'ok': True,
            'pulls': [
                {'number': p['number'], 'state': p['state'], 'merged_at': p.get('merged_at'),
                 'title': p['title'], 'head': p['head']['ref'], 'url': p['html_url'], 'updated_at': p.get('updated_at')}
                for p in pulls
            ],
        }
    if action == 'get_pull':
        num = int(args['pr_number'])
        p = _get(f'/pulls/{num}')
        files = _get(f'/pulls/{num}/files', {'per_page': 30})
        return {
            'ok': True,
            'number': p['number'], 'state': p['state'], 'mergeable': p.get('mergeable'),
            'title': p['title'], 'body': (p.get('body') or '')[:4000], 'url': p['html_url'],
            'head_sha': p['head']['sha'],
            'files': [{'filename': f['filename'], 'status': f['status'], 'patch': (f.get('patch') or '')[:2500]} for f in files],
        }
    if action == 'list_workflow_runs':
        runs = _get('/actions/runs', {'per_page': min(int(args.get('limit') or 10), 30)})
        return {
            'ok': True,
            'workflow_runs': [
                {'id': r['id'], 'name': r.get('name'), 'status': r.get('status'),
                 'conclusion': r.get('conclusion'), 'head_sha': (r.get('head_sha') or '')[:8],
                 'created_at': r.get('created_at'), 'url': r.get('html_url')}
                for r in (runs.get('workflow_runs') or [])
            ],
        }
    if action == 'list_issues':
        issues = _get('/issues', {'state': str(args.get('state') or 'open'), 'per_page': 20})
        return {
            'ok': True,
            'issues': [
                {'number': i['number'], 'title': i['title'], 'state': i['state'], 'url': i['html_url']}
                for i in issues if 'pull_request' not in i
            ],
        }
    raise ValueError('github action 支持: repo_status / list_commits / get_commit / list_pulls / get_pull / list_workflow_runs / list_issues')


def railway_ops(args: dict) -> dict:
    """Pinned Railway operations on the configured project (SOAI & soai-coo logs, deployments, status)."""
    token = (os.getenv('SOAI_RAILWAY_TOKEN') or '').strip()
    if not token:
        raise RuntimeError('未配置 SOAI_RAILWAY_TOKEN。可在 Railway -> Account Settings -> Tokens 创建 API Token 并填入 soai-coo 的 SOAI_RAILWAY_TOKEN 变量。')
    action = str(args.get('action') or 'list_deployments').strip().lower()
    svc_alias = str(args.get('service') or 'soai').strip().lower()
    if svc_alias not in RAILWAY_SERVICES:
        raise PermissionError(f'安全锁拦截：service 仅允许 soai (ERP) 或 soai-coo，收到 {svc_alias}')
    service_id = RAILWAY_SERVICES[svc_alias]

    def _gql(query: str, variables: dict) -> dict:
        r = requests.post(
            'https://backboard.railway.com/graphql/v2',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json={'query': query, 'variables': variables},
            timeout=35,
        )
        data = r.json() if r.content else {}
        if r.status_code >= 300 or data.get('errors'):
            raise RuntimeError(f"Railway GraphQL 错误: {redact_secrets(data.get('errors') or r.text[:300])}")
        return redact_secrets(data.get('data') or {})

    if action == 'list_deployments':
        limit = min(max(1, int(args.get('limit') or 8)), 25)
        q = '''
        query($projectId: String!, $serviceId: String!, $environmentId: String!, $first: Int!) {
          deployments(first: $first, input: {projectId: $projectId, serviceId: $serviceId, environmentId: $environmentId}) {
            edges { node { id status createdAt updatedAt staticUrl meta } }
          }
        }'''
        data = _gql(q, {'projectId': PINNED_RAILWAY_PROJECT_ID, 'serviceId': service_id, 'environmentId': PINNED_RAILWAY_ENV_ID, 'first': limit})
        edges = (data.get('deployments') or {}).get('edges') or []
        return {'ok': True, 'service': svc_alias, 'deployments': [e['node'] for e in edges if e.get('node')]}

    if action in ('deploy_logs', 'build_logs'):
        dep_id = str(args.get('deployment_id') or '').strip()
        if not dep_id:
            # Resolve latest deployment automatically
            latest = railway_ops({'action': 'list_deployments', 'service': svc_alias, 'limit': 1})
            deps = latest.get('deployments') or []
            if not deps:
                return {'ok': True, 'logs': [], 'note': '无部署记录'}
            dep_id = deps[0]['id']
        limit = min(max(1, int(args.get('limit') or 120)), 400)
        field = 'deploymentLogs' if action == 'deploy_logs' else 'buildLogs'
        q = f'''
        query($deploymentId: String!, $limit: Int!) {{
          {field}(deploymentId: $deploymentId, limit: $limit) {{
            timestamp severity message
          }}
        }}'''
        data = _gql(q, {'deploymentId': dep_id, 'limit': limit})
        logs = data.get(field) or []
        filt = str(args.get('filter') or '').strip().lower()
        if filt:
            logs = [l for l in logs if filt in str(l.get('message') or '').lower()]
        return {'ok': True, 'service': svc_alias, 'deployment_id': dep_id, 'logs': logs[-limit:]}

    if action == 'redeploy':
        dep_id = str(args.get('deployment_id') or '').strip()
        if not dep_id:
            latest = railway_ops({'action': 'list_deployments', 'service': svc_alias, 'limit': 1})
            deps = latest.get('deployments') or []
            if not deps:
                raise RuntimeError('找不到可重部署的记录')
            dep_id = deps[0]['id']
        q = 'mutation($id: String!) { deploymentRedeploy(id: $id) { id status } }'
        data = _gql(q, {'id': dep_id})
        return {'ok': True, 'service': svc_alias, 'redeployed': data.get('deploymentRedeploy')}

    raise ValueError('railway action 支持: list_deployments / deploy_logs / build_logs / redeploy')


def supabase_ops(args: dict) -> dict:
    """Pinned Supabase diagnostics on the configured project: logs, advisors, schema & remote MCP."""
    action = str(args.get('action') or 'status').strip().lower()
    pat = (os.getenv('SOAI_SUPABASE_PAT') or '').strip()

    if action in ('query_logs', 'get_advisors', 'list_migrations', 'execute_sql'):
        if not pat:
            raise RuntimeError(
                '未配置 SOAI_SUPABASE_PAT。可在 https://supabase.com/dashboard/account/tokens 创建 Scoped Access Token（仅勾选 SmartonAI）并填入 soai-coo 的 SOAI_SUPABASE_PAT 变量。'
            )
        tool_map = {
            'query_logs': 'query_logs',
            'get_advisors': 'get_advisors',
            'list_migrations': 'list_migrations',
            'execute_sql': 'execute_sql',
        }
        raw_mcp = args.get('mcp_args')
        if not raw_mcp and args.get('mcp_args_json'):
            raw_mcp = json.loads(str(args['mcp_args_json']))
        mcp_args = dict(raw_mcp or {})
        if action == 'query_logs' and args.get('service'):
            mcp_args.setdefault('service', str(args['service']))
        if action == 'get_advisors' and args.get('advisor_type'):
            mcp_args.setdefault('type', str(args['advisor_type']))
        if action == 'execute_sql' and args.get('query'):
            mcp_args.setdefault('query', str(args['query']))
        return call_remote_mcp('supabase', mode='call', tool_name=tool_map[action], arguments=mcp_args)

    # OpenAPI schema inspection works immediately using already-configured SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY
    import store
    if not store.ok():
        raise RuntimeError('SUPABASE_URL 未配置')
    if action == 'status':
        r = requests.get(f'{store.URL}/rest/v1/', headers=store._h({'Accept': 'application/openapi+json'}), timeout=30)
        r.raise_for_status()
        defs = (r.json() or {}).get('definitions') or {}
        return {
            'ok': True,
            'project_ref': PINNED_SUPABASE_REF,
            'rest_online': True,
            'exposed_table_count': len(defs),
            'management_mcp_enabled': bool(pat),
        }
    raise ValueError('supabase action 支持: status / query_logs / get_advisors / list_migrations / execute_sql')


def vercel_ops(args: dict) -> dict:
    """Pinned Vercel deployment & build-log inspection."""
    token = (os.getenv('SOAI_VERCEL_TOKEN') or '').strip()
    if not token:
        raise RuntimeError('未配置 SOAI_VERCEL_TOKEN。如需大飞查看 Vercel 部署与预览链接，请在 soai-coo 配置 SOAI_VERCEL_TOKEN。')
    action = str(args.get('action') or 'list_deployments').strip().lower()
    headers = {'Authorization': f'Bearer {token}'}
    team_id = (os.getenv('SOAI_VERCEL_TEAM_ID') or '').strip()
    proj_id = (os.getenv('SOAI_VERCEL_PROJECT_ID') or '').strip()
    base_params: dict[str, Any] = {}
    if team_id:
        base_params['teamId'] = team_id

    if action == 'list_deployments':
        params = {**base_params, 'limit': min(max(1, int(args.get('limit') or 10)), 25)}
        if proj_id:
            params['projectId'] = proj_id
        elif args.get('app'):
            params['app'] = str(args['app'])
        r = requests.get('https://api.vercel.com/v6/deployments', headers=headers, params=params, timeout=30)
        data = r.json() if r.content else {}
        if r.status_code >= 300:
            raise RuntimeError(f"Vercel API HTTP {r.status_code}: {redact_secrets(data)}")
        return {
            'ok': True,
            'deployments': [
                {'uid': d.get('uid'), 'name': d.get('name'), 'url': f"https://{d['url']}" if d.get('url') else None,
                 'state': d.get('state') or d.get('readyState'), 'target': d.get('target'),
                 'created': d.get('created'), 'meta': redact_secrets(d.get('meta') or {})}
                for d in (data.get('deployments') or [])
            ],
        }
    if action == 'build_logs':
        dep_id = str(args.get('deployment_id') or '').strip()
        if not dep_id:
            raise ValueError('build_logs 需要 deployment_id (uid)')
        r = requests.get(f'https://api.vercel.com/v3/deployments/{dep_id}/events', headers=headers, params=base_params, timeout=30)
        data = r.json() if r.content else []
        if r.status_code >= 300:
            raise RuntimeError(f"Vercel events HTTP {r.status_code}: {redact_secrets(data)}")
        events = data if isinstance(data, list) else (data.get('events') or [])
        lines = [redact_secrets((ev.get('payload') or {}).get('text') or ev.get('text') or '') for ev in events[-150:]]
        return {'ok': True, 'deployment_id': dep_id, 'logs': [l for l in lines if l]}
    raise ValueError('vercel action 支持: list_deployments / build_logs')


def hub_status() -> dict:
    """Report connection readiness across all 4 controlled cloud MCP providers without exposing secrets."""
    return {
        'ok': True,
        'pinned_scopes': {
            'github_repo': PINNED_GITHUB_REPO,
            'railway_project_id': PINNED_RAILWAY_PROJECT_ID,
            'supabase_project_ref': PINNED_SUPABASE_REF,
            'vercel_project_id': os.getenv('SOAI_VERCEL_PROJECT_ID') or '(all token-scoped)',
        },
        'providers': {
            'github': {'configured': bool((os.getenv('SOAI_GITHUB_TOKEN') or os.getenv('GITHUB_TOKEN') or '').strip())},
            'railway': {'configured': bool((os.getenv('SOAI_RAILWAY_TOKEN') or '').strip())},
            'supabase_rest': {'configured': bool((os.getenv('SUPABASE_URL') or '').strip())},
            'supabase_management_mcp': {'configured': bool((os.getenv('SOAI_SUPABASE_PAT') or '').strip())},
            'vercel': {'configured': bool((os.getenv('SOAI_VERCEL_TOKEN') or '').strip())},
        },
    }


def run(request: dict) -> dict:
    op = str(request.get('provider') or 'status').strip().lower()
    args = request.get('arguments') or {}
    if op == 'status':
        return hub_status()
    if op == 'github':
        return github_ops(args)
    if op == 'railway':
        return railway_ops(args)
    if op == 'supabase':
        return supabase_ops(args)
    if op == 'vercel':
        return vercel_ops(args)
    if op == 'remote_mcp':
        target = str(args.get('provider') or '').strip().lower()
        mode = str(args.get('mode') or 'list').strip().lower()
        tool_args = args.get('tool_args')
        if not tool_args and args.get('tool_args_json'):
            tool_args = json.loads(str(args['tool_args_json']))
        return call_remote_mcp(target, mode=mode, tool_name=str(args.get('tool_name') or ''), arguments=tool_args or {})
    raise ValueError(f'Unknown infra_mcp provider: {op}')
