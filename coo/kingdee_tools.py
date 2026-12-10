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
    {
        'name': 'get_kingdee_sales_orders',
        'description': (
            '查询金蝶云·星空实时销售订单（XSDD-*，sm_salorder），含正式 8 位成品料号与 YF* 研发样品销售订单、'
            '备注中的客户 PO 订单号、订购数量、承诺交期，并自动联查 SOAI 同步映射表（kd_sales_order_line）与产品主档（md_product）判断每行是否已同步至 SOAI 客户订单。'
            '可按 bill_no（XSDD-* 或客户 PO 号）、material_code（8位金蝶号、YF* 或 ZB-*）、customer、keyword、unsynced_only 过滤。'
            '客户名称与含税单价/金额仅对采购/财务/管理员返回。'
        ),
        'input_schema': {
            'type': 'object',
            'properties': {
                'bill_no': {'type': 'string', 'minLength': 2, 'maxLength': 100,
                            'description': '金蝶销售订单号 XSDD-* 或备注中的客户 PO 订单号（如 0300065971、0400002490）'},
                'material_code': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                                  'description': '8位金蝶料号、YF* 研发料号或 ZB-* 编码'},
                'customer': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                             'description': '客户名称关键词（仅具备财务/管理员权限时匹配客户名）'},
                'keyword': {'type': 'string', 'minLength': 1, 'maxLength': 100,
                            'description': '物料名称、规格或备注关键词'},
                'open_only': {'type': 'boolean', 'description': '默认 false（返回全部销售订单行）；true 仅看已审核且未关闭行'},
                'unsynced_only': {'type': 'boolean', 'description': '默认 false；true 仅返回尚未关联/同步进 SOAI 客户订单的行'},
                'days': {'type': 'integer', 'minimum': 1, 'maximum': 730,
                         'description': '往回查询的业务日期天数，默认 365'},
            },
        },
    },
    {
        'name': 'audit_kingdee_anomalies',
        'description': (
            '对金蝶云·星空与 SOAI ERP 进行跨系统全量只读对账与异常体检，一次扫描五大板块：'
            '① 物料主档同步缺口（金蝶 bd_material 已启用但未进 SOAI md_material 的 8 位料号、YF 研发料号、未绑 ZB 料号）；'
            '② 销售订单同步阻塞与差异（XSDD 备注漏填客户 PO 号、SOAI 产品未绑金蝶 8 位料号、客户名未匹配、两边数量不一致、YF 研发单）；'
            '③ 采购订单异常（CGDD 真实交期逾期 vs 录单默认当天伪交期、已收料未入库差额、未审核挂起）；'
            '④ 收料 IQC 与入库滞留（CGSL 超 48h 待检积压、检验合格未下推 CGRK 入库、判退未清）；'
            '⑤ 销售出库关联异常（XSCK 手工直建未关联源销售订单号导致无法自动核销）。'
        ),
        'input_schema': {
            'type': 'object',
            'properties': {
                'days': {'type': 'integer', 'minimum': 7, 'maximum': 730,
                         'description': '采购与收发存单据往回核查天数，默认 180'},
            },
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


def _extract_customer_po(comment):
    m = re.search(r'(?<!\d)(\d{8,12})(?!\d)', str(comment or ''))
    return m.group(1) if m else ''


def _norm_company_name(s):
    return re.sub(r'[\s.,，。()（）]', '', str(s or '')).lower()


def _txt_field(v):
    if isinstance(v, list):
        return ','.join(_txt_field(x) for x in v)
    if isinstance(v, dict):
        return str(v.get('text') or v.get('name') or v.get('value') or '')
    return '' if v is None else str(v)


def _load_soai_order_sync_context():
    """Load SOAI products, customers, kd_sales_order_line links, and active SOAI customer orders."""
    products, customers, links, soai_orders = [], [], [], []
    if not store.ok():
        return {'products': products, 'customers': customers, 'links': links, 'soai_orders': soai_orders}
    try:
        products = store.select('md_product', {
            'select': 'id,part_no,name,customer_part_no,kingdee_code,active,disabled',
            'limit': '2000',
        }) or []
    except Exception:
        products = []
    try:
        customers = store.select('md_customer', {
            'select': 'id,full_name,name_en,short_name,active,disabled',
            'limit': '2000',
        }) or []
    except Exception:
        customers = []
    try:
        links = store.select('kd_sales_order_line', {
            'select': 'entry_id,billno,seq,customer_po,kingdee_code,qty,soai_order_record_id,synced_at',
            'limit': '5000',
        }) or []
    except Exception:
        links = []
    try:
        order_table_id = ''
        sample_rids = [str(l.get('soai_order_record_id') or '').strip() for l in links if l.get('soai_order_record_id')]
        if sample_rids:
            probe = store.select('erp_record', {
                'select': 'table_id',
                'record_id': f'eq.{sample_rids[0]}',
                'limit': '1',
            }) or []
            if probe:
                order_table_id = str(probe[0].get('table_id') or '').strip()
        if order_table_id:
            soai_orders = store.select('erp_record', {
                'select': 'record_id,fields',
                'table_id': f'eq.{order_table_id}',
                'deleted_at': 'is.null',
                'limit': '5000',
            }) or []
    except Exception:
        soai_orders = []
    return {'products': products, 'customers': customers, 'links': links, 'soai_orders': soai_orders}


def _get_sales_orders(args, financial):
    bill_kw = (args.get('bill_no') or '').strip()
    mat_arg = (args.get('material_code') or '').strip()
    cust_kw = (args.get('customer') or '').strip()
    keyword = (args.get('keyword') or '').strip()
    open_only = bool(args.get('open_only', False))
    unsynced_only = bool(args.get('unsynced_only', False))
    days = int(args.get('days') or 365)
    min_date = (_today_cn() - timedelta(days=days)).isoformat()

    index = _load_material_index()
    resolved = _resolve_material_targets(mat_arg, index) if mat_arg else None
    sync_ctx = _load_soai_order_sync_context()
    link_by_entry = {str(l.get('entry_id') or ''): l for l in sync_ctx['links']}
    prod_by_kd = {}
    for p in sync_ctx['products']:
        kc = _zh(p.get('kingdee_code'))
        if kc and p.get('active') is not False and not p.get('disabled'):
            prod_by_kd.setdefault(kc, []).append(p)

    bills = _fetch_all_pages('/kapi/v2/sm/sm_salorder/query', {})
    lines = []
    for h in bills:
        billno = _zh(h.get('billno'))
        billstatus = _zh(h.get('billstatus'))
        biz_date = _date_str(h.get('bizdate') or h.get('biztime') or h.get('createtime'))
        if biz_date and biz_date < min_date:
            continue
        comment = _zh(h.get('comment'))
        cpo = _extract_customer_po(comment)
        cust_name = _zh(h.get('customer_name'))
        bill_closed = _closed_flag(h.get('closestatus'))
        if cust_kw:
            if not financial or not _matches_keyword(cust_kw, cust_name):
                continue
        if bill_kw and not _matches_keyword(bill_kw, billno, cpo, comment):
            continue
        if open_only and (billstatus != 'C' or bill_closed):
            continue

        for e in h.get('billentry') or []:
            entry_id = str(e.get('id') or '')
            m_code = _zh(e.get('material_masterid_number')) or _zh(e.get('material_number'))
            if not m_code and e.get('material_id'):
                m_code = index['by_master_id'].get(_zh(e.get('material_id')), '')
            mat_info = index['by_number'].get(m_code) or {}
            m_name = _zh(e.get('material_name')) or mat_info.get('name', '')
            modelnum = mat_info.get('modelnum', '')

            if mat_arg:
                exact_match = m_code.casefold() == mat_arg.casefold()
                resolved_match = bool(resolved and resolved['kingdee_codes'] and m_code in resolved['kingdee_codes'])
                if not (exact_match or resolved_match):
                    continue
            if keyword and not _matches_keyword(keyword, m_code, m_name, modelnum, comment, cpo):
                continue

            row_closed = bill_closed or _closed_flag(e.get('rowclosestatus')) or _closed_flag(e.get('rowterminatestatus'))
            if open_only and row_closed:
                continue

            link = link_by_entry.get(entry_id)
            soai_prods = prod_by_kd.get(m_code) or []
            soai_synced = bool(link and link.get('soai_order_record_id'))
            if unsynced_only and soai_synced:
                continue

            rec = {
                'billno': billno,
                'seq': e.get('seq'),
                'entry_id': entry_id or None,
                'bill_status': billstatus,
                'biz_date': biz_date or None,
                'customer_po': cpo or None,
                'comment': comment or None,
                'kingdee_code': m_code or None,
                'is_rd_sample_code': bool(m_code and not _KD8_RE.match(m_code)),
                'material_name': m_name,
                'modelnum': modelnum or None,
                'soai_part_nos': [p.get('part_no') for p in soai_prods if p.get('part_no')],
                'qty': _num(e.get('qty')),
                'deliver_date': _date_str(e.get('deliverydate') or e.get('deliverdate')) or None,
                'closed': row_closed,
                'soai_synced': soai_synced,
                'soai_order_record_id': (link or {}).get('soai_order_record_id'),
            }
            if financial:
                rec['customer_name'] = cust_name or None
                rec['financial'] = {
                    'currency': _zh(h.get('currency_name')) or 'CNY',
                    'price_and_tax': _num(e.get('priceandtax')),
                    'amount_and_tax': _num(e.get('amountandtax')) or round(_num(e.get('qty')) * _num(e.get('priceandtax')), 2),
                }
            lines.append(rec)

    lines.sort(key=lambda r: (r['biz_date'] or '', r['billno'], r['seq'] or 0), reverse=True)
    return {
        'success': True,
        'source': 'kingdee_sm_salorder',
        'financial_fields_included': bool(financial),
        'summary': {
            'matched_lines': len(lines),
            'soai_synced_lines': sum(1 for r in lines if r['soai_synced']),
            'unsynced_lines': sum(1 for r in lines if not r['soai_synced']),
            'rd_sample_lines': sum(1 for r in lines if r['is_rd_sample_code']),
            'total_qty': round(sum(r['qty'] for r in lines), 4),
        },
        'truncated': len(lines) > 150,
        'lines': lines[:150],
        'note': (
            '金蝶 XSDD 销售订单实时数据（含 8 位正式成品与 YF* 研发样品订单），并已对照 SOAI kd_sales_order_line 标注同步状态。'
            + ('' if financial else '客户名与含税单价已按当前身份权限自动脱敏隐藏。')
        ),
    }


def _audit_anomalies(args, financial):
    days = int((args or {}).get('days') or 180)
    today = _today_cn()
    today_s = today.isoformat()
    start_date = (today - timedelta(days=days)).isoformat()
    end_date = (today + timedelta(days=60)).isoformat()

    index = _load_material_index()
    kd_mats = index['by_number']
    md_mats = index['md_by_code']
    kd_to_zb = index['kd_to_zb']

    # 1. Material sync & mapping anomalies
    missing_8digit_in_md = []
    rd_yf_materials = []
    disabled_mismatch = []
    unmapped_raw_to_zb = []
    for code, m in sorted(kd_mats.items()):
        enabled = bool(m.get('enabled', True))
        if _KD8_RE.match(code):
            if code not in md_mats:
                if enabled:
                    missing_8digit_in_md.append({
                        'kingdee_code': code, 'name': m.get('name'), 'modelnum': m.get('modelnum'), 'unit': m.get('unit'),
                    })
            else:
                erp_dis = bool(md_mats[code].get('erp_disabled'))
                if (not enabled) != erp_dis:
                    disabled_mismatch.append({'kingdee_code': code, 'name': m.get('name'), 'kingdee_enabled': enabled, 'soai_disabled': erp_dis})
            if enabled and not code.startswith('50') and not kd_to_zb.get(code):
                unmapped_raw_to_zb.append({'kingdee_code': code, 'name': m.get('name'), 'modelnum': m.get('modelnum')})
        elif enabled:
            rd_yf_materials.append({'kingdee_code': code, 'name': m.get('name'), 'modelnum': m.get('modelnum'), 'unit': m.get('unit')})

    # 2. Sales order sync blockers & mismatches
    sync_ctx = _load_soai_order_sync_context()
    prod_by_id, prod_by_kd = {}, {}
    for p in sync_ctx['products']:
        if p.get('active') is False or p.get('disabled'):
            continue
        kc = _zh(p.get('kingdee_code'))
        if _KD8_RE.match(kc):
            prod_by_id[p['id']] = kc
            prod_by_kd.setdefault(kc, []).append(p)
    cust_by_norm = {}
    for c in sync_ctx['customers']:
        if c.get('active') is False or c.get('disabled'):
            continue
        for fn in ('full_name', 'name_en', 'short_name'):
            if c.get(fn):
                cust_by_norm.setdefault(_norm_company_name(c[fn]), set()).add(c['id'])
    linked_entries = {str(l.get('entry_id') or ''): l.get('soai_order_record_id') for l in sync_ctx['links']}

    soai_po_index = {}
    soai_unmapped_po = set()
    for r in sync_ctx['soai_orders']:
        f = r.get('fields') or {}
        po_k = str(_txt_field(f.get('订单号码')) or '').strip().lstrip('0')
        if not po_k:
            continue
        pids = [x for x in (f.get('产品') or []) if isinstance(x, str)]
        kc = prod_by_id.get(pids[0]) if pids else None
        if kc:
            soai_po_index.setdefault((po_k, kc), []).append(_num(_txt_field(f.get('下单数量（QTY）'))))
        else:
            soai_unmapped_po.add(po_k)

    so_bills = _fetch_all_pages('/kapi/v2/sm/sm_salorder/query', {})
    so_missing_cpo, so_product_unmapped, so_customer_unmatched, so_rd_yf, so_unreviewed = [], [], [], [], []
    kd_po_groups = {}
    for h in so_bills:
        bno = _zh(h.get('billno'))
        bst = _zh(h.get('billstatus'))
        bdt = _date_str(h.get('bizdate') or h.get('createtime'))
        cpo = _extract_customer_po(_zh(h.get('comment')))
        cust = _zh(h.get('customer_name'))
        if bst != 'C':
            if not _closed_flag(h.get('closestatus')):
                so_unreviewed.append({'billno': bno, 'bill_status': bst, 'biz_date': bdt})
            continue
        for e in h.get('billentry') or []:
            if _closed_flag(e.get('rowclosestatus')) or _closed_flag(e.get('rowterminatestatus')):
                continue
            eid = str(e.get('id') or '')
            code = _zh(e.get('material_masterid_number')) or _zh(e.get('material_number'))
            qty = _num(e.get('qty'))
            m_name = _zh(e.get('material_name')) or (kd_mats.get(code) or {}).get('name', '')
            row_brief = {
                'billno': bno, 'seq': e.get('seq'), 'biz_date': bdt,
                'kingdee_code': code, 'material_name': m_name, 'qty': qty,
                'customer_po': cpo or None,
                **({'customer_name': cust} if financial else {}),
            }
            if not cpo:
                so_missing_cpo.append(row_brief)
                continue
            if not _KD8_RE.match(code):
                so_rd_yf.append(row_brief)
                continue
            po_k = cpo.lstrip('0')
            g = kd_po_groups.setdefault((po_k, code), {'customer_po': cpo, 'kingdee_code': code, 'kingdee_qty': 0.0, 'billnos': set()})
            g['kingdee_qty'] = round(g['kingdee_qty'] + qty, 4)
            g['billnos'].add(bno)
            if soai_po_index.get((po_k, code)) or linked_entries.get(eid):
                continue
            if po_k in soai_unmapped_po:
                so_product_unmapped.append({**row_brief, 'reason': 'SOAI已有该客户订单号，但对应产品未填金蝶8位料号'})
                continue
            prods = prod_by_kd.get(code) or []
            if len(prods) != 1:
                so_product_unmapped.append({**row_brief, 'reason': 'SOAI md_product 未绑定该金蝶料号' if not prods else '绑定了多个SOAI产品'})
                continue
            cids = cust_by_norm.get(_norm_company_name(cust)) or set()
            if len(cids) != 1:
                so_customer_unmatched.append({**row_brief, 'reason': '客户名称在SOAI md_customer未唯一匹配'})

    so_qty_mismatch = []
    for (po_k, code), g in sorted(kd_po_groups.items()):
        if (po_k, code) in soai_po_index:
            s_qty = round(sum(soai_po_index[(po_k, code)]), 4)
            if abs(s_qty - g['kingdee_qty']) > 1e-6:
                so_qty_mismatch.append({
                    'customer_po': g['customer_po'], 'kingdee_code': code,
                    'kingdee_qty': g['kingdee_qty'], 'soai_qty': s_qty,
                    'billnos': sorted(g['billnos']),
                })

    # 3. Purchase orders (CGDD)
    po_bills = _fetch_all_pages('/kapi/v2/pm/pm_purorderbill/getList', {'start_biztime': start_date, 'end_biztime': end_date})
    po_real_overdue, po_default_due, po_rec_not_in, po_unreviewed = [], [], [], []
    for bill in po_bills:
        bno = _zh(bill.get('billno'))
        bst = _zh(bill.get('billstatus'))
        bdt = _date_str(bill.get('biztime'))
        sup = _zh(bill.get('supplier_name'))
        b_closed = _closed_flag(bill.get('closestatus'))
        if bst != 'C':
            if not b_closed:
                po_unreviewed.append({'billno': bno, 'bill_status': bst, 'biz_date': bdt, 'supplier_name': sup})
            continue
        if b_closed:
            continue
        for entry in bill.get('billentry') or []:
            if _closed_flag(entry.get('rowclosestatus')) or _closed_flag(entry.get('rowterminatestatus')):
                continue
            mc = _zh(entry.get('material_number')) or index['by_master_id'].get(_zh(entry.get('material_id')), '')
            mn = _zh(entry.get('material_name')) or (kd_mats.get(mc) or {}).get('name', '')
            qty = _num(entry.get('qty'))
            rec_q = _num(entry.get('receiveqty'))
            inv_q = _num(entry.get('invqty'))
            uninv = _num(entry.get('uninvqty')) if entry.get('uninvqty') not in (None, '') else max(0.0, round(qty - inv_q, 6))
            unrec = _num(entry.get('unreceiveqty')) if entry.get('unreceiveqty') not in (None, '') else max(0.0, round(qty - rec_q, 6))
            if uninv <= 1e-6 and unrec <= 1e-6:
                continue
            ddt = _date_str(entry.get('deliverdate'))
            brief = {
                'billno': bno, 'supplier_name': sup, 'material_code': mc, 'material_name': mn,
                'ordered_qty': qty, 'received_qty': rec_q, 'in_stock_qty': inv_q,
                'biz_date': bdt, 'deliver_date': ddt or None,
            }
            if rec_q - inv_q > 1e-6:
                po_rec_not_in.append({**brief, 'gap_qty': round(rec_q - inv_q, 4)})
            if ddt and ddt < today_s:
                if ddt == bdt:
                    po_default_due.append(brief)
                else:
                    po_real_overdue.append(brief)

    # 4. Receiving / IQC / Putaway (CGSL)
    cgsl_bills = _fetch_all_pages('/kapi/v2/im/im_purreceivebill/getList', {'start_biztime': start_date, 'end_biztime': end_date})
    cgsl_pending_iqc, cgsl_qual_not_in, cgsl_unqual = [], [], []
    for b in cgsl_bills:
        if _zh(b.get('billstatus')) != 'C':
            continue
        bno = _zh(b.get('billno'))
        bdt = _date_str(b.get('biztime'))
        sup = _zh(b.get('supplier_name'))
        age_days = (today - datetime.strptime(bdt, '%Y-%m-%d').date()).days if bdt and _DATE_RE.match(bdt) else 0
        for e in b.get('billentry') or []:
            mc = _zh(e.get('material_number')) or index['by_master_id'].get(_zh(e.get('material_id')), '')
            mn = _zh(e.get('material_name')) or (kd_mats.get(mc) or {}).get('name', '')
            left_i = _num(e.get('leftinspqty'))
            rem_in = _num(e.get('remaininvqty'))
            unq = _num(e.get('unqualifiedqty'))
            if left_i > 0:
                cgsl_pending_iqc.append({'billno': bno, 'biz_date': bdt, 'age_days': age_days, 'supplier_name': sup,
                                         'material_code': mc, 'material_name': mn, 'pending_iqc_qty': left_i})
            if rem_in > 0 and left_i == 0:
                cgsl_qual_not_in.append({'billno': bno, 'biz_date': bdt, 'age_days': age_days, 'supplier_name': sup,
                                         'material_code': mc, 'material_name': mn, 'pending_putaway_qty': rem_in})
            if unq > 0:
                cgsl_unqual.append({'billno': bno, 'biz_date': bdt, 'age_days': age_days, 'supplier_name': sup,
                                    'material_code': mc, 'material_name': mn, 'unqualified_qty': unq})

    # 5. Sales Outbound (XSCK) missing source order link
    xsck_bills = _fetch_all_pages('/kapi/v2/im/im_saloutbill/getList', {'start_biztime': start_date, 'end_biztime': end_date})
    xsck_unlinked = []
    for b in xsck_bills:
        if _zh(b.get('billstatus')) != 'C':
            continue
        bno = _zh(b.get('billno'))
        bdt = _date_str(b.get('biztime'))
        cust = _zh(b.get('customer_name'))
        unlinked_entries = [
            e for e in (b.get('billentry') or [])
            if not _zh(e.get('srcbillnumber') or e.get('mainbillnumber'))
        ]
        if unlinked_entries:
            total_q = round(sum(_num(e.get('qty')) for e in unlinked_entries), 4)
            codes = sorted({_zh(e.get('material_number')) for e in unlinked_entries if _zh(e.get('material_number'))})
            xsck_unlinked.append({
                'billno': bno, 'biz_date': bdt, 'material_codes': codes,
                'unlinked_lines': len(unlinked_entries), 'total_qty': total_q,
                **({'customer_name': cust} if financial else {}),
            })

    return {
        'success': True,
        'audited_at': datetime.now(_CN).strftime('%Y-%m-%d %H:%M:%S'),
        'window': {'start_date': start_date, 'end_date': end_date},
        'summary': {
            'kingdee_materials_total': len(kd_mats),
            'soai_md_materials_total': len(md_mats),
            'missing_8digit_in_soai_md_material': len(missing_8digit_in_md),
            'rd_yf_materials_in_kingdee': len(rd_yf_materials),
            'unmapped_raw_to_zb_count': len(unmapped_raw_to_zb),
            'sales_orders_missing_customer_po': len(so_missing_cpo),
            'sales_orders_product_unmapped': len(so_product_unmapped),
            'sales_orders_customer_unmatched': len(so_customer_unmatched),
            'sales_orders_qty_mismatch': len(so_qty_mismatch),
            'sales_orders_rd_yf_unsynced': len(so_rd_yf),
            'po_real_overdue_lines': len(po_real_overdue),
            'po_default_bizdate_due_lines': len(po_default_due),
            'po_received_not_inbounded_lines': len(po_rec_not_in),
            'cgsl_pending_iqc_lines': len(cgsl_pending_iqc),
            'cgsl_qualified_not_inbounded_lines': len(cgsl_qual_not_in),
            'cgsl_unqualified_lines': len(cgsl_unqual),
            'xsck_unlinked_source_order_bills': len(xsck_unlinked),
        },
        'material_sync': {
            'missing_8digit_in_md_material': missing_8digit_in_md[:40],
            'disabled_state_mismatch': disabled_mismatch[:20],
            'rd_yf_materials': rd_yf_materials[:30],
            'unmapped_raw_to_zb_sample': unmapped_raw_to_zb[:30],
        },
        'sales_order_sync': {
            'missing_customer_po': so_missing_cpo[:25],
            'product_missing_kingdee_code': so_product_unmapped[:25],
            'customer_unmatched': so_customer_unmatched[:25],
            'qty_mismatch': so_qty_mismatch[:25],
            'rd_yf_sample_orders': so_rd_yf[:25],
            'unreviewed_bills': so_unreviewed[:20],
        },
        'purchase_order_anomalies': {
            'real_overdue_lines': po_real_overdue[:25],
            'default_bizdate_due_lines': po_default_due[:25],
            'received_not_inbounded_lines': po_rec_not_in[:25],
            'unreviewed_bills': po_unreviewed[:20],
        },
        'receiving_iqc_anomalies': {
            'pending_iqc': cgsl_pending_iqc[:25],
            'qualified_not_inbounded': cgsl_qual_not_in[:25],
            'unqualified_hold': cgsl_unqual[:25],
        },
        'sales_outbound_anomalies': {
            'unlinked_source_order_bills': xsck_unlinked[:25],
        },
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
    if name == 'get_kingdee_sales_orders':
        return _get_sales_orders(args or {}, financial=financial)
    if name == 'audit_kingdee_anomalies':
        return _audit_anomalies(args or {}, financial=financial)
    raise ValueError(f'未知的金蝶只读工具: {name}')
