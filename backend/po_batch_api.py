# -*- coding: utf-8 -*-
"""采购分批交期(po_delivery_batch)。

一条采购执行行可以有多个交货批次(如「9/30交货2K，10/20交货2K」),
批次是结构化的,能算逾期、能被到货核销、能按月统筹。
飞书执行行的「交期」字段自动跟随"最早未齐批次",保证旧视图与逾期告警仍准。
"""
from __future__ import annotations
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import re
import datetime as dt
from flask import Blueprint, request, jsonify

po_batch_bp = Blueprint('po_batch', __name__)


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


# ── 进展文本解析 ────────────────────────────────────────────
_DONE = re.compile(r'已到货|已取消|已入库|已完成|已收货')
_DATE_PATS = [
    re.compile(r'(?<!\d)(\d{1,2})\s*[/／]\s*(\d{1,2})(?!\d)'),
    re.compile(r'(?<!\d)(\d{1,2})\s*\.\s*(\d{1,2})(?!\d)'),
    re.compile(r'(\d{1,2})\s*月\s*(\d{1,2})\s*日?'),
]
_MONTH_END = re.compile(r'(\d{1,2})\s*月[份]?\s*底')
_MONTH_ONLY = re.compile(r'(\d{1,2})\s*月[份]?')
# 数量:2K / 2000 / 600套 / 1000pcs
_QTY = re.compile(r'(\d+(?:\.\d+)?)\s*([kK千万]?)\s*(?:pcs|PCS|片|套|个|只)?')
# 滚动承诺:后续2K/月、余下1K/月、600套/月
_ROLL = re.compile(r'(?:后续|余下|之后|以后|每月)?\s*(\d+(?:\.\d+)?)\s*([kK千]?)\s*(?:pcs|片|套|个)?\s*[/／]\s*月')


def _norm_qty(num: str, unit: str) -> float:
    v = float(num)
    if unit in ('k', 'K', '千'):
        v *= 1000
    elif unit == '万':
        v *= 10000
    return v


def _pick_year(mo: int, dy: int, anchor: dt.date):
    """年份按下单日推:取使 日期>=下单日 的最近年份"""
    for y in (anchor.year, anchor.year + 1):
        try:
            d = dt.date(y, mo, dy)
        except ValueError:
            continue
        if d >= anchor:
            return d
    return None


def parse_progress(text: str, order_date: dt.date, total_qty: float):
    """把进展文字拆成批次 [{plan_date, plan_qty, note, source}]。
    解析不出日期返回 []。滚动承诺(2K/月)按月排到订单量用完,标 source=预估。"""
    text = (text or '').strip()
    if not text or _DONE.search(text):
        return []

    # 按分隔符切片,每片里找"日期+数量"
    segs = [s for s in re.split(r'[,，;；、]| 和 ', text) if s.strip()]
    batches = []
    for seg in segs:
        d, date_end = None, 0
        for pat in _DATE_PATS:
            m = pat.search(seg)
            if m:
                mo, dy = int(m.group(1)), int(m.group(2))
                if 1 <= mo <= 12 and 1 <= dy <= 31:
                    d, date_end = _pick_year(mo, dy, order_date), m.end()
                    break
        if d is None:
            m = _MONTH_END.search(seg) or (_MONTH_ONLY.search(seg) if '/' not in seg else None)
            if m:                              # 「8月底」「8月份交货600」→ 该月月底
                mo = int(m.group(1))
                try:
                    base = dt.date(order_date.year + (1 if mo < order_date.month else 0), mo, 1)
                    d = (base.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
                    date_end = m.end()         # 数量必须从月份之后找,否则把月份数字当成数量
                except ValueError:
                    d = None
        if d is None:
            continue
        # 数量:取该片里日期之后的第一个数字
        qty = 0.0
        tail = seg[date_end:]
        mq = _QTY.search(tail)
        if mq and mq.group(1):
            qty = _norm_qty(mq.group(1), mq.group(2))
        batches.append({'plan_date': d.isoformat(), 'plan_qty': qty,
                        'note': seg.strip(), 'source': '解析'})

    if not batches:
        return []

    # 滚动承诺:把剩余量按月排下去
    mr = _ROLL.search(text)
    if mr and total_qty > 0:
        per = _norm_qty(mr.group(1), mr.group(2))
        used = sum(b['plan_qty'] for b in batches)
        rest = total_qty - used
        last = dt.date.fromisoformat(batches[-1]['plan_date'])
        guard = 0
        while rest > 0.001 and per > 0 and guard < 24:
            guard += 1
            y, m = last.year + (1 if last.month == 12 else 0), (last.month % 12) + 1
            try:
                last = last.replace(year=y, month=m)
            except ValueError:                       # 31号跨到小月
                last = dt.date(y, m, 28)
            take = min(per, rest)
            batches.append({'plan_date': last.isoformat(), 'plan_qty': take,
                            'note': f'滚动承诺 {mr.group(0)}(按订单量推算)', 'source': '预估'})
            rest -= take
    # 只有一批且没写数量(如「8/24开始正常交货」)→ 按整单量算
    if len(batches) == 1 and batches[0]['plan_qty'] <= 0 and total_qty > 0:
        batches[0]['plan_qty'] = total_qty
    for i, b in enumerate(batches, 1):
        b['seq'] = i
    return batches


# ── 交期字段跟随最早未齐批次 ────────────────────────────────
def _sync_due(exec_record_id: str):
    """把飞书执行行「交期」改成最早未齐批次日期(全齐则不动)"""
    try:
        sb = _sb()
        rows = (sb.table('po_delivery_batch').select('plan_date,plan_qty,received_qty')
                .eq('exec_record_id', exec_record_id).order('plan_date').execute().data) or []
        nxt = next((r['plan_date'] for r in rows
                    if float(r.get('received_qty') or 0) < float(r.get('plan_qty') or 0) - 1e-6), None)
        if not nxt:
            return None
        ms = int(dt.datetime.strptime(nxt, '%Y-%m-%d').timestamp() * 1000)
        import api as _api
        from flask import current_app
        with current_app.test_request_context(json={'delivery_date_ms': ms}):
            _api.update_procurement_execution(exec_record_id)
        return nxt
    except Exception as e:
        print('[po_batch] 同步交期失败: %s' % e)
        return None


@po_batch_bp.route('/api/erp/po-batch/list', methods=['GET'])
def batch_list():
    """?order_no= 或 ?exec_record_id= 查某单批次;都不传返回全部(按计划日)"""
    try:
        q = _sb().table('po_delivery_batch').select('*')
        if request.args.get('order_no'):
            q = q.eq('order_no', request.args['order_no'])
        if request.args.get('exec_record_id'):
            q = q.eq('exec_record_id', request.args['exec_record_id'])
        rows = q.order('plan_date').limit(2000).execute().data or []
        return jsonify({'success': True, 'items': rows})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@po_batch_bp.route('/api/erp/po-batch/parse', methods=['POST'])
def batch_parse():
    """从「交期进展」文本解析批次。body:{exec_record_id, order_no, item_desc, supplier,
    progress, order_date, total_qty, dry_run?} —— dry_run 只返回不落库"""
    d = request.get_json() or {}
    try:
        od = dt.date.fromisoformat(str(d.get('order_date') or dt.date.today().isoformat())[:10])
    except ValueError:
        od = dt.date.today()
    try:
        total = float(str(d.get('total_qty') or 0).replace(',', '') or 0)
    except ValueError:
        total = 0
    batches = parse_progress(d.get('progress') or '', od, total)
    if not batches:
        return jsonify({'success': False, 'error': '没从进展文字里解析出交货日期'}), 400
    if d.get('dry_run'):
        return jsonify({'success': True, 'batches': batches, 'dry_run': True})
    rid = d.get('exec_record_id')
    if not rid:
        return jsonify({'success': False, 'error': '缺 exec_record_id'}), 400
    try:
        sb = _sb()
        sb.table('po_delivery_batch').delete().eq('exec_record_id', rid).eq('source', '解析').execute()
        sb.table('po_delivery_batch').delete().eq('exec_record_id', rid).eq('source', '预估').execute()
        rows = [{**b, 'exec_record_id': rid, 'order_no': d.get('order_no') or '',
                 'item_desc': d.get('item_desc'), 'supplier': d.get('supplier')} for b in batches]
        sb.table('po_delivery_batch').insert(rows).execute()
        due = _sync_due(rid)
        planned = sum(b['plan_qty'] for b in batches)
        warn = None
        if total > 0 and abs(planned - total) > 0.5:
            warn = '批次合计%g与采购数量%g不一致,请核对' % (planned, total)
        return jsonify({'success': True, 'count': len(rows), 'batches': batches,
                        'due_synced': due, 'planned_qty': planned, 'warning': warn})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@po_batch_bp.route('/api/erp/po-batch', methods=['POST'])
def batch_upsert():
    """手工加/改一条批次。body:{id?, exec_record_id, order_no, plan_date, plan_qty, note,
    received_qty?, received_date?}"""
    d = request.get_json() or {}
    if not d.get('exec_record_id') or not d.get('plan_date'):
        return jsonify({'success': False, 'error': '缺 exec_record_id / plan_date'}), 400
    row = {k: d.get(k) for k in ('exec_record_id', 'order_no', 'item_desc', 'supplier',
                                 'plan_date', 'plan_qty', 'note', 'received_qty', 'received_date')
           if d.get(k) is not None}
    row.setdefault('source', '手工')
    row['updated_at'] = dt.datetime.utcnow().isoformat()
    try:
        sb = _sb()
        if d.get('id'):
            sb.table('po_delivery_batch').update(row).eq('id', d['id']).execute()
        else:
            cur = (sb.table('po_delivery_batch').select('seq')
                   .eq('exec_record_id', d['exec_record_id']).execute().data) or []
            row['seq'] = max([int(x.get('seq') or 0) for x in cur] or [0]) + 1
            sb.table('po_delivery_batch').insert(row).execute()
        return jsonify({'success': True, 'due_synced': _sync_due(d['exec_record_id'])})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@po_batch_bp.route('/api/erp/po-batch/<batch_id>', methods=['DELETE'])
def batch_delete(batch_id):
    try:
        sb = _sb()
        rows = sb.table('po_delivery_batch').select('exec_record_id').eq('id', batch_id).execute().data or []
        sb.table('po_delivery_batch').delete().eq('id', batch_id).execute()
        if rows:
            _sync_due(rows[0]['exec_record_id'])
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@po_batch_bp.route('/api/erp/po-batch/schedule', methods=['GET'])
def batch_schedule():
    """统筹用:按月×物料汇总计划到货量。?months=6 (从本月起)"""
    try:
        months = int(request.args.get('months') or 6)
    except ValueError:
        months = 6
    today = dt.date.today()
    start = today.replace(day=1)
    try:
        rows = (_sb().table('po_delivery_batch').select('*')
                .gte('plan_date', (start - dt.timedelta(days=370)).isoformat())
                .order('plan_date').limit(5000).execute().data) or []
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

    cols, y, m = [], start.year, start.month
    for _ in range(months):
        cols.append('%04d-%02d' % (y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)

    grid, overdue = {}, []
    from po_replan import get_active_replans
    from po_replan_views import read_projection, fully_covered_orders
    from delivery_plan_api import _list_records, _erp_pos, _token
    import os
    _replans = get_active_replans()
    _projection = read_projection(_list_records(site_config.get('WAREHOUSE_TABLE_ID'), _token()),
                                  _erp_pos(), _replans) if _replans else read_projection([], [], [])
    _purchases = _list_records(site_config.get('PURCHASE_TABLE_ID'), _token()) + _erp_pos() if _replans else []
    _covered_nos = fully_covered_orders(_projection, _purchases)
    rows = [row for row in rows if row.get('order_no') not in _covered_nos]
    for supply in _projection['supply']:
        if supply['due'] is None:
            continue
        rows.append({'order_no': supply['po_no'], 'item_desc': supply['zb'],
                     'plan_date': dt.datetime.fromtimestamp(supply['due']/1000, dt.timezone(dt.timedelta(hours=8))).date().isoformat(),
                     'plan_qty': supply['ordered'], 'received_qty': supply['received'],
                     'is_replan': True, 'date_precision': supply['precision']})
    for r in rows:
        pd = str(r.get('plan_date') or '')[:10]
        if not pd:
            continue
        plan = float(r.get('plan_qty') or 0)
        recv = float(r.get('received_qty') or 0)
        key = (r.get('item_desc') or r.get('order_no') or '?')
        mon = pd[:7]
        if recv < plan - 1e-6 and pd < today.isoformat():
            overdue.append({'order_no': r.get('order_no'), 'item': key, 'plan_date': pd,
                            'plan_qty': plan, 'received_qty': recv, 'short': plan - recv})
        if mon in cols:
            g = grid.setdefault(key, {c: {'plan': 0.0, 'received': 0.0} for c in cols})
            g[mon]['plan'] += plan
            g[mon]['received'] += recv
    return jsonify({'success': True, 'months': cols, 'grid': grid,
                    'overdue': sorted(overdue, key=lambda x: x['plan_date']),
                    'undated_replans': [supply for supply in _projection['supply'] if supply['due'] is None],
                    'replan_adjustments': _projection['adjustments']})
