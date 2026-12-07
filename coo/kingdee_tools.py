# -*- coding: utf-8 -*-
"""金蝶云·星空（AI星空 kapi/v2）实时只读实账工具。

安全与权限铁律：
1. 100% 物理只读：硬编码白名单仅放行 `/kapi/oauth2/getToken` 与
   `/kapi/v2/<module>/<form>/(getList|batchQuery|query)`，物理隔绝任何保存/审核/反审核/删除接口。
2. 财务与客户脱敏：非财务角色（`not actor.financial`，即非 admin/procurement/finance）
   一律在服务端物理剥离单价、含税价、税率、金额及销售出库客户名称字段，模型上下文根本拿不到敏感数字。
3. 自动双料号桥接：支持直接传入 8 位金蝶正式号（如 `11010001`）或内部 `ZB-*` 编码，
   自动联查 Supabase `md_material_zb` 与 `md_material` 还原双号映射与置信度。
4. 失败闭合（Fail-Closed）：缺环境变量、网关报错或分页超上限一律抛错，绝不把查询失败伪装成“0 在途 / 0 出入库”。
"""
from datetime import datetime, timedelta, timezone
import os
import re
import threading
import time
import uuid

import requests

import store

_CN = timezone(timedelta(hours=8))
_READONLY_ENDPOINT_RE = re.compile(r'^/kapi/v2/[a-z0-9_]+/[a-z0-9_]+/(?:getList|batchQuery|query)$')
_ZB_RE = re.compile(r'^ZBR?-\d{4,8}$', re.I)
_KD8_RE = re.compile(r'^\d{8}$')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')

_PAGE_SIZE = 200
_MAX_PAGES = 25
_TOKEN_TTL_SECONDS = 5400
_CACHE_TTL_SECONDS = 120

_lock = threading.Lock()
_token_cache = {}
_data_cache = {}


class KingdeeError(RuntimeError):
    """金蝶只读查询未完成（配置缺失、鉴权失败、网关异常或分页超限）。"""
    effect_state = 'not_started'


TOOLS = [
    {
        'name': 'get_kingdee_material',
        'description': (
            '查询金蝶云·星空实时物料主数据（bd_material），并自动联查 ERP 扩展物料表（md_material）与 '
            '8位金蝶号↔ZB双料号映射表（md_material_zb）。可传 code（8位正式料号、ZB-* 编码或厂牌型号）或 '
            'keyword（名称/规格/厂家关键词）。核对正式料号启用状态、规格型号（modelnum）及双号对照时优先调用。'
        ),
        'input_schema': {
            'type': 'object',
            'properties': {
                'code': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                         'description': '8位金蝶料号（如 11010001）、ZB编码（如 ZB-000123）或厂牌料号'},
                'keyword': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                            'description': '物料名称、规格型号或厂家关键词（如 PCB、磁芯、R76）'},
                'include_disabled': {'type': 'boolean', 'description': '是否包含已禁用物料，默认 false'},
            },
            'anyOf': [{'required': ['code']}, {'required': ['keyword']}],
        },
    },
    {
        'name': 'get_kingdee_purchase_orders',
        'description': (
            '查询金蝶云·星空实时采购订单（CGDD-*，pm_purorderbill），核实真实在途采购单、供应商、订单数、'
            '已收料数（receiveqty）、已入库数（invqty）、剩余未入库数（uninvqty）、承诺交期（deliverdate）及备注中的旧 PO 号。'
            '支持传 material_code（8位金蝶号或 ZB-* 自动转换）、keyword、supplier（供应商关键词）或 po_no（CGDD-* 或旧 -PO 号）。'
            '默认 open_only=true 只看已审核且未关闭/未终止、仍有未入库或未收料余量的在途行；查历史已完结订单设 open_only=false。'
            '单价与金额仅对采购/财务/管理员返回。'
        ),
        'input_schema': {
            'type': 'object',
            'properties': {
                'material_code': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                                  'description': '8位金蝶料号或 ZB-* 内部编码（自动映射）'},
                'keyword': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                            'description': '物料名称或规格关键词'},
                'supplier': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                             'description': '供应商名称关键词，如 PCB 厂或磁芯厂的简称'},
                'po_no': {'type': 'string', 'minLength': 2, 'maxLength': 100,
                          'description': '金蝶采购单号 CGDD-* 或备注关联的旧 PO 号（如 00000544-PO）'},
                'open_only': {'type': 'boolean', 'description': '默认 true（仅未完结在途行）；false 返回含已入库完结和已关闭行'},
                'days': {'type': 'integer', 'minimum': 1, 'maximum': 730,
                         'description': '未指定 start_date 时往回查询的天数，默认 180'},
                'start_date': {'type': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$', 'description': '业务起始日期 YYYY-MM-DD'},
                'end_date': {'type': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$', 'description': '业务结束日期 YYYY-MM-DD'},
            },
        },
    },
    {
        'name': 'get_kingdee_stock_movements',
        'description': (
            '查询金蝶云·星空实时收料与出入库单据流水：采购收料单（CGSL，含 IQC 待检/合格/判退/待入库数）、'
            '采购入库单（CGRK）、其他入库单（QTRK，含期初建账与盘盈）、其他出库单（QTCK，含产线领料与盘点冲销）、'
            '直接调拨单（ZJDB）及销售出库单（XSCK）。可按 material_code（8位金蝶号或 ZB-*）、keyword、bill_no 或 warehouse 过滤。'
            '用于交叉核实金蝶实账到货、入库、领料冲销与各仓变动；实时批次结存请与 get_inventory 配合对账。'
        ),
        'input_schema': {
            'type': 'object',
            'properties': {
                'material_code': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                                  'description': '8位金蝶料号或 ZB-* 内部编码（自动映射）'},
                'keyword': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                            'description': '物料名称或规格关键词'},
                'bill_no': {'type': 'string', 'minLength': 2, 'maxLength': 100,
                            'description': '金蝶单号（CGSL-/CGRK-/QTRK-/QTCK-/ZJDB-/XSCK-）或关联源单号（CGDD-）'},
                'warehouse': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                              'description': '仓库名称关键词，如 原料仓、不良品仓、成品仓'},
                'days': {'type': 'integer', 'minimum': 1, 'maximum': 365,
                         'description': '未指定 start_date 时往回查询的天数，默认 90'},
                'start_date': {'type': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$', 'description': '业务起始日期 YYYY-MM-DD'},
                'end_date': {'type': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$', 'description': '业务结束日期 YYYY-MM-DD'},
                'bill_types': {
                    'type': 'array',
                    'minItems': 1,
                    'maxItems': 6,
                    'uniqueItems': True,
                    'items': {'type': 'string', 'enum': ['purreceive', 'purin', 'otherin', 'otherout', 'transdir', 'salout']},
                    'description': '可选限定单据种类，默认查询全部 6 类出入库/收料单据',
                },
            },
            'anyOf': [
                {'required': ['material_code']},
                {'required': ['keyword']},
                {'required': ['bill_no']},
                {'required': ['warehouse']},
            ],
        },
    },
]
NAMES = {t['name'] for t in TOOLS}


def clear_cache():
    """Clear in-memory token and query caches (used by tests and token rotation)."""
    with _lock:
        _token_cache.clear()
        _data_cache.clear()


def _zh(value):
    """Normalize Kingdee multi-language dicts or scalars into a clean stripped string."""
    if value is None:
        return ''
    if isinstance(value, dict):
        for key in ('zh_CN', 'GLang', 'zh_TW', 'en_US'):
            if value.get(key):
                return str(value[key]).strip()
        for v in value.values():
            if v:
                return str(v).strip()
        return ''
    return str(value).strip()


def _num(value):
    if value in (None, ''):
        return 0.0
    try:
        num = float(value)
        return round(num, 6)
    except (TypeError, ValueError):
        return 0.0


def _date_str(value):
    s = _zh(value)
    return s[:10] if len(s) >= 10 else s


def _today_cn():
    return datetime.now(_CN).date()


def _resolve_window(args, default_days, future_days=30):
    today = _today_cn()
    start_s = (args.get('start_date') or '').strip()
    end_s = (args.get('end_date') or '').strip()
    if start_s and not _DATE_RE.match(start_s):
        raise ValueError('start_date 格式须为 YYYY-MM-DD')
    if end_s and not _DATE_RE.match(end_s):
        raise ValueError('end_date 格式须为 YYYY-MM-DD')
    days = int(args.get('days') or default_days)
    start = start_s or (today - timedelta(days=days)).isoformat()
    end = end_s or (today + timedelta(days=future_days)).isoformat()
    if start > end:
        raise ValueError('start_date 不能晚于 end_date')
    return start, end


def _config():
    cfg = {
        'base_url': (os.getenv('KINGDEE_BASE_URL') or '').strip().rstrip('/'),
        'client_id': (os.getenv('KINGDEE_CLIENT_ID') or '').strip(),
        'client_secret': (os.getenv('KINGDEE_CLIENT_SECRET') or '').strip(),
        'identity': (os.getenv('KINGDEE_IDENTITY') or '').strip(),
        'username': (os.getenv('KINGDEE_USERNAME') or '').strip(),
        'account_id': (os.getenv('KINGDEE_ACCOUNT_ID') or '').strip(),
    }
    missing = [k for k, v in cfg.items() if not v]
    if missing:
        raise KingdeeError('金蝶只读连接未配置完整（缺少环境变量：' + ', '.join(sorted(missing)) + '）')
    if not cfg['base_url'].startswith('https://'):
        raise KingdeeError('KINGDEE_BASE_URL 必须使用 https://')
    return cfg


def _token_key(cfg):
    return (cfg['base_url'], cfg['identity'], cfg['client_id'], cfg['username'], cfg['account_id'])


def _get_token(cfg, *, force_refresh=False):
    key = _token_key(cfg)
    now = time.time()
    if not force_refresh:
        with _lock:
            cached = _token_cache.get(key)
            if cached and now - cached[0] < _TOKEN_TTL_SECONDS:
                return cached[1]
    timestamp = datetime.now(_CN).strftime('%Y-%m-%d %H:%M:%S')
    try:
        resp = requests.post(
            cfg['base_url'] + '/kapi/oauth2/getToken',
            headers={'x-acgw-identity': cfg['identity'], 'Content-Type': 'application/json'},
            json={
                'client_id': cfg['client_id'],
                'client_secret': cfg['client_secret'],
                'username': cfg['username'],
                'accountId': cfg['account_id'],
                'nonce': str(uuid.uuid4()),
                'timestamp': timestamp,
                'language': 'zh_CN',
            },
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise KingdeeError(f'金蝶 OAuth 令牌获取失败: {exc}') from exc
    token = ((payload.get('data') or {}) if isinstance(payload, dict) else {}).get('access_token')
    if not payload.get('status') or not token:
        msg = _zh(payload.get('message') or payload.get('description') or payload.get('errorCode') or '未知鉴权错误')
        raise KingdeeError(f'金蝶 OAuth 鉴权未通过: {msg}')
    with _lock:
        _token_cache[key] = (time.time(), str(token))
    return str(token)


def _post_readonly(endpoint, data_filter, *, page_size=_PAGE_SIZE, page_no=1):
    """Invoke a strictly allowlisted read-only Kingdee OpenAPI v2 query endpoint."""
    if not _READONLY_ENDPOINT_RE.match(endpoint or ''):
        raise ValueError(f'金蝶工具物理只读：严禁调用非只读查询路径 {endpoint!r}')
    cfg = _config()
    for attempt in range(2):
        token = _get_token(cfg, force_refresh=(attempt > 0))
        try:
            resp = requests.post(
                cfg['base_url'] + endpoint,
                headers={
                    'accesstoken': token,
                    'x-acgw-identity': cfg['identity'],
                    'Accept-Language': 'zh_CN',
                    'Content-Type': 'application/json',
                },
                json={'data': dict(data_filter or {}), 'pageSize': int(page_size), 'pageNo': int(page_no)},
                timeout=30,
            )
            if resp.status_code == 401 and attempt == 0:
                continue
            resp.raise_for_status()
            body = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise KingdeeError(f'金蝶接口 {endpoint} 请求失败: {exc}') from exc
        if not isinstance(body, dict):
            raise KingdeeError(f'金蝶接口 {endpoint} 返回非对象响应')
        if body.get('status') is True:
            return body.get('data') or {}
        err_msg = _zh(body.get('message') or body.get('description') or body.get('errorCode') or '未知网关错误')
        if attempt == 0 and any(tok in err_msg.lower() for tok in ('token', 'accesstoken', '令牌', '过期', '未登录')):
            continue
        raise KingdeeError(f'金蝶接口 {endpoint} 返回错误: {err_msg}')
    raise KingdeeError(f'金蝶接口 {endpoint} 令牌重试后仍失败')


def _fetch_all_pages(endpoint, data_filter):
    """Read all pages up to _MAX_PAGES; fail closed if truncated so partial data is never mistaken for complete."""
    cfg = _config()
    cache_key = ('pages', cfg['base_url'], endpoint, tuple(sorted((data_filter or {}).items())))
    now = time.time()
    with _lock:
        hit = _data_cache.get(cache_key)
        if hit and now - hit[0] < _CACHE_TTL_SECONDS:
            return hit[1]
    all_rows = []
    for page_no in range(1, _MAX_PAGES + 1):
        data = _post_readonly(endpoint, data_filter, page_size=_PAGE_SIZE, page_no=page_no)
        rows = data.get('rows') if isinstance(data, dict) else None
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            raise KingdeeError(f'金蝶接口 {endpoint} rows 字段异常')
        all_rows.extend(rows)
        if len(rows) < _PAGE_SIZE:
            with _lock:
                if len(_data_cache) > 64:
                    _data_cache.clear()
                _data_cache[cache_key] = (time.time(), all_rows)
            return all_rows
    raise KingdeeError(
        f'金蝶接口 {endpoint} 单次查询超过 {_PAGE_SIZE * _MAX_PAGES} 单安全上限，请缩短 start_date/end_date 或缩小 days 范围后再查'
    )


def _load_material_index():
    """Load and cross-index Kingdee bd_material + Supabase md_material_zb + md_material."""
    cfg = _config()
    cache_key = ('material_index', cfg['base_url'], store.URL)
    now = time.time()
    with _lock:
        hit = _data_cache.get(cache_key)
        if hit and now - hit[0] < _CACHE_TTL_SECONDS:
            return hit[1]

    kd_rows = _fetch_all_pages('/kapi/v2/basedata/bd_material/batchQuery', {})
    by_number = {}
    by_master_id = {}
    for row in kd_rows:
        num = _zh(row.get('number'))
        if not num:
            continue
        item = {
            'kingdee_code': num,
            'name': _zh(row.get('name')),
            'modelnum': _zh(row.get('modelnum')),
            'description': _zh(row.get('description')),
            'oldnumber': _zh(row.get('oldnumber')),
            'unit': _zh(row.get('baseunit_name')),
            'group_name': _zh(row.get('group_name')),
            'status': _zh(row.get('status')),
            'enabled': str(row.get('enable') if row.get('enable') is not None else '1') == '1',
            'disable_date': _date_str(row.get('disabledate')) or None,
            'master_id': _zh(row.get('masterid') or row.get('id')),
        }
        by_number[num] = item
        if item['master_id']:
            by_master_id[item['master_id']] = num
        if row.get('id'):
            by_master_id[_zh(row.get('id'))] = num

    zb_to_kd = {}
    kd_to_zb = {}
    md_by_code = {}
    if store.ok():
        try:
            zb_rows = store.select('md_material_zb', {
                'select': 'material_code,zb_code,confidence,note,confirmed_at',
                'limit': '5000',
            })
            for zr in zb_rows or []:
                mc = _zh(zr.get('material_code'))
                zb = _zh(zr.get('zb_code')).upper()
                if not mc or not zb:
                    continue
                entry = {
                    'material_code': mc,
                    'zb_code': zb,
                    'confidence': zr.get('confidence'),
                    'confirmed': bool(zr.get('confirmed_at')),
                    'note': _zh(zr.get('note')) or None,
                }
                zb_to_kd.setdefault(zb, []).append(entry)
                kd_to_zb.setdefault(mc, []).append(entry)
        except Exception:
            pass
        try:
            md_rows = store.select('md_material', {
                'select': 'code,name,description,unit,project,maker,legacy_name,disabled',
                'limit': '5000',
            })
            for mr in md_rows or []:
                mc = _zh(mr.get('code'))
                if mc:
                    md_by_code[mc] = {
                        'maker': _zh(mr.get('maker')) or None,
                        'erp_description': _zh(mr.get('description')) or None,
                        'project': _zh(mr.get('project')) or None,
                        'legacy_name': _zh(mr.get('legacy_name')) or None,
                        'erp_disabled': bool(mr.get('disabled')),
                    }
        except Exception:
            pass

    index = {
        'by_number': by_number,
        'by_master_id': by_master_id,
        'zb_to_kd': zb_to_kd,
        'kd_to_zb': kd_to_zb,
        'md_by_code': md_by_code,
    }
    with _lock:
        _data_cache[cache_key] = (time.time(), index)
    return index


def _enrich_material(num, index):
    base = dict(index['by_number'].get(num) or {'kingdee_code': num})
    base.pop('master_id', None)
    zbs = index['kd_to_zb'].get(num) or []
    base['zb_codes'] = [z['zb_code'] for z in zbs]
    base['zb_mappings'] = [
        {'zb_code': z['zb_code'], 'confidence': z['confidence'], 'confirmed': z['confirmed']}
        for z in zbs
    ]
    md = index['md_by_code'].get(num)
    if md:
        base.update({k: v for k, v in md.items() if v is not None})
    return base


def _resolve_material_targets(raw_code, index):
    """Resolve an input `code` / `material_code` (8-digit, ZB-*, or maker/oldnumber) into Kingdee codes."""
    code = (raw_code or '').strip()
    if not code:
        return {'input': '', 'kingdee_codes': set(), 'zb_mappings': [], 'unmapped_zb': False}
    upper = code.upper()
    if _ZB_RE.match(upper):
        mappings = index['zb_to_kd'].get(upper) or []
        codes = {m['material_code'] for m in mappings if m.get('material_code')}
        return {
            'input': upper,
            'kingdee_codes': codes,
            'zb_mappings': mappings,
            'unmapped_zb': not bool(codes),
        }
    if code in index['by_number']:
        return {
            'input': code,
            'kingdee_codes': {code},
            'zb_mappings': index['kd_to_zb'].get(code) or [],
            'unmapped_zb': False,
        }
    matched = set()
    needle = code.casefold()
    for num, item in index['by_number'].items():
        md = index['md_by_code'].get(num) or {}
        fields = (
            item.get('kingdee_code') or '',
            item.get('oldnumber') or '',
            item.get('modelnum') or '',
            md.get('erp_description') or '',
            md.get('legacy_name') or '',
        )
        if any(needle == f.casefold() or (len(needle) >= 4 and needle in f.casefold()) for f in fields if f):
            matched.add(num)
    return {
        'input': code,
        'kingdee_codes': matched,
        'zb_mappings': [m for c in sorted(matched) for m in (index['kd_to_zb'].get(c) or [])],
        'unmapped_zb': False,
    }


def _matches_keyword(keyword, *texts):
    if not keyword:
        return True
    terms = [t.casefold() for t in re.split(r'\s+', keyword.strip()) if t]
    blob = ' '.join(str(x or '') for x in texts).casefold()
    return all(t in blob for t in terms)


def _closed_flag(val):
    """Kingdee close/terminate status: 'B' / 'C' / '1' / True / '已关闭' / '业务关闭' means closed."""
    s = _zh(val).upper()
    if not s or s in ('A', '0', 'FALSE', 'N', '未关闭', '正常', 'UNCLOSED'):
        return False
    return s in ('B', 'C', '1', 'TRUE', 'Y', '已关闭', '业务关闭', '手工关闭', '已终止')


def _get_material(args):
    code = (args.get('code') or '').strip()
    keyword = (args.get('keyword') or '').strip()
    include_disabled = bool(args.get('include_disabled', False))
    if not code and not keyword:
        raise ValueError('请提供 code（8位金蝶料号或ZB编码）或 keyword（名称/规格/厂家关键词）')

    index = _load_material_index()
    resolved = _resolve_material_targets(code, index) if code else None
    candidates = []
    for num, item in index['by_number'].items():
        if not include_disabled and not item.get('enabled', True):
            if not (resolved and num in resolved['kingdee_codes']):
                continue
        if resolved is not None:
            if resolved['unmapped_zb']:
                continue
            if resolved['kingdee_codes'] and num not in resolved['kingdee_codes']:
                continue
            if not resolved['kingdee_codes']:
                continue
        if keyword:
            md = index['md_by_code'].get(num) or {}
            zbs = ' '.join(z['zb_code'] for z in (index['kd_to_zb'].get(num) or []))
            if not _matches_keyword(
                keyword,
                num, item.get('name'), item.get('modelnum'), item.get('description'),
                item.get('oldnumber'), item.get('group_name'),
                md.get('maker'), md.get('erp_description'), md.get('legacy_name'), zbs,
            ):
                continue
        candidates.append(_enrich_material(num, index))

    candidates.sort(key=lambda r: (not r.get('enabled', True), r.get('kingdee_code') or ''))
    return {
        'success': True,
        'source': 'kingdee_bd_material',
        'query': {'code': code or None, 'keyword': keyword or None, 'include_disabled': include_disabled},
        'unmapped_zb': bool(resolved and resolved['unmapped_zb']),
        'zb_mappings': resolved['zb_mappings'] if resolved else [],
        'total_matched': len(candidates),
        'truncated': len(candidates) > 50,
        'materials': candidates[:50],
        'note': (
            f'{resolved["input"]} 尚未在 md_material_zb 登记对应的 8 位金蝶正式料号，请先用 keyword 检索金蝶物料名称/规格核对。'
            if (resolved and resolved['unmapped_zb'])
            else '金蝶 bd_material 实时主数据（已合并 ERP md_material 厂牌描述与 md_material_zb 双料号映射）。'
        ),
    }


def _get_purchase_orders(args, financial):
    mat_arg = (args.get('material_code') or '').strip()
    keyword = (args.get('keyword') or '').strip()
    supplier_kw = (args.get('supplier') or '').strip()
    po_kw = (args.get('po_no') or '').strip()
    open_only = args.get('open_only', True) is not False
    start_date, end_date = _resolve_window(args, default_days=180, future_days=60)

    index = _load_material_index()
    resolved = _resolve_material_targets(mat_arg, index) if mat_arg else None
    if resolved and resolved['unmapped_zb']:
        return {
            'success': True,
            'source': 'kingdee_pm_purorderbill',
            'window': {'start_date': start_date, 'end_date': end_date},
            'unmapped_zb': True,
            'queried_material': resolved['input'],
            'matched_lines': 0,
            'lines': [],
            'note': f'{resolved["input"]} 尚未绑定 8 位金蝶料号，不能据此断言金蝶无在途采购单；请改传 8 位料号、supplier 或 keyword 核查。',
        }
    if mat_arg and resolved and not resolved['kingdee_codes']:
        return {
            'success': True,
            'source': 'kingdee_pm_purorderbill',
            'window': {'start_date': start_date, 'end_date': end_date},
            'matched_kingdee_material': False,
            'queried_material': mat_arg,
            'matched_lines': 0,
            'lines': [],
            'note': f'金蝶物料主档中未找到编码或型号匹配 {mat_arg!r} 的物料。',
        }

    bills = _fetch_all_pages('/kapi/v2/pm/pm_purorderbill/getList', {
        'start_biztime': start_date,
        'end_biztime': end_date,
    })
    today_s = _today_cn().isoformat()
    lines = []
    for bill in bills:
        billno = _zh(bill.get('billno'))
        billstatus = _zh(bill.get('billstatus'))
        bill_closed = _closed_flag(bill.get('closestatus'))
        supplier_name = _zh(bill.get('supplier_name'))
        supplier_no = _zh(bill.get('supplier_number'))
        comment = _zh(bill.get('comment'))
        biz_date = _date_str(bill.get('biztime'))
        if supplier_kw and not _matches_keyword(supplier_kw, supplier_name, supplier_no):
            continue
        if po_kw and not _matches_keyword(po_kw, billno, comment):
            continue
        if open_only and (billstatus != 'C' or bill_closed):
            continue

        for entry in bill.get('billentry') or []:
            m_code = _zh(entry.get('material_number'))
            if not m_code and entry.get('material_id'):
                m_code = index['by_master_id'].get(_zh(entry.get('material_id')), '')
            m_name = _zh(entry.get('material_name')) or (index['by_number'].get(m_code) or {}).get('name', '')
            modelnum = (index['by_number'].get(m_code) or {}).get('modelnum', '')
            zbs = [z['zb_code'] for z in (index['kd_to_zb'].get(m_code) or [])]

            if resolved and resolved['kingdee_codes'] and m_code not in resolved['kingdee_codes']:
                continue
            if keyword and not _matches_keyword(keyword, m_code, m_name, modelnum, ' '.join(zbs), comment):
                continue

            row_closed = bill_closed or _closed_flag(entry.get('rowclosestatus')) or _closed_flag(entry.get('rowterminatestatus'))
            qty = _num(entry.get('qty'))
            receive_qty = _num(entry.get('receiveqty'))
            inv_qty = _num(entry.get('invqty'))
            return_qty = _num(entry.get('returnqty'))
            raw_uninv = entry.get('uninvqty')
            uninv_qty = _num(raw_uninv) if raw_uninv not in (None, '') else max(0.0, round(qty - inv_qty, 6))
            raw_unrec = entry.get('unreceiveqty')
            unrec_qty = _num(raw_unrec) if raw_unrec not in (None, '') else max(0.0, round(qty - receive_qty, 6))
            is_open_row = (billstatus == 'C') and (not row_closed) and (uninv_qty > 1e-6 or unrec_qty > 1e-6)
            if open_only and not is_open_row:
                continue

            deliver_date = _date_str(entry.get('deliverdate'))
            item = {
                'billno': billno,
                'bill_status': billstatus,
                'biz_date': biz_date,
                'supplier_name': supplier_name,
                'supplier_number': supplier_no or None,
                'comment': comment or None,
                'material_code': m_code,
                'zb_codes': zbs,
                'material_name': m_name,
                'modelnum': modelnum or None,
                'unit': _zh(entry.get('unit_name')) or (index['by_number'].get(m_code) or {}).get('unit') or None,
                'ordered_qty': qty,
                'received_qty': receive_qty,
                'in_stock_qty': inv_qty,
                'returned_qty': return_qty,
                'unreceived_qty': unrec_qty,
                'uninvoiced_in_qty': uninv_qty,
                'deliver_date': deliver_date or None,
                'is_overdue': bool(is_open_row and deliver_date and deliver_date < today_s),
                'is_open': is_open_row,
                'closed': row_closed,
                'warehouse': _zh(entry.get('warehouse_name')) or None,
            }
            if financial:
                item['financial'] = {
                    'currency': _zh(bill.get('currency_name')) or 'CNY',
                    'price': _num(entry.get('price')),
                    'price_and_tax': _num(entry.get('priceandtax')),
                    'tax_rate': _num(entry.get('taxrate')),
                    'amount': _num(entry.get('amount')),
                    'amount_and_tax': _num(entry.get('amountandtax')),
                }
            lines.append(item)

    lines.sort(key=lambda r: (not r['is_open'], r['deliver_date'] or '9999-99-99', r['billno']))
    summary = {
        'matched_lines': len(lines),
        'open_lines': sum(1 for r in lines if r['is_open']),
        'overdue_open_lines': sum(1 for r in lines if r['is_overdue']),
        'total_ordered_qty': round(sum(r['ordered_qty'] for r in lines), 4),
        'total_received_qty': round(sum(r['received_qty'] for r in lines), 4),
        'total_in_stock_qty': round(sum(r['in_stock_qty'] for r in lines), 4),
        'total_uninvoiced_in_qty': round(sum(r['uninvoiced_in_qty'] for r in lines if r['is_open']), 4),
    }
    return {
        'success': True,
        'source': 'kingdee_pm_purorderbill',
        'window': {'start_date': start_date, 'end_date': end_date, 'open_only': open_only},
        'financial_fields_included': bool(financial),
        'resolved_materials': [_enrich_material(c, index) for c in sorted(resolved['kingdee_codes'])[:15]] if resolved else [],
        'summary': summary,
        'truncated': len(lines) > 150,
        'lines': lines[:150],
        'note': (
            '金蝶 CGDD 采购订单实时数据：bill_status=C 为已审核，uninvoiced_in_qty 为订单尚未入库余量；'
            'comment 常含历史旧 -PO 关联号。'
            + ('' if financial else '单价与含税金额已按当前身份权限自动脱敏隐藏。')
        ),
    }


_MOVEMENT_SPECS = (
    ('purreceive', '采购收料单(CGSL)', '/kapi/v2/im/im_purreceivebill/getList', 'dock'),
    ('purin', '采购入库单(CGRK)', '/kapi/v2/im/im_purinbill/getList', 'in'),
    ('otherin', '其他入库单(QTRK)', '/kapi/v2/im/im_otherinbill/getList', 'in'),
    ('otherout', '其他出库单(QTCK)', '/kapi/v2/im/im_otheroutbill/getList', 'out'),
    ('transdir', '直接调拨单(ZJDB)', '/kapi/v2/im/im_transdirbill/getList', 'transfer'),
    ('salout', '销售出库单(XSCK)', '/kapi/v2/im/im_saloutbill/getList', 'out'),
)


def _get_stock_movements(args, financial):
    mat_arg = (args.get('material_code') or '').strip()
    keyword = (args.get('keyword') or '').strip()
    bill_kw = (args.get('bill_no') or '').strip()
    wh_kw = (args.get('warehouse') or '').strip()
    if not (mat_arg or keyword or bill_kw or wh_kw):
        raise ValueError('请至少提供 material_code、keyword、bill_no 或 warehouse 之一')

    start_date, end_date = _resolve_window(args, default_days=90, future_days=7)
    requested_types = set(args.get('bill_types') or [s[0] for s in _MOVEMENT_SPECS])

    index = _load_material_index()
    resolved = _resolve_material_targets(mat_arg, index) if mat_arg else None
    if resolved and resolved['unmapped_zb']:
        return {
            'success': True,
            'source': 'kingdee_im_movements',
            'window': {'start_date': start_date, 'end_date': end_date},
            'unmapped_zb': True,
            'queried_material': resolved['input'],
            'matched_lines': 0,
            'lines': [],
            'note': f'{resolved["input"]} 尚未绑定 8 位金蝶料号，请改用 8 位料号或 keyword 查询金蝶收发存单据。',
        }
    if mat_arg and resolved and not resolved['kingdee_codes']:
        return {
            'success': True,
            'source': 'kingdee_im_movements',
            'window': {'start_date': start_date, 'end_date': end_date},
            'matched_kingdee_material': False,
            'queried_material': mat_arg,
            'matched_lines': 0,
            'lines': [],
            'note': f'金蝶物料主档中未找到编码或型号匹配 {mat_arg!r} 的物料。',
        }

    lines = []
    by_material = {}
    by_warehouse = {}

    for kind, label, endpoint, direction in _MOVEMENT_SPECS:
        if kind not in requested_types:
            continue
        bills = _fetch_all_pages(endpoint, {'start_biztime': start_date, 'end_biztime': end_date})
        for bill in bills:
            billstatus = _zh(bill.get('billstatus'))
            if billstatus and billstatus != 'C':
                continue
            billno = _zh(bill.get('billno'))
            biz_date = _date_str(bill.get('biztime'))
            comment = _zh(bill.get('comment'))
            partner = ''
            if kind in ('purreceive', 'purin'):
                partner = _zh(bill.get('supplier_name'))
            elif kind == 'salout' and financial:
                partner = _zh(bill.get('customer_name'))

            for entry in bill.get('billentry') or []:
                m_code = _zh(entry.get('material_number'))
                if not m_code:
                    mid = _zh(entry.get('materialmasterid') or entry.get('material_id'))
                    if mid:
                        m_code = index['by_master_id'].get(mid, '')
                m_name = (
                    _zh(entry.get('material_name') or entry.get('materialname'))
                    or (index['by_number'].get(m_code) or {}).get('name', '')
                )
                modelnum = (index['by_number'].get(m_code) or {}).get('modelnum', '')
                zbs = [z['zb_code'] for z in (index['kd_to_zb'].get(m_code) or [])]
                src_bill = _zh(entry.get('srcbillnumber') or entry.get('purorderbillnumber') or entry.get('mainbillnumber'))
                wh_in = _zh(entry.get('warehouse_name') or entry.get('warehouse_number'))
                wh_out = _zh(entry.get('outwarehouse_name') or entry.get('outwarehouse_number'))
                warehouse_display = wh_in or wh_out or None

                if resolved and resolved['kingdee_codes'] and m_code not in resolved['kingdee_codes']:
                    continue
                if keyword and not _matches_keyword(keyword, m_code, m_name, modelnum, ' '.join(zbs), comment):
                    continue
                if bill_kw and not _matches_keyword(bill_kw, billno, src_bill, comment):
                    continue
                if wh_kw and not _matches_keyword(wh_kw, wh_in, wh_out):
                    continue

                qty = _num(entry.get('qty'))
                lot = _zh(entry.get('lotnumber') or entry.get('lot_number'))
                unit = (
                    _zh(entry.get('unit_name') or entry.get('baseunit_name'))
                    or (index['by_number'].get(m_code) or {}).get('unit')
                    or None
                )
                rec = {
                    'bill_type': kind,
                    'bill_label': label,
                    'direction': direction,
                    'billno': billno,
                    'biz_date': biz_date,
                    'material_code': m_code or None,
                    'zb_codes': zbs,
                    'material_name': m_name,
                    'modelnum': modelnum or None,
                    'qty': qty,
                    'unit': unit,
                    'warehouse': warehouse_display,
                    'out_warehouse': wh_out or None,
                    'lot': lot or None,
                    'src_billno': src_bill or None,
                    'partner': partner or None,
                    'comment': _zh(entry.get('entrycomment')) or comment or None,
                }
                if kind == 'purreceive':
                    rec['iqc'] = {
                        'qualified_qty': _num(entry.get('qualifiedqty')),
                        'unqualified_qty': _num(entry.get('unqualifiedqty')),
                        'pending_iqc_qty': _num(entry.get('leftinspqty')),
                        'in_stock_qty': _num(entry.get('invqty')),
                        'pending_putaway_qty': _num(entry.get('remaininvqty')),
                    }
                lines.append(rec)

                m_key = m_code or m_name or 'UNKNOWN'
                agg = by_material.setdefault(m_key, {
                    'material_code': m_code or None,
                    'zb_codes': zbs,
                    'material_name': m_name,
                    'unit': unit,
                    'purreceive_dock_qty': 0.0,
                    'pending_iqc_qty': 0.0,
                    'unqualified_qty': 0.0,
                    'pending_putaway_qty': 0.0,
                    'purin_qty': 0.0,
                    'otherin_qty': 0.0,
                    'otherout_qty': 0.0,
                    'salout_qty': 0.0,
                    'transfer_qty': 0.0,
                    'window_net_stock_delta': 0.0,
                })
                if kind == 'purreceive':
                    agg['purreceive_dock_qty'] = round(agg['purreceive_dock_qty'] + qty, 4)
                    agg['pending_iqc_qty'] = round(agg['pending_iqc_qty'] + rec['iqc']['pending_iqc_qty'], 4)
                    agg['unqualified_qty'] = round(agg['unqualified_qty'] + rec['iqc']['unqualified_qty'], 4)
                    agg['pending_putaway_qty'] = round(agg['pending_putaway_qty'] + rec['iqc']['pending_putaway_qty'], 4)
                elif kind == 'purin':
                    agg['purin_qty'] = round(agg['purin_qty'] + qty, 4)
                    agg['window_net_stock_delta'] = round(agg['window_net_stock_delta'] + qty, 4)
                elif kind == 'otherin':
                    agg['otherin_qty'] = round(agg['otherin_qty'] + qty, 4)
                    agg['window_net_stock_delta'] = round(agg['window_net_stock_delta'] + qty, 4)
                elif kind == 'otherout':
                    agg['otherout_qty'] = round(agg['otherout_qty'] + qty, 4)
                    agg['window_net_stock_delta'] = round(agg['window_net_stock_delta'] - qty, 4)
                elif kind == 'salout':
                    agg['salout_qty'] = round(agg['salout_qty'] + qty, 4)
                    agg['window_net_stock_delta'] = round(agg['window_net_stock_delta'] - qty, 4)
                elif kind == 'transdir':
                    agg['transfer_qty'] = round(agg['transfer_qty'] + qty, 4)

                if direction in ('in', 'out') and warehouse_display:
                    w_agg = by_warehouse.setdefault(warehouse_display, {'warehouse': warehouse_display, 'in_qty': 0.0, 'out_qty': 0.0, 'net_delta': 0.0})
                    if direction == 'in':
                        w_agg['in_qty'] = round(w_agg['in_qty'] + qty, 4)
                        w_agg['net_delta'] = round(w_agg['net_delta'] + qty, 4)
                    else:
                        w_agg['out_qty'] = round(w_agg['out_qty'] + qty, 4)
                        w_agg['net_delta'] = round(w_agg['net_delta'] - qty, 4)

    lines.sort(key=lambda r: (r['biz_date'] or '', r['billno']), reverse=True)
    return {
        'success': True,
        'source': 'kingdee_im_movements',
        'window': {'start_date': start_date, 'end_date': end_date, 'bill_types': sorted(requested_types)},
        'matched_lines': len(lines),
        'material_summary': list(by_material.values())[:50],
        'warehouse_summary': list(by_warehouse.values()),
        'truncated': len(lines) > 150,
        'lines': lines[:150],
        'note': (
            '已审核（billstatus=C）金蝶收发存单据实账：CGSL 为收料/IQC 状态（尚未正式入库部分见 pending_iqc_qty 与 pending_putaway_qty），'
            'CGRK+QTRK 为正式入库，QTCK+XSCK 为正式出库/领料冲销。window_net_stock_delta 为所查日期区间内的出入库净变动（非无期初条件下的即时库存快照），'
            '核对实物结存请同时对照 get_inventory；查全年含期初建账可设 start_date="2026-01-01"。'
        ),
    }


def execute(name, args, actor=None):
    """Execute one read-only Kingdee OpenAPI tool with role-aware financial field filtering."""
    financial = bool(actor is not None and getattr(actor, 'financial', False))
    if name == 'get_kingdee_material':
        return _get_material(args or {})
    if name == 'get_kingdee_purchase_orders':
        return _get_purchase_orders(args or {}, financial=financial)
    if name == 'get_kingdee_stock_movements':
        return _get_stock_movements(args or {}, financial=financial)
    raise ValueError(f'未知的金蝶只读工具: {name}')
