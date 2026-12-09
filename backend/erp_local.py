"""经营数据存储适配:出货链八表、采购执行与产品成本存入Supabase。
开关 ERP_TABLES_WRITE:

- 不设(默认):什么都不装,行为和原来完全一样。
- shadow:飞书仍为准。ERP 写这 8 张表,飞书写成功后同一笔也写进 Supabase;/api/erp/local/compare
  把飞书副本(feishu_mirror)和 Supabase 逐字段比,用真实流量验证这一层。
- local:Supabase为准。十张经营表的CRUD和查询由本地引擎回答，主数据读md_*，历史采购读已核活跃集合。
  新附件直接存私有erp-files桶，旧file_token沿用迁移索引；未迁移文件明确报错，不回飞书取原件。
  本地经营写入要求已部署erp_record_atomic.sql，主记录和反向关联同事务提交。

在requests发送口只认ERP应用的已登记经营表、主数据和历史采购；其他应用、消息和测试/LABEL通道不改。
自动编号、公式和查找引用由erp_local_model.py计算。切换前须冻结旧源、核对原值/编号/附件并部署审批后的SQL。
local产生的新ID不会写回飞书，已有本地写入后不能用改回shadow代替反向迁移。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import email.parser
import email.policy
import functools
import json
import os
import random
import re
import string
import threading
import time
import traceback
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from flask import Blueprint, jsonify, request
from requests.adapters import HTTPAdapter
from requests.models import Response

import erp_local_model as M
import erp_local_files as F
import erp_local_atomic as A
from erp_local_query import query_records
from legacy_tables import TABLES as LEGACY_TABLES
import feishu_mirror as fm

CN = timezone(timedelta(hours=8))
APP = fm._APP
LOCAL = {**{tid: name for tid, name in fm.MIRROR_TABLES.items() if name in M.LOCAL_NAMES}, **LEGACY_TABLES}
PURCHASE_TABLE = site_config.get('PURCHASE_TABLE_ID')
# 查找引用、关联显示文字要读的外部表:主数据 6 张(读飞书副本)+ 采购表(读飞书,W3 再搬)
EXTERNAL = {**{tid: n for tid, n in fm.MIRROR_TABLES.items() if tid not in LOCAL}, PURCHASE_TABLE: '采购表'}
BUCKET = 'erp-files'
FEISHU_HOST = 'open.feishu.cn'
# 程序写入的记录在飞书里显示的创建人(soai 应用)
APP_USER = {'id': site_config.get('FEISHU_APP_USER_ID'), 'name': 'soai', 'en_name': 'soai', 'email': '',
            'avatar_url': ''}
OFFLINE_TOKEN = 'erp-local-offline'
CAS_ATTEMPTS = 5

stats = Counter()
_last = {}            # 最近一次种子 / 对账的结果
_tls = threading.local()


def mode():
    v = (os.getenv('ERP_TABLES_WRITE') or '').strip().lower()
    return v if v in ('local', 'shadow') else 'off'


def is_local(table_id):
    return mode() == 'local' and table_id in LOCAL


def _now_ms():
    return int(time.time()) * 1000          # 飞书的时间戳精确到秒


def _new_record_id():
    # 飞书的是 rec + 11 位;我们的多一位且带 L,不会撞
    return 'recL' + ''.join(random.choices(string.ascii_letters + string.digits, k=12))


@contextmanager
def bypass():
    """块内的请求不拦截,直接发飞书(种子、读采购表用)"""
    old = getattr(_tls, 'bypass', False)
    _tls.bypass = True
    try:
        yield
    finally:
        _tls.bypass = old


# ---------------- Supabase 存储 ----------------

class Store:
    def __init__(self, sb=None):
        self._sb = sb
        self._schema, self._schema_at = None, 0
        self._atomic_ready = False

    @property
    def sb(self):
        if self._sb is None:
            self._sb = fm._sb()
        return self._sb

    def _retry(self, fn):
        return fm._sb_retry(fn)

    # 表结构
    def schemas(self, force=False):
        if force or self._schema is None or time.time() - self._schema_at > 60:
            rows = self._retry(lambda: self.sb.table('erp_table').select('table_id,name,fields').execute().data
                               or [])
            self._schema = {r['table_id']: M.Table(r['table_id'], r['name'], r['fields'] or []) for r in rows}
            self._schema_at = time.time()
        return self._schema

    def save_schema(self, table_id, name, fields):
        self._retry(lambda: self.sb.table('erp_table').upsert(
            {'table_id': table_id, 'name': name, 'fields': fields, 'local': table_id in LOCAL,
             'updated_at': datetime.now(CN).isoformat()}, on_conflict='table_id').execute())
        self._schema = None

    # 记录
    def rows(self, table_id, ids=None):
        out, off = [], 0
        while True:
            def page():
                q = self.sb.table('erp_record').select('*').eq('table_id', table_id).is_('deleted_at', 'null')
                if ids is not None:
                    q = q.in_('record_id', list(ids))
                return (q.order('pos').order('created_time').order('record_id')
                        .range(off, off + 999).execute().data or [])
            got = self._retry(page)
            out += got
            if len(got) < 1000:
                return out
            off += 1000

    def row(self, table_id, record_id):
        got = self.rows(table_id, ids=[record_id]) if record_id else []
        return got[0] if got else None

    def insert(self, row):
        self.insert_many([row])

    def insert_many(self, rows, chunk=200):
        for i in range(0, len(rows), chunk):
            part = rows[i:i + chunk]
            self._retry(lambda: self.sb.table('erp_record').upsert(part, on_conflict='table_id,record_id').execute())

    def patch(self, table_id, record_id, values):
        self._retry(lambda: self.sb.table('erp_record').update(values).eq('table_id', table_id)
                    .eq('record_id', record_id).execute())

    def patch_cas(self, table_id, record_id, version, values):
        """Update a live row only if its version still matches the caller's read."""
        rows = self._retry(lambda: self.sb.table('erp_record').update(values).eq('table_id', table_id)
                           .eq('record_id', record_id).eq('last_modified_time', version)
                           .is_('deleted_at', 'null').execute().data or [])
        return bool(rows)

    def atomic_apply(self, operation_id, changes):
        """Commit one version-checked batch; network retries reuse its operation ID."""
        def commit():
            try:
                self.sb.rpc('erp_apply_record_batch', {
                    'p_operation_id': operation_id, 'p_changes': changes}).execute()
                return True
            except Exception as exc:
                code = str(getattr(exc, 'code', ''))
                if code in ('40001', '23505') or re.search(r'40001|ERP record version conflict', str(exc)):
                    return False
                if code in ('PGRST202', '42883', '42501') or re.search(r'PGRST202|erp_apply_record_batch.*(not exist|schema cache)', str(exc)):
                    return CutoverUnavailable('ERP事务RPC尚未安装或未授权，请先完成审批后的erp_record_atomic.sql迁移')
                # Database validation errors are deterministic; only transport
                # failures use the bounded retry with the same operation ID.
                if code:
                    return exc
                raise
        result = self._retry(commit)
        if isinstance(result, Exception):
            raise result
        return result

    def require_atomic(self):
        """Refuse local mutation before the atomic-commit capability has been installed."""
        if not self._atomic_ready:
            if not self.atomic_apply('00000000-0000-0000-0000-000000000000', []):
                raise CutoverUnavailable('ERP事务RPC尚未就绪')
            self._atomic_ready = True

    def next_pos(self, table_id):
        got = self._retry(lambda: self.sb.table('erp_record').select('pos').eq('table_id', table_id)
                          .order('pos', desc=True).limit(1).execute().data or [])
        return int((got[0] or {}).get('pos') or 0) + 1 if got else 1

    def next_seq(self, table_id, field_name):
        v = self._retry(lambda: self.sb.rpc('erp_next_seq', {'p_table': table_id, 'p_field': field_name}).execute()
                        .data)
        if isinstance(v, list):
            v = v[0] if v else None
            if isinstance(v, dict):
                v = next(iter(v.values()), None)
        return int(v)

    def set_seq_floor(self, table_id, field_name, value):
        self._retry(lambda: self.sb.table('erp_seq').upsert(
            {'table_id': table_id, 'field_name': field_name, 'last_value': int(value)},
            on_conflict='table_id,field_name').execute())

    # 附件
    def files(self, tokens):
        tokens = [t for t in tokens if t]
        if not tokens:
            return {}
        got = self._retry(lambda: self.sb.table('erp_file').select('*').in_('file_token', tokens).execute().data
                          or [])
        return {r['file_token']: r for r in got}

    def save_file(self, row):
        self.save_files([row])

    def save_files(self, rows, chunk=200):
        for i in range(0, len(rows), chunk):
            part = rows[i:i + chunk]
            self._retry(lambda: self.sb.table('erp_file').upsert(part, on_conflict='file_token').execute())

    def upload(self, bucket, path, data, mime):
        try:
            self.sb.storage.from_(bucket).upload(path, data, {'content-type': mime or 'application/octet-stream'})
        except Exception as e:
            if not re.search(r'Duplicate|already exists|409', str(e)):
                raise

    def require_private_bucket(self, bucket):
        """Fail closed if the configured attachment bucket is missing or public."""
        info = self.sb.storage.get_bucket(bucket)
        public = info.get('public') if isinstance(info, dict) else getattr(info, 'public', None)
        if public is not False:
            raise F.AttachmentError('ERP附件必须使用现有私有存储桶')

    def download(self, bucket, path):
        return self.sb.storage.from_(bucket).download(path)

    def signed_url(self, bucket, path, seconds=600):
        v = self.sb.storage.from_(bucket).create_signed_url(path, seconds)
        return v.get('signedURL') or v.get('signedUrl') or v.get('signed_url')

    # 飞书副本(主数据、对账)
    def mirror_rows(self, table_id, deleted=False):
        out, off = [], 0
        while True:
            def page():
                q = self.sb.table('feishu_mirror').select('record_id,fields,deleted_at').eq('table_id', table_id)
                if not deleted:
                    q = q.is_('deleted_at', 'null')
                return q.order('record_id').range(off, off + 999).execute().data or []
            got = self._retry(page)
            out += got
            if len(got) < 1000:
                return out
            off += 1000

    def purchase_rows(self):
        """Read the frozen historical PO dataset, preserving cancellation as business history."""
        states, off = {}, 0
        while True:
            page = self._retry(lambda: self.sb.table('erp_record').select('record_id,deleted_at')
                               .eq('table_id', PURCHASE_TABLE).order('record_id')
                               .range(off, off + 999).execute().data or [])
            states.update({r['record_id']: r.get('deleted_at') for r in page})
            if len(page) < 1000:
                break
            off += 1000
        out, off = [], 0
        while True:
            page = self._retry(lambda: self.sb.table('purchase_order').select('*')
                               .order('feishu_record_id').range(off, off + 999).execute().data or [])
            for row in page:
                raw = row.get('raw') or {}
                markers = ('deleted_at', 'removed_at', '_deleted_at', '_removed_at')
                flags = ('deleted', 'removed', '_deleted', '_removed')
                deleted = (any(row.get(k) or raw.get(k) for k in markers)
                           or any(row.get(k) is True or raw.get(k) is True for k in flags)
                           or row.get('active') is False)
                rid = row.get('feishu_record_id')
                if rid and rid not in states:
                    raise M.FieldError(M.E_UNSUPPORTED, '历史采购活跃ID清单未迁移完整，请先补齐切换快照')
                if rid and not deleted and states[rid] is None:
                    out.append({'record_id': row['feishu_record_id'], 'id': row['feishu_record_id'],
                                'fields': raw})
            if len(page) < 1000:
                return out
            off += 1000

    def native_purchase_rows(self):
        """Project native PO IDs exactly as erp_virtual_pos, without swallowing DB failures."""
        from rd_purchase_api import _po_fields
        def all_rows(table):
            rows, off = [], 0
            while True:
                page = self._retry(lambda: self.sb.table(table).select('*').order('id')
                                   .range(off, off + 999).execute().data or [])
                rows += page
                if len(page) < 1000:
                    return rows
                off += 1000
        items = {}
        for item in all_rows('erp_po_item'):
            items.setdefault(item['po_id'], []).append(item)
        out = []
        for row in all_rows('erp_po'):
            lines = sorted(items.get(row['id'], []), key=lambda r: r.get('line_no') or 0)
            rid = 'erp:' + str(row.get('order_no') or row['id'])
            out.append({'id': rid, 'record_id': rid, 'fields': _po_fields(row, lines)})
        return out


# ---------------- 外部表(查找引用、关联显示文字) ----------------

class External:
    """local只读正式主数据与已核采购源；shadow沿旧源缓存用于切换前逐字段对账。"""

    def __init__(self, store, purchase_fetch=None):
        self.store = store
        self.purchase_fetch = purchase_fetch or _fetch_purchase
        self._cache, self._lock = {}, threading.Lock()

    def rows(self, table_id):
        if mode() == 'local':
            if table_id == PURCHASE_TABLE:
                return self.store.purchase_rows() + self.store.native_purchase_rows()
            import master_data
            return master_data.native_records(table_id)
        ttl = 600 if table_id == PURCHASE_TABLE else 30
        hit = self._cache.get(table_id)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        try:
            if table_id == PURCHASE_TABLE:
                got = self.purchase_fetch()
            else:
                got = [{'record_id': r['record_id'], 'fields': r.get('fields') or {}}
                       for r in self.store.mirror_rows(table_id)]
        except Exception as e:
            stats[f'external:{EXTERNAL.get(table_id, table_id)}:error'] += 1
            print(f'[erp_local] 读 {EXTERNAL.get(table_id, table_id)} 失败: {type(e).__name__}: {e}', flush=True)
            if hit:
                return hit[1]
            if table_id != PURCHASE_TABLE:
                raise
            got = [{'record_id': r['feishu_record_id'], 'fields': r.get('raw') or {}}
                   for r in self.store.sb.table('purchase_order').select('feishu_record_id,raw').execute().data or []]
            stats['external:采购表:fallback_raw'] += 1
        self._cache[table_id] = (time.time(), got)
        return got

    def forget(self):
        self._cache.clear()


class CutoverUnavailable(RuntimeError):
    """A required native-storage capability has not been installed by the owner."""


def _fetch_purchase():
    with bypass():
        return [{'record_id': r['record_id'], 'fields': r.get('fields') or {}}
                for r in fm.list_records(PURCHASE_TABLE, fm._token())]


# ---------------- 引擎:读、写一条条记录 ----------------

class Engine:
    def __init__(self, store=None, external=None, now=None):
        self.store = store or Store()
        self.external = external or External(self.store)
        self.now = now or _now_ms
        self._ptext = {}          # 本地表 → (读入时间, {record_id: 主字段文字}),关联显示文字用,5 秒

    def _primary_map(self, table_id):
        hit = self._ptext.get(table_id)
        if hit and time.time() - hit[0] < 5:
            return hit[1]
        t = self.table(table_id)
        m = {r['record_id']: M.primary_text(t, r['fields']) for r in self.store.rows(table_id)}
        self._ptext[table_id] = (time.time(), m)
        return m

    def _local_text(self, table_id, record_id):
        m = self._primary_map(table_id)
        if record_id not in m:                      # 别的进程刚建的:单读一条
            row = self.store.row(table_id, record_id)
            if not row:
                return None
            m[record_id] = M.primary_text(self.table(table_id), row['fields'])
        return m[record_id]

    def _remember_text(self, table_id, record_id, fields=None, gone=False):
        hit = self._ptext.get(table_id)
        if not hit:
            return
        if gone:
            hit[1].pop(record_id, None)
        else:
            hit[1][record_id] = M.primary_text(self.table(table_id), fields)

    def table(self, table_id):
        t = self.store.schemas().get(table_id)
        if not t:
            raise M.FieldError(1254004, f'WrongTableId: {table_id}(没有表结构,先跑种子)')
        return t

    def context(self):
        local_text = {}
        external_rows = {}

        def external(tid):
            if tid not in external_rows:
                external_rows[tid] = self.external.rows(tid)
            return external_rows[tid]

        def link_text(tid, rid):
            if tid in LOCAL:
                return self._local_text(tid, rid)
            if tid not in local_text:
                t = self.store.schemas().get(tid)
                local_text[tid] = {r['record_id']: M.display_text((r['fields'] or {}).get(t.primary)) if t else ''
                                   for r in external(tid)}
            return local_text[tid].get(rid)

        def rows(tid):
            if tid in LOCAL:
                raise M.FieldError(M.E_UNSUPPORTED, '查找引用目标是本地表,还不支持')
            return external(tid)

        return M.Context(self.store.schemas(), link_text, rows)

    def record(self, t, row, ctx, auto=False):
        rec = {'fields': M.assemble(t, row['fields'], ctx), 'id': row['record_id'], 'record_id': row['record_id']}
        if auto:
            rec.update(created_by=row.get('created_by') or APP_USER, created_time=row['created_time'],
                       last_modified_by=row.get('last_modified_by') or APP_USER,
                       last_modified_time=row['last_modified_time'])
        return rec

    def get(self, table_id, record_id, auto=False):
        t = self.table(table_id)
        row = self.store.row(table_id, record_id)
        if not row:
            raise M.FieldError(M.E_RECORD_NOT_FOUND, f'RecordIdNotFound: {record_id}')
        return self.record(t, row, self.context(), auto)

    def list(self, table_id, auto=False):
        t = self.table(table_id)
        ctx = self.context()
        return [self.record(t, r, ctx, auto) for r in self.store.rows(table_id)]

    # 写
    def _file_meta(self, token):
        r = self.store.files([token]).get(token)
        return {'name': r.get('name'), 'size': r.get('size'), 'type': r.get('mime')} if r else None

    def _convert(self, t, fields, current=None):
        cur = current or {}
        if not isinstance(fields, dict):
            raise M.FieldError(1254001, 'WrongRequestBody: fields')
        out = {}
        for k, v in fields.items():
            out[k] = M.write_value(t, k, v, file_meta=self._file_meta, current=cur.get(k))
        for f in t.fields:                                   # 双向关联:目标记录必须存在
            if f['type'] == M.T_DUPLEX and f['field_name'] in out:
                ids = out[f['field_name']] or []
                tid = f['property']['table_id']
                have = {r['record_id'] for r in self.store.rows(tid, ids=ids)} if ids else set()
                lost = [x for x in ids if x not in have]
                if lost:
                    raise M.FieldError(M.E_LINK, f'LinkFieldConvFail: {f["field_name"]} 关联的记录不存在 {lost[:3]}')
        return out

    def _sync_back(self, t, record_id, old, new, when):
        """双向关联:这条记录的关联变了,对面那张表的反向字段跟着加 / 减(新加的排在最后,和飞书一样)"""
        for f in t.fields:
            if f['type'] != M.T_DUPLEX:
                continue
            name = f['field_name']
            if name not in new:
                continue
            before = M.link_ids(old.get(name)) or []
            after = M.link_ids(new.get(name)) or []
            tid, back = f['property']['table_id'], f['property']['back_field_name']
            for rid in [x for x in after if x not in before] + [x for x in before if x not in after]:
                for _ in range(CAS_ATTEMPTS):
                    other = self.store.row(tid, rid)
                    if not other:
                        break
                    ids = list(M.link_ids(other['fields'].get(back)) or [])
                    if rid in after and record_id not in ids:
                        ids.append(record_id)
                    elif rid not in after and record_id in ids:
                        ids.remove(record_id)
                    else:
                        break
                    version = int(other.get('last_modified_time') or 0)
                    if self.store.patch_cas(tid, rid, version, {
                            'fields': {**other['fields'], back: ids},
                            'last_modified_time': max(when, version + 1), 'last_modified_by': APP_USER}):
                        break
                else:
                    raise M.FieldError(1254090, '关联记录被并发修改，请读取最新记录后重试；前序操作可能已保存')

    def create(self, table_id, fields, record_id=None, autos=None, ctx=None):
        return self.create_many(table_id, [fields], [record_id], [autos])[0]

    def create_many(self, table_id, fields_list, record_ids=None, autos_list=None):
        if mode() == 'local':
            return A.apply(self, 'create', (table_id, fields_list), make_id=_new_record_id,
                           actor=APP_USER, record_ids=record_ids, autos_list=autos_list)
        t = self.table(table_id)
        converted = [self._convert(t, f) for f in fields_list]        # 先全部校验,有错一条也不写
        rows, when = [], self.now()
        pos = self.store.next_pos(table_id)
        for i, stored in enumerate(converted):
            autos = (autos_list or [None] * len(converted))[i] or {}
            for f in t.auto_fields():
                name = f['field_name']
                stored[name] = autos.get(name) or M.autonumber(f, self.store.next_seq(table_id, name), when)
            rid = (record_ids or [None] * len(converted))[i] or _new_record_id()
            row = {'table_id': table_id, 'record_id': rid, 'fields': stored, 'created_time': when,
                   'last_modified_time': when, 'created_by': APP_USER, 'last_modified_by': APP_USER,
                   'pos': pos + i, 'deleted_at': None}
            rows.append(row)
        # One record batch is one PostgREST UPSERT. Sequence allocation and reverse
        # links are separate operations, so the entire business action is not atomic.
        self.store.insert_many(rows, chunk=max(len(rows), 1))
        for row in rows:
            self._remember_text(table_id, row['record_id'], row['fields'])
            self._sync_back(t, row['record_id'], {}, row['fields'], when)
        ctx = self.context()
        return [self.record(t, self.store.row(table_id, row['record_id']), ctx) for row in rows]

    def update(self, table_id, record_id, fields, *, expected_version=None):
        if expected_version is not None:
            return A.apply(self, 'update', (table_id, [(record_id, fields)]),
                           make_id=_new_record_id, actor=APP_USER,
                           expected_versions={record_id: expected_version})[0]
        return self.update_many(table_id, [(record_id, fields)])[0]

    def update_many(self, table_id, items):
        if mode() == 'local':
            return A.apply(self, 'update', (table_id, items), make_id=_new_record_id, actor=APP_USER)
        t = self.table(table_id)
        plans = []
        for rid, fields in items:
            row = self.store.row(table_id, rid)
            if not row:
                raise M.FieldError(M.E_RECORD_NOT_FOUND, f'RecordIdNotFound: {rid}')
            plans.append((row, self._convert(t, fields, row['fields'])))
        out = []
        for original, conv in plans:
            row = original
            for _ in range(CAS_ATTEMPTS):
                new = {**row['fields'], **conv}
                if _dump(new) == _dump(row['fields']):
                    break
                version = int(row.get('last_modified_time') or 0)
                when = max(self.now(), version + 1)
                if self.store.patch_cas(table_id, row['record_id'], version, {
                        'fields': new, 'last_modified_time': when, 'last_modified_by': APP_USER}):
                    self._remember_text(table_id, row['record_id'], new)
                    self._sync_back(t, row['record_id'], row['fields'], conv, when)
                    row = {**row, 'fields': new, 'last_modified_time': when}
                    break
                row = self.store.row(table_id, row['record_id'])
                if not row:
                    raise M.FieldError(M.E_RECORD_NOT_FOUND, f'RecordIdNotFound: {original["record_id"]}')
                conv = self._convert(t, dict(items[len(out)][1]), row['fields'])
            else:
                raise M.FieldError(1254090, '记录被并发修改，请读取最新记录后重试；批次前序操作可能已保存')
            out.append(row)
        ctx = self.context()
        return [self.record(t, r, ctx) for r in out]

    def delete(self, table_id, record_id):
        return self.delete_many(table_id, [record_id])[0]

    def delete_many(self, table_id, record_ids):
        if mode() == 'local':
            return A.apply(self, 'delete', (table_id, record_ids), make_id=_new_record_id, actor=APP_USER)
        t = self.table(table_id)
        rows = []
        for rid in record_ids:
            row = self.store.row(table_id, rid)
            if not row:
                raise M.FieldError(M.E_RECORD_NOT_FOUND, f'RecordIdNotFound: {rid}')
            rows.append(row)
        when = self.now()
        for row in rows:
            version = int(row.get('last_modified_time') or 0)
            if not self.store.patch_cas(table_id, row['record_id'], version,
                    {'deleted_at': datetime.now(CN).isoformat(), 'last_modified_time': max(when, version + 1)}):
                raise M.FieldError(1254090, '待删除记录被并发修改，请重新读取后核对；批次前序操作可能已保存')
            self._remember_text(table_id, row['record_id'], gone=True)
            cleared = {f['field_name']: [] for f in t.fields if f['type'] == M.T_DUPLEX}
            self._sync_back(t, row['record_id'], row['fields'], cleared, when)
        return [{'deleted': True, 'record_id': r['record_id']} for r in rows]

    def set_select_options(self, table_id, field_id, options):
        t = self.table(table_id)
        f = t.by_id.get(field_id)
        if not f:
            raise M.FieldError(1254044, f'FieldIdNotFound: {field_id}')
        if f['type'] not in (M.T_SELECT, M.T_MULTI):
            raise M.FieldError(M.E_UNSUPPORTED, f'{f["field_name"]}:只支持改单选/多选的选项')
        fields = [dict(x, property={**(x.get('property') or {}), 'options': [
            {'name': o.get('name'), **({'id': o['id']} if o.get('id') else {}),
             **({'color': o['color']} if 'color' in o else {})} for o in options]}) if x['field_id'] == field_id
            else x for x in t.fields]
        self.store.save_schema(table_id, t.name, fields)
        return next(x for x in fields if x['field_id'] == field_id)

    def remember_options(self, table_id, fields):
        """写进来的单选 / 多选新值,在表结构里补上选项(飞书写新值会自动加选项;出库页靠字段定义判断选项合不合法)"""
        t = self.table(table_id)
        for k, v in (fields or {}).items():
            f = t.by_name.get(k)
            if not f or f['type'] not in (M.T_SELECT, M.T_MULTI) or v in (None, '', []):
                continue
            vals = [v] if isinstance(v, str) else [x for x in v if isinstance(x, str)]
            have = t.select_options(k)
            new = [x for x in vals if x and x not in have]
            if new:
                self.set_select_options(table_id, f['field_id'],
                                        list((f.get('property') or {}).get('options') or []) + [{'name': x} for x in new])
                t = self.table(table_id)


def _dump(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False)


_engine = None


def engine():
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine


# ---------------- 飞书接口模拟 ----------------

_TABLE_PATH = re.compile(r'^/open-apis/bitable/v1/apps/([^/]+)/tables/([^/]+)(/[^?]*)?$')


class Route:
    def __init__(self, method, table_id, path, query):
        self.method, self.table_id, self.path, self.query = method.upper(), table_id, path.rstrip('/'), query
        self.kind, self.arg = _classify(self.method, self.path)

    @property
    def is_write(self):
        return self.kind in ('create', 'update', 'delete', 'batch_create', 'batch_update', 'batch_delete',
                             'field_update')


def _classify(method, path):
    if path == '/records':
        return {'GET': ('list', None), 'POST': ('create', None)}.get(method, ('unsupported', None))
    m = re.fullmatch(r'/records/(batch_create|batch_update|batch_delete|batch_get|search)', path)
    if m:
        return (m.group(1), None) if method == 'POST' else ('unsupported', None)
    m = re.fullmatch(r'/records/(rec\w+)', path)
    if m:
        return {'GET': ('get', m.group(1)), 'PUT': ('update', m.group(1)),
                'DELETE': ('delete', m.group(1))}.get(method, ('unsupported', None))
    if path == '/fields' and method == 'GET':
        return 'fields', None
    m = re.fullmatch(r'/fields/(\w+)', path)
    if m and method == 'PUT':
        return 'field_update', m.group(1)
    return 'unsupported', None


def route_of(method, url):
    """Route only registered ERP tables; local also handles native master and PO reads."""
    u = urlparse(url)
    if u.hostname != FEISHU_HOST:
        return None
    m = _TABLE_PATH.match(u.path)
    if (not m or m.group(1) != APP
            or m.group(2) not in (set(LOCAL) | (set(EXTERNAL) if mode() == 'local' else set()))):
        return None
    return Route(method, m.group(2), m.group(3) or '', parse_qs(u.query))


def _q1(q, key, default=None):
    v = q.get(key)
    return v[0] if v else default


def _truthy(v):
    return v is True or str(v).lower() in ('true', '1')


def _ok(data):
    return 200, {'code': 0, 'msg': 'success', 'data': data}


def _err(code, msg):
    return 400, {'code': code, 'msg': msg, 'error': {'message': msg}}


def handle(rt, body, eng=None):
    """local 模式:回答一个飞书请求。返回 (HTTP 状态码, JSON)"""
    eng = eng or engine()
    stats[f'local:{LOCAL.get(rt.table_id) or EXTERNAL.get(rt.table_id)}:{rt.kind}'] += 1
    try:
        q = rt.query
        external = rt.table_id not in LOCAL
        if external and rt.is_write and rt.table_id == PURCHASE_TABLE and rt.kind == 'update':
            import purchase_history
            try:
                rec = purchase_history.update_record(rt.arg, (body or {}).get('fields') or {},
                                                      via='erp-local-adapter')
            except purchase_history.PurchaseHistoryError as exc:
                return exc.status, {'code': getattr(exc, 'code', M.E_UNSUPPORTED), 'msg': str(exc)}
            return _ok({'record': rec})
        if external and rt.is_write:
            target = 'ERP原生采购入口(PO_TARGET=supabase)' if rt.table_id == PURCHASE_TABLE else 'md_write主数据入口'
            raise M.FieldError(M.E_UNSUPPORTED, f'历史飞书表已停止写入，请使用{target}')
        if rt.is_write:
            eng.store.require_atomic()
        def read_rows():
            if rt.table_id == PURCHASE_TABLE:
                return eng.store.purchase_rows()
            return eng.external.rows(rt.table_id) if external else eng.list(rt.table_id, auto=auto)
        auto = False
        if rt.kind in ('list', 'search'):
            params = dict(body or {}) if rt.kind == 'search' else {}
            for k in ('filter', 'sort', 'view_id', 'field_names'):
                if _q1(q, k):
                    params[k] = _q1(q, k)
            auto = _truthy(_q1(q, 'automatic_fields') or params.get('automatic_fields'))
            size = max(1, min(int(_q1(q, 'page_size') or params.get('page_size') or 20), 500))
            start = int(_q1(q, 'page_token') or params.get('page_token') or 0)
            if start < 0:
                raise M.FieldError(M.E_UNSUPPORTED, 'page_token不能为负数')
            page, total = query_records(read_rows(), eng.table(rt.table_id), params, start=start, size=size)
            more = start + size < total
            return _ok({'has_more': more, 'page_token': str(start + size) if more else '', 'total': total,
                        'items': page})
        if rt.kind == 'get':
            if external:
                rec = next((r for r in read_rows() if r['record_id'] == rt.arg), None)
                if not rec:
                    raise M.FieldError(M.E_RECORD_NOT_FOUND, f'RecordIdNotFound: {rt.arg}')
                return _ok({'record': rec})
            return _ok({'record': eng.get(rt.table_id, rt.arg, auto=_truthy(_q1(q, 'automatic_fields')))})
        if rt.kind == 'batch_get':
            wanted = (body or {}).get('record_ids')
            if not isinstance(wanted, list) or not all(isinstance(rid, str) for rid in wanted):
                raise M.FieldError(M.E_UNSUPPORTED, 'record_ids必须是文本数组')
            auto = _truthy((body or {}).get('automatic_fields'))
            found = {r['record_id']: r for r in read_rows()}
            return _ok({'records': [found[rid] for rid in wanted if rid in found]})
        if rt.kind == 'create':
            fields = (body or {}).get('fields') or {}
            eng.remember_options(rt.table_id, fields)
            return _ok({'record': eng.create(rt.table_id, fields)})
        if rt.kind == 'update':
            fields = (body or {}).get('fields') or {}
            eng.remember_options(rt.table_id, fields)
            return _ok({'record': eng.update(rt.table_id, rt.arg, fields)})
        if rt.kind == 'delete':
            return _ok(eng.delete(rt.table_id, rt.arg))
        if rt.kind == 'batch_create':
            recs = (body or {}).get('records') or []
            for r in recs:
                eng.remember_options(rt.table_id, r.get('fields'))
            return _ok({'records': eng.create_many(rt.table_id, [r.get('fields') or {} for r in recs])})
        if rt.kind == 'batch_update':
            recs = (body or {}).get('records') or []
            for r in recs:
                eng.remember_options(rt.table_id, r.get('fields'))
            return _ok({'records': eng.update_many(rt.table_id, [(r.get('record_id'), r.get('fields') or {})
                                                                 for r in recs])})
        if rt.kind == 'batch_delete':
            return _ok({'records': eng.delete_many(rt.table_id, (body or {}).get('records') or [])})
        if rt.kind == 'fields':
            fs = eng.table(rt.table_id).fields
            return _ok({'has_more': False, 'page_token': '', 'total': len(fs), 'items': fs})
        if rt.kind == 'field_update':
            opts = (((body or {}).get('property') or {}).get('options')) or []
            return _ok({'field': eng.set_select_options(rt.table_id, rt.arg, opts)})
        raise M.FieldError(M.E_UNSUPPORTED, f'erp_local:不支持 {rt.method} {rt.path}')
    except CutoverUnavailable as exc:
        stats['local:cutover_unavailable'] += 1
        return 503, {'code': 1254290, 'msg': str(exc)}
    except M.FieldError as e:
        stats[f'local:error:{e.code}'] += 1
        if e.code == M.E_UNSUPPORTED:
            print(f'[erp_local] 不支持的请求 {rt.method} {LOCAL.get(rt.table_id)} {rt.path}: {e.msg}', flush=True)
        return _err(e.code, e.msg)
    except Exception as e:
        stats['local:exception'] += 1
        traceback.print_exc()
        return 500, {'code': 1254290, 'msg': f'erp_local: {type(e).__name__}: {e}'[:300]}


def _json_body(req):
    b = req.body
    if not b:
        return None
    if isinstance(b, bytes):
        b = b.decode('utf-8')
    try:
        return json.loads(b)
    except ValueError:
        return None


def _response(req, status, body=None, raw=None, content_type='application/json; charset=utf-8'):
    r = Response()
    r.status_code = status
    r._content = raw if raw is not None else json.dumps(body, ensure_ascii=False).encode('utf-8')
    r.headers['Content-Type'] = content_type
    r.encoding = 'utf-8'
    r.url = req.url
    r.request = req
    r.reason = 'OK' if status < 400 else 'Bad Request'
    return r


# ---------------- shadow:写飞书成功后同一笔写进 Supabase ----------------

def _feishu_record(table_id, record_id, auth):
    import requests
    with bypass():
        j = requests.get(f'https://{FEISHU_HOST}/open-apis/bitable/v1/apps/{APP}/tables/{table_id}/records/{record_id}',
                         headers={'Authorization': auth or ''}, timeout=15).json()
    return (j.get('data') or {}).get('record') or {}


def shadow_apply(rt, body, resp_json, eng=None, auth=None, fetch=None):
    """飞书写成功(code=0)后,同一笔写进 Supabase。记录 id、自动编号用飞书发的(新建响应里没带自动编号时
    再向飞书读一次这条)。失败只计数,不影响业务。"""
    if not rt.is_write or (resp_json or {}).get('code') != 0:
        return
    eng = eng or engine()
    fetch = fetch or (lambda rid: _feishu_record(rt.table_id, rid, auth))
    data = resp_json.get('data') or {}
    name = LOCAL.get(rt.table_id)
    try:
        t = eng.table(rt.table_id)

        def autos_of(rec):
            want = [f['field_name'] for f in t.auto_fields()]
            got = {k: M.display_text(((rec or {}).get('fields') or {}).get(k)) for k in want}
            if want and not all(got.values()) and (rec or {}).get('record_id'):
                try:
                    again = (fetch(rec['record_id']) or {}).get('fields') or {}
                    got = {k: got[k] or M.display_text(again.get(k)) for k in want}
                except Exception as e:
                    stats[f'shadow:{name}:autonumber_fetch_error'] += 1
                    print(f'[erp_local] shadow 读飞书自动编号失败: {e}', flush=True)
            return {k: v for k, v in got.items() if v}
        if rt.kind == 'create':
            rec = data.get('record') or {}
            eng.create(rt.table_id, (body or {}).get('fields') or {}, record_id=rec.get('record_id'),
                       autos=autos_of(rec))
        elif rt.kind == 'batch_create':
            recs = data.get('records') or []
            eng.create_many(rt.table_id, [r.get('fields') or {} for r in (body or {}).get('records') or []],
                            [r.get('record_id') for r in recs], [autos_of(r) for r in recs])
        elif rt.kind == 'update':
            eng.update(rt.table_id, rt.arg, (body or {}).get('fields') or {})
        elif rt.kind == 'batch_update':
            eng.update_many(rt.table_id, [(r.get('record_id'), r.get('fields') or {})
                                          for r in (body or {}).get('records') or []])
        elif rt.kind == 'delete':
            eng.delete(rt.table_id, rt.arg)
        elif rt.kind == 'batch_delete':
            eng.delete_many(rt.table_id, (body or {}).get('records') or [])
        elif rt.kind == 'field_update':
            eng.set_select_options(rt.table_id, rt.arg, (((body or {}).get('property') or {}).get('options')) or [])
        stats[f'shadow:{name}:{rt.kind}'] += 1
    except M.FieldError as e:
        stats[f'shadow:{name}:fail'] += 1
        print(f'[erp_local] shadow {name} {rt.kind} 没写进 Supabase: {e.code} {e.msg}', flush=True)
    except Exception:
        stats[f'shadow:{name}:exception'] += 1
        traceback.print_exc()


# ---------------- 附件 ----------------

def _multipart(req):
    """上传请求(multipart/form-data)→ ({字段: 文本}, (文件名, 字节, 类型))"""
    ctype = req.headers.get('Content-Type') or ''
    body = req.body if isinstance(req.body, bytes) else (req.body or '').encode('utf-8')
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b'Content-Type: ' + ctype.encode('latin-1') + b'\r\n\r\n' + body)
    form, file = {}, None
    for part in msg.iter_parts():
        name = part.get_param('name', header='content-disposition')
        if part.get_filename() is not None or name == 'file':
            file = (part.get_filename() or '', part.get_payload(decode=True) or b'', part.get_content_type())
        elif name:
            form[name] = (part.get_payload(decode=True) or b'').decode('utf-8', 'replace')
    return form, file


def after_upload(req, resp, store=None):
    """附件照旧传飞书;传成功后记下 file_token 的名称、大小、类型,并在 erp-files 桶存一份"""
    store = store or engine().store
    try:
        j = resp.json()
        tok = ((j.get('data') or {}).get('file_token')) if j.get('code') == 0 else None
        form, file = _multipart(req)
        if not tok or form.get('parent_node') != APP or not file:
            return
        name, data, mime = file
        name = form.get('file_name') or name
        mime = mime if mime and mime != 'application/octet-stream' else (mime or '')
        path = fm.storage_path('upload', tok, name)
        try:
            store.upload(BUCKET, path, data, mime)
            stored = path
        except Exception as e:
            print(f'[erp_local] 附件存桶失败 {tok}: {e}', flush=True)
            stored = None
        store.save_file({'file_token': tok, 'name': name, 'size': len(data), 'mime': mime, 'bucket': BUCKET,
                         'storage_path': stored, 'created_at': datetime.now(CN).isoformat()})
        stats['files:upload_recorded'] += 1
    except Exception:
        stats['files:upload_error'] += 1
        traceback.print_exc()


def local_upload(req, store=None):
    """Handle ERP attachments without a Feishu request; non-ERP uploads pass through."""
    store = store or engine().store
    try:
        form, file = _multipart(req)
        if form.get('parent_node') != APP:
            return None
        if not file:
            raise F.AttachmentError('未收到附件文件')
        name, data, mime = file
        registered = F.save_attachment(store, form.get('file_name') or name, data, mime)
        stats['files:upload_local'] += 1
        return _response(req, 200, {'code': 0, 'msg': 'success', 'data': registered})
    except F.AttachmentError as exc:
        return _response(req, 400, {'code': M.E_ATTACH, 'msg': str(exc)})
    except Exception:
        stats['files:upload_error'] += 1
        traceback.print_exc()
        return _response(req, 503, {'code': M.E_ATTACH, 'msg': '私有附件存储失败，未创建文件引用'})


def local_download(req, store=None):
    """Resolve ERP file tokens privately; missing migration never silently reads Feishu."""
    store = store or engine().store
    u = urlparse(req.url)
    if u.hostname != FEISHU_HOST:
        return None
    extra = parse_qs(u.query).get('extra', [''])[0]
    erp_context = any(tid in extra for tid in set(LOCAL) | set(EXTERNAL))
    owned = erp_context
    try:
        if u.path == '/open-apis/drive/v1/medias/batch_get_tmp_download_url':
            toks = parse_qs(u.query).get('file_tokens') or []
            known = store.files(toks)
            owned = owned or bool(known)
            # Non-ERP apps still own their tokens. Native ERP tokens and tokens in
            # the migrated ERP index must never escape to a remote fallback.
            erp_request = erp_context or any(t.startswith(F.NATIVE_PREFIX) or t in known for t in toks)
            if not erp_request:
                return None
            urls = [{'file_token': t, 'tmp_download_url': F.signed_attachment_url(store, t)} for t in toks]
            stats['files:tmp_url_local'] += 1
            return _response(req, 200, {'code': 0, 'msg': 'success', 'data': {'tmp_download_urls': urls}})
        m = re.fullmatch(r'/open-apis/drive/v1/medias/([^/]+)/download', u.path)
        if m and req.method == 'GET':
            r = store.files([m.group(1)]).get(m.group(1))
            owned = owned or r is not None
            if not r and not erp_context and not m.group(1).startswith(F.NATIVE_PREFIX):
                return None
            data, mime = F.download_attachment(store, m.group(1))
            stats['files:download_local'] += 1
            return _response(req, 200, raw=data, content_type=mime)
    except F.AttachmentError as exc:
        stats['files:migration_missing'] += 1
        return _response(req, 404, {'code': M.E_ATTACH, 'msg': str(exc)})
    except Exception:
        stats['files:download_error'] += 1
        traceback.print_exc()
        if owned or F.NATIVE_PREFIX in u.path or F.NATIVE_PREFIX in u.query:
            return _response(req, 503, {'code': M.E_ATTACH, 'msg': '私有附件存储暂不可用，请稍后重试'})
    return None


# ---------------- requests 发送口 ----------------

_orig_send = None


def install():
    """开关打开时在 requests 发送口装拦截。不打开就不装(原来的行为一点不变)。返回是否装了。"""
    global _orig_send
    if mode() == 'off' or _orig_send is not None:
        return False
    _orig_send = HTTPAdapter.send
    HTTPAdapter.send = _send
    print(f'[erp_local] ERP_TABLES_WRITE={mode()}:已接管 {len(LOCAL)} 张出货链表的飞书请求', flush=True)
    return True


def uninstall():
    global _orig_send
    if _orig_send is not None:
        HTTPAdapter.send = _orig_send
        _orig_send = None


def _send(adapter, req, *args, **kwargs):
    send = functools.partial(_orig_send, adapter, req, *args, **kwargs)
    m = mode()
    if getattr(_tls, 'bypass', False) or m == 'off':
        return send()
    try:
        rt = route_of(req.method, req.url)
    except Exception:
        rt = None
    if rt is not None:
        if m == 'local':
            status, body = handle(rt, _json_body(req))
            return _response(req, status, body)
        resp = send()
        if rt.is_write and not kwargs.get('stream'):
            try:
                shadow_apply(rt, _json_body(req), resp.json(), auth=req.headers.get('Authorization'))
            except Exception:
                traceback.print_exc()
        return resp
    path = urlparse(req.url).path if urlparse(req.url).hostname == FEISHU_HOST else ''
    if m == 'local':
        local = local_download(req)
        if local is not None:
            return local
    if path == '/open-apis/drive/v1/medias/upload_all':
        if m == 'local':
            uploaded = local_upload(req)
            if uploaded is not None:
                return uploaded
        resp = send()
        after_upload(req, resp)
        return resp
    if m == 'local' and path == '/open-apis/auth/v3/tenant_access_token/internal':
        try:
            resp = send()
            j = resp.json() or {}
            if resp.status_code < 500 and j.get('code') == 0:
                return resp
            why = f"HTTP {resp.status_code} code={j.get('code')} msg={j.get('msg')}"
        except Exception as e:
            why = f'{type(e).__name__}: {e}'
        print(f'[erp_local] 飞书token不可用，ERP本地请求继续使用占位token: {why}', flush=True)
        stats['auth:offline_token'] += 1
        return _response(req, 200, {'code': 0, 'msg': 'ok', 'tenant_access_token': OFFLINE_TOKEN, 'expire': 60})
    return send()


# ---------------- 种子:从飞书整表拷进 Supabase ----------------

def seed(store=None, log=print, fetch_fields=None, fetch_records=None, force=False):
    """把 8 张表的字段定义和全部记录从飞书拷进 Supabase(覆盖),外部表只拷字段定义。
    local 模式下不许跑(会把只在 Supabase 的新记录标成已删),除非 force(W2-3 切换时,飞书已冻结)。"""
    if mode() == 'local' and not force:
        raise RuntimeError('local 模式下不能重新种子(Supabase 已为准);确需要先把开关改回 shadow')
    store = store or engine().store
    t0 = time.time()
    with bypass():
        tok = None
        if fetch_fields is None or fetch_records is None:
            tok = fm._token()
        fetch_fields = fetch_fields or (lambda tid: fm._paged(f'bitable/v1/apps/{APP}/tables/{tid}/fields', tok))
        fetch_records = fetch_records or (lambda tid: fm.list_records(tid, tok))
        names = {**LOCAL, **EXTERNAL}
        for tid, name in names.items():
            fields = fetch_fields(tid)
            if tid in LOCAL:
                M.check_supported(M.Table(tid, name, fields))
            store.save_schema(tid, name, fields)
        tables = store.schemas(force=True)
        summary = {}
        now_iso = datetime.now(CN).isoformat()
        for tid, name in LOCAL.items():
            t = tables[tid]
            recs = fetch_records(tid)
            seen, files, rows = set(), {}, []
            for pos, rec in enumerate(recs):
                seen.add(rec['record_id'])
                rows.append({'table_id': tid, 'record_id': rec['record_id'],
                             'fields': M.from_feishu(t, rec.get('fields') or {}),
                             'created_time': int(rec.get('created_time') or 0),
                             'last_modified_time': int(rec.get('last_modified_time') or rec.get('created_time') or 0),
                             'created_by': rec.get('created_by'), 'last_modified_by': rec.get('last_modified_by'),
                             'pos': pos + 1, 'deleted_at': None})
                for _, a in fm.attachments_of(rec.get('fields')):
                    files[a['file_token']] = a
            store.insert_many(rows)
            stale = [r['record_id'] for r in store.rows(tid) if r['record_id'] not in seen]
            for rid in stale:
                store.patch(tid, rid, {'deleted_at': now_iso})
            # 自动编号接着飞书往下发:取飞书现有 + 副本里已删记录的最大号
            gone = [r for r in store.mirror_rows(tid, deleted=True) if r.get('deleted_at')]
            for f in t.auto_fields():
                vals = [M.autonumber_seq((r.get('fields') or {}).get(f['field_name'])) for r in recs + gone]
                store.set_seq_floor(tid, f['field_name'], max(vals or [0]))
            # 附件:记下名称大小;副本已转存的,下载就用副本那份
            mf = {}
            if files:
                got = store.sb.table('feishu_mirror_file').select('file_token,storage_path') \
                    .in_('file_token', list(files)).execute().data or []
                mf = {r['file_token']: r.get('storage_path') for r in got}
            store.save_files([{'file_token': tok_, 'name': a.get('name'), 'size': a.get('size'), 'mime': a.get('type'),
                               'bucket': fm.BUCKET if mf.get(tok_) else BUCKET, 'storage_path': mf.get(tok_),
                               'created_at': now_iso} for tok_, a in files.items()])
            summary[name] = {'records': len(recs), 'marked_deleted': len(stale), 'files': len(files),
                             'files_in_storage': sum(1 for x in files if mf.get(x))}
            log(f'[erp_local] 种子 {name}: {summary[name]}')
    engine().external.forget()
    _last['seed'] = {'at': datetime.now(CN).isoformat(), 'seconds': round(time.time() - t0, 1), 'tables': summary}
    return _last['seed']


# ---------------- 对账:飞书副本 vs Supabase ----------------

def compare(eng=None, limit=20):
    """逐表逐字段比对飞书副本(feishu_mirror,飞书为准时的真值)和 Supabase 组装出的读出格式"""
    eng = eng or engine()
    ctx = eng.context()
    out, total = {}, 0
    for tid, name in LOCAL.items():
        t = eng.store.schemas().get(tid)
        if not t:
            out[name] = {'error': '没有表结构(还没跑种子)'}
            total += 1
            continue
        fe = {r['record_id']: r.get('fields') or {} for r in eng.store.mirror_rows(tid)}
        lo = {r['record_id']: r for r in eng.store.rows(tid)}
        diffs = Counter()
        examples = []
        for rid in fe.keys() & lo.keys():
            got = M.assemble(t, lo[rid]['fields'], ctx)
            for k in set(got) | set(fe[rid]):
                if not M.same_fields(got.get(k), fe[rid].get(k)):
                    diffs[k] += 1
                    if len(examples) < limit:
                        examples.append({'record_id': rid, 'field': k, 'feishu': fe[rid].get(k), 'local': got.get(k)})
        miss, extra = sorted(fe.keys() - lo.keys()), sorted(lo.keys() - fe.keys())
        n = sum(diffs.values()) + len(miss) + len(extra)
        total += n
        out[name] = {'feishu': len(fe), 'local': len(lo), 'missing_local': len(miss), 'extra_local': len(extra),
                     'field_diffs': dict(diffs), 'examples': examples, 'missing_ids': miss[:limit],
                     'extra_ids': extra[:limit]}
    res = {'at': datetime.now(CN).isoformat(), 'differences': total, 'tables': out}
    _last['compare'] = {'at': res['at'], 'differences': total,
                        'tables': {k: v if 'error' in v else
                                   {**{x: v[x] for x in ('feishu', 'local', 'missing_local', 'extra_local')},
                                    'field_diffs': sum(v['field_diffs'].values())} for k, v in out.items()}}
    return res


# ---------------- 接口 ----------------

erp_local_bp = Blueprint('erp_local', __name__)


def _admin():
    from md_write_api import actor
    from role_api import is_admin
    who = actor()
    if not is_admin(who):
        raise PermissionError('只有管理员能看')
    return who


def _admin_endpoint(fn):
    @functools.wraps(fn)
    def wrapped(*a, **kw):
        try:
            _admin()
        except PermissionError as e:
            return jsonify(success=False, error=str(e)), 401
        except Exception as e:
            return jsonify(success=False, error=f'{type(e).__name__}: {e}'[:200]), 503
        try:
            return fn(*a, **kw)
        except Exception as e:
            traceback.print_exc()
            return jsonify(success=False, error=f'{type(e).__name__}: {e}'[:300]), 500
    return wrapped


@erp_local_bp.route('/api/erp/local/status', methods=['GET'])
def local_status():
    """不含业务数据:开关、计数、最近一次种子 / 对账的条数"""
    return jsonify(success=True, mode=mode(), installed=_orig_send is not None, tables=list(LOCAL.values()),
                   stats=dict(stats), seed=_last.get('seed'), compare=_last.get('compare'))


@erp_local_bp.route('/api/erp/local/compare', methods=['GET'])
@_admin_endpoint
def local_compare():
    return jsonify(success=True, mode=mode(), **compare(limit=int(request.args.get('limit') or 20)))


@erp_local_bp.route('/api/erp/local/seed', methods=['POST'])
@_admin_endpoint
def local_seed():
    return jsonify(success=True, mode=mode(), **seed())
