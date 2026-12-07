# -*- coding: utf-8 -*-
"""照模板 erp_tables.json 在你自己的飞书多维表格里建出 ERP 用的表,打印要填进配置的表号。

开源版的 ERP 有一部分数据仍在飞书多维表格里(订单、交付计划、子件建档、仓库……),
代码按 backend/site_config.json 里的表号去读写。这个脚本替你把表建好。

步骤:
  1. 在飞书里建两个空的多维表格(一个放 ERP 业务表,一个放产线工位表),把你的飞书应用加为可编辑的协作者;
  2. 先看计划(不会改任何东西):
       python tools/feishu_schema/init_tables.py --erp-app <ERP 多维表格的 app_token> --test-app <工位多维表格的 app_token>
  3. 确认后真建:同上加 --apply;再加 --write-config 会把表号直接写进 backend/site_config.json。

需要环境变量 FEISHU_APP_ID / FEISHU_APP_SECRET(或 --env 指一个 .env)。

说明:
  - 先建表(只带普通字段),第二遍再加关联字段,因为关联要指向已经建好的表;
  - 飞书接口建不了的字段(查找引用、按钮、模板里去掉了表达式的公式)先建成文本,脚本最后列出来,要你在飞书里手动改;
  - 已经有同名表就跳过、沿用它的表号,重复跑不会建出两份。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TEMPLATE = HERE / 'erp_tables.json'
API = 'https://open.feishu.cn/open-apis'

LINK_TYPES = {18, 21}
# 配置里同一张表的另一个名字(物料档案就是子件建档)
ALIASES = {'MATERIAL_PROFILE_ID': 'SUBITEM_TABLE_ID'}
TEXT = 1
# 接口建不了、或模板里没有足够设置的字段类型:先建成文本,最后提醒人工改
MANUAL_TYPES = {19: '查找引用', 3001: '按钮'}
CREATE_PROPS = {3: ('options',), 4: ('options',), 2: ('formatter',), 5: ('date_formatter', 'auto_fill'),
                1001: ('date_formatter',), 1002: ('date_formatter',), 1005: ('auto_serial',), 11: ('multiple',),
                20: ('formula_expression', 'formatter')}


def _field_body(f):
    """模板字段 → 建字段的请求体;建不了的降级成文本,返回 (body, 人工待办或 None)。"""
    t = f['type']
    prop = f.get('property') or {}
    if t in MANUAL_TYPES or (t == 20 and not prop.get('formula_expression')):
        why = MANUAL_TYPES.get(t, '公式(模板里没有表达式)')
        return {'field_name': f['field_name'], 'type': TEXT}, why
    body = {'field_name': f['field_name'], 'type': t}
    keep = {k: prop[k] for k in CREATE_PROPS.get(t, ()) if k in prop}
    if keep.get('options') == []:
        keep.pop('options')
    if keep:
        body['property'] = keep
    return body, None


def plan(template):
    """→ 每个多维表格要建的表:[{base, config_key, name, fields:[普通字段请求体], links:[(字段名, 类型, 目标键, multiple)], manual:[...]}]"""
    out = []
    for base_key, base in template['bases'].items():
        for t in base['tables']:
            fields, links, manual = [], [], []
            ordered = sorted(t['fields'], key=lambda f: not f.get('is_primary'))   # 主字段放第一个
            for f in ordered:
                if f['type'] in LINK_TYPES:
                    target = (f.get('property') or {}).get('table')
                    if target:
                        links.append((f['field_name'], f['type'], target, (f.get('property') or {}).get('multiple', True)))
                    else:
                        fields.append({'field_name': f['field_name'], 'type': TEXT})
                        manual.append((f['field_name'], '关联的表不在模板里'))
                    continue
                body, why = _field_body(f)
                fields.append(body)
                if why:
                    manual.append((f['field_name'], why))
            if fields and fields[0]['type'] not in (TEXT, 2, 5, 20, 1005):   # 主字段只能是文本类
                fields[0] = {'field_name': fields[0]['field_name'], 'type': TEXT}
            out.append({'base': base_key, 'config_key': t['config_key'], 'name': t['name'],
                        'fields': fields, 'links': links, 'manual': manual})
    return out


class Feishu:
    def __init__(self, app_id, secret):
        import requests
        self.rq = requests
        r = requests.post(f'{API}/auth/v3/tenant_access_token/internal',
                          json={'app_id': app_id, 'app_secret': secret}, timeout=20).json()
        if r.get('code'):
            raise SystemExit(f'取 token 失败: code={r.get("code")} {r.get("msg")}')
        self.h = {'Authorization': f'Bearer {r["tenant_access_token"]}'}

    def call(self, method, path, body=None, params=None):
        for attempt in range(4):
            try:
                r = self.rq.request(method, f'{API}{path}', json=body, params=params, headers=self.h, timeout=30).json()
            except self.rq.RequestException:
                time.sleep(2 * (attempt + 1))
                continue
            if r.get('code') == 0:
                return r.get('data') or {}
            raise RuntimeError(f'{method} {path}: code={r.get("code")} {r.get("msg")}')
        raise RuntimeError(f'{method} {path}: 网络一直失败')

    def tables(self, app):
        items, page = [], None
        while True:
            d = self.call('GET', f'/bitable/v1/apps/{app}/tables', params={'page_size': 100, **({'page_token': page} if page else {})})
            items += d.get('items') or []
            if not d.get('has_more'):
                return {t['name']: t['table_id'] for t in items}
            page = d.get('page_token')

    def fields(self, app, table):
        d = self.call('GET', f'/bitable/v1/apps/{app}/tables/{table}/fields', params={'page_size': 100})
        return {f['field_name'] for f in d.get('items') or []}


def apply(steps, apps, fs, log=print):
    """真建表。apps = {base_key: app_token}。→ ({config_key: table_id}, 人工待办)"""
    ids, todo = {}, []
    existing = {b: fs.tables(a) for b, a in apps.items()}
    for s in steps:                                   # 第一遍:建表 + 普通字段
        app = apps[s['base']]
        if s['name'] in existing[s['base']]:
            ids[s['config_key']] = existing[s['base']][s['name']]
            log(f'已有「{s["name"]}」,沿用')
            continue
        d = fs.call('POST', f'/bitable/v1/apps/{app}/tables',
                    {'table': {'name': s['name'], 'default_view_name': '表格', 'fields': s['fields']}})
        ids[s['config_key']] = d['table_id']
        log(f'建好「{s["name"]}」:{len(s["fields"])} 个字段')
        todo += [(s['name'], n, why) for n, why in s['manual']]
    for s in steps:                                   # 第二遍:关联字段
        app, tid = apps[s['base']], ids.get(s['config_key'])
        have = fs.fields(app, tid) if tid else set()
        for name, ftype, target, multiple in s['links']:
            if name in have:
                continue
            if target not in ids:
                todo.append((s['name'], name, f'关联目标 {target} 没建'))
                continue
            fs.call('POST', f'/bitable/v1/apps/{app}/tables/{tid}/fields',
                    {'field_name': name, 'type': ftype, 'property': {'table_id': ids[target], 'multiple': multiple}})
        if s['links']:
            log(f'「{s["name"]}」:关联字段 {len(s["links"])} 个')
    return ids, todo


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--erp-app', required=True, help='放 ERP 业务表的多维表格 app_token')
    ap.add_argument('--test-app', required=True, help='放产线工位表(_工位、_产品参数、_软件版本)的多维表格 app_token')
    ap.add_argument('--apply', action='store_true', help='真的去建;不加只打印计划')
    ap.add_argument('--write-config', action='store_true', help='把表号写进 backend/site_config.json')
    ap.add_argument('--env', help='含 FEISHU_APP_ID/SECRET 的 .env')
    args = ap.parse_args(argv)
    steps = plan(json.loads(TEMPLATE.read_text(encoding='utf-8')))
    apps = {'ERP_APP_TOKEN': args.erp_app, 'TEST_BASE_TOKEN': args.test_app}
    if not args.apply:
        for s in steps:
            print(f'[{s["base"]}] {s["name"]} → {s["config_key"]}:普通字段 {len(s["fields"])},关联 {len(s["links"])},'
                  f'要手动改 {len(s["manual"])}')
        print('这只是计划,没有改任何东西。确认后加 --apply。')
        return 0
    if args.env:
        from dotenv import load_dotenv
        load_dotenv(args.env, override=False)
    fs = Feishu(os.environ['FEISHU_APP_ID'], os.environ['FEISHU_APP_SECRET'])
    ids, todo = apply(steps, apps, fs)
    config = {**apps, **ids, **{a: ids[t] for a, t in ALIASES.items() if t in ids}}
    print(json.dumps(config, ensure_ascii=False, indent=2))
    if todo:
        print('\n这些字段要你在飞书里手动改一下类型或设置:')
        for table, field, why in todo:
            print(f'  {table} / {field}:{why}')
    if args.write_config:
        p = ROOT / 'backend' / 'site_config.json'
        cur = json.loads(p.read_text(encoding='utf-8')) if p.exists() else json.loads(
            (ROOT / 'backend' / 'site_config.example.json').read_text(encoding='utf-8'))
        cur.update(config)
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(f'已写入 {p.relative_to(ROOT)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
