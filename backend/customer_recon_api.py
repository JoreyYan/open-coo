# -*- coding: utf-8 -*-
"""客户应收台账（对账中心·客户侧）。

数据来源全部是已有的：
  INV主表 出货日期/客户 + INV明细 金额_RMB(明细里已带单价与金额) + 订单 PAYMENT TERMS
口径：
  - 撤销的 INV 主单与撤销的明细行都不计
  - 「月結N天(25日)」：出货日 ≤ 当月25日 → 结帐日=当月25日，否则=次月25日；到期日=结帐日+N天
  - 「T/T IN ADVANCE」等预付条款：不产生应收账期，单列
注意：系统目前没有收款记录，所以只算「已开票 / 已到期 / 逾期」，
      算不了「已收/未收」——要那个得先有回款数据。
"""
from __future__ import annotations
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import calendar
from datetime import datetime, date, timedelta, timezone
from flask import Blueprint, jsonify, request

customer_recon_bp = Blueprint('customer_recon', __name__)
_CN = timezone(timedelta(hours=8))

_CUSTOMER_TABLE = site_config.get('CUSTOMER_TABLE_ID')
_ORDER_TABLE = site_config.get('ORDER_TABLE_ID')
_INVOICE_MASTER = site_config.get('INVOICE_MASTER_ID')
_INVOICE_DETAIL = site_config.get('INVOICE_DETAIL_ID')
_REVOKED = '[已撤销]'


def _helpers():
    from invoice_api import _get_token, _list_records, _extract_text, _extract_linked_ids
    return _get_token, _list_records, _extract_text, _extract_linked_ids


def _num(v):
    try:
        return float(str(v).replace(',', '').strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _parse_terms(terms: str):
    """'B60 月結60天期票(25日)' → {'kind':'月结','days':60,'cutoff':25,'note':'期票'}
       'TADV T/T IN ADVANCE'    → {'kind':'预付'}"""
    t = (terms or '').strip()
    if not t:
        return {'kind': '未设置', 'raw': t}
    if 'ADVANCE' in t.upper() or '預付' in t or '预付' in t:
        return {'kind': '预付', 'raw': t}
    m = re.search(r'(\d+)\s*天', t)
    c = re.search(r'\((\d+)\s*日\)', t)
    if m:
        return {'kind': '月结', 'days': int(m.group(1)),
                'cutoff': int(c.group(1)) if c else 31,
                'note': '商票' if '商票' in t else ('期票' if '期票' in t else ''), 'raw': t}
    return {'kind': '其他', 'raw': t}


def _due_date(ship: date, terms: dict):
    """结帐日 → 打款日。返回 (结帐日, 到期日) 或 (None, None)

    用户口径(2026-08-30 确认): 当月25日结帐当月货, 账期N天按月数往后推, **月底打款**。
    例: 7/15 的 INV → 7/25 结帐 → 60天=2个月 → 9/30 打款。
    注意不是 结帐日+60天(那是 9/23), 差几天会让预测串月。
    """
    if terms.get('kind') != '月结':
        return None, None
    cut = min(int(terms.get('cutoff') or 31), 31)
    last = calendar.monthrange(ship.year, ship.month)[1]
    settle = date(ship.year, ship.month, min(cut, last))
    if ship > settle:                      # 过了结帐日 → 滚到下个月结帐
        y, m = (ship.year + 1, 1) if ship.month == 12 else (ship.year, ship.month + 1)
        settle = date(y, m, min(cut, calendar.monthrange(y, m)[1]))
    months = max(1, int(round(int(terms.get('days') or 0) / 30.0)))
    m0 = settle.month - 1 + months
    y, m = settle.year + m0 // 12, m0 % 12 + 1
    return settle, date(y, m, calendar.monthrange(y, m)[1])


def _aging_of(invs, today=None):
    """逐张 INV 按到期日分账龄档"""
    today = today or datetime.now(_CN).date()
    b = {'not_due': 0.0, 'd0_30': 0.0, 'd31_60': 0.0, 'd61_90': 0.0, 'd90p': 0.0,
         'due_total': 0.0, 'max_overdue': 0}
    for v in invs:
        amt = v.get('amount') or 0
        if not amt:
            continue
        if v['status'] == '未到期':
            b['not_due'] += amt
            continue
        if v['status'] != '已到期':
            continue
        od = int(v.get('overdue_days') or 0)
        b['due_total'] += amt
        b['max_overdue'] = max(b['max_overdue'], od)
        if od <= 30:
            b['d0_30'] += amt
        elif od <= 60:
            b['d31_60'] += amt
        elif od <= 90:
            b['d61_90'] += amt
        else:
            b['d90p'] += amt
    for k in ('not_due', 'd0_30', 'd31_60', 'd61_90', 'd90p', 'due_total'):
        b[k] = round(b[k], 2)
    return b


def _build():
    """拉数据 → 每张 INV 一行（金额/客户/条款/结帐日/到期日/状态）"""
    get_token, list_records, txt, links = _helpers()
    token = get_token()
    if not token:
        raise RuntimeError('无法获取飞书 Token')

    customers = {r['record_id']: (txt(r['fields'].get('简称', '')) or txt(r['fields'].get('全称', '')))
                 for r in list_records(_CUSTOMER_TABLE, token)}
    # 订单号 → 付款条款（订单号去掉前导零做兜底索引）
    terms_by_order = {}
    for r in list_records(_ORDER_TABLE, token):
        f = r.get('fields') or {}
        no = txt(f.get('订单号码', '')).strip()
        tm = txt(f.get('PAYMENT TERMS', '')).strip()
        if no:
            terms_by_order[no] = tm
            terms_by_order[no.lstrip('0')] = tm

    masters = {}
    for r in list_records(_INVOICE_MASTER, token):
        f = r.get('fields') or {}
        if _REVOKED in txt(f.get('备注', '')):
            continue
        cid = (links(f.get('客户', [])) or [None])[0]
        masters[r['record_id']] = {
            'invoice_no': txt(f.get('INVOICE号', '')),
            'date_ms': f.get('出货日期'),
            'customer': customers.get(cid, '') or txt(f.get('客户', '')),
            # 条款以 INVOICE 单据自身为准(23张有效单里22张都填了),订单表只兜底
            'terms': txt(f.get('PAYMENT_TERMS', '')).strip(),
        }

    rows = {}
    for d in list_records(_INVOICE_DETAIL, token):
        f = d.get('fields') or {}
        if _REVOKED in txt(f.get('备注', '')):
            continue
        mid = next((x for x in links(f.get('关联出货单', [])) if x in masters), None)
        if not mid:
            continue
        m = masters[mid]
        amt = _num(f.get('金额_RMB'))
        if amt <= 0:                        # 金额缺失时用 单价×数量 兜底
            amt = _num(f.get('单价_RMB')) * _num(f.get('数量'))
        ono = txt(f.get('客户订单号', '')).strip()
        r = rows.setdefault(mid, {**m, 'amount': 0.0, 'qty': 0.0, 'lines': 0,
                                  'orders': set(), 'products': set(), 'unpriced': 0})
        r['amount'] += amt
        r['qty'] += _num(f.get('数量'))
        r['lines'] += 1
        if amt <= 0:
            r['unpriced'] += 1
        if ono:
            r['orders'].add(ono)
        p = txt(f.get('产品', '')).strip()
        if p:
            r['products'].add(p)

    today = datetime.now(_CN).date()
    out = []
    for mid, r in rows.items():
        ship = (datetime.fromtimestamp(r['date_ms'] / 1000, _CN).date()
                if r.get('date_ms') else None)
        raw_terms = r.get('terms') or ''
        if not raw_terms:
            for o in r['orders']:
                raw_terms = terms_by_order.get(o) or terms_by_order.get(o.lstrip('0')) or ''
                if raw_terms:
                    break
        tm = _parse_terms(raw_terms)
        settle, due = (_due_date(ship, tm) if ship else (None, None))
        if tm['kind'] == '预付':
            status = '预付条款'
        elif due is None:
            status = '账期未设置'
        elif due <= today:
            status = '已到期'
        else:
            status = '未到期'
        out.append({
            'master_record_id': mid,
            'invoice_no': r['invoice_no'],
            'customer': r['customer'],
            'ship_date': ship.isoformat() if ship else None,
            'amount': round(r['amount'], 2),
            'qty': round(r['qty'], 3),
            'lines': r['lines'], 'unpriced_lines': r['unpriced'],
            'orders': sorted(r['orders']), 'products': sorted(r['products']),
            'due_month': due.strftime('%Y-%m') if due else None,
            'terms_raw': raw_terms, 'terms_kind': tm['kind'],
            'terms_days': tm.get('days'), 'terms_note': tm.get('note', ''),
            'settle_date': settle.isoformat() if settle else None,
            'due_date': due.isoformat() if due else None,
            'status': status,
            'overdue_days': (today - due).days if (due and due <= today) else 0,
        })
    out.sort(key=lambda x: (x.get('ship_date') or '', x['invoice_no']), reverse=True)
    from invoice_claims import apply_receivable_claims, read_active
    from infrastructure.supabase_client import SupabaseManager
    return apply_receivable_claims(out, read_active(SupabaseManager().client))


@customer_recon_bp.route('/api/erp/customer-recon/overview', methods=['GET'])
def overview():
    """按客户汇总应收：已开票 / 已到期 / 未到期 / 最长逾期 / 按月"""
    try:
        invs = _build()
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
    by_cust = {}
    for v in invs:
        c = v['customer'] or '（未知客户）'
        g = by_cust.setdefault(c, {'customer': c, 'invoiced': 0.0, 'due': 0.0, 'not_due': 0.0,
                                   'prepay': 0.0, 'no_terms': 0.0, 'count': 0,
                                   'max_overdue_days': 0, 'unpriced_lines': 0, 'months': {}})
        g['invoiced'] += v['amount']
        g['count'] += 1
        g['unpriced_lines'] += v['unpriced_lines']
        g['max_overdue_days'] = max(g['max_overdue_days'], v['overdue_days'])
        if v['status'] == '已到期':
            g['due'] += v['amount']
        elif v['status'] == '未到期':
            g['not_due'] += v['amount']
        elif v['status'] == '预付条款':
            g['prepay'] += v['amount']
        else:
            g['no_terms'] += v['amount']
        g.setdefault('_invs', []).append(v)
        g['last_date'] = max(g.get('last_date') or '', v['ship_date'] or '')
        mk = (v['ship_date'] or '')[:7]
        if mk:
            g['months'][mk] = round(g['months'].get(mk, 0) + v['amount'], 2)
    items = []
    for g in by_cust.values():
        g['aging'] = _aging_of(g.pop('_invs', []))
        # 没有往来的不列(既无金额也无单据)
        if not g['count'] and not g['invoiced']:
            continue
        for k in ('invoiced', 'due', 'not_due', 'prepay', 'no_terms'):
            g[k] = round(g[k], 2)
        g['months'] = [{'month': m, 'amount': a} for m, a in sorted(g['months'].items(), reverse=True)][:6]
        items.append(g)
    items.sort(key=lambda x: -x['invoiced'])

    # 回款预测:按打款月归集(月结=结帐月+N月月底打款),用户要的"每月能收到多少钱"
    today = datetime.now(_CN).date()
    fc = {}
    no_date = {'amount': 0.0, 'count': 0}
    for v in invs:
        mk = v.get('due_month')
        if not mk:
            no_date['amount'] += v['amount']
            no_date['count'] += 1
            continue
        g = fc.setdefault(mk, {'month': mk, 'amount': 0.0, 'count': 0,
                               'by_customer': {}, 'invoices': []})
        g['amount'] += v['amount']
        g['count'] += 1
        c = v['customer'] or '（未知客户）'
        g['by_customer'][c] = round(g['by_customer'].get(c, 0) + v['amount'], 2)
        # 这笔钱是哪几张 INV 带来的
        g['invoices'].append({'invoice_no': v['invoice_no'], 'customer': c,
                              'claim_invoice_no': v.get('claim_invoice_no'), 'claim_date': v.get('claim_date'),
                              'ship_date': v['ship_date'], 'settle_date': v['settle_date'],
                              'due_date': v['due_date'], 'amount': v['amount'],
                              'orders': v['orders'], 'products': v['products'],
                              'overdue_days': v['overdue_days']})
    forecast = []
    for mk in sorted(fc):
        g = fc[mk]
        # 严格早于今天才算"本该收到却还挂着";打款日当天不标逾期
        g['overdue'] = date(int(mk[:4]), int(mk[5:7]),
                            calendar.monthrange(int(mk[:4]), int(mk[5:7]))[1]) < today
        g['amount'] = round(g['amount'], 2)
        g['by_customer'] = [{'customer': k, 'amount': a}
                            for k, a in sorted(g['by_customer'].items(), key=lambda x: -x[1])]
        g['invoices'].sort(key=lambda x: -x['amount'])
        forecast.append(g)
    no_date['amount'] = round(no_date['amount'], 2)

    return jsonify({'success': True, 'items': items, 'invoice_count': len(invs),
                    'forecast': forecast, 'no_due_date': no_date,
                    'today': today.isoformat(),
                    'note': '系统暂无收款记录,此处只算已开票/已到期/逾期,不含已收未收'})


@customer_recon_bp.route('/api/erp/customer-recon/invoices', methods=['GET'])
def invoices():
    """明细：?customer= 过滤；?status=已到期 只看到期的"""
    try:
        invs = _build()
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
    c = request.args.get('customer')
    st = request.args.get('status')
    if c:
        invs = [x for x in invs if x['customer'] == c]
    if st:
        invs = [x for x in invs if x['status'] == st]
    if c:
        # 明细账:日期升序累计余额(暂无回款记录,余额=累计已开票)
        invs = sorted(invs, key=lambda x: (x.get('ship_date') or '', x['invoice_no']))
        bal = 0.0
        for v in invs:
            bal = round(bal + (v['amount'] or 0), 2)
            v['balance'] = bal
    return jsonify({'success': True, 'items': invs,
                    'aging': _aging_of(invs),
                    'total_amount': round(sum(x['amount'] for x in invs), 2)})
