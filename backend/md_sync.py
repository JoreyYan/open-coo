# -*- coding: utf-8 -*-
"""飞书仍为准期间:把镜像里的主数据变化刷进 md_* 正式表(停用飞书多维表 · W1)

每轮镜像同步之后(feishu_mirror.run 调用)、以及 ERP 写完一条主数据刷新镜像之后(master_data.refresh 调用)跑。
  - 只写真的变了的行(按 md_model.data_cols 逐列比);新出现的记录新增。
  - 镜像里已删除 / 不在了的记录:正式表里标 active=false,不删行。一次要停用太多(>20% 且 >5 条)视为读取异常,本次不停用。
  - MASTER_AUTHORITY=md 时正式表独立为准,不再从镜像刷新或把正式表变化推回飞书;
    drift() 仅供显式检查历史镜像差异,不决定业务数据。
只写 md_* 六张表,不碰飞书,不碰其他表。ERP 写在 md_* 上的停用标记(disabled)和飞书里没有的列
(客户、供应商的备注)不在 md_model.data_cols 里,这里不会动它们。
"""
import os

import md_model as mm

SYNC_TABLES = set(mm.ORDER)
DEACTIVATE_GUARD_RATIO = 0.2
DEACTIVATE_GUARD_MIN = 5


def authority():
    return 'md' if (os.getenv('MASTER_AUTHORITY') or 'feishu').strip().lower() == 'md' else 'feishu'


def enabled():
    return authority() == 'feishu'


def _all(sb, table, cols, **eq):
    out, off = [], 0
    while True:
        q = sb.table(table).select(cols)
        for k, v in eq.items():
            q = q.eq(k, v)
        page = q.order('record_id' if table == 'feishu_mirror' else 'id').range(off, off + 999).execute().data or []
        out += page
        if len(page) < 1000:
            return out
        off += 1000


_MIRROR_COLS = 'record_id,fields,fields_text,links,created_time,last_modified_time,created_by,last_modified_by,deleted_at'
_MD_COLS = 'id,active,source,created_at,created_by,feishu_record_id,'


def plan(name, mirror_rows, md_rows):
    """→ (要 upsert 的行, 要停用的 id, 计数, 保护提示或 None)"""
    cols = mm.data_cols(name)
    current = {r['id']: r for r in md_rows}
    live = [r for r in mirror_rows if not r.get('deleted_at')]
    ups, n = [], {'mirror': len(live), 'new': 0, 'changed': 0, 'reactivated': 0, 'unchanged': 0, 'deactivated': 0}
    seen = set()
    for r in live:
        want = mm.to_md(name, r)
        seen.add(want['id'])
        cur = current.get(want['id'])
        if cur is None:
            n['new'] += 1
        elif cur.get('active') is False:
            n['reactivated'] += 1
        elif any(not mm.same_value(cur.get(c), want.get(c)) for c in cols):
            n['changed'] += 1
        else:
            n['unchanged'] += 1
            continue
        if cur is not None:   # 已有的行保留首次导入时的来源和创建信息
            for k in ('source', 'created_at', 'created_by'):
                want[k] = cur.get(k, want.get(k))
        want['active'] = True
        ups.append(want)
    alive = [rid for rid, r in current.items() if r.get('active') is not False]
    # 有飞书副本(feishu_record_id)却不在镜像里 = 飞书里删了。正式表独有的(还没建飞书副本)不算。
    gone = sorted(rid for rid in alive if rid not in seen and current[rid].get('feishu_record_id'))
    guard = None
    if gone and (not seen or len(gone) > max(DEACTIVATE_GUARD_MIN, DEACTIVATE_GUARD_RATIO * len(alive))):
        guard = f'镜像里少了 {len(gone)} 条(正式表在用 {len(alive)} 条),超过保护阈值,本次不停用'
        gone = []
    n['deactivated'] = len(gone)
    return ups, gone, n, guard


def _write(sb, name, ups, gone):
    table = mm.TARGET[name]
    for i in range(0, len(ups), 200):
        sb.table(table).upsert(ups[i:i + 200], on_conflict='id').execute()
    for i in range(0, len(gone), 200):
        sb.table(table).update({'active': False}).in_('id', gone[i:i + 200]).execute()


def sync(sb, names=None, dry_run=False):
    """按依赖顺序同步(客户先于地址和产品,供应商和产品先于子件)。返回 {表名: 计数}。"""
    if not enabled():
        return {'skipped': 'MASTER_AUTHORITY=md,正式表为准,不再从镜像刷'}
    out = {}
    for name in mm.ORDER:
        if names is not None and name not in names:
            continue
        try:
            mirror_rows = _all(sb, 'feishu_mirror', _MIRROR_COLS, table_id=mm.TABLE_ID[name])
            md_rows = _all(sb, mm.TARGET[name], _MD_COLS + ','.join(mm.data_cols(name)))
            ups, gone, n, guard = plan(name, mirror_rows, md_rows)
            if guard:
                n['guard'] = guard
            if not dry_run:
                _write(sb, name, ups, gone)
            out[name] = n
        except Exception as e:
            out[name] = {'error': f'{type(e).__name__}: {e}'[:300]}
    return out


def drift(sb, names=None):
    """正式表为准(MASTER_AUTHORITY=md)以后:正式表 vs 飞书副本(镜像)对账,只报告、不改任何东西。
      feishu_only   飞书里有、正式表没有(有人绕过 ERP 在飞书里新建了)
      different     两边不一样:还在待同步队列里的算 pending,其余是有人在飞书里改了或推送漏了
      feishu_gone   正式表记着飞书副本,飞书里却删了
    """
    pending = {}
    try:
        for r in _all_outbox_pending(sb):
            pending.setdefault(r['table_name'], set()).add(r['record_id'])
    except Exception as e:
        pending = {'_error': f'{type(e).__name__}: {e}'[:200]}
    out = {}
    for name in mm.ORDER:
        if names is not None and name not in names:
            continue
        try:
            mirror_rows = _all(sb, 'feishu_mirror', _MIRROR_COLS, table_id=mm.TABLE_ID[name])
            md_rows = _all(sb, mm.TARGET[name], _MD_COLS + ','.join(mm.data_cols(name)))
            known = {r['id'] for r in md_rows}
            ups, gone, n, guard = plan(name, mirror_rows, md_rows)
            waiting = pending.get(name, set()) if isinstance(pending, dict) else set()
            only = [u['id'] for u in ups if u['id'] not in known]
            diff = [u['id'] for u in ups if u['id'] in known]
            out[name] = {'feishu_only': len(only), 'different': len([i for i in diff if i not in waiting]),
                         'pending': len([i for i in diff if i in waiting]), 'feishu_gone': len(gone),
                         'samples': {'feishu_only': only[:5], 'different': [i for i in diff if i not in waiting][:5],
                                     'feishu_gone': gone[:5]}}
            if guard:
                out[name]['guard'] = guard
        except Exception as e:
            out[name] = {'error': f'{type(e).__name__}: {e}'[:300]}
    if '_error' in pending:
        out['outbox_error'] = pending['_error']
    return out


def _all_outbox_pending(sb):
    return sb.table('md_outbox').select('table_name,record_id').is_('done_at', 'null').limit(5000).execute().data or []


def sync_one(sb, table_id, record_id):
    """ERP 写完一条主数据、镜像刷新之后:只同步这一条"""
    name = mm.BY_TABLE_ID.get(table_id)
    if not name or not enabled():
        return None
    rows = (sb.table('feishu_mirror').select(_MIRROR_COLS).eq('table_id', table_id).eq('record_id', record_id)
            .limit(1).execute().data or [])
    if not rows:
        return None
    if rows[0].get('deleted_at'):
        sb.table(mm.TARGET[name]).update({'active': False}).eq('id', record_id).execute()
        return 'deactivated'
    cur = (sb.table(mm.TARGET[name]).select(_MD_COLS + ','.join(mm.data_cols(name)))
           .eq('id', record_id).limit(1).execute().data or [])
    ups, _, n, _ = plan(name, rows, cur)
    if ups:
        _write(sb, name, ups, [])
    return 'written' if ups else 'unchanged'
