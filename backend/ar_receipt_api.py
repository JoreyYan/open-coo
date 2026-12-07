# -*- coding: utf-8 -*-
"""回款登记与确认(财务侧)。

财务中心原来只有「应收」没有「实收」:客户什么时候打的钱、打了多少,一笔都没记,
所以账龄是按开票日加账期推算的,不是真账。这里补上实收那一半。

规则:
  - 一张 INVOICE 可以有多笔回款(分批很常见),所以一行 = 一次确认,不是一行一张发票
  - 是否结清由「累计回款 vs 应收」现算,不存状态字段——存了就会有和明细对不上的一天
  - 部分回款必须写原因:扣款 / 质量索赔 / 对方现金紧张,后续动作完全不同,不记等于没记
  - 只有财务确认才算数,confirmed_by 必填

需要 Supabase: 表 ar_receipt(见 sql/ar_receipt.sql)。
"""
from __future__ import annotations

import traceback
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

ar_bp = Blueprint('ar_receipt', __name__)
_CN = timezone(timedelta(hours=8))


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def received_map():
    """{invoice_no: {received, count, last_date}}。给对账/总览做减项用。"""
    out = {}
    try:
        rows = _sb().table('ar_receipt').select('invoice_no,amount,received_date').execute().data or []
    except Exception:
        traceback.print_exc()
        return out
    for r in rows:
        no = str(r.get('invoice_no') or '').strip()
        if not no:
            continue
        g = out.setdefault(no, {'received': 0.0, 'count': 0, 'last_date': ''})
        g['received'] = round(g['received'] + _num(r.get('amount')), 2)
        g['count'] += 1
        d = str(r.get('received_date') or '')
        if d > g['last_date']:
            g['last_date'] = d
    return out


@ar_bp.route('/api/erp/ar/receipts', methods=['GET'])
def list_receipts():
    """?invoice_no= / ?customer= 过滤;不带参数给全部(按到账日倒序)。"""
    try:
        q = _sb().table('ar_receipt').select('*')
        no = (request.args.get('invoice_no') or '').strip()
        cu = (request.args.get('customer') or '').strip()
        if no:
            q = q.eq('invoice_no', no)
        if cu:
            q = q.eq('customer', cu)
        rows = q.order('received_date', desc=True).limit(500).execute().data or []
        return jsonify({'success': True, 'items': rows,
                        'total': round(sum(_num(r.get('amount')) for r in rows), 2)})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@ar_bp.route('/api/erp/ar/summary', methods=['GET'])
def summary():
    """按 INVOICE 汇总已回款,供前端和对账页做减项。"""
    try:
        return jsonify({'success': True, 'items': received_map()})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@ar_bp.route('/api/erp/ar/receipt', methods=['POST'])
def create_receipt():
    """登记一笔回款(财务确认)。
    body: {invoice_no, customer?, due_amount?, amount, received_date(YYYY-MM-DD),
           settle_kind:'全额'|'部分', reason?(部分必填), method?, note?, by}
    """
    d = request.get_json() or {}
    no = str(d.get('invoice_no') or '').strip()
    by = str(d.get('by') or '').strip()
    amount = _num(d.get('amount'))
    kind = str(d.get('settle_kind') or '').strip()
    reason = str(d.get('reason') or '').strip()
    date_s = str(d.get('received_date') or '').strip() or datetime.now(_CN).strftime('%Y-%m-%d')

    if not no:
        return jsonify({'success': False, 'error': '缺少 INVOICE 号'}), 400
    if not by:
        return jsonify({'success': False, 'error': '缺少确认人——回款必须由财务确认'}), 400
    if amount <= 0:
        return jsonify({'success': False, 'error': '回款金额必须大于 0'}), 400
    if kind not in ('全额', '部分'):
        return jsonify({'success': False, 'error': "结算方式须为「全额」或「部分」"}), 400
    if kind == '部分' and not reason:
        return jsonify({'success': False, 'error': '部分回款必须填原因(扣款/索赔/对方资金等)'}), 400

    row = {
        'invoice_no': no,
        'customer': str(d.get('customer') or '').strip() or None,
        'due_amount': _num(d.get('due_amount')) or None,
        'amount': amount,
        'received_date': date_s,
        'settle_kind': kind,
        'reason': reason or None,
        'method': str(d.get('method') or '').strip() or None,
        'note': str(d.get('note') or '').strip() or None,
        'confirmed_by': by,
    }
    try:
        sb = _sb()
        if d.get('operation_id'):
            from uuid import UUID
            row['id'] = str(UUID(str(d['operation_id'])))
        if no.startswith('INV-C-'):
            candidates = sb.table('invoice_payment_claim').select('id,source_invoice_no,status').eq('claim_no', no).execute().data or []
            if not candidates or candidates[0]['status'] != 'active':
                return jsonify(success=False, error='请款单不存在或已失效，请刷新核对'), 409
        else:
            candidates = sb.table('invoice_payment_claim').select('id,source_invoice_no,status').eq('source_invoice_no', no).eq('status', 'active').execute().data or []
        if candidates:
            from ww_kitting_api import actor
            from uuid import UUID
            row['confirmed_by'] = actor()
            row['id'] = str(UUID(str(d.get('operation_id'))))
            res = sb.rpc('receive_invoice_payment_claim', {'p_request': {'claim_id': candidates[0]['id'], 'row': row}}).execute()
            no = candidates[0]['source_invoice_no']
        else:
            res = sb.table('ar_receipt').insert(row).execute()
        saved = res.data if isinstance(res.data, dict) else (res.data or [{}])[0]
        got = received_map().get(no) or {}
        due = _num(saved.get('due_amount'))
        return jsonify({'success': True, 'item': saved,
                        'received_total': got.get('received', amount),
                        'remaining': round(due - got.get('received', amount), 2) if due else None})
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 401
    except ValueError as e:
        return jsonify(success=False, error=str(e)), 400
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@ar_bp.route('/api/erp/ar/receipt/<rid>/delete', methods=['POST'])
def delete_receipt(rid):
    """删错登记的回款。body: {by}——谁删的要能查到,所以写日志再删。"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip()
    if not by:
        return jsonify({'success': False, 'error': '缺少操作人'}), 400
    try:
        sb = _sb()
        rows = sb.table('ar_receipt').select('*').eq('id', rid).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '记录不存在'}), 404
        print(f'[ar_receipt] {by} 删除回款登记 {rows[0]}')
        sb.table('ar_receipt').delete().eq('id', rid).execute()
        return jsonify({'success': True})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
