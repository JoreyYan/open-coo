# -*- coding: utf-8 -*-
"""一键部署:建数据库 → 建飞书表 → 写配置 → 发后端和助手到 Railway、前端到 Vercel。

先要你自己在网页上建好的(没有接口能代建):
  1. 一个 Supabase 项目;
  2. 一个飞书企业自建应用(开好权限,见 DEPLOY.md);
  3. 登录好 Railway 和 Vercel 的命令行(railway login、vercel login)。

用法(在仓库根目录):
  pip install -r tools/deploy/requirements.txt
  cp tools/deploy/deploy.example.json deploy.json      # 填公司名、管理员邮箱等(不放密钥)
  python tools/deploy/deploy.py --plan                 # 只看要做什么,什么都不改
  python tools/deploy/deploy.py                        # 真做

密钥从环境变量读,没设的会在终端里问(输入不显示),**不会写进任何文件**:
  SUPABASE_DB_URL            数据库连接串(Supabase → Connect → Session pooler)
  SUPABASE_ANON_KEY、SUPABASE_SERVICE_ROLE_KEY
  FEISHU_APP_ID、FEISHU_APP_SECRET、FEISHU_VERIFICATION_TOKEN
  DEEPSEEK_API_KEY

可以重复跑:做过的步骤记在 .deploy/state.json(只有项目号、网址,没有密钥),再跑会跳过;
建库按文件记录在数据库的 public._deploy_sql 表里,执行过的文件不再执行。
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE_DIR = ROOT / '.deploy'
STATE = STATE_DIR / 'state.json'
CONFIG = ROOT / 'deploy.json'
SQL_DIR = ROOT / 'backend' / 'sql'
FRONTEND = ROOT / 'frontend' / 'soai-frontend'

SECRETS = ('SUPABASE_DB_URL', 'SUPABASE_ANON_KEY', 'SUPABASE_SERVICE_ROLE_KEY',
           'FEISHU_APP_ID', 'FEISHU_APP_SECRET', 'FEISHU_VERIFICATION_TOKEN', 'DEEPSEEK_API_KEY')
SERVICES = ('backend', 'coo')


class Fail(SystemExit):
    pass


# ---------------------------------------------------------------- 小工具

def say(msg=''):
    print(msg, flush=True)


def load_json(p: Path, default=None):
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else (default if default is not None else {})


def save_json(p: Path, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


class Cli:
    """跑命令行。密钥只经 stdin 传,不放在参数里(参数在本机进程列表里看得见)。"""

    def __init__(self, plan_only=False):
        self.plan_only = plan_only

    def which(self, name):
        return shutil.which(name)

    def run(self, args, input=None, cwd=None, check=True):
        exe = self.which(args[0])
        if not exe:
            raise Fail(f'找不到命令 {args[0]}:先装好它的命令行工具')
        r = subprocess.run([exe, *args[1:]], input=input, cwd=str(cwd or ROOT), capture_output=True,
                           text=True, encoding='utf-8', errors='replace')
        if check and r.returncode != 0:
            # 只回显命令名和输出的末尾;参数里没有密钥,输出里也不会有我们传的值
            tail = (r.stderr or r.stdout or '').strip()[-800:]
            raise Fail(f'命令失败:{" ".join(args[:3])} …\n{tail}')
        return (r.stdout or '') + (r.stderr or '')


def find_url(text, host_pattern):
    m = re.findall(r'https?://[A-Za-z0-9.-]*' + host_pattern, text) or \
        re.findall(r'\b[A-Za-z0-9.-]*' + host_pattern, text)
    if not m:
        return ''
    u = m[-1]
    return u if u.startswith('http') else 'https://' + u


def json_field(text, *keys):
    """从命令行的 --json 输出里取字段;输出前面可能夹着别的行,取第一个能解析的 JSON。"""
    for line in [text] + text.splitlines():
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        for k in keys:
            cur = d
            for part in k.split('.'):
                cur = cur.get(part) if isinstance(cur, dict) else None
            if cur:
                return cur
    return ''


# ---------------------------------------------------------------- 输入

def read_config():
    if not CONFIG.exists():
        raise Fail(f'没有 {CONFIG.name}:先 cp tools/deploy/deploy.example.json deploy.json 再填')
    cfg = load_json(CONFIG)
    missing = [k for k in ('project_name', 'admin_emails', 'supabase_url') if not cfg.get(k)]
    if missing:
        raise Fail(f'deploy.json 里这些要填:{", ".join(missing)}')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,40}', cfg['project_name']):
        raise Fail('project_name 只能用小写字母、数字和横线(会用作 Railway/Vercel 的项目名和网址)')
    return cfg


def read_secrets(need, ask=getpass.getpass, env=os.environ):
    out = {}
    for k in need:
        v = (env.get(k) or '').strip()
        if not v:
            if not sys.stdin.isatty() and ask is getpass.getpass:
                raise Fail(f'缺环境变量 {k}')
            v = ask(f'{k}: ').strip()
        if not v:
            raise Fail(f'{k} 不能为空')
        out[k] = v
    return out


# ---------------------------------------------------------------- 1. 数据库

def sql_files():
    order = [l.strip() for l in (SQL_DIR / 'ORDER.txt').read_text(encoding='utf-8').splitlines()
             if l.strip() and not l.startswith('#')]
    return [SQL_DIR / n for n in order]


def connect(db_url):
    try:
        import psycopg2
    except ImportError:
        raise Fail('缺 psycopg2:pip install -r tools/deploy/requirements.txt')
    conn = psycopg2.connect(db_url)
    conn.autocommit = True          # 每个文件按原样整段执行,文件里自己的 begin/commit 照常生效
    return conn


def apply_sql(conn, files, log=say):
    """按顺序执行 sql 文件;执行过的(记在 public._deploy_sql)跳过。→ (执行了几个, 跳过几个)"""
    cur = conn.cursor()
    cur.execute('create table if not exists public._deploy_sql ('
                ' name text primary key, sha256 text not null, applied_at timestamptz not null default now());'
                'alter table public._deploy_sql enable row level security;')
    cur.execute('select name, sha256 from public._deploy_sql')
    done = dict(cur.fetchall())
    ran = skipped = 0
    for f in files:
        body = f.read_text(encoding='utf-8')
        digest = hashlib.sha256(body.encode('utf-8')).hexdigest()
        if f.name in done:
            if done[f.name] != digest:
                log(f'  ! {f.name} 执行过之后又改过,不自动重跑;要的话自己看着改库')
            skipped += 1
            continue
        try:
            cur.execute(body)
        except Exception as e:
            raise Fail(f'执行 {f.name} 失败:{str(e).strip()[:500]}\n'
                       f'(前面的文件已经执行并记下了,修好后重跑会从这个文件接着来)')
        cur.execute('insert into public._deploy_sql (name, sha256) values (%s, %s)', (f.name, digest))
        ran += 1
        log(f'  ✓ {f.name}')
    return ran, skipped


# ---------------------------------------------------------------- 2. 飞书表

def feishu_tables(cfg, sec, state, log=say, client=None):
    """建两个多维表格(没给 app_token 就新建)和里面的表,返回要写进后端配置的 {键: 值}。"""
    sys.path.insert(0, str(ROOT / 'tools' / 'feishu_schema'))
    import init_tables as it
    fs = client or it.Feishu(sec['FEISHU_APP_ID'], sec['FEISHU_APP_SECRET'])
    fcfg = cfg.get('feishu') or {}
    apps = {}
    for key, title in (('ERP_APP_TOKEN', 'ERP 业务表'), ('TEST_BASE_TOKEN', '产线工位表')):
        token = fcfg.get(key) or state.get('feishu', {}).get(key)
        if not token:
            d = fs.call('POST', '/bitable/v1/apps', {'name': f'{cfg["project_name"]} · {title}'})
            token = (d.get('app') or {}).get('app_token')
            if not token:
                raise Fail(f'建多维表格「{title}」没拿到 app_token')
            state.setdefault('feishu', {})[key] = token
            save_state(state)
            log(f'  ✓ 建好多维表格「{title}」')
            share = fcfg.get('share_with_email') or cfg['admin_emails'][0]
            try:
                fs.call('POST', f'/drive/v1/permissions/{token}/members',
                        {'member_type': 'email', 'member_id': share, 'perm': 'full_access'},
                        params={'type': 'bitable', 'need_notification': 'false'})
                log(f'    已把它分享给 {share}(可管理)')
            except Exception as e:
                log(f'    ! 分享给 {share} 没成功({e});表是应用建的,要在飞书里手动加你为协作者才看得见')
        apps[key] = token
    steps = it.plan(json.loads(it.TEMPLATE.read_text(encoding='utf-8')))
    ids, todo = it.apply(steps, apps, fs, log=lambda m: log('    ' + m))
    out = {**apps, **ids, **{a: ids[t] for a, t in it.ALIASES.items() if t in ids}}
    state['feishu_todo'] = [f'{t} / {f}:{why}' for t, f, why in todo]
    return out


# ---------------------------------------------------------------- 3. 配置文件(只放公司设置,不放密钥)

def write_site_configs(cfg, table_ids, urls):
    company = cfg.get('company') or {}
    be = ROOT / 'backend' / 'site_config.json'
    data = load_json(be) or load_json(ROOT / 'backend' / 'site_config.example.json')
    data.update({k: v for k, v in company.items() if k in data or k.isupper()})
    data.update(table_ids)
    data['ADMIN_USERS'] = ','.join(cfg['admin_emails'])
    if urls.get('frontend'):
        data['ALLOWED_ORIGINS'] = urls['frontend']
        data['PUBLIC_SITE_URL'] = urls['frontend']
    if urls.get('backend'):
        data['API_BASE_URL'] = urls['backend']
        data['HARNESS_SELF_BASE'] = urls['backend']
    save_json(be, data)

    fe = FRONTEND / 'site_config.json'
    fdata = load_json(fe) or load_json(FRONTEND / 'site_config.example.json')
    for k in ('COMPANY_BRAND', 'COMPANY_SHORT', 'COMPANY_EMAIL_DOMAIN', 'SITE_TITLE', 'SITE_DESCRIPTION'):
        if company.get(k):
            fdata[k] = company[k]
    if urls.get('backend'):
        fdata['API_BASE_URL'] = urls['backend']
    if urls.get('frontend'):
        fdata['PUBLIC_SITE_HOST'] = urls['frontend'].split('://', 1)[-1]
    save_json(fe, fdata)

    co = ROOT / 'coo' / 'site_config.json'
    cdata = load_json(co) or load_json(ROOT / 'coo' / 'site_config.example.json')
    for k in ('COMPANY_BRAND', 'COMPANY_SHORT'):
        if company.get(k):
            cdata[k] = company[k]
    for k in ('ERP_APP_TOKEN', 'TEST_BASE_TOKEN'):
        if table_ids.get(k):
            cdata[k] = table_ids[k]
    if urls.get('backend'):
        cdata['ERP_BASE'] = urls['backend']
    if urls.get('frontend'):
        cdata['SOAI_FRONTEND_URL'] = urls['frontend']
    save_json(co, cdata)


# ---------------------------------------------------------------- 4. Railway / Vercel

def save_state(state):
    save_json(STATE, state)


def railway_setup(cli, cfg, state, log=say):
    rw = state.setdefault('railway', {})
    if not rw.get('project_id'):
        out = cli.run(['railway', 'init', '--name', cfg['project_name'], '--json',
                       *(['--workspace', cfg['railway_workspace']] if cfg.get('railway_workspace') else [])])
        rw['project_id'] = json_field(out, 'id', 'project.id', 'projectId')
        if not rw['project_id']:
            raise Fail('railway init 没返回项目号')
        save_state(state)
        log(f'  ✓ Railway 项目 {cfg["project_name"]}')
    else:
        cli.run(['railway', 'link', '--project', rw['project_id'], '--environment', 'production'])
    for svc in SERVICES:
        if svc not in rw.setdefault('services', []):
            cli.run(['railway', 'add', '--service', svc])
            rw['services'].append(svc)
            save_state(state)
            log(f'  ✓ 服务 {svc}')
    if not rw.get('coo_volume'):
        cli.run(['railway', 'service', 'link', 'coo'])
        cli.run(['railway', 'volume', 'add', '--mount-path', '/data'])
        rw['coo_volume'] = True
        save_state(state)
        log('  ✓ 助手的持久卷 /data')
    for svc in SERVICES:
        if not rw.get(f'{svc}_url'):
            out = cli.run(['railway', 'domain', '--service', svc, '--json'])
            url = find_url(out, r'\.up\.railway\.app') or json_field(out, 'domain', 'url')
            if not url:
                raise Fail(f'没拿到 {svc} 的网址')
            rw[f'{svc}_url'] = url if url.startswith('http') else 'https://' + url
            save_state(state)
            log(f'  ✓ {svc} 网址 {rw[f"{svc}_url"]}')
    return rw


def railway_vars(cli, sec, state, frontend_url, coo_key, log=say):
    """coo_key:后端和助手互认的服务密钥。每次部署新生成一串、两边同时设上,所以不用在本机存它。"""
    rw = state['railway']
    common = {'SUPABASE_URL': state['supabase_url'], 'SUPABASE_SERVICE_ROLE_KEY': sec['SUPABASE_SERVICE_ROLE_KEY'],
              'FEISHU_APP_ID': sec['FEISHU_APP_ID'], 'FEISHU_APP_SECRET': sec['FEISHU_APP_SECRET'],
              'DEEPSEEK_API_KEY': sec['DEEPSEEK_API_KEY'], 'COO_KEY': coo_key}
    plan = {
        'backend': {**common, 'SUPABASE_ANON_KEY': sec['SUPABASE_ANON_KEY'], 'COO_BASE': rw['coo_url'],
                    'PO_TARGET': 'supabase', 'FRONTEND_URL': frontend_url, 'ALLOWED_ORIGINS': frontend_url},
        'coo': {**common, 'ERP_BASE': rw['backend_url'], 'FEISHU_VERIFICATION_TOKEN': sec['FEISHU_VERIFICATION_TOKEN'],
                'RAILWAY_DOCKERFILE_PATH': 'coo/Dockerfile'},
    }
    for svc, kv in plan.items():
        for k, v in kv.items():
            cli.run(['railway', 'variable', 'set', k, '--stdin', '--skip-deploys', '--service', svc], input=v)
        log(f'  ✓ {svc}:{len(kv)} 个环境变量')


def vercel_deploy(cli, cfg, sec, state, log=say):
    vc = state.setdefault('vercel', {})
    name = cfg['project_name']
    scope = ['--scope', cfg['vercel_scope']] if cfg.get('vercel_scope') else []
    if not vc.get('linked'):
        cli.run(['vercel', 'link', '--yes', '--project', name, *scope], cwd=FRONTEND)
        vc['linked'] = True
        save_state(state)
        log(f'  ✓ Vercel 项目 {name}')
    envs = {'NEXT_PUBLIC_API_URL': state['railway']['backend_url'],
            'NEXT_PUBLIC_SUPABASE_URL': state['supabase_url'],
            'NEXT_PUBLIC_SUPABASE_ANON_KEY': sec['SUPABASE_ANON_KEY']}
    for k, v in envs.items():
        cli.run(['vercel', 'env', 'add', k, 'production', '--force', *scope], input=v, cwd=FRONTEND)
    log(f'  ✓ 前端 {len(envs)} 个环境变量')
    out = cli.run(['vercel', 'deploy', '--prod', '--yes', *scope], cwd=FRONTEND)
    url = cfg.get('frontend_url') or find_url(out.split('Aliased', 1)[-1] if 'Aliased' in out else out, r'\.vercel\.app')
    if not url:
        raise Fail('Vercel 部署完没拿到网址;在 deploy.json 里填 frontend_url 后重跑')
    vc['url'] = url
    save_state(state)
    log(f'  ✓ 前端上线 {url}')
    return url


def railway_up(cli, state, log=say):
    for svc in SERVICES:
        cli.run(['railway', 'up', '--service', svc, '--detach', '--message', 'deploy.py'])
        log(f'  ✓ {svc} 已提交构建(在 Railway 上构建,几分钟)')


# ---------------------------------------------------------------- 总流程

STEPS = ('检查', '建数据库', '建飞书表', 'Railway 项目和服务', '前端发到 Vercel', '写配置', '后端和助手的环境变量', '发后端和助手')


def check_tools(cli):
    problems = []
    for tool, who in (('railway', ['railway', 'whoami']), ('vercel', ['vercel', 'whoami'])):
        if not cli.which(tool):
            problems.append(f'没装 {tool} 命令行')
            continue
        try:
            cli.run(who)
        except Fail:
            problems.append(f'{tool} 没登录:先跑 {tool} login')
    if problems:
        raise Fail('\n'.join(problems))


def main(argv=None, cli=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--plan', action='store_true', help='只列出要做的事,什么都不改')
    ap.add_argument('--skip-feishu', action='store_true', help='飞书表已经建好、表号已在 backend/site_config.json 里')
    args = ap.parse_args(argv)

    if (ROOT / 'tools' / 'opensource' / 'private_terms.json').exists():
        # 原公司的生产仓库:里面的 site_config.json 是线上在用的配置,这个脚本会改写它们
        raise Fail('这是原公司的生产仓库,不能在这里跑一键部署(会改写线上在用的配置)。到导出的公开版里跑。')
    cfg = read_config()
    if args.plan:
        say('会依次做:')
        for i, s in enumerate(STEPS, 1):
            say(f'  {i}. {s}')
        say(f'\n建库会按 backend/sql/ORDER.txt 执行 {len(sql_files())} 个文件(执行过的跳过)。')
        say(f'Railway 项目 / Vercel 项目名:{cfg["project_name"]};服务:{", ".join(SERVICES)} + 前端。')
        say('密钥从环境变量读,缺的会问;不写进任何文件。')
        return 0

    cli = cli or Cli()
    state = load_json(STATE)
    state['supabase_url'] = cfg['supabase_url'].rstrip('/')

    say(f'1/{len(STEPS)} 检查命令行')
    check_tools(cli)
    sec = read_secrets(SECRETS)

    say(f'2/{len(STEPS)} 建数据库')
    conn = connect(sec['SUPABASE_DB_URL'])
    try:
        ran, skipped = apply_sql(conn, sql_files())
    finally:
        conn.close()
    say(f'  执行 {ran} 个,跳过 {skipped} 个(之前执行过)')

    say(f'3/{len(STEPS)} 建飞书表')
    if args.skip_feishu:
        table_ids = {}
        say('  跳过(--skip-feishu)')
    else:
        table_ids = feishu_tables(cfg, sec, state)
    save_state(state)

    say(f'4/{len(STEPS)} Railway 项目和服务')
    railway_setup(cli, cfg, state)

    say(f'5/{len(STEPS)} 前端发到 Vercel')
    write_site_configs(cfg, table_ids, {'backend': state['railway']['backend_url']})
    frontend_url = vercel_deploy(cli, cfg, sec, state)

    say(f'6/{len(STEPS)} 写配置')
    write_site_configs(cfg, {}, {'backend': state['railway']['backend_url'], 'frontend': frontend_url})
    say('  ✓ backend/site_config.json、frontend/soai-frontend/site_config.json、coo/site_config.json')

    say(f'7/{len(STEPS)} 后端和助手的环境变量')
    railway_vars(cli, sec, state, frontend_url, coo_key=secrets.token_urlsafe(32))

    say(f'8/{len(STEPS)} 发后端和助手')
    railway_up(cli, state)
    save_state(state)

    rw = state['railway']
    say('\n部署完成。还剩几件只能在网页上做的事:')
    say(f'  · 飞书开放平台 → 你的应用 → 事件订阅:请求地址填 {rw["coo_url"]}/feishu/event,订阅"接收消息"')
    say(f'  · Supabase → Authentication → URL Configuration:Site URL 填 {frontend_url}')
    say(f'  · 用 {cfg["admin_emails"][0]} 在 {frontend_url}/register 注册,登录后就是管理员')
    for t in state.get('feishu_todo') or []:
        say(f'  · 飞书表字段要手动改:{t}')
    say('Railway 构建要几分钟;构建状态:railway service status --all')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Fail as e:
        print(f'\n停下了:{e}', file=sys.stderr)
        sys.exit(1)
