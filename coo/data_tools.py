"""通用只读查询:SOAI 自己去 ERP 接口、Supabase 表、飞书多维表格里找数据。

不再一个模块接一个专用工具。先看目录(erp_catalog / supabase_tables / feishu_tables)知道有什么,
再用对应的查询工具去读。全部只读:ERP 只发 GET,Supabase 只走 PostgREST 查询,飞书只调读记录接口。

保护:
- 密码、密钥、令牌一类字段一律抹掉,不交给模型;
- 金额与财务:路径/表名明显是财务的(对账、发票、报价、财务…)只给采购、财务、管理员(与 get_sales_invoices
  同一条线);其他人照常能查采购单等,但单价、金额字段抹掉;
- 下载、导出、触发同步等有副作用或返回文件的 GET 不让调;
- 结果有大小上限,超了明确标出截断并提示缩小范围,不悄悄当成全部数据。
"""
import coo_config  # 本公司配置(值在 coo/site_config.json)
import json
import os
import re
import time

import requests

import erp
import feishu
import identity
import store

MAX_CHARS = int(os.getenv('SOAI_DATA_TOOL_MAX_CHARS', '120000'))
_CACHE_SECONDS = 600
_cache = {}
BASES = {'erp': coo_config.get('ERP_APP_TOKEN'),
         'test': coo_config.get('TEST_BASE_TOKEN')}

_SECRET_KEY = re.compile(r'pass(word|wd)?(_hash)?$|secret|token|api_?key|credential|private_?key|service_?role|'
                         r'cookie|authorization|session_?key|access_?key|密码|密钥|令牌|口令', re.I)
_PAGING_KEYS = {'page_token', 'next_page_token', 'next_token', 'cursor', 'next_cursor'}
_AMOUNT_KEY = re.compile(r'金额|单价|总价|价格|税额|含税|未税|货款|付款|收款|price|amount|cost|payment|subtotal', re.I)
_FIN_PATH = re.compile(r'financ|recon|invoice|quote|pric|payment|statement|salary|payroll|margin|profit', re.I)
_FIN_TABLE = re.compile(r'invoice|recon|price|quote|payment|financ|salary|payroll|statement|margin|'
                        r'发票|对账|报价|价格|付款|收款|应收|应付|财务|工资|薪', re.I)
_ERP_DENY = re.compile(r'download|export|pdf|print|label|relay|upload|sync|trigger|refresh|rebuild|send|notify|'
                       r'callback|webhook|oauth|login|logout|_catalog|/admin/|/ai/files/|software|backup|restore|migrate|seed|'
                       r'reset|cancel|delete|approve|reject|^/api/supplier/|^/api/auth', re.I)
_NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')
_COLUMN = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}(->>?[A-Za-z0-9_]{1,62}){0,3}$')
_FIN_DENIED = '金额/客户/财务相关的数据只有采购、财务和管理员能看'
MATERIAL_LOOKUP_PATH = '/api/erp/materials/lookup'
_MATERIAL_TERMS = ('物料', '料号', '厂牌', '厂家', '双号', '双料号', '金蝶', '8位', '八位',
                   'material', 'manufacturer', 'part number', 'part_number')
_MATERIAL_TABLES = {'md_material', 'md_material_zb', 'md_subitem', 'subitem_profile'}
_MATERIAL_IDENTIFIER = re.compile(r'(?<![A-Za-z0-9])(?:ZBR?-\d{6}|\d{8}|[A-Za-z]{2,6}\d{4,}[A-Za-z0-9_-]*)(?![A-Za-z0-9])')
_MATERIAL_HINT = ('物料身份先用 erp_get /api/erp/materials/lookup，params.q 填准确厂家料号、8位正式新号、'
                  '内部ZB或名称；该接口合并扩展档案与双料号对照。正式表达以已登记8位新号为主，ZB只作内部关联。'
                  '候选、停用、未映射和来源须照实保留；没有金蝶来源凭证不能称已核实金蝶号。')

_TEXT = {'type': 'string', 'minLength': 1, 'maxLength': 200}
_BASE = {'type': 'string', 'minLength': 2, 'maxLength': 40,
         'description': 'erp=历史ERP飞书库；test=测试与工位历史库；当前业务主档与物料身份优先查ERP接口。也可给多维表格链接中的 app token'}
TOOLS = [
    {'name': 'erp_catalog',
     'description': ('ERP 后端全部查询接口目录(路径、路径参数、说明,由后端路由表实时生成)。要查 ERP 里的任何东西,'
                     '先用关键词(中英文都可,如 工位、deploy、库存、采购、iqc)找到接口,再用 erp_get 调用。'
                     '正式料号、新料号、金蝶、厂牌、厂家料号或双料号查询优先找 materials/lookup，再把实际编号传入q。'
                     '已登记8位正式新号主显示，ZB仅作内部关联；不能只查单表或旧飞书断言没有映射。不填关键词只列路径。'),
     'input_schema': {'type': 'object', 'properties': {'keyword': _TEXT}}},
    {'name': 'erp_get',
     'description': ('只读调用任意 ERP GET 接口并返回 JSON。path 用 erp_catalog 里的路径,<参数> 换成实际值;查询参数放 params。'
                     '物料/厂家料号/正式新号先查 /api/erp/materials/lookup，params.q填实际值；保留候选、停用及来源状态，'
                     '8位正式号主显示、ZB内部关联；未核实金蝶来源不能冒称金蝶号。'
                     '下载、导出、同步等接口不开放。结果超长会标 truncated,要按提示加条件或分页,不能当作全部数据。'),
     'input_schema': {'type': 'object', 'properties': {
         'path': {'type': 'string', 'minLength': 5, 'maxLength': 300},
         'params': {'type': 'object', 'additionalProperties': {'type': ['string', 'number', 'boolean']}}},
         'required': ['path']}},
    {'name': 'supabase_tables',
     'description': ('Supabase 数据库的表和字段目录。新业务数据(自建采购单 erp_po、委外单 ww_order、品质议题、测试记录、'
                     '技术资料、COO 任务等)都在这里。填关键词返回匹配表的字段,不填只列表名。'),
     'input_schema': {'type': 'object', 'properties': {'keyword': _TEXT}}},
    {'name': 'supabase_query',
     'description': ('只读查询一张 Supabase 表。filters 每项 {column, op, value},op 为 eq/neq/gt/gte/lt/lte/like/ilike/in/is;'
                     'like/ilike 用 * 作通配;in 的 value 给数组;is 只用 null/true/false。order 如 created_at.desc。'
                     '返回 total 总条数,limit 最多 200,用 offset 翻页。uuid 列只能拿 uuid 去比。'),
     'input_schema': {'type': 'object', 'properties': {
         'table': {'type': 'string', 'minLength': 1, 'maxLength': 63},
         'select': {'type': 'string', 'minLength': 1, 'maxLength': 500},
         'filters': {'type': 'array', 'maxItems': 10, 'items': {'type': 'object', 'properties': {
             'column': {'type': 'string', 'minLength': 1, 'maxLength': 200},
             'op': {'enum': ['eq', 'neq', 'gt', 'gte', 'lt', 'lte', 'like', 'ilike', 'in', 'is']},
             'value': {'type': ['string', 'number', 'boolean', 'array']}}, 'required': ['column', 'op', 'value']}},
         'order': {'type': 'string', 'minLength': 1, 'maxLength': 200},
         'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200},
         'offset': {'type': 'integer', 'minimum': 0}},
         'required': ['table']}},
    {'name': 'feishu_tables',
     'description': ('飞书多维表格的表目录，用于历史业务、原始文档和明确的飞书来源核对；当前ERP业务主档优先查ERP接口。'
                     '物料身份及双料号先用ERP materials/lookup，不以旧飞书缺字段推断无映射。'
                     '填关键词返回匹配表的字段名和类型,不填只列表名和 table_id。'),
     'input_schema': {'type': 'object', 'properties': {'base': _BASE, 'keyword': _TEXT}}},
    {'name': 'feishu_records',
     'description': ('只读读取一张飞书多维表格的记录。filter 用飞书公式,如 CurrentValue.[订单号]="0100188966";'
                     '可用 AND()/OR()/CONTAINS()。field_names 只取需要的列。has_more 为真时用 page_token 继续读,读完再下结论。'),
     'input_schema': {'type': 'object', 'properties': {
         'base': _BASE, 'table_id': {'type': 'string', 'minLength': 5, 'maxLength': 40},
         'filter': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
         'field_names': {'type': 'array', 'maxItems': 50, 'items': {'type': 'string', 'minLength': 1, 'maxLength': 100}},
         'page_size': {'type': 'integer', 'minimum': 1, 'maximum': 500},
         'page_token': {'type': 'string', 'minLength': 1, 'maxLength': 500}},
         'required': ['table_id']}},
    {'name': 'feishu_docs',
     'description': ('按标题搜索机器人能看到的飞书云文档、电子表格、多维表格和知识库页面(机器人加入的知识库、它的云空间、'
                     '共享给它的文件夹),返回标题、类型、位置和链接;再用 read_feishu_doc 读全文。问到规范、SOP、纪要、'
                     '报告、计划表等资料时先搜这里,不要求用户提供链接。关键词按空格分开,全部命中标题才算。'),
     'input_schema': {'type': 'object', 'properties': {'keyword': _TEXT}}},
]
NAMES = {t['name'] for t in TOOLS}


def _cached(key, load):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < _CACHE_SECONDS:
        return hit[1]
    value = load()
    _cache[key] = (time.time(), value)
    return value


def _clean(value, financial):
    """Remove credentials always and money fields for people without financial access."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if _SECRET_KEY.search(str(k)) and str(k).lower() not in _PAGING_KEYS:
                continue
            if not financial and _AMOUNT_KEY.search(str(k)):
                out[k] = '[需采购/财务/管理员权限]'
                continue
            out[k] = _clean(v, financial)
        return out
    if isinstance(value, list):
        return [_clean(v, financial) for v in value]
    return value


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _fit(value):
    """Shrink the largest list until the payload fits, and say exactly what was cut."""
    if _size(value) <= MAX_CHARS:
        return value
    holder, key = (None, None)
    if isinstance(value, list):
        holder = {'items': value}
        key = 'items'
    elif isinstance(value, dict):
        lists = [(k, v) for k, v in value.items() if isinstance(v, list)]
        if lists:
            key = max(lists, key=lambda kv: _size(kv[1]))[0]
            holder = dict(value)
    if holder is None:
        text = json.dumps(value, ensure_ascii=False, default=str)
        return {'truncated': True, 'total_chars': len(text), 'preview': text[:MAX_CHARS],
                'hint': '结果太大只给了开头,请加查询条件缩小范围'}
    full = holder[key]
    n = len(full)
    while n > 0 and _size({**holder, key: full[:n]}) > MAX_CHARS:
        n //= 2
    return {**holder, key: full[:n], 'truncated': True,
            'truncation': {'list': key, 'total_items': len(full), 'shown_items': n},
            'hint': '结果太大只给了前一部分,请加查询条件、分页或只取需要的字段后再查,不能当作全部数据'}


# ---------- ERP ----------

def _erp_routes():
    def load():
        data = erp.get('/api/erp/_catalog', timeout=60)
        if not isinstance(data, dict) or not data.get('success'):
            raise RuntimeError('ERP 接口目录读取失败')
        return data.get('routes') or []
    return _cached('erp_routes', load)


def erp_catalog(args):
    routes = [r for r in _erp_routes() if not _ERP_DENY.search(r['path'])]
    words = (args.get('keyword') or '').lower().split()
    if not words:
        return {'count': len(routes), 'paths': [r['path'] for r in routes],
                'hint': '用关键词查看接口说明和参数,再用 erp_get 调用'}
    hits = [r for r in routes if all(w in (r['path'] + ' ' + r['doc']).lower() for w in words)]
    material_query = any(term in ' '.join(words) for term in _MATERIAL_TERMS) or bool(
        _MATERIAL_IDENTIFIER.search(args.get('keyword') or ''))
    lookup = next((r for r in routes if r['path'] == MATERIAL_LOOKUP_PATH), None)
    if material_query and lookup is not None:
        hits = [lookup, *[r for r in hits if r['path'] != MATERIAL_LOOKUP_PATH]]
    result = {'count': len(hits), 'routes': hits}
    if material_query:
        result['hint'] = _MATERIAL_HINT if lookup is not None else (
            '当前ERP目录未提供统一物料身份查询，不能把单表或旧飞书未命中当作无映射，也不能把缺接口说成缺权限。')
    return _fit(result)


def erp_get(args, actor, context=None):
    path = (args.get('path') or '').strip()
    if not re.fullmatch(r'/api/[\w./:%()\-]+', path) or '..' in path or '//' in path or '<' in path:
        raise ValueError('path 要用 erp_catalog 里的路径,并把 <参数> 换成实际值;查询参数放 params')
    if _ERP_DENY.search(path):
        raise ValueError('下载、导出、同步等接口不对助手开放,只能用查询接口')
    if _FIN_PATH.search(path) and not actor.financial:
        raise PermissionError(_FIN_DENIED)
    headers = erp._h(json_body=False)
    principal = (context or {}).get('material_read_principal')
    if principal is not None:
        configured = coo_config.get('SOAI_ERP_SERVICE_EMAIL').strip().lower()
        if (principal != 'david' or path != MATERIAL_LOOKUP_PATH or actor.surface != 'system'
                or actor.email != configured or os.getenv('SOAI_DAVID_AUTONOMY') != 'on'):
            raise PermissionError('物料身份只读服务授权无效')
        headers['X-SOAI-ERP-Principal'] = 'david'
    r = requests.get(erp.BASE + path, params=args.get('params') or None, headers=headers,
                     timeout=120, stream=True)
    raw = r.raw.read(5 * 1024 * 1024 + 1, decode_content=True)
    if len(raw) > 5 * 1024 * 1024:
        raise ValueError('返回内容超过 5MB,请加查询参数缩小范围')
    if 'json' not in (r.headers.get('Content-Type') or ''):
        raise ValueError(f'该接口不返回 JSON 数据(HTTP {r.status_code}),不适合用查询读取')
    data = json.loads(raw.decode('utf-8'))
    if r.status_code >= 400:
        return {'http_status': r.status_code, 'error': _clean(data, actor.financial)}
    fitted = _fit(_clean(data, actor.financial))
    if path == MATERIAL_LOOKUP_PATH and isinstance(fitted, dict) and fitted.get('truncated'):
        page = fitted.get('items')
        offset, total = fitted.get('offset'), fitted.get('total')
        if (fitted.get('truncation', {}).get('list') != 'items' or not isinstance(page, list) or not page
                or type(offset) is not int or type(total) is not int):
            raise ValueError('物料身份结果超过工具上限，请缩小q或limit；未返回部分物料结论')
        fitted['next_offset'] = offset + len(page) if offset + len(page) < total else None
    return fitted


# ---------- Supabase ----------

def _sb_schema():
    def load():
        r = requests.get(f'{store.URL}/rest/v1/', headers=store._h({'Accept': 'application/openapi+json'}), timeout=60)
        r.raise_for_status()
        out = {}
        for table, spec in (r.json().get('definitions') or {}).items():
            out[table] = {col: (p.get('format') or p.get('type') or '') for col, p in (spec.get('properties') or {}).items()
                          if not _SECRET_KEY.search(col)}
        return out
    return _cached('sb_schema', load)


def supabase_tables(args):
    schema = _sb_schema()
    word = (args.get('keyword') or '').lower()
    if not word:
        return {'count': len(schema), 'tables': sorted(schema)}
    hits = {t: cols for t, cols in schema.items() if word in t.lower() or any(word in c.lower() for c in cols)}
    return _fit({'count': len(hits), 'tables': hits})


def _pg_value(v):
    s = str(v).lower() if isinstance(v, bool) else str(v)
    return '"' + s.replace('"', '\\"') + '"' if re.search(r'[,.:()"\s]', s) else s


def supabase_query(args, actor):
    table = args['table']
    if not _NAME.fullmatch(table):
        raise ValueError('表名不对,先用 supabase_tables 查准确表名')
    if _FIN_TABLE.search(table) and not actor.financial:
        raise PermissionError(_FIN_DENIED)
    select = (args.get('select') or '*').replace(' ', '')
    if not all(c == '*' or _COLUMN.fullmatch(c) for c in select.split(',')):
        raise ValueError('select 只接受逗号分隔的列名或 *')
    params = {'select': select, 'limit': args.get('limit') or 50, 'offset': args.get('offset') or 0}
    filters = []
    for f in args.get('filters') or []:
        col, op, val = f['column'], f['op'], f['value']
        if not _COLUMN.fullmatch(col):
            raise ValueError(f'列名不对:{col}')
        if op == 'in':
            if not isinstance(val, list) or not val:
                raise ValueError('in 的 value 要给数组')
            expr = 'in.(' + ','.join(_pg_value(v) for v in val) + ')'
        elif op == 'is':
            if str(val).lower() not in ('null', 'true', 'false'):
                raise ValueError('is 只能用 null/true/false')
            expr = 'is.' + str(val).lower()
        elif isinstance(val, list):
            raise ValueError(f'{op} 的 value 不能是数组')
        else:
            expr = f'{op}.{_pg_value(val) if op not in ("like", "ilike") else val}'
        filters.append((col, expr))
    if args.get('order'):
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(\.(asc|desc))?(\.nulls(first|last))?'
                            r'(,[A-Za-z_][A-Za-z0-9_]*(\.(asc|desc))?(\.nulls(first|last))?)*', args['order']):
            raise ValueError('order 格式如 created_at.desc')
        params['order'] = args['order']
    r = requests.get(f'{store.URL}/rest/v1/{table}', params=list(params.items()) + filters,
                     headers=store._h({'Prefer': 'count=exact'}), timeout=60)
    if r.status_code >= 300:
        return {'http_status': r.status_code, 'error': r.text[:500]}
    total = (r.headers.get('Content-Range') or '').rpartition('/')[2]
    rows = _clean(r.json(), actor.financial)
    result = {'table': table, 'total': int(total) if total.isdigit() else None,
              'offset': params['offset'], 'items': rows}
    if table in _MATERIAL_TABLES:
        result['identity_scope'] = '单表原始字段，不代表完整物料身份或无映射结论'
        result['hint'] = _MATERIAL_HINT
    return _fit(result)


# ---------- 飞书 ----------

def _base(value):
    token = BASES.get((value or 'erp').strip().lower(), (value or '').strip())
    if not re.fullmatch(r'[A-Za-z0-9]{15,40}', token):
        raise ValueError('base 用 erp、test,或多维表格链接里的 app token')
    return token


def _fs_get(path, params=None):
    r = requests.get(feishu._FS + path, params=params, headers=feishu._h(), timeout=60)
    data = r.json()
    if data.get('code') != 0:
        raise RuntimeError(f"飞书读取失败:{data.get('msg') or r.status_code}")
    return data.get('data') or {}


def _fs_tables(app):
    def load():
        out, page = [], None
        while True:
            data = _fs_get(f'/bitable/v1/apps/{app}/tables', {'page_size': 100, **({'page_token': page} if page else {})})
            out += [{'table_id': t['table_id'], 'name': t.get('name')} for t in data.get('items') or []]
            page = data.get('page_token')
            if not data.get('has_more') or not page:
                return out
    return _cached('fs_tables:' + app, load)


def feishu_tables(args):
    app = _base(args.get('base'))
    tables = _fs_tables(app)
    word = (args.get('keyword') or '').lower()
    if not word:
        return {'count': len(tables), 'tables': tables}
    hits = [t for t in tables if word in (t['name'] or '').lower()][:10]
    for t in hits:
        fields = _fs_get(f"/bitable/v1/apps/{app}/tables/{t['table_id']}/fields", {'page_size': 200}).get('items') or []
        t['fields'] = [{'name': f.get('field_name'), 'type': f.get('ui_type') or f.get('type')} for f in fields]
    return _fit({'count': len(hits), 'tables': hits})


def _flat(v):
    """Feishu cell values → plain values the model can read."""
    if isinstance(v, list):
        if all(isinstance(x, dict) and 'text' in x and set(x) <= {'text', 'type', 'link', 'mentionType', 'token'} for x in v):
            return ''.join(str(x.get('text') or '') for x in v)
        return [_flat(x) for x in v]
    if isinstance(v, dict):
        if 'link_record_ids' in v:
            return {'record_ids': v['link_record_ids']}
        if 'name' in v and ('id' in v or 'en_name' in v or 'email' in v):
            return v.get('name')
        if 'record_ids' in v:
            return {'record_ids': v['record_ids'], 'text': v.get('text') or v.get('text_arr')}
        if 'value' in v and 'type' in v:
            return _flat(v['value'])
        return {k: _flat(x) for k, x in v.items()}
    return v


def feishu_records(args, actor):
    app = _base(args.get('base'))
    tid = args['table_id']
    if not re.fullmatch(r'tbl[A-Za-z0-9]{5,30}', tid):
        raise ValueError('table_id 形如 tblXXXX,先用 feishu_tables 查')
    name = next((t['name'] for t in _fs_tables(app) if t['table_id'] == tid), None)
    if name is None:
        raise ValueError('这个库里没有这张表,先用 feishu_tables 查')
    if _FIN_TABLE.search(name or '') and not actor.financial:
        raise PermissionError(_FIN_DENIED)
    params = {'page_size': args.get('page_size') or 100}
    if args.get('filter'):
        params['filter'] = args['filter']
    if args.get('field_names'):
        params['field_names'] = json.dumps(args['field_names'], ensure_ascii=False)
    if args.get('page_token'):
        params['page_token'] = args['page_token']
    data = _fs_get(f'/bitable/v1/apps/{app}/tables/{tid}/records', params)
    items = [{'record_id': r.get('record_id'), 'fields': {k: _flat(v) for k, v in (r.get('fields') or {}).items()}}
             for r in data.get('items') or []]
    return _fit({'table': name, 'total': data.get('total'), 'has_more': bool(data.get('has_more')),
                 'page_token': data.get('page_token') if data.get('has_more') else None,
                 'items': _clean(items, actor.financial)})


# ---------- 飞书云文档(文档、电子表格、知识库) ----------
# 飞书的全文搜索只认个人身份,机器人用不了;所以列出机器人看得见的范围(加入的知识库、自己的云空间、
# SOAI_FEISHU_FOLDERS 里共享给它的文件夹)做一份标题目录,搜到后用 read_feishu_doc 读全文。

_DOC_HOST = coo_config.get('FEISHU_DOC_HOST')
_DOC_LIMIT = 5000
_CALL_LIMIT = 300


def _pages(path, params, budget):
    page = None
    while budget['calls'] < _CALL_LIMIT:
        budget['calls'] += 1
        data = _fs_get(path, {**params, **({'page_token': page} if page else {})})
        yield from data.get('items') or data.get('files') or []
        page = data.get('page_token') or data.get('next_page_token')
        if not data.get('has_more') or not page:
            return
    budget['partial'] = True


def _doc_index():
    def load():
        docs, budget = [], {'calls': 0, 'partial': False}
        for space in list(_pages('/wiki/v2/spaces', {'page_size': 50}, budget)):
            stack = [None]
            while stack and len(docs) < _DOC_LIMIT:
                parent = stack.pop()
                params = {'page_size': 50, **({'parent_node_token': parent} if parent else {})}
                for n in _pages(f"/wiki/v2/spaces/{space['space_id']}/nodes", params, budget):
                    docs.append({'title': n.get('title'), 'type': n.get('obj_type'), 'where': '知识库:' + (space.get('name') or ''),
                                 'url': f"https://{_DOC_HOST}/wiki/{n.get('node_token')}"})
                    if n.get('has_child'):
                        stack.append(n.get('node_token'))
        folders = [(t.strip(), '共享文件夹') for t in os.getenv('SOAI_FEISHU_FOLDERS', '').split(',') if t.strip()]
        try:
            root = _fs_get('/drive/explorer/v2/root_folder/meta').get('token')
            if root:
                folders.insert(0, (root, '机器人云空间'))
        except RuntimeError:
            pass
        seen = set()
        while folders and len(docs) < _DOC_LIMIT:
            token, where = folders.pop()
            if token in seen:
                continue
            seen.add(token)
            for f in _pages('/drive/v1/files', {'folder_token': token, 'page_size': 200}, budget):
                if f.get('type') == 'folder':
                    folders.append((f.get('token'), where + '/' + (f.get('name') or '')))
                else:
                    docs.append({'title': f.get('name'), 'type': f.get('type'), 'where': where, 'url': f.get('url')})
        return {'docs': docs, 'partial': budget['partial'] or len(docs) >= _DOC_LIMIT}
    return _cached('fs_docs', load)


def feishu_docs(args):
    index = _doc_index()
    words = (args.get('keyword') or '').lower().split()
    if not words:
        spaces = {}
        for d in index['docs']:
            spaces[d['where']] = spaces.get(d['where'], 0) + 1
        return {'count': len(index['docs']), 'by_location': spaces, 'partial': index['partial'],
                'hint': '用关键词按标题搜索,再用 read_feishu_doc 读全文'}
    hits = [d for d in index['docs'] if all(w in (d['title'] or '').lower() for w in words)]
    return _fit({'count': len(hits), 'docs': hits[:50], 'partial': index['partial'],
                 'hint': ('只按标题匹配;没找到可换关键词,或用 search_messages 找群里分享过的文档链接。'
                          '没共享给机器人的文档看不到。')})


def execute(name, args, actor, context=None):
    args = args or {}
    if name == 'erp_catalog':
        return erp_catalog(args)
    if name == 'erp_get':
        return erp_get(args, actor, context)
    if name == 'supabase_tables':
        return supabase_tables(args)
    if name == 'supabase_query':
        return supabase_query(args, actor)
    if name == 'feishu_tables':
        return feishu_tables(args)
    if name == 'feishu_records':
        return feishu_records(args, actor)
    if name == 'feishu_docs':
        return feishu_docs(args)
    raise ValueError('Unknown data tool: ' + name)
