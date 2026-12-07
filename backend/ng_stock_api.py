# -*- coding: utf-8 -*-
"""不良品库存(NG Stock)。

**刻意不进飞书仓库表**：MRP/物料规划/交付就绪度全部读飞书「在库数量」，
不良品只要不在那张表里，就天然不参与运算——靠数据隔离，不靠到处加过滤条件
（后者漏一处，不良品就被当好料算进可用量）。

库存 = 流水累计，不存快照，余额永远由 ng_stock_txn 算出来。

入库是独立入口：代工厂退回、客户退货、盘点发现都直接开单，不需要挂 IQC。
IQC 判退只是「一键带入」的一个来源。
"""
from __future__ import annotations
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import time
from datetime import datetime, date, timedelta, timezone
from flask import Blueprint, jsonify, request

ng_stock_bp = Blueprint('ng_stock', __name__)
_CN = timezone(timedelta(hours=8))

_SUBITEM_T = site_config.get('SUBITEM_TABLE_ID')     # 子件建档(ZB编码)
_PRODUCT_T = site_config.get('PRODUCT_TABLE_ID')     # 产品表(成品)

IN_SOURCES = ('IQC判退', '委外返回', '产线不良', '客户退货', '盘点发现', '其他')
OUT_DISPOSALS = ('退供应商', '报废', '返工转良品', '让步接收转良品', '其他')

_opt_cache = {'ts': 0, 'data': None}


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _num(v):
    try:
        return float(str(v).replace(',', '').strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _today():
    return datetime.now(_CN).date()


def _gen_no(direction: str) -> str:
    """NGI-20260831-001 / NGO-20260831-001"""
    prefix = ('NGI-' if direction == 'in' else 'NGO-') + _today().strftime('%Y%m%d')
    rows = _sb().table('ng_stock_txn').select('txn_no').like('txn_no', prefix + '%').execute().data or []
    n = 0
    for r in rows:
        try:
            n = max(n, int(str(r['txn_no']).rsplit('-', 1)[-1]))
        except (ValueError, IndexError):
            continue
    return f'{prefix}-{n + 1:03d}'


# ---------------- 物料候选 ----------------

def _material_options():
    """子件建档(ZB) + 产品表(成品)。代工厂退回来的可能是成品,所以两边都要给。"""
    if _opt_cache['data'] and time.time() - _opt_cache['ts'] < 300:
        return _opt_cache['data']
    out = []
    try:
        from inbound_api import _get_token, _list_records, _extract_text, _mat_profile_name
        token = _get_token()
        for r in _list_records(_SUBITEM_T, token):
            f = r.get('fields') or {}
            nm = _mat_profile_name(f)
            if not nm:
                continue
            out.append({'material_key': r['record_id'], 'material_name': nm,
                        'zb_code': _extract_text(f.get('物料编号', '')).strip(), 'kind': '子件'})
        for r in _list_records(_PRODUCT_T, token):
            f = r.get('fields') or {}
            nm = _extract_text(f.get('产品名称', '')).strip()
            if not nm:
                continue
            out.append({'material_key': r['record_id'], 'material_name': nm,
                        'zb_code': (_extract_text(f.get('产品料号', '')).strip() or
                                    _extract_text(f.get('手动料号', '')).strip()), 'kind': '成品'})
    except Exception:
        import traceback; traceback.print_exc()
    out.sort(key=lambda x: (x['kind'] != '子件', x['material_name']))
    _opt_cache.update(ts=time.time(), data=out)
    return out


@ng_stock_bp.route('/api/erp/ng/options', methods=['GET'])
def ng_options():
    """开单要用的下拉:物料/仓位/来源/去向/供应商"""
    try:
        locs = _sb().table('ng_location').select('*').eq('active', True).order('code').execute().data or []
        sups = []
        try:
            sups = [r['name'] for r in
                    (_sb().table('supplier_profile').select('name').order('name').execute().data or [])
                    if r.get('name')]
        except Exception:
            pass
        return jsonify({'success': True, 'materials': _material_options(),
                        'locations': locs, 'suppliers': sups,
                        'in_sources': list(IN_SOURCES), 'out_disposals': list(OUT_DISPOSALS)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------------- 库存 ----------------

def _txns(**filters):
    q = _sb().table('ng_stock_txn').select('*').eq('revoked', False)
    for k, v in filters.items():
        if v:
            q = q.eq(k, v)
    return q.order('txn_date').order('created_at').execute().data or []


def _balances(rows):
    """(material_key, location) → 结存;同时给每个物料的合计"""
    by_ml, by_m = {}, {}
    for r in rows:
        sign = 1 if r['direction'] == 'in' else -1
        q = sign * _num(r['qty'])
        k = (r['material_key'], r['location'])
        b = by_ml.setdefault(k, {'material_key': r['material_key'],
                                 'material_name': r['material_name'],
                                 'zb_code': r.get('zb_code'), 'location': r['location'],
                                 'qty': 0.0})
        b['qty'] += q
        m = by_m.setdefault(r['material_key'], {'material_key': r['material_key'],
                                                'material_name': r['material_name'],
                                                'zb_code': r.get('zb_code'),
                                                'qty_in': 0.0, 'qty_out': 0.0, 'qty': 0.0,
                                                'amount': 0.0, 'locations': [],
                                                'last_date': None, 'sources': {}})
        if sign > 0:
            m['qty_in'] += _num(r['qty'])
            s = r.get('source') or '未填'
            m['sources'][s] = round(m['sources'].get(s, 0) + _num(r['qty']), 3)
        else:
            m['qty_out'] += _num(r['qty'])
        m['qty'] += q
        m['amount'] += q * _num(r.get('unit_price'))
        m['last_date'] = max(m['last_date'] or '', str(r['txn_date']))
    return by_ml, by_m


@ng_stock_bp.route('/api/erp/ng/stock', methods=['GET'])
def ng_stock():
    """不良库存总账:按物料汇总(含仓位拆分)。结存<=0 的不列(没有的东西不占版面)。"""
    try:
        rows = _txns()
        by_ml, by_m = _balances(rows)
        for (mk, _loc), b in by_ml.items():
            if by_m.get(mk) and abs(b['qty']) > 1e-9:
                by_m[mk]['locations'].append({'location': b['location'], 'qty': round(b['qty'], 3)})
        items = []
        for m in by_m.values():
            if m['qty'] <= 1e-9:
                continue
            m['qty'] = round(m['qty'], 3)
            m['qty_in'] = round(m['qty_in'], 3)
            m['qty_out'] = round(m['qty_out'], 3)
            m['amount'] = round(m['amount'], 2)
            m['locations'].sort(key=lambda x: x['location'])
            m['sources'] = [{'source': k, 'qty': v}
                            for k, v in sorted(m['sources'].items(), key=lambda x: -x[1])]
            items.append(m)
        items.sort(key=lambda x: -x['qty'])
        return jsonify({'success': True, 'items': items,
                        'summary': {'material_count': len(items),
                                    'total_qty': round(sum(i['qty'] for i in items), 3),
                                    'total_amount': round(sum(i['amount'] for i in items), 2),
                                    'txn_count': len(rows)},
                        'note': '不良库存独立记账,不进飞书仓库表,不参与MRP/物料规划任何运算'})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@ng_stock_bp.route('/api/erp/ng/txns', methods=['GET'])
def ng_txns():
    """不良品明细账:逐笔 + 累计结存。?material_key= 只看一个物料"""
    mk = request.args.get('material_key')
    try:
        rows = _txns(material_key=mk) if mk else _txns()
        rows.sort(key=lambda r: (str(r['txn_date']), str(r.get('created_at') or '')))
        bal = 0.0
        for r in rows:
            bal += (_num(r['qty']) if r['direction'] == 'in' else -_num(r['qty']))
            r['balance'] = round(bal, 3)
        rows.reverse()                       # 页面按时间倒序看,余额已算好
        return jsonify({'success': True, 'items': rows, 'count': len(rows)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------------- 开单 ----------------

def _save(direction, d):
    mk = str(d.get('material_key') or '').strip()
    mn = str(d.get('material_name') or '').strip()
    qty = _num(d.get('qty'))
    loc = str(d.get('location') or '').strip().upper()
    if not mk or not mn:
        return None, '缺少物料'
    if qty <= 0:
        return None, '数量必须大于 0'
    if not loc:
        return None, '缺少不良仓位'
    sb = _sb()
    if not (sb.table('ng_location').select('code').eq('code', loc).execute().data or []):
        return None, f'不良仓位「{loc}」不存在,请先在仓位管理里建'

    # 出库不能超过该物料在该仓位的结存
    if direction == 'out':
        by_ml, _ = _balances(_txns(material_key=mk))
        have = (by_ml.get((mk, loc)) or {}).get('qty', 0.0)
        if qty > have + 1e-9:
            return None, f'{loc} 只有 {round(have, 3)},出不了 {qty}'

    row = {
        'txn_no': _gen_no(direction), 'direction': direction,
        'txn_date': str(d.get('txn_date') or _today()),
        'material_key': mk, 'material_name': mn,
        'zb_code': (str(d.get('zb_code') or '').strip() or None),
        'qty': qty, 'location': loc,
        'ref_type': (str(d.get('ref_type') or '').strip() or None),
        'ref_no': (str(d.get('ref_no') or '').strip() or None),
        'good_batch_record_id': (str(d.get('good_batch_record_id') or '').strip() or None),
        'supplier': (str(d.get('supplier') or '').strip() or None),
        'customer': (str(d.get('customer') or '').strip() or None),
        'defect_code': (str(d.get('defect_code') or '').strip() or None),
        'defect_desc': (str(d.get('defect_desc') or '').strip() or None),
        'unit_price': (_num(d.get('unit_price')) or None),
        'operator': (str(d.get('operator') or '').strip() or None),
        'note': (str(d.get('note') or '').strip() or None),
    }
    if direction == 'in':
        row['source'] = str(d.get('source') or '其他').strip()
    else:
        row['disposal'] = str(d.get('disposal') or '其他').strip()
    try:
        res = sb.table('ng_stock_txn').insert(row).execute()
        return (res.data or [row])[0], None
    except Exception as e:
        msg = str(e)
        if 'uq_ng_in_ref' in msg or 'duplicate key' in msg.lower():
            return None, f'{row.get("ref_no")} 已经入过不良仓了,不能重复入'
        raise


@ng_stock_bp.route('/api/erp/ng/in', methods=['POST'])
def ng_in():
    """不良入库(独立入口):代工厂退回/客户退货/盘点发现/IQC判退 都走这里"""
    try:
        d = request.get_json() or {}
        # 从退回预告一键带入的,走统一接收(顺带处理直退原厂、回写预告状态)
        if str(d.get('ref_type') or '') == '委外退回' and str(d.get('ref_no') or '').startswith('RTN-'):
            from supplier_recon_api import receive_subcontract_return
            row, err = receive_subcontract_return(str(d.get('ref_no')), {
                'received_qty': d.get('qty'), 'location': d.get('location'),
                'txn_date': d.get('txn_date'), 'operator': d.get('operator'), 'note': d.get('note')})
            if err:
                return jsonify({'success': False, 'error': err}), 400
            return jsonify({'success': True, 'item': {'txn_no': row.get('ng_txn_no')},
                            'return': row, 'warning': row.get('warning')})
        rec, err = _save('in', d)
        if err:
            return jsonify({'success': False, 'error': err}), 400
        return jsonify({'success': True, 'item': rec})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@ng_stock_bp.route('/api/erp/ng/out', methods=['POST'])
def ng_out():
    """不良出库:退供应商/报废/返工转良品/让步接收转良品"""
    try:
        rec, err = _save('out', request.get_json() or {})
        if err:
            return jsonify({'success': False, 'error': err}), 400
        return jsonify({'success': True, 'item': rec})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@ng_stock_bp.route('/api/erp/ng/revoke', methods=['POST'])
def ng_revoke():
    """撤销一笔(软删,流水留痕)。body: {txn_no, note}"""
    d = request.get_json() or {}
    no = str(d.get('txn_no') or '').strip()
    if not no:
        return jsonify({'success': False, 'error': '缺 txn_no'}), 400
    try:
        _sb().table('ng_stock_txn').update(
            {'revoked': True, 'revoke_note': str(d.get('note') or '')[:500]}
        ).eq('txn_no', no).execute()
        return jsonify({'success': True})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------------- 仓位 ----------------

@ng_stock_bp.route('/api/erp/ng/locations', methods=['GET', 'POST'])
def ng_locations():
    sb = _sb()
    if request.method == 'GET':
        rows = sb.table('ng_location').select('*').order('code').execute().data or []
        return jsonify({'success': True, 'items': rows})
    d = request.get_json() or {}
    code = str(d.get('code') or '').strip().upper()
    if not code.startswith('NG-'):
        return jsonify({'success': False,
                        'error': '不良仓位必须以 NG- 开头(和良品库位 A-1-1 区分开)'}), 400
    try:
        sb.table('ng_location').upsert({
            'code': code, 'name': str(d.get('name') or '').strip() or None,
            'active': bool(d.get('active', True)),
            'note': str(d.get('note') or '').strip() or None}, on_conflict='code').execute()
        return jsonify({'success': True})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------------- IQC 判退待入 ----------------

@ng_stock_bp.route('/api/erp/ng/pending', methods=['GET'])
def ng_pending():
    """IQC 判了退、但还没入不良仓的单。只是「一键带入」的便利,不是唯一入口。"""
    try:
        sb = _sb()
        insp = sb.table('iqc_inspection').select(
            'iqc_no,asn_no,supplier_name,material,material_code,qty,'
            'accepted_qty,rejected_qty,result,status,created_at'
        ).execute().data or []
        done = {r['ref_no'] for r in
                (sb.table('ng_stock_txn').select('ref_no')
                 .eq('ref_type', 'iqc').eq('direction', 'in').eq('revoked', False)
                 .execute().data or []) if r.get('ref_no')}
        out = []
        for r in insp:
            rej = _num(r.get('rejected_qty'))
            if rej <= 0 or r.get('iqc_no') in done:
                continue
            if str(r.get('status') or '') == '已作废':
                continue
            out.append({'iqc_no': r['iqc_no'], 'asn_no': r.get('asn_no'),
                        'supplier': r.get('supplier_name'), 'material': r.get('material'),
                        'material_code': r.get('material_code'),
                        'declared_qty': _num(r.get('qty')), 'accepted_qty': _num(r.get('accepted_qty')),
                        'rejected_qty': rej, 'result': r.get('result'),
                        'created_at': r.get('created_at')})
        out.sort(key=lambda x: str(x.get('created_at') or ''), reverse=True)
        # 代工厂退回预告(门户申报、我方未接收):同样一键带入
        try:
            rets = (sb.table('subcontract_return').select('*').eq('status', '已申报')
                    .order('created_at', desc=True).execute().data or [])
        except Exception:
            rets = []
        return jsonify({'success': True, 'items': out, 'returns': rets,
                        'total_qty': round(sum(x['rejected_qty'] for x in out), 3)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
