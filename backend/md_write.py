# -*- coding: utf-8 -*-
"""Create, update and disable the six ERP master-data kinds.

MASTER_AUTHORITY=md stores authoritative rows only in md_*. Existing record IDs
remain stable; new IDs and customer/product/subitem numbers are allocated locally
using the existing erp_next_seq counter. No Feishu replica or outbox is required.
The legacy feishu authority keeps its original write-and-refresh behavior.
Product codes and supplier category codes use md_model's shared calculation rules.
Disabling a row preserves historical references. Changes are recorded in md_change_log.
Native mutations and their audit receipts commit together through md_apply_change;
updates compare the original database version while holding the row lock.
"""
import time
import traceback
import uuid
import re
from datetime import datetime

import requests

import feishu_mirror as fm
import md_model as mm
import md_sync

KINDS = {'customer': '客户列表', 'address': '客户收货地址', 'seller': '出货主体',
         'supplier': '供应商建档', 'product': '产品型号', 'subitem': '子件建档'}
AUTO_COL = {'客户列表': 'code', '产品型号': 'serial_no', '子件建档': 'zb_code'}           # 飞书自动编号
COMPUTED = {'产品型号': ('part_no', 'auto_part_no', 'major_version'), '供应商建档': ('category_code',)}
MD_ONLY = {'客户列表': ('remark',), '供应商建档': ('remark',)}                         # 飞书里没有这一列
OUTBOX_MAX_ATTEMPTS = 20
SQL_HINT = '请先在 Supabase 执行 backend/sql/md_write.sql'
NATIVE_SQL_HINT = '请先在 Supabase 执行 backend/sql/md_native_atomic.sql'
NATIVE_RPC = 'md_apply_change'


class MdWriteError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _f(t, label, **k):
    return dict(t=t, label=label, **k)


def _texts(*pairs):
    return {c: _f('text', label) for c, label in pairs}


# 每张表 ERP 能写的列。unique:always = 新建和修改都不许重名;update = 只在修改时查(子件名本来就有 18 组重名)
SPEC = {
    '客户列表': {'short_name': _f('text', '简称', required=True, unique='always'),
             **_texts(('full_name', '全称'), ('name_en', '英文名'), ('remark', '备注'))},
    '客户收货地址': {'customer_id': _f('id', '客户', required=True, ref='客户列表'),
               **_texts(('alias', '地址别名'), ('consignee', '收货人'), ('phone', '收货电话'),
                        ('address_en', '英文地址'), ('address_cn', '中文地址'), ('remark', '备注')),
               'is_default': _f('bool', '是否默认')},
    '出货主体': {'short_name': _f('text', '主体简称', required=True, unique='always'),
             **_texts(('name_cn', '中文公司名'), ('name_en', '英文公司名'), ('address_cn', '中文地址'),
                      ('address_en', '英文地址'), ('phone', '电话'), ('email', '邮箱'), ('tax_no', '税号'),
                      ('contact', '联系人'), ('remark', '备注'))},
    '供应商建档': {'name': _f('text', '供应商名称', required=True, unique='always'),
              'code': _f('text', '供应商代码', unique='always'),
              **_texts(('full_name', '供应商全称'), ('category', '供应商类别'), ('business_scope', '主营业务范围'),
                       ('contact', '联系人'), ('phone', '电话'), ('email', '邮箱'), ('remark', '备注')),
              'payment_method': _f('choice', '付款方式', choices=mm.PAYMENT_METHODS),
              'monthly_days': _f('int', '月结天数', min=1),
              'supply_tags': _f('list', '供应标签')},
    '产品型号': {'name': _f('text', '产品名称', required=True),
             'form': _f('choice', '产品形态', choices=tuple(mm.FORM_CODE), required=True),
             'winding': _f('choice', '绕线方式', choices=tuple(mm.WINDING_CODE), required=True),
             'status': _f('choice', '状态', choices=mm.PRODUCT_STATUS),
             **_texts(('manual_part_no', '手动料号'), ('parasitic_part_no', '寄生料号'), ('remark', '说明'),
                      ('customer_part_no', '客户料号'), ('customs_name', '报关品名'), ('name_en', '英文品名'),
                      ('hs_code', 'HS编码'), ('material', '材质'), ('approval_doc', '承认书'), ('usage', '用途')),
             'parasitic_use_count': _f('int', '寄生料号使用次数', min=0),
             'exclude_parasitic_serial': _f('num', '排除寄生流水号'),
             'customer_ids': _f('ids', '客户', ref='客户列表'),
             'net_kg': _f('num', '单件净重', min=0), 'gross_kg': _f('num', '单件毛重', min=0),
             'component_tags': _f('list', '组成物料标签'),
             'register_date': _f('date', '创建时间')},
    '子件建档': {'name': _f('text', '子件名称', required=True, unique='update'),
             **_texts(('category', '类型'), ('product_supplier', '产品供应商'), ('maker_part_no', '生产厂家料号'),
                      ('process_note', '工艺说明'), ('foundry_part_no', '代工厂流转料号'),
                      ('temp_flame_grade', '温度|阻燃等级'), ('ul_file_no', 'UL FILE NO'), ('approval_doc', '承认书')),
             'self_procured': _f('choice', '是否自采', choices=mm.SELF_PROCURED),
             'maker_ids': _f('ids', '生产厂商', ref='供应商建档'),
             'product_ids': _f('ids', '关联产品', ref='产品型号'),
             'product_tags': _f('list', '从属产品标签'),
             'parent_id': _f('id', '父记录', ref='子件建档'),
             'lead_weeks': _f('num', '备料周期(周)', min=0),
             'legacy_stock_qty': _f('num', '在库数量')},
}
_UNIQUE_LABEL = {('产品型号', 'part_no'): '产品料号'}


def authority():
    return md_sync.authority()


def _sb():
    import master_data
    return master_data._sb()


def _now():
    return datetime.now(fm._CN).isoformat()


def name_of(kind_or_name):
    n = KINDS.get(kind_or_name, kind_or_name)
    if n not in SPEC:
        raise MdWriteError(f'没有这种主数据:{kind_or_name}', 404)
    return n


# ---------------- 取值清洗 ----------------

def _clean(name, col, v):
    s = SPEC[name][col]
    t, label = s['t'], s['label']
    if t in ('text', 'choice', 'id'):
        v = None if v is None else (str(v).strip() or None)
        if t == 'choice' and v is not None and v not in s['choices']:
            raise MdWriteError(f"{label}只能是:{'、'.join(s['choices'])}")
        return v
    if t in ('int', 'num'):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        try:
            n = float(str(v).replace(',', '').strip())
        except ValueError:
            raise MdWriteError(f'{label}要填数字') from None
        if t == 'int':
            if not n.is_integer():
                raise MdWriteError(f'{label}要填整数')
            n = int(n)
        if 'min' in s and n < s['min']:
            raise MdWriteError(f"{label}不能小于 {s['min']}")
        return n
    if t == 'bool':
        return v is True or str(v).strip().lower() in ('true', '1', 'yes', '是')
    if t == 'date':
        if v in (None, ''):
            return None
        try:
            return datetime.strptime(str(v).strip()[:10], '%Y-%m-%d').date().isoformat()
        except ValueError:
            raise MdWriteError(f'{label}要填日期,如 2026-10-24') from None
    # list / ids
    if v in (None, ''):
        return []
    if not isinstance(v, (list, tuple)):
        raise MdWriteError(f'{label}要传数组')
    out = []
    for x in v:
        x = str(x).strip() if x is not None else ''
        if x and (t == 'list' or x not in out):     # 标签照原样(飞书里有带重复的);关联 id 去重
            out.append(x)
    return out


def normalize(name, values):
    """页面/调用方传来的 {列: 值} → 清洗过的值;不能写的列直接报错"""
    if not isinstance(values, dict):
        raise MdWriteError('values 要是对象')
    bad = [c for c in values if c not in SPEC[name]]
    if bad:
        system = [c for c in bad if c in COMPUTED.get(name, ()) or c == AUTO_COL.get(name)]
        if system:
            raise MdWriteError(f"{'、'.join(system)} 由系统生成(料号/编号/类别代码),不能直接改")
        raise MdWriteError(f"不能写的字段:{'、'.join(bad)}")
    return {c: _clean(name, c, v) for c, v in values.items()}


# ---------------- 计算列、校验 ----------------

_cat_cache = {'at': 0.0, 'map': None}


def _categories(sb):
    if _cat_cache['map'] is None or time.time() - _cat_cache['at'] > 300:
        _cat_cache['map'] = {r['name']: r['code'] for r in
                             (sb.table('md_supplier_category').select('name,code').execute().data or [])}
        _cat_cache['at'] = time.time()
    return _cat_cache['map']


def compute(sb, name, row):
    if name == '产品型号':
        row.update(mm.product_part_numbers(row))
    elif name == '供应商建档':
        row['category_code'] = mm.supplier_category_code(row.get('category'), _categories(sb))
    return row


def _key(v):
    return str(v).strip().casefold() if v not in (None, '') else None


def _check(sb, name, new, cur, changed):
    """新建(cur=None)或修改后的整行是否合规。changed:这次变了的列。"""
    creating = cur is None
    for col, s in SPEC[name].items():
        if s.get('required') and (creating or col in changed) and new.get(col) in (None, '', []):
            raise MdWriteError(f"{s['label']}不能为空")
    if name == '供应商建档':
        if new.get('payment_method') == '月结' and not new.get('monthly_days'):
            raise MdWriteError('月结要填天数(如 30)')
    uniques = [c for c, s in SPEC[name].items() if s.get('unique') == 'always' or (s.get('unique') == 'update' and not creating)]
    if name == '产品型号' and (not creating or new.get('manual_part_no') or new.get('parasitic_part_no')):
        uniques.append('part_no')      # 新建时自动料号要等飞书发流水号,流水号本身不重复
    for col in uniques:
        if not (creating or col in changed) or _key(new.get(col)) is None:
            continue
        rows = md_sync._all(sb, mm.TARGET[name], f'id,active,{col}')
        dup = next((r for r in rows if r.get('active') is not False and r['id'] != new.get('id')
                    and _key(r.get(col)) == _key(new.get(col))), None)
        if dup:
            label = _UNIQUE_LABEL.get((name, col)) or SPEC[name][col]['label']
            raise MdWriteError(f"已经有{label}是「{new.get(col)}」的记录了")
    for col, s in SPEC[name].items():
        if s['t'] not in ('id', 'ids') or not (creating or col in changed):
            continue
        want = new.get(col) if s['t'] == 'ids' else ([new[col]] if new.get(col) else [])
        had = (cur or {}).get(col) if s['t'] == 'ids' else ([cur[col]] if cur and cur.get(col) else [])
        added = [i for i in (want or []) if i not in (had or [])]
        if not added:
            continue
        if name == '子件建档' and col == 'parent_id' and new.get('id') in added:
            raise MdWriteError('父记录不能是自己')
        rows = sb.table(mm.TARGET[s['ref']]).select('*').in_('id', added).execute().data or []
        known = {r['id'] for r in rows}
        if authority() == 'feishu' and len(set(added) - known) <= 5:
            for i in set(added) - known:      # 刚在飞书新建、正式表还没同步到的,先刷一下
                _refresh(s['ref'], i)
            rows = sb.table(mm.TARGET[s['ref']]).select('*').in_('id', added).execute().data or []
        ok = {r['id'] for r in rows if r.get('active') is not False and not r.get('disabled')}
        missing = [i for i in added if i not in ok]
        if missing:
            raise MdWriteError(f"{s['label']}里有找不到或已停用的记录:{'、'.join(missing[:5])}")


def _diff(name, cur, new):
    cols = list(SPEC[name]) + list(COMPUTED.get(name, ()))
    return {c: [(cur or {}).get(c), new.get(c)] for c in cols
            if not mm.same_value((cur or {}).get(c), new.get(c))}


# ---------------- 飞书 ----------------

def _fs(method, path, body=None, params=None):
    """调飞书多维表接口;业务错误不重试,网络错误重试 3 次(新建带 client_token,重试不会建出两条)"""
    url = f'{fm._API}bitable/v1/apps/{fm._APP}/tables/{path}'
    last = None
    for i in range(3):
        try:
            j = requests.request(method, url, headers={'Authorization': f'Bearer {fm._token()}',
                                                       'Content-Type': 'application/json'},
                                 json=body, params=params, timeout=30).json()
        except requests.RequestException as e:
            last = e
            time.sleep(1 + i)
            continue
        except ValueError as e:
            raise MdWriteError(f'飞书返回的不是 JSON:{e}', 502) from None
        if j.get('code') == 0:
            return j.get('data') or {}
        raise MdWriteError(f"飞书写入失败:{j.get('msg')}(code={j.get('code')})", 502)
    raise MdWriteError(f'连不上飞书:{type(last).__name__}', 502)


def feishu_fields(name, row, cols, skip_empty=False):
    """正式表一行里这些列 → 飞书写入接口的 fields"""
    out = {}
    for e in mm.entries_for(name, cols):
        v = mm.fs_value(e, row)
        if skip_empty and v in (None, [], False):
            continue
        out[e[0]] = v
    return out


def _get_feishu(table_id, rid):
    import master_data
    return master_data._feishu_get_one(table_id, rid, fm._token())


def _feishu_as_md(name, rec):
    """飞书接口返回的一条记录 → 正式表的样子(拿自动编号和飞书公式算出的值)"""
    import master_data
    tid = mm.TABLE_ID[name]
    row = fm.build_row(tid, name, rec, master_data._field_types(tid, fm._token()), _now())
    return row, mm.to_md(name, row)


def _refresh(name, rid, rec=None):
    """镜像刷这一条(飞书为准时顺带刷进正式表)。失败只返回提示,不抛。"""
    import master_data
    try:
        master_data.refresh(mm.TABLE_ID[name], rid, rec=rec)
        return None
    except Exception as e:
        traceback.print_exc()
        return f'镜像/正式表稍后同步({type(e).__name__})'


# ---------------- 记录 ----------------

def _log(sb, name, rid, action, actor, via, changes, note=None, required=False):
    row = {'table_name': name, 'record_id': rid, 'action': action, 'actor': actor or None, 'via': via,
           'authority': authority(), 'changes': changes, 'note': note}
    try:
        sb.table('md_change_log').insert(row).execute()
        return True
    except Exception:
        if required:
            raise
        traceback.print_exc()
        return False


_ready = {'ok': False}


def _require_sql(sb):
    """Refuse native writes before their atomic database function is installed."""
    if _ready['ok']:
        return
    try:
        result = sb.rpc(NATIVE_RPC, {'p_operation_id': None, 'p_name': None, 'p_record': None,
                        'p_action': 'probe', 'p_expected': None, 'p_values': {}, 'p_request': {},
                        'p_actor': '', 'p_via': '', 'p_note': None}).execute().data
        if result != {'ready': True}:
            raise ValueError('主数据事务探针返回不完整')
    except Exception:
        raise MdWriteError(NATIVE_SQL_HINT, 503) from None
    _ready['ok'] = True


def _operation_id(value=None):
    try:
        return str(uuid.UUID(str(value))) if value else str(uuid.uuid4())
    except ValueError:
        raise MdWriteError('operation_id 要是 UUID') from None


def _native_request(name, rid, action, intent, actor, via, note=None):
    return {'name': name, 'record_id': rid, 'action': action, 'intent': intent,
            'actor': actor or '', 'via': via or '', 'note': note}


def _native_prior(sb, operation, requested):
    """Replay a confirmed request before allocation or mutable precondition checks."""
    try:
        rows = sb.table('md_change_log').select('request,result').eq('operation_id', operation).limit(1).execute().data or []
    except Exception as exc:
        raise MdWriteError(NATIVE_SQL_HINT, 503) from exc
    if not rows:
        return None
    if rows[0].get('request') != requested or not isinstance(rows[0].get('result'), dict):
        raise MdWriteError('同一主数据操作 ID 不能用于不同请求', 409)
    _native_invalidate(requested['name'])
    return {**rows[0]['result'], 'reused': True}


def _native_commit(sb, name, rid, action, patch, intent, actor, via, operation, expected=None, note=None):
    """Commit the business row, dependent supplier projection and audit atomically.

    The same operation ID and arguments are used for transport retries. A database
    conflict never falls back to separate table writes or to Feishu.
    """
    params = {'p_operation_id': operation, 'p_name': name, 'p_record': rid, 'p_action': action,
              'p_expected': expected, 'p_values': patch, 'p_request': intent,
              'p_actor': actor or '', 'p_via': via or '', 'p_note': note}
    for attempt in range(2):
        try:
            result = sb.rpc(NATIVE_RPC, params).execute().data
            break
        except Exception as exc:
            code = str(getattr(exc, 'code', ''))
            if code in ('PGRST202', 'PGRST205', '42703', '42883', '42P01'):
                raise MdWriteError(NATIVE_SQL_HINT, 503) from exc
            if code in ('40001', '23505', '22023'):
                raise MdWriteError(str(getattr(exc, 'message', '') or exc), 409) from exc
            if code == 'P0002':
                raise MdWriteError('主数据记录不存在或已删除', 404) from exc
            if not code and attempt == 0:
                continue
            raise MdWriteError('主数据保存失败，结果尚未确认，请按操作 ID 核对后重试：' + operation, 503) from exc
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    if (not isinstance(result, dict) or result.get('id') != rid or
            not isinstance(result.get('row'), dict) or not isinstance(result.get('changed'), dict)):
        raise MdWriteError('主数据事务返回不完整，请先核对操作 ID：' + operation, 503)
    _native_invalidate(name)
    return result


def _native_invalidate(name):
    import master_data
    master_data.invalidate_native_cache()
    master_data.forget_disabled(mm.TABLE_ID[name])


def _native_response(result):
    return {**result, 'feishu': _native_saved(), 'warning': None}


def _load(sb, name, rid, refresh_missing=True):
    rows = sb.table(mm.TARGET[name]).select('*').eq('id', rid).eq('active', True).limit(1).execute().data or []
    if not rows and refresh_missing and authority() == 'feishu':
        _refresh(name, rid)          # 刚在飞书新建、还没同步过来的
        rows = sb.table(mm.TARGET[name]).select('*').eq('id', rid).eq('active', True).limit(1).execute().data or []
    return rows[0] if rows else None


def _next_native_number(sb, name):
    """Allocate above imported numbers using the existing atomic ERP counter.

    Advancing an unseeded counter uses a compare-and-set on the value just
    allocated. A concurrent caller can advance it, but no caller can lower it.
    Deleted/inactive imported records also reserve their previous numbers.
    """
    col = AUTO_COL[name]
    rows = md_sync._all(sb, mm.TARGET[name], f'id,{col}')
    pattern = {'客户列表': r'CUS-(\d+)', '子件建档': r'ZB-(\d+)'}
    numbers = []
    for row in rows:
        value = row.get(col)
        if name == '产品型号':
            if value is not None:
                numbers.append(int(value))
        else:
            match = re.fullmatch(pattern[name], str(value or ''))
            if match:
                numbers.append(int(match.group(1)))
    floor = max(numbers, default=0)
    params = {'p_table': mm.TABLE_ID[name], 'p_field': col}
    try:
        for _ in range(16):
            allocated = sb.rpc('erp_next_seq', params).execute().data
            if isinstance(allocated, list):
                allocated = allocated[0] if allocated else None
            if isinstance(allocated, dict):
                allocated = next(iter(allocated.values()), None)
            allocated = int(allocated)
            if allocated <= 0:
                raise ValueError('发号器返回非正整数')
            if allocated > floor:
                return allocated
            (sb.table('erp_seq').update({'last_value': floor})
             .eq('table_id', params['p_table']).eq('field_name', col)
             .eq('last_value', allocated).execute())
        raise RuntimeError('发号器持续竞争，请核对后重试')
    except Exception as exc:
        raise MdWriteError('主数据发号失败，请核对现有 erp_next_seq / erp_seq；未创建记录', 503) from exc


def _native_saved():
    """Keep the legacy response fields without scheduling a Feishu replica."""
    return {'synced': False, 'pending': False, 'required': False, 'note': None}


def _native_create(sb, name, new, intent, actor, via, operation):
    """Allocate a stable ID and commit the authoritative row with its audit."""
    rid = 'recM' + uuid.UUID(operation).hex
    requested = _native_request(name, rid, 'create', intent, actor, via)
    prior = _native_prior(sb, operation, requested)
    if prior is not None:
        return _native_response(prior)
    if name in AUTO_COL:
        number = _next_native_number(sb, name)
        new[AUTO_COL[name]] = (number if name == '产品型号' else
                               f'CUS-{number:03d}' if name == '客户列表' else f'ZB-{number:06d}')
    compute(sb, name, new)
    _check(sb, name, new, None, set(new))
    result = _native_commit(sb, name, rid, 'create', new, intent, actor, via, operation)
    return _native_response(result)


# ---------------- 新建 / 修改 / 停用 ----------------

def create(kind, values, actor='', via='master-api', allow_subitem=False, *, operation_id=None):
    """新建一条。返回 {'id', 'row', 'feishu': {...}, 'warning'}。"""
    name = name_of(kind)
    if name == '子件建档' and not allow_subitem:
        raise MdWriteError('新建子件请走子件申请审批', 403)
    sb = _sb()
    md_mode = authority() == 'md'
    if md_mode:
        _require_sql(sb)
    vals = normalize(name, values)
    new = {c: vals.get(c, [] if SPEC[name][c]['t'] in ('list', 'ids') else
                       False if SPEC[name][c]['t'] == 'bool' else None) for c in SPEC[name]}
    if name == '产品型号' and not new.get('register_date'):
        new['register_date'] = datetime.now(fm._CN).date().isoformat()     # 北京时间的今天(线上服务器是 UTC)
    if name == '供应商建档' and new.get('payment_method') != '月结':
        new['monthly_days'] = None
    compute(sb, name, new)
    if md_mode:
        return _native_create(sb, name, new, vals, actor, via, _operation_id(operation_id))
    _check(sb, name, new, None, set(new))
    tid = mm.TABLE_ID[name]
    md_only = {c: new[c] for c in MD_ONLY.get(name, ()) if new.get(c) is not None}
    fields = feishu_fields(name, new, [c for c in new if c not in MD_ONLY.get(name, ())], skip_empty=True)
    data = _fs('POST', f'{tid}/records', {'fields': fields}, params={'client_token': str(uuid.uuid4())})
    rid = data['record']['record_id']
    rec = _get_feishu(tid, rid) or data['record']
    rec = {**rec, 'record_id': rid}
    _, from_fs = _feishu_as_md(name, rec)
    new['id'] = rid
    if AUTO_COL.get(name):
        new[AUTO_COL[name]] = from_fs.get(AUTO_COL[name])
    compute(sb, name, new)                       # 产品料号要等流水号
    now = _now()
    note, warning = None, None
    warning = _refresh(name, rid, rec=rec)
    patch = {'source': 'erp', 'created_by': actor or None, 'updated_by': actor or None, **md_only}
    try:
        sb.table(mm.TARGET[name]).update(patch).eq('id', rid).execute()
    except Exception:
        traceback.print_exc()
    changes = {c: [None, v] for c, v in new.items() if c != 'id' and v not in (None, [], False)}
    _log(sb, name, rid, 'create', actor, via, changes, note=note, required=md_mode)
    row = _load(sb, name, rid, refresh_missing=False) or {**new, **from_fs, 'id': rid}
    _after_write(sb, name, row, created=True)
    return {'id': rid, 'row': row, 'feishu': {'synced': True, 'pending': False, 'note': note}, 'warning': warning}


def update(kind, rid, values, actor='', via='master-api', base_updated_at=None, *, operation_id=None):
    """改一条。values 只放要改的列。返回 {'id', 'row', 'changed', 'feishu': {...}, 'warning'}。"""
    name = name_of(kind)
    sb = _sb()
    md_mode = authority() == 'md'
    if md_mode:
        _require_sql(sb)
    vals = normalize(name, values)
    if md_mode:
        operation = _operation_id(operation_id)
        intent = {'values': vals, 'base_updated_at': base_updated_at}
        prior = _native_prior(sb, operation, _native_request(name, rid, 'update', intent, actor, via))
        if prior is not None:
            return _native_response(prior)
    cur = _load(sb, name, rid)
    if cur is None:
        raise MdWriteError('找不到这条记录(或已在飞书删除)', 404)
    if base_updated_at and str(base_updated_at) != str(cur.get('updated_at')):
        raise MdWriteError('这条记录刚被别人改过,请刷新后再改', 409)
    new = {**cur, **vals}
    if name == '供应商建档' and new.get('payment_method') != '月结':
        new['monthly_days'] = None
    compute(sb, name, new)
    diff = _diff(name, cur, new)
    if not diff:
        if md_mode:
            return _native_response(_native_commit(sb, name, rid, 'update', {}, intent,
                actor, via, operation, expected=cur.get('updated_at')))
        if not md_mode:
            _after_write(sb, name, cur)
        return {'id': rid, 'row': cur, 'changed': {}, 'feishu': _native_saved() if md_mode else
                {'synced': True, 'pending': False, 'note': None},
                'warning': None}
    _check(sb, name, new, cur, set(diff))
    tid = mm.TABLE_ID[name]
    md_only = {c: new.get(c) for c in MD_ONLY.get(name, ()) if c in diff}
    now = _now()
    warning, fs = None, {'synced': True, 'pending': False, 'note': None}
    if md_mode:
        result = _native_commit(sb, name, rid, 'update', {c: new.get(c) for c in diff}, intent,
                                actor, via, operation, expected=cur.get('updated_at'))
        return _native_response(result)
    else:
        fields = feishu_fields(name, new, [c for c in diff if c not in MD_ONLY.get(name, ())])
        if fields:
            _fs('PUT', f'{tid}/records/{rid}', {'fields': fields})
            warning = _refresh(name, rid)
        try:
            sb.table(mm.TARGET[name]).update({**md_only, 'updated_by': actor or None}).eq('id', rid).execute()
        except Exception:
            traceback.print_exc()
        _log(sb, name, rid, 'update', actor, via, diff)
    row = _load(sb, name, rid, refresh_missing=False) or new
    _after_write(sb, name, row)
    return {'id': rid, 'row': row, 'changed': diff, 'feishu': fs, 'warning': warning}


def _after_write(sb, name, row, created=False):
    """供应商写完后,对账档案 supplier_profile 跟着改(对账、研发采购下单、不良品页从那里读付款方式和联系人);
    新建时带了联系人、联系人表里还没有,就播种成默认联系人。失败只打日志,不影响已经保存的主数据。"""
    if name != '供应商建档' or not row or not row.get('id'):
        return
    rid = row['id']
    try:
        label = str(row.get('name') or row.get('full_name') or '').strip()
        if label:
            sb.table('supplier_profile').upsert({
                'feishu_record_id': rid, 'name': label, 'code': row.get('code'), 'category': row.get('category'),
                'payment_method': row.get('payment_method'), 'monthly_days': row.get('monthly_days'),
                'contact': row.get('contact'), 'phone': row.get('phone'), 'email': row.get('email'),
                'synced_at': _now()}, on_conflict='feishu_record_id').execute()
        if created and row.get('contact'):
            have = sb.table('supplier_contact').select('id').eq('supplier_record_id', rid).limit(1).execute().data
            if not have:
                sb.table('supplier_contact').insert({'supplier_record_id': rid, 'name': row['contact'],
                                                     'phone': row.get('phone'), 'email': row.get('email'),
                                                     'is_default': True}).execute()
    except Exception:
        traceback.print_exc()


def preview_product(values, rid=None):
    """产品料号预览(编辑页边填边看):按正在填的值算 产品料号 / 自动料号 / 重大版本号,查料号重名。不写任何东西。
    新建时流水号还没发:按已有最大流水号 + 1 估(飞书自动编号,以保存后实际发的为准)。填错的字段放进 errors,不抛。"""
    name = '产品型号'
    sb = _sb()
    vals, errors = {}, {}
    for c, v in (values or {}).items():
        if c not in SPEC[name]:
            continue
        try:
            vals[c] = _clean(name, c, v)
        except MdWriteError as e:
            errors[c] = str(e)
    rows = md_sync._all(sb, mm.TARGET[name], 'id,active,serial_no,part_no,name')
    if rid:
        cur = _load(sb, name, rid, refresh_missing=False)
        if cur is None:
            raise MdWriteError('找不到这条记录(或已在飞书删除)', 404)
        new, estimated = {**cur, **vals}, False
    else:
        new = {c: vals.get(c) for c in SPEC[name]}
        new['register_date'] = new.get('register_date') or datetime.now(fm._CN).date().isoformat()
        serials = [r['serial_no'] for r in rows if r.get('serial_no') is not None]     # 含飞书已删的,号不会回收
        new['serial_no'], estimated = (max(serials) if serials else 0) + 1, True
    parts = mm.product_part_numbers(new)
    key = _key(parts['part_no'])
    dup = next((r for r in rows if key and r.get('active') is not False and r['id'] != rid
                and _key(r.get('part_no')) == key), None)
    # 和 _check 一样:新建只在填了手动/寄生料号时查重;修改只在料号变了时查(已经重复的老数据改别的字段不拦)
    checked = ((new.get('manual_part_no') or new.get('parasitic_part_no')) if not rid
               else not mm.same_value(parts['part_no'], cur.get('part_no')))
    return {**parts, 'serial_no': new.get('serial_no'), 'serial_estimated': estimated, 'errors': errors,
            'duplicate': {'id': dup['id'], 'name': dup.get('name'), 'part_no': dup.get('part_no'),
                          'blocks': bool(checked)} if dup else None}


def set_disabled(kind, rid, disabled, actor='', via='master-api', reason=None, *, operation_id=None):
    """停用 / 启用。只改正式表,飞书不动。"""
    name = name_of(kind)
    sb = _sb()
    md_mode = authority() == 'md'
    disabled = bool(disabled)
    if md_mode:
        _require_sql(sb)
        operation = _operation_id(operation_id)
        intent = {'disabled': disabled}
        action = 'disable' if disabled else 'enable'
        prior = _native_prior(sb, operation, _native_request(name, rid, action, intent, actor, via, reason))
        if prior is not None:
            return prior
    cur = _load(sb, name, rid)
    if cur is None:
        raise MdWriteError('找不到这条记录(或已在飞书删除)', 404)
    if 'disabled' not in cur:
        raise MdWriteError(SQL_HINT, 503)
    disabled = bool(disabled)
    if bool(cur.get('disabled')) == disabled and not md_mode:
        return {'id': rid, 'row': cur, 'changed': {}}
    if md_mode:
        return _native_commit(sb, name, rid, action, {'disabled': disabled}, intent, actor, via,
                              operation, expected=cur.get('updated_at'), note=reason)
    now = _now()
    patch = {'disabled': disabled, 'disabled_at': now if disabled else None, 'disabled_by': (actor or None) if disabled else None}
    sb.table(mm.TARGET[name]).update(patch).eq('id', rid).execute()
    changes = {'disabled': [bool(cur.get('disabled')), disabled]}
    _log(sb, name, rid, 'disable' if disabled else 'enable', actor, via, changes, note=reason)
    import master_data
    master_data.forget_disabled(mm.TABLE_ID[name])      # 开新单的下拉立刻跟上
    return {'id': rid, 'row': {**cur, **patch}, 'changed': changes}


# ---------------- 正式表 → 飞书副本(MASTER_AUTHORITY=md) ----------------

def enqueue(sb, name, rid):
    sb.table('md_outbox').upsert({'table_name': name, 'record_id': rid, 'queued_at': _now(), 'attempts': 0,
                                  'last_try_at': None, 'last_error': None, 'done_at': None},
                                 on_conflict='table_name,record_id').execute()


def _differs(name, md_row, mirror_row):
    """飞书副本和正式表不一样的字段:(要写的, 飞书自己算的)。关联只比 id,不比显示文字。"""
    exp = mm.to_md(name, mirror_row)
    write, calc = [], []
    for e in mm.RECON[name]:
        cols = e[2] if isinstance(e[2], tuple) else (e[2],)
        if all(mm.same_value(md_row.get(c), exp.get(c)) for c in cols):
            continue
        (write if e[1] in mm.WRITABLE_KINDS else calc).append(e)
    return write, calc


def _mirror_row(sb, name, rid):
    import master_data
    rows = (sb.table('feishu_mirror').select(master_data._MD_BASE_COLS).eq('table_id', mm.TABLE_ID[name])
            .eq('record_id', rid).is_('deleted_at', 'null').limit(1).execute().data or [])
    return rows[0] if rows else None


def push(sb, name, rid):
    """把飞书副本改成和正式表一样:先刷镜像拿到飞书现状,只改不一样的字段,改完再刷一次核对。"""
    if authority() == 'md':
        return _native_saved()
    import master_data
    tid = mm.TABLE_ID[name]
    now = _now()
    out = sb.table('md_outbox').select('attempts').eq('table_name', name).eq('record_id', rid).limit(1).execute().data
    attempts = ((out or [{}])[0].get('attempts') or 0) + 1
    try:
        rows = sb.table(mm.TARGET[name]).select('*').eq('id', rid).limit(1).execute().data or []
        if not rows or rows[0].get('active') is False:
            note = '正式表里没有这条或已不在用,不推'
        else:
            row = rows[0]
            rec = _get_feishu(tid, rid)
            if rec is None:
                raise MdWriteError('飞书副本不存在(被删了?)', 409)
            master_data.refresh(tid, rid, rec=rec)
            write, calc = _differs(name, row, _mirror_row(sb, name, rid))
            if write:
                _fs('PUT', f'{tid}/records/{rid}', {'fields': {e[0]: mm.fs_value(e, row) for e in write}})
                master_data.refresh(tid, rid)
                write, calc = _differs(name, row, _mirror_row(sb, name, rid))
            if write:
                raise MdWriteError(f"推送后飞书仍不一致:{'、'.join(e[0] for e in write)}", 502)
            note = f"飞书公式/编号和正式表不一样:{'、'.join(e[0] for e in calc)}" if calc else None
        sb.table('md_outbox').update({'done_at': now, 'last_try_at': now, 'attempts': attempts, 'last_error': note}) \
            .eq('table_name', name).eq('record_id', rid).execute()
        return {'synced': True, 'pending': False, 'note': note}
    except Exception as e:
        traceback.print_exc()
        msg = str(e) if isinstance(e, MdWriteError) else f'{type(e).__name__}: {e}'
        try:
            sb.table('md_outbox').update({'last_try_at': now, 'attempts': attempts, 'last_error': msg[:500]}) \
                .eq('table_name', name).eq('record_id', rid).execute()
        except Exception:
            traceback.print_exc()
        return {'synced': False, 'pending': True, 'note': msg[:200]}


def flush_outbox(sb=None, limit=50):
    """Historical replication jobs remain inspectable but are never replayed."""
    return {'skipped': '主数据不再自动写入飞书副本'}


def outbox_status(sb=None):
    sb = sb or _sb()
    rows = sb.table('md_outbox').select('*').is_('done_at', 'null').order('queued_at').limit(500).execute().data or []
    return {'pending': len(rows), 'stuck': sum(1 for r in rows if (r.get('attempts') or 0) >= OUTBOX_MAX_ATTEMPTS),
            'oldest': rows[0]['queued_at'] if rows else None,
            'last_errors': [{'table': r['table_name'], 'id': r['record_id'], 'error': r.get('last_error')}
                            for r in rows if r.get('last_error')][:5]}
