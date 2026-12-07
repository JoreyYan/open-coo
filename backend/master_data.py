# -*- coding: utf-8 -*-
"""主数据读取层(切换到 Supabase 第 1 步 · 1-1)

客户 / 收货地址 / 出货主体 / 供应商 / 产品型号 / 子件 这 6 张表,读的地方改调这里:
拿到的记录和飞书接口返回的一模一样({'id', 'record_id', 'fields'}),后面的解析代码不用改。
(实测 6 张表"整表读"和"按 id 读单条"返回的 fields 形态完全一致,镜像存的就是这个形态。)

数据从哪来由环境变量 MASTER_READ 决定,默认 feishu —— 合并后行为不变:
  feishu    照旧读飞书(调用方自己原来的读取函数)
  shadow    照旧返回飞书数据,同时和镜像逐条比对指纹;差异记日志,看 /api/erp/master-data/status
  supabase  读镜像 feishu_mirror。以下情况回落读飞书:
              - 这张表镜像超过 MASTER_MAX_STALE_MIN(默认 30)分钟没同步成功(同时催一次同步)
              - 读镜像出错 / 镜像里这张表是空的
              - 按 id 读不到(读到后顺手补进镜像)

读镜像时具体读哪份由 MASTER_SOURCE 决定(默认 mirror):
  mirror    feishu_mirror 里的飞书原样字段
  md        md_* 正式表,经 md_model.to_feishu 还原成飞书接口的样子(意思没变的字段直接用镜像原值,
            所以飞书仍为准期间结果和 mirror 逐字节一致;重新生成了几个字段记在 stats 的 md_rebuilt_*)
MASTER_AUTHORITY(默认 feishu):feishu 时 md_* 每轮镜像同步后由 md_sync 刷新,读 md 也要求镜像新鲜;
  md 时六张正式表独立为准,强制从 md_* 读取,空表或缺少记录也不回落飞书。
  native_records 提供不依赖镜像的关联字段投影,供本地业务适配层使用。

list_records 只给"整表读"用;带视图、筛选条件的读法不要接到这里(比对会误报)。
ERP 写主数据一律走 md_write.py(它写完会调 refresh(),立刻把那一条刷进镜像;飞书为准期间也顺带刷进 md_*),
不用等 10 分钟一轮。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import functools
import inspect
import threading
import time
import traceback
from collections import Counter
from datetime import datetime, timezone

import requests
from flask import Blueprint, jsonify

import feishu_mirror as fm
import md_model as mm

TABLES = dict(fm.MASTER_TABLES)          # {table_id: 表名}
_ID = {v: k for k, v in TABLES.items()}
CUSTOMER = _ID['客户列表']
ADDRESS = _ID['客户收货地址']
SELLER = _ID['出货主体']
SUPPLIER = _ID['供应商建档']
PRODUCT = _ID['产品型号']
SUBITEM = _ID['子件建档']

MODES = ('feishu', 'shadow', 'supabase')
MAX_STALE_MIN = float(os.getenv('MASTER_MAX_STALE_MIN') or 30)
_RUNS_TTL = 60          # 运行记录(判断新鲜度)缓存秒数
_FTYPES_TTL = 600       # 字段类型缓存秒数(刷单条时要用)

master_bp = Blueprint('master_data', __name__)

_stats = {name: Counter() for name in TABLES.values()}
_last_diff = {}
_last_rebuilt = {}
_cache = {'runs': None, 'runs_at': 0.0, 'ftypes': {}, 'ctx': None, 'ctx_at': 0.0}
_CTX_TTL = 60           # 关联显示名缓存秒数
_client = {'sb': None}


def mode():
    if authority() == 'md':
        return 'supabase'
    m = (os.getenv('MASTER_READ') or 'feishu').strip().lower()
    return m if m in MODES else 'feishu'


def source():
    if authority() == 'md':
        return 'md'
    return 'md' if (os.getenv('MASTER_SOURCE') or 'mirror').strip().lower() == 'md' else 'mirror'


def authority():
    return 'md' if (os.getenv('MASTER_AUTHORITY') or 'feishu').strip().lower() == 'md' else 'feishu'


def native_records(table_id, record_id=None):
    """Read authoritative md_* records in the existing ERP record format.

    This reader never consults Feishu or its mirror, including empty tables and
    missing IDs. Existing IDs remain unchanged so historical links still resolve.
    Disabled rows remain readable for historical documents; inactive rows do not.
    """
    name = TABLES.get(table_id)
    if name is None:
        raise ValueError(f'不是主数据表: {table_id}')
    query = _sb().table(mm.TARGET[name]).select('*').eq('active', True)
    if record_id:
        rows = mm.select_rows(query.eq('id', record_id).limit(1))
    else:
        rows, offset = [], 0
        while True:
            page = mm.select_rows(_sb().table(mm.TARGET[name]).select('*').eq('active', True)
                                  .order('id').range(offset, offset + 999))
            rows.extend(page)
            if len(page) < 1000:
                break
            offset += 1000
    context = mm.load_context(_sb()) if rows else {}
    return [{'id': row['id'], 'record_id': row['id'],
             'fields': mm.to_feishu(name, row, None, context)[0]}
            for row in rows]


def invalidate_native_cache():
    """Discard display-name caches after a native master-data change."""
    _cache['ctx'], _cache['ctx_at'] = None, 0.0


def _sb():
    if _client['sb'] is None:
        _client['sb'] = fm._sb()
    return _client['sb']


def _item(row):
    rid = row['record_id']
    return {'id': rid, 'record_id': rid, 'fields': row.get('fields') or {}}


# ---------------- 新鲜度 ----------------

def _runs(force=False):
    now = time.time()
    if force or _cache['runs'] is None or now - _cache['runs_at'] > _RUNS_TTL:
        _cache['runs'] = (_sb().table('feishu_mirror_run').select('started_at,finished_at,summary')
                          .order('started_at', desc=True).limit(40).execute().data or [])
        _cache['runs_at'] = now
    return _cache['runs']


def fresh_age_min(table_id, runs=None):
    """这张表镜像距上次成功同步多少分钟;从没成功过返回 None"""
    at = fm.table_fresh_at(None, TABLES[table_id], runs=runs if runs is not None else _runs())
    return None if at is None else (datetime.now(timezone.utc) - at).total_seconds() / 60


def order_ready(table_id, runs=None):
    """这张表最近一次成功同步有没有写飞书顺序(记了位置的运行,计数里有 moved)"""
    name = TABLES[table_id]
    for r in (runs if runs is not None else _runs()):
        st = (r.get('summary') or {}).get(name)
        if r.get('finished_at') and isinstance(st, dict) and not st.get('error'):
            return 'moved' in st
    return False


def _is_fresh(table_id):
    if source() == 'md' and authority() == 'md':
        return True       # 正式表为准:md_* 本身就是最新的,不看镜像新鲜度
    age = fresh_age_min(table_id)
    return age is not None and age <= MAX_STALE_MIN


# ---------------- 读 ----------------

def _mirror_rows(table_id, cols='record_id,fields', ordered=False):
    """在用的镜像行,按飞书列表里的位置排(feishu_pos;刚刷进来还没位置的排最后),再按 id"""
    out, off = [], 0
    while True:
        q = _sb().table('feishu_mirror').select(cols).eq('table_id', table_id).is_('deleted_at', 'null')
        q = q.order('feishu_pos').order('record_id') if ordered else q.order('record_id')
        page = q.range(off, off + 999).execute().data or []
        out += page
        if len(page) < 1000:
            return out
        off += 1000


_MD_BASE_COLS = 'record_id,fields,fields_text,links,created_time,last_modified_time,created_by,last_modified_by'


def _ctx():
    now = time.time()
    if _cache['ctx'] is None or now - _cache['ctx_at'] > _CTX_TTL:
        _cache['ctx'] = mm.load_context(_sb())
        _cache['ctx_at'] = now
    return _cache['ctx']


def _md_items(table_id, record_id=None):
    """Project md_* rows; only legacy authority preserves mirror byte formatting."""
    if authority() == 'md':
        return native_records(table_id, record_id)
    name = TABLES[table_id]
    st = _stats[name]
    if record_id:
        base_rows = (_sb().table('feishu_mirror').select(_MD_BASE_COLS).eq('table_id', table_id)
                     .eq('record_id', record_id).is_('deleted_at', 'null').limit(1).execute().data or [])
        md_rows = (_sb().table(mm.TARGET[name]).select('*').eq('id', record_id).eq('active', True)
                   .limit(1).execute().data or [])
    else:
        base_rows = _mirror_rows(table_id, _MD_BASE_COLS, ordered=True)
        md_rows, off = [], 0
        while True:
            page = (_sb().table(mm.TARGET[name]).select('*').eq('active', True).order('id')
                    .range(off, off + 999).execute().data or [])
            md_rows += page
            if len(page) < 1000:
                break
            off += 1000
    base = {r['record_id']: r for r in base_rows}
    pos = {r['record_id']: i for i, r in enumerate(base_rows)}
    md_rows.sort(key=lambda r: (r['id'] not in pos, pos.get(r['id'], 0), r['id']))
    ctx = _ctx()
    items = []
    for r in md_rows:
        fields, rebuilt = mm.to_feishu(name, r, base.get(r['id']), ctx)
        if rebuilt:
            st['md_rebuilt_records'] += 1
            st['md_rebuilt_fields'] += len(rebuilt)
            _last_rebuilt[name] = {'at': datetime.now(fm._CN).isoformat(), 'id': r['id'], 'fields': rebuilt[:10],
                                   'no_mirror_row': r['id'] not in base}
        items.append({'id': r['id'], 'record_id': r['id'], 'fields': fields})
    return items


def list_records(table_id, feishu_list):
    """整表读。feishu_list:调用方原来的飞书整表读取(无参),返回飞书 items。"""
    name = TABLES.get(table_id)
    if name and authority() == 'md':
        items = native_records(table_id)
        _stats[name]['list_from_md'] += 1
        return items
    m = mode()
    if not name or m == 'feishu':
        return feishu_list()
    st = _stats[name]
    st['list'] += 1
    if m == 'shadow':
        items = feishu_list()
        _shadow(table_id, items)
        return items
    try:
        if not _is_fresh(table_id):
            st['fallback_stale'] += 1
            fm.kick('read')
        elif not order_ready(table_id):
            # 镜像还没记下飞书里的顺序(sql/feishu_mirror_pos.sql 没执行,或执行后还没同步过一轮):
            # 读镜像会打乱页面上的顺序,照旧读飞书
            st['fallback_no_order'] += 1
        elif source() == 'md':
            items = _md_items(table_id)
            if items:
                st['list_from_md'] += 1
                return items
            st['fallback_empty'] += 1
        else:
            rows = _mirror_rows(table_id, ordered=True)
            if rows:
                st['list_from_mirror'] += 1
                return [_item(r) for r in rows]
            st['fallback_empty'] += 1
    except Exception:
        st['fallback_error'] += 1
        traceback.print_exc()
    return feishu_list()


def get_record(table_id, record_id, feishu_get):
    """按 id 读一条。feishu_get:调用方原来的飞书单条读取(无参),返回 {'record_id','fields',...} 或 None。"""
    name = TABLES.get(table_id)
    if name and authority() == 'md':
        items = native_records(table_id, record_id) if record_id else []
        _stats[name]['get_from_md'] += 1
        return items[0] if items else None
    m = mode()
    if not name or m == 'feishu' or not record_id:
        return feishu_get()
    st = _stats[name]
    st['get'] += 1
    if m == 'shadow':
        rec = feishu_get()
        _shadow(table_id, [rec] if rec else [], only=[record_id])
        return rec
    try:
        if _is_fresh(table_id) and source() == 'md':
            items = _md_items(table_id, record_id)
            if items:
                st['get_from_md'] += 1
                return items[0]
            st['get_miss'] += 1
        elif _is_fresh(table_id):
            rows = (_sb().table('feishu_mirror').select('record_id,fields,deleted_at')
                    .eq('table_id', table_id).eq('record_id', record_id).limit(1).execute().data or [])
            if rows and not rows[0].get('deleted_at'):
                st['get_from_mirror'] += 1
                return _item(rows[0])
            st['get_miss'] += 1
        else:
            st['fallback_stale'] += 1
            fm.kick('read')
    except Exception:
        st['fallback_error'] += 1
        traceback.print_exc()
    rec = feishu_get()
    if isinstance(rec, dict) and isinstance(rec.get('fields'), dict):
        refresh_async(table_id, record_id, rec=rec)      # 镜像里没有或太旧:顺手补上
    return rec


# ---------------- ERP 停用标记 ----------------

_disabled = {}
_DISABLED_TTL = 30


def disabled_ids(table_id):
    """ERP 里停用了的主数据 id(md_* 的 disabled)。只给"开新单"的下拉用:停用后新单选不到,
    历史单据照常显示。读不到(表没建、Supabase 出错)就当没有停用的,不挡开单。"""
    name = TABLES.get(table_id)
    if not name:
        return set()
    hit = _disabled.get(table_id)
    if hit and time.time() - hit[0] < _DISABLED_TTL:
        return hit[1]
    try:
        rows = _sb().table(mm.TARGET[name]).select('id').eq('disabled', True).limit(5000).execute().data or []
        ids = {r['id'] for r in rows}
    except Exception:
        traceback.print_exc()
        ids = set()
    _disabled[table_id] = (time.time(), ids)
    return ids


def forget_disabled(table_id=None):
    """停用/启用后调:本进程立刻生效(其他进程最多 30 秒)"""
    if table_id:
        _disabled.pop(table_id, None)
    else:
        _disabled.clear()


# ---------------- 装饰器:接到各模块现有的飞书读取辅助函数上 ----------------
# 加上后,传进来的表是主数据 6 张表之一时交给 list_records / get_record(按 MASTER_READ 决定读哪边);
# 其他表、其他飞书应用原样直通。调用点和解析代码一行不用改。

def _bound(sig, args, kwargs, *names):
    try:
        b = sig.bind_partial(*args, **kwargs).arguments
    except TypeError:
        return None
    return [b.get(n) for n in names]


def reads_table(table_param='table_id', app_param=None):
    """整表读辅助函数的装饰器。table_param:表 id 参数名;app_param:飞书应用参数名(没有就当作 ERP 应用)"""
    def deco(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            got = _bound(sig, args, kwargs, table_param, app_param or table_param)
            tid, app = (got or [None, None])
            if app_param and app != fm._APP:
                return fn(*args, **kwargs)
            if tid in TABLES:
                return list_records(tid, lambda: fn(*args, **kwargs))
            if tid in COPIES:
                return copy_list(tid, lambda: fn(*args, **kwargs))
            return fn(*args, **kwargs)
        return wrapper
    return deco


def reads_record(table_param='table_id', id_param='record_id', app_param=None):
    """按 id 读单条辅助函数的装饰器(原函数返回记录 dict 或 None)"""
    def deco(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            got = _bound(sig, args, kwargs, table_param, id_param, app_param or table_param)
            tid, rid, app = (got or [None, None, None])
            if app_param and app != fm._APP:
                return fn(*args, **kwargs)
            if tid in TABLES:
                return get_record(tid, rid, lambda: fn(*args, **kwargs))
            if tid in COPIES:
                return copy_get(tid, rid, lambda: fn(*args, **kwargs))
            return fn(*args, **kwargs)
        return wrapper
    return deco


# ---------------- 飞书故障时:其他在用表也读 Supabase 副本 ----------------
# FEISHU_TABLES_READ=mirror 时(默认不设 = 照旧读飞书,合并后行为不变):
#   镜像里的 8 张非主数据表(订单、交付计划批次、INV 出货单主表/明细、出库单头表/出库记录、仓库、报价记录表)
#     读 feishu_mirror(飞书原样字段;每 10 分钟快轮同步,ERP 写完这几张表后几秒内再刷一遍,见 writes_tables)
#   采购表读 purchase_order.raw(采购单同步表,存的也是飞书原样字段;飞书里删掉的单这里会保留)
#   副本读不到或是空的,照旧读飞书。其他表、写入一律不变。
#   **只有查看类请求(GET)读副本**。保存类请求(POST/PUT/DELETE)和后台任务照旧读飞书:
#   出库、入库、出货单、交付批次的保存都是"读出当前数量 → 加减 → 写回飞书",读到晚了的副本会把别人刚做的加减覆盖掉。
# W2-1 起长期打开:查看页面不再等飞书,飞书出故障也照常打开;只有保存还依赖飞书(W2-3 切换后也不再依赖)。
PURCHASE_TABLE = site_config.get('PURCHASE_TABLE_ID')
COPIES = {**{tid: name for tid, name in fm.MIRROR_TABLES.items() if tid not in TABLES}, PURCHASE_TABLE: '采购表'}
_copy_stats = Counter()


def copy_mode():
    return 'mirror' if (os.getenv('FEISHU_TABLES_READ') or '').strip().lower() == 'mirror' else 'feishu'


def _view_request():
    """当前是不是查看类请求(GET/HEAD)。保存类请求、后台线程(没有请求上下文)都算否。"""
    try:
        from flask import has_request_context, request
        return has_request_context() and request.method in ('GET', 'HEAD')
    except Exception:
        return False


def _use_copy(table_id):
    import erp_local
    if erp_local.is_local(table_id) or (erp_local.mode() == 'local' and table_id == PURCHASE_TABLE):
        return False          # 已切到 Supabase(ERP_TABLES_WRITE=local):直接读那份,不读晚 10 分钟的副本
    if copy_mode() != 'mirror':
        return False
    if not _view_request():
        _copy_stats[f'{COPIES[table_id]}:write_request_feishu'] += 1
        return False
    return True


def _purchase_item(r):
    rid = r['feishu_record_id']
    return {'id': rid, 'record_id': rid, 'fields': r.get('raw') or {}}


def _copy_rows(table_id):
    if table_id == PURCHASE_TABLE:
        out, off = [], 0
        while True:
            page = (_sb().table('purchase_order').select('feishu_record_id,raw').order('feishu_record_id')
                    .range(off, off + 999).execute().data or [])
            out += [_purchase_item(r) for r in page if r.get('feishu_record_id')]
            if len(page) < 1000:
                return out
            off += 1000
    return [_item(r) for r in _mirror_rows(table_id, ordered=True)]


def copy_list(table_id, feishu_list):
    """COPIES 里的表整表读:FEISHU_TABLES_READ=mirror 且是查看类请求时读 Supabase 副本"""
    if not _use_copy(table_id):
        return feishu_list()
    name = COPIES[table_id]
    try:
        items = _copy_rows(table_id)
        if items:
            _copy_stats[f'{name}:list'] += 1
            return items
        _copy_stats[f'{name}:empty'] += 1
    except Exception:
        _copy_stats[f'{name}:error'] += 1
        traceback.print_exc()
    return feishu_list()


def copy_get(table_id, record_id, feishu_get):
    """COPIES 里的表按 id 读一条:FEISHU_TABLES_READ=mirror 且是查看类请求时读 Supabase 副本"""
    if not record_id or not _use_copy(table_id):
        return feishu_get()
    name = COPIES[table_id]
    try:
        if table_id == PURCHASE_TABLE:
            rows = (_sb().table('purchase_order').select('feishu_record_id,raw').eq('feishu_record_id', record_id)
                    .limit(1).execute().data or [])
            if rows:
                _copy_stats[f'{name}:get'] += 1
                return _purchase_item(rows[0])
        else:
            rows = (_sb().table('feishu_mirror').select('record_id,fields').eq('table_id', table_id)
                    .eq('record_id', record_id).is_('deleted_at', 'null').limit(1).execute().data or [])
            if rows:
                _copy_stats[f'{name}:get'] += 1
                return _item(rows[0])
        _copy_stats[f'{name}:miss'] += 1
    except Exception:
        _copy_stats[f'{name}:error'] += 1
        traceback.print_exc()
    return feishu_get()


def writes_tables(*names):
    """ERP 写入接口(Flask 视图)的装饰器:接口成功返回(状态码 < 400)后,几秒内把这几张表从飞书整表刷进镜像,
    查看页面读副本就能马上看到刚保存的东西。写一张表会被飞书连带改到的表(双向关联、累加数量)也要列上。
    放在 @route 下面、紧贴 def。刷新在后台跑,失败只打日志,不影响接口返回。"""
    unknown = [n for n in names if n not in fm.MIRROR_TABLES.values()]
    if unknown:
        raise ValueError(f'不在镜像里的表:{unknown}')

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            resp = fn(*args, **kwargs)
            try:
                status = resp[1] if isinstance(resp, tuple) and len(resp) > 1 and isinstance(resp[1], int) else                     getattr(resp[0] if isinstance(resp, tuple) else resp, 'status_code', 200)
                if status < 400:
                    import erp_local
                    table_ids = {name: tid for tid, name in fm.MIRROR_TABLES.items()}
                    remote_names = [name for name in names
                                    if not (authority() == 'md' and table_ids[name] in TABLES)
                                    and not erp_local.is_local(table_ids[name])]
                    if remote_names:
                        fm.refresh_soon(*remote_names)
            except Exception:
                traceback.print_exc()
            return resp
        return wrapper
    return deco


# ---------------- shadow:逐条比对 ----------------

def _shadow(table_id, items, only=None):
    """飞书刚读到的 vs 镜像,按内容指纹比。绝不抛异常、不改返回值。"""
    name = TABLES[table_id]
    st = _stats[name]
    try:
        fs = {}
        for it in items:
            rid = (it or {}).get('record_id') or (it or {}).get('id')
            if rid:
                fs[rid] = it.get('fields') or {}
        if only:
            rows = (_sb().table('feishu_mirror').select('record_id,content_hash,fields')
                    .eq('table_id', table_id).is_('deleted_at', 'null').in_('record_id', list(only)).execute().data or [])
        else:
            rows = _mirror_rows(table_id, 'record_id,content_hash')
        mr = {r['record_id']: r for r in rows}
        missing = sorted(set(fs) - set(mr))                      # 飞书有、镜像没有
        extra = [] if only else sorted(set(mr) - set(fs))        # 镜像有、飞书没有
        changed = sorted(r for r in set(fs) & set(mr) if fm.content_hash(fs[r]) != mr[r]['content_hash'])
        st['shadow_checks'] += 1
        if not (missing or extra or changed):
            return
        st['shadow_mismatch'] += 1
        fields_diff = {}
        if changed:
            sample = changed[:3]
            have = {r['record_id']: r.get('fields') or {} for r in rows if r['record_id'] in sample and 'fields' in r}
            if len(have) < len(sample):
                have.update({r['record_id']: r.get('fields') or {} for r in
                             (_sb().table('feishu_mirror').select('record_id,fields').eq('table_id', table_id)
                              .in_('record_id', sample).execute().data or [])})
            for rid in sample:
                a, b = fs[rid], have.get(rid, {})
                fields_diff[rid] = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        _last_diff[name] = {'at': datetime.now(fm._CN).isoformat(), 'only': bool(only),
                            'missing': missing[:10], 'extra': extra[:10], 'changed': changed[:10],
                            'counts': [len(missing), len(extra), len(changed)], 'fields': fields_diff}
        print(f'[master-shadow] {name} missing={len(missing)} extra={len(extra)} changed={len(changed)} '
              f'fields={fields_diff}', flush=True)
    except Exception:
        st['shadow_error'] += 1
        traceback.print_exc()


# ---------------- 写完立刻刷新镜像 ----------------

def _field_types(table_id, token):
    hit = _cache['ftypes'].get(table_id)
    if hit and time.time() - hit[0] < _FTYPES_TTL:
        return hit[1]
    types = fm.list_field_types(table_id, token)
    _cache['ftypes'][table_id] = (time.time(), types)
    return types


def _feishu_get_one(table_id, record_id, token):
    """直接读一条;记录不存在返回 None(不重试),其他错误抛出"""
    last = None
    for i in range(3):
        try:
            j = requests.get(f'{fm._API}bitable/v1/apps/{fm._APP}/tables/{table_id}/records/{record_id}',
                             headers={'Authorization': f'Bearer {token}'},
                             params={'automatic_fields': 'true'}, timeout=30).json()
        except requests.RequestException as e:
            last = e
            time.sleep(1 + i)
            continue
        if j.get('code') == 0:
            return (j.get('data') or {}).get('record')
        if j.get('code') == 1254043 or 'NotFound' in str(j.get('msg')):
            return None
        last = fm.FeishuError(f"code={j.get('code')} msg={j.get('msg')}")
        time.sleep(1 + i)
    raise last


def refresh(table_id, record_id, rec=None):
    """把一条主数据从飞书刷进镜像。飞书说没有这条 → 打删除标记。返回 'ok' / 'deleted' / 'skip'。"""
    if table_id not in TABLES or not record_id:
        return 'skip'
    if authority() == 'md':
        invalidate_native_cache()
        return 'native'
    token = fm._token()
    if rec is None:
        rec = _feishu_get_one(table_id, record_id, token)
    now = datetime.now(fm._CN).isoformat()
    sb = _sb()
    if rec is None:
        sb.table('feishu_mirror').update({'deleted_at': now, 'synced_at': now}) \
            .eq('table_id', table_id).eq('record_id', record_id).execute()
        _sync_md_one(sb, table_id, record_id)
        return 'deleted'
    row = fm.build_row(table_id, TABLES[table_id], {**rec, 'record_id': record_id},
                       _field_types(table_id, token), now)
    # 调用方给的记录可能不带创建/修改时间和人:别拿空值盖掉镜像里已有的
    for k in ('created_time', 'last_modified_time', 'created_by', 'last_modified_by'):
        if row.get(k) is None:
            row.pop(k, None)
    sb.table('feishu_mirror').upsert(row, on_conflict='table_id,record_id').execute()
    _sync_md_one(sb, table_id, record_id)
    return 'ok'


def _sync_md_one(sb, table_id, record_id):
    """飞书为准期间:镜像刷完这一条,正式表也跟着刷(失败只记数,不影响镜像)"""
    try:
        import md_sync
        md_sync.sync_one(sb, table_id, record_id)
    except Exception:
        _stats[TABLES[table_id]]['md_sync_error'] += 1
        traceback.print_exc()


def refresh_async(table_id, record_id, rec=None):
    """ERP 写完主数据后调用:后台刷新,绝不抛异常、不拖慢请求"""
    if table_id not in TABLES or not record_id:
        return
    if authority() == 'md':
        invalidate_native_cache()
        return

    def _bg():
        try:
            refresh(table_id, record_id, rec=rec)
            _stats[TABLES[table_id]]['refreshed'] += 1
        except Exception:
            _stats[TABLES[table_id]]['refresh_error'] += 1
            traceback.print_exc()
    threading.Thread(target=_bg, daemon=True).start()


# ---------------- 状态 ----------------

@master_bp.route('/api/erp/master-data/status', methods=['GET'])
def master_status():
    """读取模式、每张表镜像新鲜度、本进程读取/回落/比对计数、最近一次差异(只有 record_id 和字段名)"""
    try:
        if authority() == 'md':
            import md_sync
            tables = {name: {'native': True,
                             'record_count': len(md_sync._all(_sb(), mm.TARGET[name], 'id', active=True)),
                             'stats': dict(_stats[name])}
                      for name in TABLES.values()}
            return jsonify({'success': True, 'mode': 'supabase', 'source': 'md', 'authority': 'md',
                            'tables': tables, 'writes': {'replication': 'disabled'},
                            'copies': {'mode': copy_mode(), 'stats': dict(_copy_stats)}})
        runs = _runs(force=True)
        tables = {}
        for tid, name in TABLES.items():
            age = fresh_age_min(tid, runs)
            tables[name] = {'age_min': None if age is None else round(age, 1),
                            'fresh': age is not None and age <= MAX_STALE_MIN,
                            'order_ready': order_ready(tid, runs),
                            'stats': dict(_stats[name]), 'last_diff': _last_diff.get(name),
                            'last_rebuilt': _last_rebuilt.get(name)}
        writes = {}
        try:            # 主数据写入(md_write):待同步队列、最近一次对账
            import md_write
            writes['outbox'] = md_write.outbox_status(_sb())
        except Exception as e:
            writes['outbox'] = {'error': f'{type(e).__name__}'}
        latest = next((r.get('summary') or {} for r in runs if r.get('finished_at')
                       and ('md_drift' in (r.get('summary') or {}) or 'md_sync' in (r.get('summary') or {}))), {})
        writes['last_sync'] = latest.get('md_sync')
        writes['last_drift'] = latest.get('md_drift')
        writes['last_outbox_flush'] = latest.get('md_outbox')
        copies = {'mode': copy_mode(), 'stats': dict(_copy_stats), 'age_min': {}}
        for tid, name in COPIES.items():
            if tid in fm.MIRROR_TABLES:
                at = fm.table_fresh_at(None, name, runs=runs)
                copies['age_min'][name] = None if at is None else round((datetime.now(timezone.utc) - at).total_seconds() / 60, 1)
        return jsonify({'success': True, 'mode': mode(), 'source': source(), 'authority': authority(),
                        'max_stale_min': MAX_STALE_MIN, 'tables': tables, 'writes': writes, 'copies': copies})
    except Exception as e:
        return jsonify({'success': False, 'mode': mode(), 'error': str(e)}), 200
