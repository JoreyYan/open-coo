# -*- coding: utf-8 -*-
"""进销存影子账 Phase 1
飞书仍是唯一权威账本,现有读写路径一律不动。这里只做:
  1. sync : 仓库批次(入库) + 出库明细(出库) → Supabase 只追加流水(按 src_key 幂等 upsert)
           撤销([已撤销]标记)同步为 status=已冲销
  2. recon: 逐批次比对 飞书维护的 入库/出库/在库 vs 流水视图算出的数字,输出不一致清单
           不一致 = 同步缺口 或 飞书代码维护的汇总数字本身漂了(这正是要抓的)
  3. balance: 视图余额查询(给Phase 2切读做准备,现在不被任何页面使用)
切换接管等用户明确确认后另做(Phase 2)。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import requests
from master_data import reads_table
from datetime import datetime, timezone, timedelta
from flask import Blueprint, request, jsonify

inv_bp = Blueprint('inv_ledger', __name__)
_CN = timezone(timedelta(hours=8))
_APP = site_config.get('ERP_APP_TOKEN')
_T_WAREHOUSE = site_config.get('WAREHOUSE_TABLE_ID')
_T_OUT_MASTER = site_config.get('OUTBOUND_MASTER_ID')
_T_OUT_DETAIL = site_config.get('OUTBOUND_DETAIL_ID')
_T_MATERIAL = site_config.get('SUBITEM_TABLE_ID')   # 子件建档(物料档案,主字段=产品名称)
_REVOKED = '[已撤销]'


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _tok():
    r = requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                      json={'app_id': os.getenv('FEISHU_APP_ID'),
                            'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15)
    return r.json().get('tenant_access_token')


@reads_table('table_id')  # 查看类请求读 Supabase 副本(W2-1),保存类和后台任务照旧读飞书
def _list(table_id, token):
    out, page = [], ''
    while True:
        params = {'page_size': 500}
        if page:
            params['page_token'] = page
        r = requests.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{table_id}/records',
                         headers={'Authorization': f'Bearer {token}'}, params=params, timeout=60).json()
        data = r.get('data') or {}
        out += data.get('items') or []
        if not data.get('has_more'):
            break
        page = data.get('page_token') or ''
        if not page:
            break
    return out


def _txt(v):
    if isinstance(v, list):
        return ''.join(str(x.get('text') or '') if isinstance(x, dict)
                       else ('' if x is None else str(x)) for x in v)
    if isinstance(v, dict):
        return str(v.get('text') or '')
    return str(v) if v is not None else ''


def _num(v):
    try:
        if isinstance(v, list):
            v = _txt(v)
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _links(v):
    """兼容飞书link字段的各种形态: [{'record_ids':[...]}] / {'link_record_ids':[...]} / ['rec...']"""
    ids = []
    if isinstance(v, dict):
        v = v.get('link_record_ids') or v.get('record_ids') or []
    if isinstance(v, list):
        for x in v:
            if isinstance(x, str):
                ids.append(x)
            elif isinstance(x, dict):
                for rid in (x.get('record_ids') or x.get('link_record_ids') or []):
                    if isinstance(rid, str):
                        ids.append(rid)
    return ids


def _ms_iso(ms):
    try:
        ms = int(ms or 0)
        if ms <= 0:
            return None
        return datetime.fromtimestamp(ms / 1000, _CN).isoformat()
    except (TypeError, ValueError):
        return None


def _mat_name(mf):
    return _txt(mf.get('物料名称', '')) or _txt(mf.get('产品名称', ''))


def out_detail_no(f):
    """出库明细属于哪张出库单(明细表里三个字段历史上都用过)"""
    return _txt(f.get('出库编号', '')) or _txt(f.get('关联出库单号', '')) or _txt(f.get('出库单号', ''))


def out_party(customer='', supplier=''):
    """出库流水的 counterparty:出货=客户,其余(生产/委外发料等)=供应商,即领料方"""
    return (str(customer or '').strip() or str(supplier or '').strip())


def out_master_index(masters):
    """出库单号 → {'order_no': 主表「关联订单」(委外单号 WW-… 等), 'counterparty': 领料方}。
    同一单号出现多条主记录时,优先取未撤销的那条(撤销后重开过的单)。"""
    idx = {}
    for m in masters:
        f = m.get('fields', {})
        no = _txt(f.get('出库单号', '')).strip()
        if not no:
            continue
        revoked = _REVOKED in _txt(f.get('备注', ''))
        if no in idx and not idx[no]['_revoked']:
            continue
        idx[no] = {
            'order_no': _txt(f.get('关联订单', '')).strip(),
            'counterparty': out_party(_txt(f.get('客户', '')), _txt(f.get('供应商', ''))),
            '_revoked': revoked,
        }
    return idx


def _upsert_grouped(sb, table, rows, on_conflict, chunk=200):
    """按字段集合分组 upsert。
    supabase-py 批量 upsert 取整批字段的并集,某行缺的字段会被写成 NULL;
    入库行和出库行字段不同,混在一批里会互相把对方独有的列清空。"""
    groups = {}
    for r in rows:
        groups.setdefault(tuple(sorted(r)), []).append(r)
    for g in groups.values():
        for i in range(0, len(g), chunk):
            sb.table(table).upsert(g[i:i + chunk], on_conflict=on_conflict).execute()


def _run_sync(sb, token):
    """全量拉取→幂等upsert。返回 (batches原始行, n_in, n_out)"""
    batches = _list(_T_WAREHOUSE, token)
    masters = _list(_T_OUT_MASTER, token)
    details = _list(_T_OUT_DETAIL, token)
    mats = _list(_T_MATERIAL, token)
    mat_by_rid = {}
    for m in mats:
        f = m.get('fields', {})
        mat_by_rid[m.get('record_id')] = {
            'name': _mat_name(f),
            'zb': _txt(f.get('物料编号', '')),
        }
    out_idx = out_master_index(masters)
    # 已撤销的出库单号(主表备注标记) → 其明细全部冲销
    revoked_out = set()
    for m in masters:
        f = m.get('fields', {})
        if _REVOKED in _txt(f.get('备注', '')):
            no = _txt(f.get('出库单号', ''))
            if no:
                revoked_out.add(no)
    # ERP 自有批次的出库明细在飞书里没有「关联仓库批次」link,
    # 全量同步不能把已记在 erp: 批次上的出库冲成空,否则那批料永远出不掉
    keep_batch = {}
    try:
        for r_ in (sb.table('inv_movement').select('src_key,batch_record_id').eq('direction', 'out')
                   .like('batch_record_id', ERP_BATCH_PREFIX + '%').execute().data or []):
            keep_batch[r_['src_key']] = r_['batch_record_id']
    except Exception:
        pass
    rows = []
    n_in = n_out = 0
    for b in batches:
        f = b.get('fields', {})
        rid = b.get('record_id')
        if not rid:
            continue
        m_ids = _links(f.get('物料', []))
        mi = mat_by_rid.get(m_ids[0]) if m_ids else None
        revoked = _REVOKED in _txt(f.get('批次备注', '')) or _REVOKED in _txt(f.get('备注', ''))
        rows.append({
            'src_key': f'in:{rid}', 'direction': 'in',
            'qty': _num(f.get('入库数量', 0)),
            'happened_at': _ms_iso(f.get('入库时间')),
            'kind': '采购入库',
            'material': (mi or {}).get('name') or '',
            'material_code': (mi or {}).get('zb') or '',
            'material_record_id': m_ids[0] if m_ids else None,
            'batch_code': _txt(f.get('库存编码', '')),
            'batch_record_id': rid,
            'order_no': _txt(f.get('采购订单', '')) or _txt(f.get('关联采购订单', '')),
            'counterparty': _txt(f.get('供应商', '')),
            'unit_price': _num(f.get('入库单价', 0)) or None,
            'status': '已冲销' if revoked else '有效',
            'remark': _txt(f.get('批次备注', ''))[:300],
            'synced_at': datetime.now(_CN).isoformat(),
        })
        n_in += 1
    for d_ in details:
        f = d_.get('fields', {})
        rid = d_.get('record_id')
        if not rid:
            continue
        no = out_detail_no(f)
        b_ids = _links(f.get('关联仓库批次', []))
        m_ids = _links(f.get('物料', []))
        mi = mat_by_rid.get(m_ids[0]) if m_ids else None
        revoked = (no in revoked_out) or (_REVOKED in _txt(f.get('备注', '')))
        row = {
            'src_key': f'out:{rid}', 'direction': 'out',
            'qty': _num(f.get('出库数量', 0)),
            'happened_at': _ms_iso(f.get('出库日期')),
            'kind': '出库',
            'material': (mi or {}).get('name') or '',
            'material_code': (mi or {}).get('zb') or '',
            'material_record_id': m_ids[0] if m_ids else None,
            'batch_code': '',
            'batch_record_id': b_ids[0] if b_ids else keep_batch.get(f'out:{rid}'),
            'outbound_no': no,
            'status': '已冲销' if revoked else '有效',
            'remark': _txt(f.get('备注', ''))[:300],
            'synced_at': datetime.now(_CN).isoformat(),
        }
        # 关联订单(委外单号)+领料方跟着主表走;主表没读到就不带这两列,保留双写写进去的值
        om = out_idx.get(no)
        if om:
            row['order_no'] = om['order_no']
            row['counterparty'] = om['counterparty']
        rows.append(row)
        n_out += 1
    _upsert_grouped(sb, 'inv_movement', rows, 'src_key')
    # 存:刷新库存表(飞书三数 vs 流水三数并排 + 库位)
    bal = {r['batch_record_id']: r for r in
           sb.table('inv_batch_balance').select('*').execute().data or []}
    loc_by_mat = {}
    try:
        for lr in sb.table('stock_location').select('material_key,location').execute().data or []:
            loc_by_mat[lr.get('material_key')] = lr.get('location')
    except Exception:
        pass
    stock_rows = []
    for b in batches:
        f = b.get('fields', {})
        rid = b.get('record_id')
        if not rid:
            continue
        m_ids = _links(f.get('物料', []))
        mi = mat_by_rid.get(m_ids[0]) if m_ids else None
        revoked = _REVOKED in _txt(f.get('批次备注', '')) or _REVOKED in _txt(f.get('备注', ''))
        lg = bal.get(rid) or {}
        fe = (_num(f.get('入库数量', 0)), _num(f.get('出库数量', 0)), _num(f.get('在库数量', 0)))
        lgv = (float(lg.get('qty_in') or 0), float(lg.get('qty_out') or 0), float(lg.get('qty_stock') or 0))
        stock_rows.append({
            'batch_record_id': rid,
            'batch_code': _txt(f.get('库存编码', '')),
            'material': (mi or {}).get('name') or '',
            'material_code': (mi or {}).get('zb') or '',
            'material_record_id': m_ids[0] if m_ids else None,
            'order_no': _txt(f.get('采购订单', '')) or _txt(f.get('关联采购订单', '')),
            'counterparty': _txt(f.get('供应商', '')),
            'received_at': _ms_iso(f.get('入库时间')),
            'unit_price': _num(f.get('入库单价', 0)) or None,
            'feishu_qty_in': fe[0], 'feishu_qty_out': fe[1], 'feishu_qty_stock': fe[2],
            'ledger_qty_in': lgv[0], 'ledger_qty_out': lgv[1], 'ledger_qty_stock': lgv[2],
            # 撤销的批次:飞书「入库数量」保留原值作历史,流水入库已冲销为 0,
            # 只比出库和在库(与 _do_recon 跳过撤销批次的口径一致,否则撤销批次全挂成不一致)
            'in_sync': all(abs(a - b_) <= 1e-6 for a, b_ in (zip(fe[1:], lgv[1:]) if revoked else zip(fe, lgv))),
            'revoked': revoked,
            'location': loc_by_mat.get(m_ids[0]) if m_ids else None,
            'remark': _txt(f.get('批次备注', ''))[:300],
            'updated_at': datetime.now(_CN).isoformat(),
        })
    for i in range(0, len(stock_rows), 200):
        sb.table('inv_stock').upsert(stock_rows[i:i + 200], on_conflict='batch_record_id').execute()
    _refresh_erp_stock(sb)
    return batches, n_in, n_out


@inv_bp.route('/api/erp/inv/sync', methods=['POST', 'GET'])
def inv_sync():
    try:
        sb = _sb()
        _, n_in, n_out = _run_sync(sb, _tok())
        return jsonify({'success': True, 'n_in': n_in, 'n_out': n_out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _do_recon(do_fix=False):
    """同步+逐批次对账的共用实现(接口和每日自动触发都走这里)"""
    sb = _sb()
    batches, n_in, n_out = _run_sync(sb, _tok())
    if True:  # 保持原缩进层级
        bal = {r['batch_record_id']: r for r in
               sb.table('inv_batch_balance').select('*').execute().data or []}
        mism, fixes = [], []
        n_checked = 0
        run_tag = datetime.now(_CN).strftime('%Y%m%d%H%M%S')
        for b in batches:
            f = b.get('fields', {})
            rid = b.get('record_id')
            if _REVOKED in _txt(f.get('批次备注', '')) or _REVOKED in _txt(f.get('备注', '')):
                continue
            n_checked += 1
            fe = (_num(f.get('入库数量', 0)), _num(f.get('出库数量', 0)), _num(f.get('在库数量', 0)))
            lg_row = bal.get(rid) or {}
            lg = (float(lg_row.get('qty_in') or 0), float(lg_row.get('qty_out') or 0),
                  float(lg_row.get('qty_stock') or 0))
            if any(abs(a - b_) > 1e-6 for a, b_ in zip(fe, lg)):
                mism.append({'batch': _txt(f.get('库存编码', '')), 'rid': rid,
                             'material': lg_row.get('material') or '',
                             'feishu_in_out_stock': list(fe), 'ledger_in_out_stock': list(lg)})
                if do_fix:
                    # 入库侧/出库侧分别对齐(负数qty=冲减),在库=入-出 自动跟着对上
                    d_in, d_out = fe[0] - lg[0], fe[1] - lg[1]
                    for delta, direction, side in ((d_in, 'in', '入库侧'), (d_out, 'out', '出库侧')):
                        if abs(delta) > 1e-6:
                            fixes.append({
                                'src_key': f'adj:{direction}:{rid}:{run_tag}',
                                'direction': direction, 'qty': delta,
                                'happened_at': datetime.now(_CN).isoformat(),
                                'kind': '对齐调整(吸收飞书手改/盘点)',
                                'material': lg_row.get('material') or '',
                                'material_code': lg_row.get('material_code') or '',
                                'material_record_id': lg_row.get('material_record_id'),
                                'batch_code': _txt(f.get('库存编码', '')),
                                'batch_record_id': rid,
                                'status': '有效', 'source': 'recon-fix',
                                'remark': f'{side} 飞书{fe[0] if direction=="in" else fe[1]:g} vs 流水{lg[0] if direction=="in" else lg[1]:g}',
                            })
        if fixes:
            for i in range(0, len(fixes), 200):
                sb.table('inv_movement').upsert(fixes[i:i + 200], on_conflict='src_key').execute()
        sb.table('inv_sync_log').insert({
            'n_in': n_in, 'n_out': n_out, 'mismatches': len(mism),
            'detail': mism[:100],
            'note': f'checked {n_checked} active batches' + (f'; fixed {len(fixes)} adjustments' if fixes else ''),
        }).execute()
        return {'success': True, 'n_in': n_in, 'n_out': n_out,
                'checked': n_checked, 'mismatch_count': len(mism),
                'fixed': len(fixes), 'mismatches': mism}


@inv_bp.route('/api/erp/inv/recon', methods=['GET'])
def inv_recon():
    """先同步再逐批次对账:飞书维护的 入库/出库/在库 vs 流水视图。
    差异即问题(同步缺口或飞书汇总漂账)。?fix=1 时插入对齐调整流水吸收差异
    (Phase 1 飞书是权威,流水必须向飞书收敛;每笔调整可追溯)"""
    try:
        return jsonify(_do_recon(request.args.get('fix') == '1'))
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------- 每日对账(导航轮询顺带触发,无需额外基础设施) ----------
_daily_guard = {'date': None}


def _cn_date(ts):
    """ran_at(UTC 存储)换成北京时间日期。直接截前 10 位是 UTC 日期:
    北京 0~8 点跑的那次会被当成"昨天",当天每个进程/每次重启都再跑一遍"""
    try:
        from feishu_mirror import parse_ts   # 线上 Python 3.9 解析不了 5 位小数秒,统一用它
        return parse_ts(ts).astimezone(_CN).strftime('%Y-%m-%d')
    except (TypeError, ValueError):
        return str(ts or '')[:10]


@inv_bp.route('/api/erp/inv/daily-check', methods=['GET'])
def inv_daily_check():
    """今天还没跑过对账 → 后台线程跑一次;返回最近一次结果摘要(双写漂移监控)"""
    # 飞书全量镜像(切 Supabase 第 0 步):到点就后台跑一次;kick 自己吞掉所有异常,和对账互不影响
    try:
        from feishu_mirror import kick
        kick('daily-check')
    except Exception:
        pass
    try:
        sb = _sb()
        logs = sb.table('inv_sync_log').select('ran_at,mismatches,n_in,n_out,note') \
            .order('ran_at', desc=True).limit(1).execute().data or []
        last = logs[0] if logs else None
        today = datetime.now(_CN).strftime('%Y-%m-%d')
        stale = not last or _cn_date(last.get('ran_at')) < today
        if stale and _daily_guard.get('date') != today:
            _daily_guard['date'] = today
            import threading

            def _run():
                try:
                    _do_recon(False)
                except Exception:
                    import traceback; traceback.print_exc()
                # 采购镜像对账也每日一次(同一触发,备份健康度一起盯)
                try:
                    from po_sync import recon_mirror
                    recon_mirror()
                except Exception:
                    import traceback; traceback.print_exc()
            threading.Thread(target=_run, daemon=True).start()
        return jsonify({'success': True, 'last': last, 'triggered': bool(stale)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 200


# ---------- 双写钩子(飞书路径成功后调用;绝不抛异常,失败只打日志不影响主流程) ----------

def _ledger_upsert(row):
    try:
        row.setdefault('source', 'erp')
        row.setdefault('status', '有效')
        row['synced_at'] = datetime.now(_CN).isoformat()
        _sb().table('inv_movement').upsert(row, on_conflict='src_key').execute()
    except Exception:
        import traceback; traceback.print_exc()


def ledger_inbound(batch_rid, qty, batch_code='', happened_ms=None, material_record_id=None,
                   order_no='', counterparty='', unit_price=None, remark='', kind='采购入库'):
    """入库双写:飞书批次建好后调用(src_key与sync一致,后续sync会补全/纠正字段)"""
    _ledger_upsert({
        'src_key': f'in:{batch_rid}', 'direction': 'in', 'qty': float(qty or 0),
        'happened_at': _ms_iso(happened_ms) or datetime.now(_CN).isoformat(),
        'kind': kind, 'batch_code': batch_code or '', 'batch_record_id': batch_rid,
        'material_record_id': material_record_id,
        'order_no': order_no or '', 'counterparty': counterparty or '',
        'unit_price': unit_price, 'remark': (remark or '')[:300],
    })


def ledger_outbound(detail_rid, qty, outbound_no='', happened_ms=None,
                    batch_record_id=None, material_record_id=None, remark='',
                    order_no='', counterparty=''):
    """出库双写:飞书出库明细建好后逐条调用。
    order_no = 出库主表「关联订单」(委外发料时是委外单号 WW-…),counterparty = 领料方(out_party)"""
    _ledger_upsert({
        'src_key': f'out:{detail_rid}', 'direction': 'out', 'qty': float(qty or 0),
        'happened_at': _ms_iso(happened_ms) or datetime.now(_CN).isoformat(),
        'kind': '出库', 'outbound_no': outbound_no or '',
        'batch_record_id': batch_record_id, 'material_record_id': material_record_id,
        'order_no': str(order_no or '').strip(), 'counterparty': str(counterparty or '').strip(),
        'remark': (remark or '')[:300],
    })


def ledger_revoke_inbound(batch_rid):
    """入库撤销双写:流水置已冲销"""
    try:
        _sb().table('inv_movement').update({'status': '已冲销'}) \
            .eq('src_key', f'in:{batch_rid}').execute()
    except Exception:
        import traceback; traceback.print_exc()


def ledger_revoke_outbound(outbound_no, order_no='', counterparty=''):
    """出库撤销双写:该出库单全部明细流水置已冲销。
    同时带上关联订单/领料方(只在有值时写):老流水可能还没补这两列,
    冲销后的流水也要能按委外单查到"发过、又撤了"。"""
    try:
        if not str(outbound_no or '').strip():
            return  # 空单号会把所有 outbound_no='' 的流水一起冲掉
        upd = {'status': '已冲销'}
        if str(order_no or '').strip():
            upd['order_no'] = str(order_no).strip()
        if str(counterparty or '').strip():
            upd['counterparty'] = str(counterparty).strip()
        _sb().table('inv_movement').update(upd) \
            .eq('outbound_no', outbound_no).eq('direction', 'out').execute()
    except Exception:
        import traceback; traceback.print_exc()


# ---------- ERP 自有批次:不建飞书仓库记录,只在 Supabase 记账 ----------
# 用途:返修回货这类"飞书那边没有对应单据"的入库。批次键 = 'erp:<批次号>',
# 与飞书 rid 永不撞。所有读仓库表的地方追加 erp_virtual_batches() 即可看到它。
ERP_BATCH_PREFIX = 'erp:'


def _erp_batch_no(sb, prefix='RW'):
    """RW-20260903-001"""
    pre = f'{prefix}-' + datetime.now(_CN).strftime('%Y%m%d') + '-'
    rows = sb.table('inv_movement').select('batch_code').like('batch_code', pre + '%').execute().data or []
    n = 0
    for r in rows:
        try:
            n = max(n, int(str(r['batch_code']).rsplit('-', 1)[-1]))
        except (ValueError, IndexError):
            continue
    return f'{pre}{n + 1:03d}'


def erp_batch_create(src_key, qty, material_record_id, material='', material_code='', kind='返修回货',
                     happened_ms=None, counterparty='', order_no='', remark='', location=None, prefix='RW'):
    """建一条 ERP 自有批次:inv_movement 入库流水 + inv_stock 一行。返回 (batch_key, batch_code)。
    src_key 幂等:同一来源重复调用只返回已建的那条,不会多记。"""
    sb = _sb()
    ex = sb.table('inv_movement').select('batch_record_id,batch_code').eq('src_key', src_key).execute().data or []
    if ex:
        return ex[0]['batch_record_id'], ex[0]['batch_code']
    code = _erp_batch_no(sb, prefix)
    key = ERP_BATCH_PREFIX + code
    when = _ms_iso(happened_ms) or datetime.now(_CN).isoformat()
    sb.table('inv_movement').insert({
        'src_key': src_key, 'direction': 'in', 'qty': float(qty), 'happened_at': when, 'kind': kind,
        'material': material or '', 'material_code': material_code or '',
        'material_record_id': material_record_id,
        'batch_code': code, 'batch_record_id': key,
        'order_no': order_no or '', 'counterparty': counterparty or '',
        'status': '有效', 'remark': (remark or '')[:300], 'source': 'erp',
        'synced_at': datetime.now(_CN).isoformat(),
    }).execute()
    sb.table('inv_stock').upsert({
        'batch_record_id': key, 'batch_code': code,
        'material': material or '', 'material_code': material_code or '',
        'material_record_id': material_record_id,
        'order_no': order_no or '', 'counterparty': counterparty or '',
        'received_at': when,
        'feishu_qty_in': None, 'feishu_qty_out': None, 'feishu_qty_stock': None,
        'ledger_qty_in': float(qty), 'ledger_qty_out': 0.0, 'ledger_qty_stock': float(qty),
        'in_sync': True, 'revoked': False, 'location': location,
        'remark': ('[ERP自有批次] ' + (remark or ''))[:300],
        'updated_at': datetime.now(_CN).isoformat(),
    }, on_conflict='batch_record_id').execute()
    return key, code


def erp_batch_revoke(batch_key, remark=''):
    """撤销一条 ERP 自有批次:入库流水置已冲销 + inv_stock 标撤销(在库归零)。
    已被出库引用的不让撤(先撤那张出库单)。返回 (ok, err, info)"""
    sb = _sb()
    try:
        outs = (sb.table('inv_movement').select('outbound_no,status,qty')
                .eq('batch_record_id', batch_key).eq('direction', 'out').execute().data or [])
        live = [o for o in outs if o.get('status') != '已冲销']
        if live:
            nos = sorted({str(o.get('outbound_no') or '?') for o in live})
            return False, f"该批次已被出库单 {'、'.join(nos)} 引用,请先撤销出库再撤入库", {}
        ins = (sb.table('inv_movement').select('qty,status,order_no,material,material_code,batch_code')
               .eq('batch_record_id', batch_key).eq('direction', 'in').execute().data or [])
        if not ins:
            return False, '批次不存在或不是 ERP 自有批次', {}
        if all(x.get('status') == '已冲销' for x in ins):
            return False, '该批次已撤销', {}
        qty_in = sum(float(x.get('qty') or 0) for x in ins if x.get('status') != '已冲销')
        sb.table('inv_movement').update({'status': '已冲销'}) \
            .eq('batch_record_id', batch_key).eq('direction', 'in').execute()
        sb.table('inv_stock').update({
            'revoked': True, 'ledger_qty_stock': 0,
            'remark': (_REVOKED + ' ' + (remark or ''))[:300],
            'updated_at': datetime.now(_CN).isoformat(),
        }).eq('batch_record_id', batch_key).execute()
        info = {'qty': qty_in, 'order_no': (ins[0].get('order_no') or ''),
                'batch_code': (ins[0].get('batch_code') or ''),
                'material_code': (ins[0].get('material_code') or '')}
        return True, '', info
    except Exception as e:
        import traceback; traceback.print_exc()
        return False, str(e), {}


def _complete_erp_rows(sb, table):
    """Read all ERP batch rows in stable order or fail without a partial balance."""
    rows = []
    for offset in range(0, 100000, 1000):
        page = (sb.table(table).select('*').like('batch_record_id', ERP_BATCH_PREFIX + '%')
                .order('batch_record_id').range(offset, offset + 999).execute().data or [])
        rows.extend(page)
        if len(page) < 1000:
            return rows
    raise RuntimeError('ERP库存批次超出完整读取上限。')


def erp_batch_balances(sb=None, require_complete=False):
    """{batch_key: 余额视图行} 只含 erp: 批次"""
    sb = sb or _sb()
    rows = (_complete_erp_rows(sb, 'inv_batch_balance') if require_complete else
            sb.table('inv_batch_balance').select('*')
            .like('batch_record_id', ERP_BATCH_PREFIX + '%').execute().data or [])
    return {r['batch_record_id']: r for r in rows}


def _refresh_erp_stock(sb):
    """ERP 批次的库存表数字跟着流水走(出库后余额变了)"""
    try:
        for key, b in erp_batch_balances(sb).items():
            sb.table('inv_stock').update({
                'ledger_qty_in': float(b.get('qty_in') or 0), 'ledger_qty_out': float(b.get('qty_out') or 0),
                'ledger_qty_stock': float(b.get('qty_stock') or 0),
                'updated_at': datetime.now(_CN).isoformat(),
            }).eq('batch_record_id', key).execute()
    except Exception:
        import traceback; traceback.print_exc()


def erp_virtual_batches(require_complete=False):
    """把 ERP 自有批次伪装成飞书仓库表记录(同样的字段名/link形态),
    读方在 _list_records(仓库表) 结果后面 + 这个即可,解析代码一行不改。"""
    try:
        sb = _sb()
        bal = erp_batch_balances(sb, require_complete=require_complete)
        stocks = (_complete_erp_rows(sb, 'inv_stock') if require_complete else
                  sb.table('inv_stock').select('*')
                  .like('batch_record_id', ERP_BATCH_PREFIX + '%').execute().data or [])
        stock = {r['batch_record_id']: r for r in stocks}
        out = []
        for key, b in bal.items():
            st = stock.get(key) or {}
            mid = b.get('material_record_id') or st.get('material_record_id')
            ms = None
            if st.get('received_at'):
                try:
                    from feishu_mirror import parse_ts   # 5 位小数秒在 Python 3.9 上解析不了,会让入库时间变空
                    ms = int(parse_ts(st['received_at']).timestamp() * 1000)
                except Exception:
                    ms = None
            remark = st.get('remark') or ''
            if st.get('revoked'):
                remark = _REVOKED + ' ' + remark
            name = b.get('material') or st.get('material') or ''
            out.append({'record_id': key, 'fields': {
                '库存编码': b.get('batch_code') or st.get('batch_code') or key,
                '物料': ([{'record_ids': [mid], 'text': name}] if mid else [{'text': name}]),
                '物料编号': b.get('material_code') or st.get('material_code') or '',
                '入库数量': float(b.get('qty_in') or 0),
                '出库数量': float(b.get('qty_out') or 0),
                '在库数量': float(b.get('qty_stock') or 0),
                '入库时间': ms,
                '关联采购订单': [], '采购订单': '',
                '供应商': st.get('counterparty') or '',
                '批次备注': remark, '备注': remark,
                '_erp_batch': True,
            }})
        return out
    except Exception:
        if require_complete:
            raise
        import traceback; traceback.print_exc()
        return []


@inv_bp.route('/api/erp/inv/adjust', methods=['POST'])
def inv_adjust():
    """手工盘点/调整:插一条流水,不改历史。body:{batch_record_id, delta(正盘盈/负盘亏), note, by}"""
    d = request.get_json() or {}
    rid = str(d.get('batch_record_id') or '').strip()
    try:
        delta = float(d.get('delta'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'delta 必须是数字(正盘盈/负盘亏)'}), 400
    if not rid or abs(delta) < 1e-9:
        return jsonify({'success': False, 'error': '缺 batch_record_id 或 delta 为 0'}), 400
    try:
        sb = _sb()
        st = (sb.table('inv_stock').select('*').eq('batch_record_id', rid).execute().data or [{}])[0]
        import uuid as _uuid
        sb.table('inv_movement').insert({
            'src_key': f'manual:{_uuid.uuid4().hex[:12]}',
            'direction': 'in', 'qty': delta,
            'happened_at': datetime.now(_CN).isoformat(),
            'kind': '盘点' + ('盘盈' if delta > 0 else '盘亏'),
            'material': st.get('material') or '', 'material_code': st.get('material_code') or '',
            'material_record_id': st.get('material_record_id'),
            'batch_code': st.get('batch_code') or '', 'batch_record_id': rid,
            'status': '有效', 'source': 'manual',
            'remark': f"{d.get('note') or ''} by {d.get('by') or ''}".strip(),
        }).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@inv_bp.route('/api/erp/inv/balance', methods=['GET'])
def inv_balance():
    """流水余额(Phase 2 切读的数据源,当前不被任何页面使用)。
    ?level=material(默认,物料汇总)|batch(批次余额)|stock(库存表:飞书vs流水并排+库位)"""
    try:
        sb = _sb()
        level = request.args.get('level') or 'material'
        if level == 'stock':
            rows = sb.table('inv_stock').select('*').eq('revoked', False) \
                .order('received_at', desc=True).limit(1000).execute().data or []
        else:
            view = 'inv_batch_balance' if level == 'batch' else 'inv_material_balance'
            rows = sb.table(view).select('*').execute().data or []
            rows.sort(key=lambda r: -(float(r.get('qty_stock') or 0)))
        return jsonify({'success': True, 'items': rows})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
