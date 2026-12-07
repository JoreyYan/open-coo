# -*- coding: utf-8 -*-
"""把本公司飞书多维表格的"表结构"导出成模板 erp_tables.json(只读;不读任何记录)。

模板给开源版用:别人照它在自己的飞书里建出同样的表(见 init_tables.py)。所以模板里
**不能有本公司的数据**:
  - 关联字段指向的表,换成配置键名(如 SUPPLIER_TABLE_ID),不留真实表号;
  - 单选/多选的选项、公式、说明里只要有一条命中开源扫描(人名、厂名、客户名……),
    这个字段的选项就整体清空,只留类型;
  - 写完再用开源扫描查一遍,有命中就不写文件。

用法(本仓库,需要 FEISHU_APP_ID / FEISHU_APP_SECRET,值从 .env 或环境变量来):
  python tools/feishu_schema/dump_schema.py [--env 仓库根/.env]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE / 'erp_tables.json'
API = 'https://open.feishu.cn/open-apis'
# 选项本身就是本公司/客户的业务约定,不进模板
PRIVATE_OPTION_FIELDS = {'PAYMENT TERMS', '认证号码', '收货地址', '收货联系人', '采购主体'}

# 哪个多维表格里有哪些表(键都是 backend/site_config.json 里的名字)
BASES = {
    'ERP_APP_TOKEN': ['CUSTOMER_TABLE_ID', 'ADDRESS_TABLE_ID', 'SELLER_TABLE_ID', 'SUPPLIER_TABLE_ID',
                      'PRODUCT_TABLE_ID', 'SUBITEM_TABLE_ID', 'BOM_TABLE_ID', 'COST_TABLE_ID',
                      'ORDER_TABLE_ID', 'DELIVERY_TABLE_ID', 'INVOICE_MASTER_ID', 'INVOICE_DETAIL_ID',
                      'OUTBOUND_MASTER_ID', 'OUTBOUND_DETAIL_ID', 'WAREHOUSE_TABLE_ID', 'QUOTE_TABLE_ID',
                      'PURCHASE_TABLE_ID', 'PROCUREMENT_EXEC_TABLE_ID', 'QC_TABLE_ID'],
    'TEST_BASE_TOKEN': ['DEPLOY_TABLE_ID', 'PARAM_TABLE_ID', 'RELEASE_TABLE_ID'],
}


def _token(app_id, secret):
    r = requests.post(f'{API}/auth/v3/tenant_access_token/internal',
                      json={'app_id': app_id, 'app_secret': secret}, timeout=20).json()
    if r.get('code'):
        raise SystemExit(f'取 token 失败: code={r.get("code")}')
    return r['tenant_access_token']


def _get(token, path, params=None):
    for attempt in range(4):
        try:
            r = requests.get(f'{API}{path}', params=params, timeout=30,
                             headers={'Authorization': f'Bearer {token}'}).json()
            if r.get('code') == 0:
                return r['data']
            raise RuntimeError(f'{path}: code={r.get("code")} {r.get("msg")}')
        except requests.RequestException:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f'{path}: 网络一直失败')


def _pages(token, path):
    items, page = [], None
    while True:
        d = _get(token, path, {'page_size': 100, **({'page_token': page} if page else {})})
        items += d.get('items') or []
        if not d.get('has_more'):
            return items
        page = d.get('page_token')


def _clean_field(f, id_to_key, sensitive):
    out = {'field_name': f['field_name'], 'type': f['type']}
    if f.get('ui_type'):
        out['ui_type'] = f['ui_type']
    if f.get('is_primary'):
        out['is_primary'] = True
    prop = dict(f.get('property') or {})
    if 'table_id' in prop:                                   # 关联 / 双向关联
        prop['table'] = id_to_key.get(prop.pop('table_id'))  # 指向本模板里的哪张表;不在模板里就是 None
        prop.pop('back_field_id', None)
        prop.pop('back_field_name', None)
        prop.pop('table_name', None)
    for k in ('field_id', 'back_field_id'):
        prop.pop(k, None)
    if 'options' in prop:
        names = [o.get('name', '') for o in prop['options']]
        # 选项是本公司的业务数据(认证编号、客户的付款条件……)时整体清空:扫描命中、带长串数字、或在清单里
        private = (any(sensitive(n) or re.search(r'\d{5,}', n) for n in names)
                   or f['field_name'] in PRIVATE_OPTION_FIELDS)
        prop['options'] = [] if private else [{'name': n} for n in names]
    text = json.dumps(prop, ensure_ascii=False)
    if sensitive(text):                                      # 公式、说明里带了本公司的东西:只留类型
        prop = {k: v for k, v in prop.items() if k in ('table', 'multiple', 'options') and not sensitive(json.dumps(v, ensure_ascii=False))}
        out['note'] = '原字段的部分设置含本公司信息,已去掉,请按需补'
    if prop:
        out['property'] = prop
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--env', default=str(ROOT / '.env'), help='含 FEISHU_APP_ID/SECRET 的 .env(不会打印其中的值)')
    args = ap.parse_args(argv)
    if Path(args.env).exists():
        from dotenv import load_dotenv
        load_dotenv(args.env, override=False)
    sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'tools' / 'opensource')]
    import site_config
    import scan
    rules = scan.compile_rules()
    sensitive = lambda s: any(r.search(s or '') for r in rules.values())

    token = _token(os.environ['FEISHU_APP_ID'], os.environ['FEISHU_APP_SECRET'])
    id_to_key = {site_config.get(k): k for keys in BASES.values() for k in keys if site_config.get(k)}
    template = {'_说明': '飞书多维表格的表结构模板(只有字段,没有记录)。用 tools/feishu_schema/init_tables.py 在你的飞书里建表,'
                        '再把打印出来的表号填进 backend/site_config.json。由 dump_schema.py 从本公司的表导出并清理过。',
                'bases': {}}
    for base_key, keys in BASES.items():
        app = site_config.get(base_key)
        names = {t['table_id']: t['name'] for t in _pages(token, f'/bitable/v1/apps/{app}/tables')}
        tables = []
        for k in keys:
            tid = site_config.get(k)
            if not tid or tid not in names:
                print(f'跳过 {k}:配置里没有或多维表格里找不到', file=sys.stderr)
                continue
            fields = [_clean_field(f, id_to_key, sensitive) for f in _pages(token, f'/bitable/v1/apps/{app}/tables/{tid}/fields')]
            name = names[tid] if not sensitive(names[tid]) else k
            tables.append({'config_key': k, 'name': name, 'fields': fields})
            print(f'{k}: {len(fields)} 个字段', file=sys.stderr)
        template['bases'][base_key] = {'tables': tables}
    text = json.dumps(template, ensure_ascii=False, indent=2) + '\n'
    hits = [n for n, line in enumerate(text.splitlines(), 1) if sensitive(line)]
    if hits:
        raise SystemExit(f'模板里还有本公司信息(第 {hits[:10]} 行),没写文件')
    OUT.write_text(text, encoding='utf-8')
    print(f'写入 {OUT.relative_to(ROOT)}', file=sys.stderr)


if __name__ == '__main__':
    main()
