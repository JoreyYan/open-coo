# -*- coding: utf-8 -*-
"""飞书 ERP 全量镜像(切换到 Supabase 的第 0 步)

只镜像,不切读写:飞书仍是权威,现有代码的读写一行不改。这里只做一件事——
把还在用的飞书表整表复制到 Supabase(表结构见 sql/feishu_mirror.sql):

  feishu_mirror       每条飞书记录一行:原样字段 fields + 可读文本 fields_text + 关联 links
  feishu_mirror_file  附件索引;文件本身转存到私有桶 feishu-mirror
  feishu_mirror_run   每次运行的计数和错误

ERP_TABLES_WRITE=local 的业务表和 MASTER_AUTHORITY=md 的主数据不再同步；
原飞书镜像保留为切换前的归档，不能用 Supabase 自己组装的响应覆盖它。

安全规则:
  - 只读飞书;Supabase 只写上面三张表。
  - 内容没变的记录不重写(content_hash)。
  - 飞书里删掉的记录只打 deleted_at,不删行;一次"少了"太多(>20% 且 >5 条)视为读取异常,本次不标删除。
  - 飞书任何一页读失败,这张表本次整体跳过(不拿半张表去比)。

触发:inv_ledger_api 的 /api/erp/inv/daily-check(ERP 导航每 5 分钟轮询)顺带调用 kick():
整轮每 FEISHU_MIRROR_EVERY_HOURS(默认 1)小时;快轮每 FEISHU_MIRROR_MASTER_EVERY_MIN(默认 10)分钟,
快轮包括主数据 6 张表和出货链 8 张表(W2-1:页面读副本,副本要跟得上)。
ERP 写完出货链的表后,master_data.writes_tables 调 refresh_soon(),几秒内把那几张表整表刷一遍。
表还没建时自动跳过。

手动:
  python backend/feishu_mirror.py                  # dry-run:只读飞书,打印会写什么,不写库
  python backend/feishu_mirror.py --apply          # 跑一次(需要先执行 sql/feishu_mirror.sql)
  python backend/feishu_mirror.py --apply --tables 订单,仓库 --max-files 0
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import hashlib
import json
import os
import re
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone

import requests

_CN = timezone(timedelta(hours=8))
_APP = site_config.get('ERP_APP_TOKEN')
_API = 'https://open.feishu.cn/open-apis/'
BUCKET = 'feishu-mirror'

# 还在用的表:main 代码在读,且还没被 Supabase 取代。没列进来的(有意不镜像):
#   采购表 / 采购执行 —— 采购已切到 erp_po,飞书历史单另有 purchase_order 镜像(po_sync)
#   子件列表 —— BOM 已在 bom_library / bom_position
#   来料检验记录 —— 已由 iqc_inspection 取代
#   产品成本表 —— 3 条,5 个月没动
#   追单 / 交付计划(旧) / 物料建档 / 采购计划 —— 代码已经不用
MIRROR_TABLES = {
    site_config.get('CUSTOMER_TABLE_ID'): '客户列表',
    site_config.get('ADDRESS_TABLE_ID'): '客户收货地址',
    site_config.get('SELLER_TABLE_ID'): '出货主体',
    site_config.get('SUPPLIER_TABLE_ID'): '供应商建档',
    site_config.get('PRODUCT_TABLE_ID'): '产品型号',
    site_config.get('SUBITEM_TABLE_ID'): '子件建档',
    site_config.get('ORDER_TABLE_ID'): '订单',
    site_config.get('DELIVERY_TABLE_ID'): '交付计划批次',
    site_config.get('INVOICE_MASTER_ID'): 'INV出货单主表',
    site_config.get('INVOICE_DETAIL_ID'): 'INV出货明细',
    site_config.get('OUTBOUND_MASTER_ID'): '出库单头表',
    site_config.get('OUTBOUND_DETAIL_ID'): '出库记录',
    site_config.get('WAREHOUSE_TABLE_ID'): '仓库',
    site_config.get('QUOTE_TABLE_ID'): '报价记录表',
}

# 主数据(切 Supabase 第 1 步):master_data.py 从镜像读它们,所以刷得更勤
MASTER_TABLES = {k: v for k, v in MIRROR_TABLES.items()
                 if v in ('客户列表', '客户收货地址', '出货主体', '供应商建档', '产品型号', '子件建档')}

# 快轮(每 10 分钟)刷的表:主数据 + 出货链,也就是全部在用表
QUICK_TABLES = dict(MIRROR_TABLES)

EVERY_HOURS = float(os.getenv('FEISHU_MIRROR_EVERY_HOURS') or 1)
MASTER_EVERY_MIN = float(os.getenv('FEISHU_MIRROR_MASTER_EVERY_MIN') or 10)
MAX_FILES_PER_RUN = int(os.getenv('FEISHU_MIRROR_MAX_FILES') or 150)
DELETE_GUARD_RATIO = 0.2
DELETE_GUARD_MIN = 5
# 可读文本的生成规则一改,把版本号加一:所有行的指纹都会变,下次运行全部重写
FLATTEN_VERSION = '1'

DATE_TYPES = {5, 1001, 1002}   # 日期 / 创建时间 / 修改时间:毫秒 → 北京时间
LINK_TYPES = {18, 21}          # 单向 / 双向关联


class FeishuError(RuntimeError):
    pass


# ---------------- 飞书读取(只读,带重试) ----------------

def _retry(fn, tries=5):
    for i in range(tries):
        try:
            return fn()
        except (requests.RequestException, FeishuError, ValueError):
            if i == tries - 1:
                raise
            time.sleep(min(2 ** i, 20))


def _token():
    def get():
        r = requests.post(_API + 'auth/v3/tenant_access_token/internal',
                          json={'app_id': os.getenv('FEISHU_APP_ID'),
                                'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15).json()
        if not r.get('tenant_access_token'):
            raise FeishuError(f"飞书 token: code={r.get('code')} msg={r.get('msg')}")
        return r['tenant_access_token']
    return _retry(get)


def _get(path, token, params=None):
    def call():
        j = requests.get(_API + path, headers={'Authorization': f'Bearer {token}'},
                         params=params or {}, timeout=60).json()
        if j.get('code') != 0:
            raise FeishuError(f"{path}: code={j.get('code')} msg={j.get('msg')}")
        return j.get('data') or {}
    return _retry(call)


def _paged(path, token, params=None):
    """整表读取;任何一页失败都抛异常"""
    out, page = [], ''
    while True:
        p = dict(params or {}, page_size=500)
        if page:
            p['page_token'] = page
        d = _get(path, token, p)
        out += d.get('items') or []
        if not d.get('has_more'):
            return out
        page = d.get('page_token') or ''
        if not page:
            raise FeishuError(f'{path}: has_more 但没有 page_token')


def list_field_types(table_id, token):
    return {f.get('field_name'): f.get('type')
            for f in _paged(f'bitable/v1/apps/{_APP}/tables/{table_id}/fields', token)}


def list_records(table_id, token):
    return _paged(f'bitable/v1/apps/{_APP}/tables/{table_id}/records', token, {'automatic_fields': 'true'})


def download_file(token, table_id, file_token):
    """飞书多维表格附件下载要带 bitablePerm extra(同 outbound_api.download_outbound_pdf)"""
    extra = json.dumps({'bitablePerm': {'tableId': table_id, 'rev': 0}})
    d = _get('drive/v1/medias/batch_get_tmp_download_url', token, {'file_tokens': file_token, 'extra': extra})
    urls = d.get('tmp_download_urls') or []
    url = (urls[0] or {}).get('tmp_download_url') if urls else ''
    if url:
        r = requests.get(url, timeout=120)
        if r.status_code == 200 and r.content:
            return r.content
    r = requests.get(f'{_API}drive/v1/medias/{file_token}/download',
                     headers={'Authorization': f'Bearer {token}'}, params={'extra': extra}, timeout=120)
    if r.status_code != 200 or not r.content:
        raise FeishuError(f'下载附件 {file_token} 失败: HTTP {r.status_code}')
    return r.content


# ---------------- 纯函数:字段 → 镜像行 ----------------

def _ms_iso(ms):
    try:
        ms = int(ms)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000, _CN).isoformat()


def _is_segment(x):
    """富文本片段:{'text': .., 'type': 'text'|'url'|'mention'},不是关联/附件/人员"""
    return (isinstance(x, dict) and 'text' in x
            and not ({'record_ids', 'text_arr', 'file_token', 'link_record_ids'} & set(x)))


def _item_text(x):
    if x is None:
        return ''
    if isinstance(x, dict):
        if 'file_token' in x:
            return str(x.get('name') or '')
        if x.get('text_arr'):
            return ','.join(str(t) for t in x['text_arr'] if t not in (None, ''))
        for k in ('text', 'name', 'full_address'):
            if x.get(k) not in (None, ''):
                return str(x[k])
        return ''
    return str(x)


def flat(v, ftype=None):
    """飞书字段值 → 可读文本:同一段文字的片段直接拼接,多个值(多选/多个关联/多个附件/多人)用逗号分隔;
    日期类字段转北京时间 ISO;数字、布尔原样保留。原样数据始终在 fields 里。"""
    if v is None:
        return None
    if ftype in DATE_TYPES and isinstance(v, (int, float)) and not isinstance(v, bool):
        return _ms_iso(v)
    if isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, dict):
        if isinstance(v.get('value'), list) and 'type' in v:   # 查找引用 / 公式的包装
            return flat(v['value'], ftype)
        if 'link_record_ids' in v and not v.get('text'):
            return ''
        t = _item_text(v)
        return t if t or not v else json.dumps(v, ensure_ascii=False, sort_keys=True)
    if isinstance(v, list):
        if v and all(_is_segment(x) for x in v):
            return ''.join(str(x.get('text') or '') for x in v)
        return ','.join(t for t in (_item_text(x) for x in v) if t)
    return str(v)


def links_of(fields, ftypes):
    """关联字段 → record_id 数组"""
    out = {}
    for k, v in (fields or {}).items():
        items = v if isinstance(v, list) else [v]
        is_link = ftypes.get(k) in LINK_TYPES or any(
            isinstance(x, dict) and ('record_ids' in x or 'link_record_ids' in x) for x in items)
        if not is_link:
            continue
        ids = []
        for x in items:
            if isinstance(x, str):
                ids.append(x)
            elif isinstance(x, dict):
                ids += [r for r in (x.get('record_ids') or x.get('link_record_ids') or []) if isinstance(r, str)]
        out[k] = ids
    return out


def attachments_of(fields):
    """[(字段名, 附件项)];附件项有 file_token/name/size/type"""
    out = []
    for k, v in (fields or {}).items():
        if isinstance(v, list):
            out += [(k, x) for x in v if isinstance(x, dict) and x.get('file_token')]
    return out


def content_hash(fields):
    """字段指纹。附件的临时下载地址不算内容。"""
    def norm(v):
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items() if not (k in ('url', 'tmp_url') and 'file_token' in v)}
        if isinstance(v, list):
            return [norm(x) for x in v]
        return v
    raw = json.dumps(norm(fields or {}), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256((FLATTEN_VERSION + '|' + raw).encode('utf-8')).hexdigest()


def _who(u):
    if isinstance(u, dict) and u:
        return u.get('name') or u.get('en_name') or u.get('id') or None
    return None


def build_row(table_id, table_name, rec, ftypes, now_iso):
    fields = rec.get('fields') or {}
    return {
        'table_id': table_id,
        'record_id': rec['record_id'],
        'table_name': table_name,
        'fields': fields,
        'fields_text': {k: flat(v, ftypes.get(k)) for k, v in fields.items()},
        'links': links_of(fields, ftypes),
        'created_time': _ms_iso(rec.get('created_time')),
        'last_modified_time': _ms_iso(rec.get('last_modified_time')),
        'created_by': _who(rec.get('created_by')),
        'last_modified_by': _who(rec.get('last_modified_by')),
        'content_hash': content_hash(fields),
        'synced_at': now_iso,
        'deleted_at': None,
    }


def plan_table(table_id, table_name, records, ftypes, existing, now_iso, with_pos=False):
    """existing = {record_id: {'content_hash', 'deleted_at', ['feishu_pos']}}(镜像里已有的)。
    with_pos:镜像表有 feishu_pos 列时记下每条在飞书列表里的位置(读的时候按它排,和飞书顺序一致);
    内容没变、只是位置变了也要写(计 moved)。
    返回 (要 upsert 的行, 要标删除的 record_id, 计数, 删除保护提示或 None)"""
    upserts, seen = [], set()
    n = {'feishu': 0, 'new': 0, 'changed': 0, 'restored': 0, 'unchanged': 0, 'deleted': 0}
    if with_pos:
        n['moved'] = 0
    for rec in records:
        rid = rec.get('record_id')
        if not rid or rid in seen:
            continue
        seen.add(rid)
        pos = n['feishu']
        n['feishu'] += 1
        row = build_row(table_id, table_name, rec, ftypes, now_iso)
        if with_pos:
            row['feishu_pos'] = pos
        ex = existing.get(rid)
        if ex is None:
            n['new'] += 1
        elif ex.get('deleted_at'):
            n['restored'] += 1
        elif ex.get('content_hash') != row['content_hash']:
            n['changed'] += 1
        elif with_pos and ex.get('feishu_pos') != pos:
            n['moved'] += 1
        else:
            n['unchanged'] += 1
            continue
        upserts.append(row)
    alive = sum(1 for ex in existing.values() if not ex.get('deleted_at'))
    gone = sorted(rid for rid, ex in existing.items() if rid not in seen and not ex.get('deleted_at'))
    guard = None
    if gone and (not seen or len(gone) > max(DELETE_GUARD_MIN, DELETE_GUARD_RATIO * alive)):
        guard = (f'飞书这次比镜像少了 {len(gone)} 条(镜像在用 {alive} 条),超过保护阈值,'
                 f'本次不标删除,请人工核对')
        gone = []
    n['deleted'] = len(gone)
    return upserts, gone, n, guard


def storage_path(table_id, file_token, name):
    """桶内路径只用 ASCII:<表id>/<file_token><扩展名>;原文件名在 feishu_mirror_file.name"""
    ext = os.path.splitext(str(name or ''))[1].lower()
    if not re.fullmatch(r'\.[a-z0-9]{1,8}', ext):
        ext = ''
    return f'{table_id}/{file_token}{ext}'


# ---------------- Supabase 写入(只写三张镜像表) ----------------

def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _sb_retry(fn, tries=4):
    for i in range(tries):
        try:
            return fn()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 ** i)


def _read_all(sb, table, cols, table_id):
    out, off = [], 0
    while True:
        page = _sb_retry(lambda: sb.table(table).select(cols).eq('table_id', table_id)
                         .order(cols.split(',')[0]).range(off, off + 999).execute().data or [])
        out += page
        if len(page) < 1000:
            return out
        off += 1000


_pos = {'ok': None, 'at': 0.0}


def has_pos(sb):
    """镜像表有没有 feishu_pos 列(执行 sql/feishu_mirror_pos.sql 之后才有)。
    确认"没有"的结果缓存 1 小时;网络等其他错误不缓存,本次按"没有"处理。"""
    if _pos['ok'] is True or (_pos['ok'] is False and time.time() - _pos['at'] < 3600):
        return _pos['ok']
    try:
        sb.table('feishu_mirror').select('feishu_pos').limit(1).execute()
        _pos.update(ok=True, at=time.time())
    except Exception as e:
        if '42703' in str(e) or 'feishu_pos' in str(e):
            _pos.update(ok=False, at=time.time())
        return False
    return True


def existing_rows(sb, table_id, with_pos=False):
    cols = 'record_id,content_hash,deleted_at' + (',feishu_pos' if with_pos else '')
    return {r['record_id']: r for r in _read_all(sb, 'feishu_mirror', cols, table_id)}


def apply_table(sb, table_id, upserts, gone, now_iso):
    for i in range(0, len(upserts), 200):
        chunk = upserts[i:i + 200]
        _sb_retry(lambda: sb.table('feishu_mirror').upsert(chunk, on_conflict='table_id,record_id').execute())
    for i in range(0, len(gone), 200):
        ids = gone[i:i + 200]
        _sb_retry(lambda: sb.table('feishu_mirror').update({'deleted_at': now_iso, 'synced_at': now_iso})
                  .eq('table_id', table_id).in_('record_id', ids).execute())


def _upload(sb, path, data, mime):
    try:
        sb.storage.from_(BUCKET).upload(path, data, {'content-type': mime or 'application/octet-stream'})
    except Exception as e:
        if re.search(r'Duplicate|already exists|409', str(e)):
            return  # 上次传成功但没记上:当作成功
        raise


def sync_files(sb, token, table_id, records, budget, now_iso, download=None):
    """把还没转存的附件下载→上传桶→记索引。返回 (成功, 失败, 本次处理数, 待转存总数)"""
    download = download or download_file
    have ={r['file_token']: r for r in _read_all(sb, 'feishu_mirror_file', 'file_token,storage_path', table_id)}
    todo = []
    for rec in records:
        for fname, a in attachments_of(rec.get('fields')):
            if not (have.get(a['file_token']) or {}).get('storage_path'):
                todo.append((rec['record_id'], fname, a))
    ok = err = 0
    for rid, fname, a in todo[:max(budget, 0)]:
        row = {'file_token': a['file_token'], 'table_id': table_id, 'record_id': rid, 'field_name': fname,
               'name': a.get('name'), 'size': a.get('size'), 'mime': a.get('type'), 'synced_at': now_iso}
        try:
            data = download(token, table_id, a['file_token'])
            if a.get('size') and len(data) != int(a['size']):
                raise FeishuError(f"大小不符:飞书 {a['size']},下载到 {len(data)}")
            path = storage_path(table_id, a['file_token'], a.get('name'))
            _upload(sb, path, data, a.get('type'))
            row.update(storage_path=path, error=None)
            ok += 1
        except Exception as e:
            row.update(storage_path=None, error=f'{type(e).__name__}: {e}'[:300])
            err += 1
        _sb_retry(lambda: sb.table('feishu_mirror_file').upsert(row, on_conflict='file_token').execute())
    return ok, err, min(len(todo), max(budget, 0)), len(todo)


# ---------------- 一次运行 ----------------


def source_tables(tables):
    """Keep only Feishu-authoritative tables; native data must not overwrite its archive."""
    import erp_local
    import md_sync
    return {tid: name for tid, name in tables.items()
            if not erp_local.is_local(tid)
            and not (tid in MASTER_TABLES and md_sync.authority() == 'md')}

def run(trigger='manual', tables=None, sb=None, token=None, dry_run=False, max_files=None, log=None):
    """跑一次镜像。dry_run=True 时只读飞书和镜像表(镜像表不存在就当空),不写任何东西。"""
    log = log or (lambda *_: None)
    requested = tables if tables is not None else MIRROR_TABLES
    tables = source_tables(requested)
    if not tables:
        return {'ok': True, 'summary': {}, 'errors': [],
                'skipped': 'Supabase is authoritative; Feishu archive is frozen'}
    sb = sb or _sb()
    token = token or _token()
    budget = MAX_FILES_PER_RUN if max_files is None else max_files
    now_iso = datetime.now(_CN).isoformat()
    run_id = None
    if not dry_run:
        run_id = sb.table('feishu_mirror_run').insert({'trigger': trigger}).execute().data[0]['id']
    summary, errors = {}, []
    with_pos = has_pos(sb)
    try:
        for tid, name in tables.items():
            st = {}
            try:
                ftypes = list_field_types(tid, token)
                records = list_records(tid, token)
                try:
                    existing = existing_rows(sb, tid, with_pos)
                except Exception:
                    if not dry_run:
                        raise
                    existing = {}  # dry-run 时镜像表可能还没建
                upserts, gone, st, guard = plan_table(tid, name, records, ftypes, existing, now_iso, with_pos)
                st['files'] = sum(len(attachments_of(r.get('fields'))) for r in records)
                if guard:
                    st['guard'] = guard
                    errors.append(f'{name}: {guard}')
                if not dry_run:
                    apply_table(sb, tid, upserts, gone, now_iso)
                    if st['files'] and budget > 0:
                        f_ok, f_err, used, pending = sync_files(sb, token, tid, records, budget, now_iso)
                        budget -= used
                        st.update(files_new=f_ok, files_err=f_err, files_pending=pending - f_ok)
                        if f_err:
                            errors.append(f'{name}: {f_err} 个附件转存失败(下次重试)')
            except Exception as e:
                st['error'] = f'{type(e).__name__}: {e}'[:300]
                errors.append(f"{name}: {st['error']}")
            summary[name] = st
            log(name, st)
        # 主数据镜像刷完之后(出错不算这轮镜像失败):
        #   飞书为准(现在):把变化刷进 md_* 正式表(md_sync.sync),记在 summary['md_sync']
        #   正式表为准(MASTER_AUTHORITY=md):把待同步队列推到飞书(md_write.flush_outbox),
        #     再对一遍账(md_sync.drift,只报不改),记在 summary['md_outbox'] / summary['md_drift']
        if not dry_run:
            synced = [n for n in summary if n in MASTER_TABLES.values() and not summary[n].get('error')]
            if synced:
                import md_sync
                if md_sync.enabled():
                    try:
                        summary['md_sync'] = md_sync.sync(sb, synced)
                    except Exception as e:
                        summary['md_sync'] = {'error': f'{type(e).__name__}: {e}'[:300]}
                    log('md_sync', summary.get('md_sync'))
                else:
                    try:
                        import md_write
                        summary['md_outbox'] = md_write.flush_outbox(sb)
                    except Exception as e:
                        summary['md_outbox'] = {'error': f'{type(e).__name__}: {e}'[:300]}
                    try:
                        summary['md_drift'] = md_sync.drift(sb, synced)
                    except Exception as e:
                        summary['md_drift'] = {'error': f'{type(e).__name__}: {e}'[:300]}
                    log('md_outbox', summary.get('md_outbox'))
                    log('md_drift', summary.get('md_drift'))
    finally:
        if run_id is not None:
            try:
                sb.table('feishu_mirror_run').update({
                    'finished_at': datetime.now(_CN).isoformat(), 'ok': not errors,
                    'summary': summary, 'error': '; '.join(errors)[:2000] or None,
                }).eq('id', run_id).execute()
            except Exception:
                traceback.print_exc()
    return {'ok': not errors, 'summary': summary, 'errors': errors}


# ---------------- 后台触发(导航轮询顺带) ----------------

_lock = threading.Lock()
_state = {'checked_at': 0.0, 'off_until': 0.0}


_FRAC = re.compile(r'\.(\d+)')


def parse_ts(v):
    """数据库时间串 → 带时区的 datetime。
    线上跑的是 Python 3.9:fromisoformat 只认 3 位或 6 位小数秒,而 Postgres 会去掉末尾的 0
    (实测 '2026-10-23T09:32:18.29644+00:00'),直接解析抛 ValueError。这里先把小数补齐/截成 6 位。"""
    s = str(v).strip().replace('Z', '+00:00').replace(' ', 'T', 1)
    s = _FRAC.sub(lambda m: '.' + (m.group(1) + '000000')[:6], s, count=1)
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


_ts = parse_ts


def _is_full(trigger):
    """整轮(全部表)的运行:trigger 不带后缀;':quick' 是每 10 分钟的快轮(以前叫 ':master',只刷主数据),
    'write:refresh' 是 ERP 写完后刷几张表,':subset' 是手动挑表"""
    return ':' not in (trigger or '')


def due(runs, now_utc):
    """该跑哪一组:'all'(满 EVERY_HOURS 没跑整轮)/ 'master'(满 MASTER_EVERY_MIN 没刷主数据)/ None。
    runs = 最近的运行记录 [{'started_at', 'trigger'}](整轮也算刷过主数据)"""
    def age(pred):
        ts = [_ts(r['started_at']) for r in runs if r.get('started_at') and pred(r.get('trigger'))]
        return (now_utc - max(ts)).total_seconds() if ts else None
    a_full = age(_is_full)
    if a_full is None or a_full >= EVERY_HOURS * 3600:
        return 'all'
    a_master = age(lambda t: _is_full(t) or str(t).endswith((':quick', ':master')))
    if a_master is None or a_master >= MASTER_EVERY_MIN * 60:
        return 'master'
    return None


def table_fresh_at(sb, table_name, runs=None):
    """这张表最近一次成功同步完成的时间(UTC datetime);没有就 None。
    看运行记录:summary 里有这张表、且没有 error。"""
    runs = runs if runs is not None else (
        sb.table('feishu_mirror_run').select('started_at,finished_at,summary')
        .order('started_at', desc=True).limit(40).execute().data or [])
    for r in runs:
        st = (r.get('summary') or {}).get(table_name)
        if r.get('finished_at') and isinstance(st, dict) and not st.get('error'):
            return _ts(r['finished_at'])
    return None


def kick(trigger='daily-check'):
    """到点就起后台线程跑一次:整轮每 EVERY_HOURS 小时,主数据 6 张表每 MASTER_EVERY_MIN 分钟。
    绝不抛异常、不阻塞请求。镜像表还没建(sql 未执行)时一小时内不再尝试;
    其他意外错误打到日志里,照常 5 分钟后再试(以前一律静默停一小时,时间解析出错时主数据同步就再也没跑)。"""
    try:
        now = time.time()
        if now < _state['off_until'] or now - _state['checked_at'] < 300 or _lock.locked():
            return False
        _state['checked_at'] = now
        runs = (_sb().table('feishu_mirror_run').select('started_at,trigger')
                .order('started_at', desc=True).limit(30).execute().data or [])
        which = due(runs, datetime.now(timezone.utc))
        if not which:
            return False
        tables = MIRROR_TABLES if which == 'all' else QUICK_TABLES
        name = trigger if which == 'all' else f'{trigger}:quick'

        def _bg():
            if not _lock.acquire(blocking=False):
                return
            try:
                run(name, tables=tables)
            except Exception:
                traceback.print_exc()
            finally:
                _lock.release()
        threading.Thread(target=_bg, daemon=True).start()
        return True
    except Exception as e:
        if re.search(r'PGRST205|42P01|does not exist|schema cache', str(e)):
            _state['off_until'] = time.time() + 3600
        else:
            traceback.print_exc()
        return False


# ---------------- ERP 写完立即刷新(W2-1) ----------------
WRITE_DEBOUNCE_SEC = 2
_pending = set()
_pending_lock = threading.Lock()
_writer = {'busy': False}


def refresh_soon(*table_names):
    """ERP 写完这些表后调:几秒内在后台把它们从飞书整表刷进镜像。同一时间来的多次请求合并成一轮;
    正在跑的同步跑完再刷。绝不抛异常、不阻塞请求。"""
    try:
        ids = {tid for tid, n in source_tables(MIRROR_TABLES).items() if n in table_names}
        if not ids:
            return False
        with _pending_lock:
            _pending.update(ids)
            if _writer['busy']:
                return True
            _writer['busy'] = True
        threading.Thread(target=_drain, daemon=True).start()
        return True
    except Exception:
        traceback.print_exc()
        return False


def _drain():
    try:
        time.sleep(WRITE_DEBOUNCE_SEC)
        while True:
            with _pending_lock:
                if not _pending:
                    _writer['busy'] = False
                    return
                batch = {tid: MIRROR_TABLES[tid] for tid in sorted(_pending)}
                _pending.clear()
            got = _lock.acquire(timeout=900)
            try:
                run('write:refresh', tables=batch)
            except Exception:
                traceback.print_exc()
            finally:
                if got:
                    _lock.release()
    except Exception:
        traceback.print_exc()
        with _pending_lock:
            _writer['busy'] = False


def _main():
    import argparse
    import sys
    from pathlib import Path
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--apply', action='store_true', help='真正写镜像表(默认 dry-run)')
    ap.add_argument('--tables', help='只跑这些表(表名逗号分隔)')
    ap.add_argument('--max-files', type=int, help='本次最多转存几个附件')
    ap.add_argument('--env', default=str(Path(__file__).resolve().parents[1] / '.env'))
    a = ap.parse_args()
    if Path(a.env).exists():
        from dotenv import load_dotenv
        load_dotenv(a.env, override=False)
    tables = MIRROR_TABLES
    if a.tables:
        want = {t.strip() for t in a.tables.split(',') if t.strip()}
        tables = {k: v for k, v in MIRROR_TABLES.items() if v in want}
        if len(tables) != len(want):
            sys.exit(f'不认识的表名:{sorted(want - set(tables.values()))}')
    res = run('manual' if tables is MIRROR_TABLES else 'manual:subset', tables=tables,
              dry_run=not a.apply, max_files=a.max_files,
              log=lambda name, st: print(f'{name}: {st}'))
    print(('OK' if res['ok'] else 'ERRORS: ' + '; '.join(res['errors'])) + ('' if a.apply else '  (dry-run,没有写库)'))
    sys.exit(0 if res['ok'] else 1)


if __name__ == '__main__':
    _main()
