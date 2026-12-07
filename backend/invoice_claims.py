"""Payment reissues are separate documents, never shipment records."""
import hashlib
import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def decimal(value):
    try:
        out = Decimal(str(value or 0).replace(',', ''))
    except InvalidOperation:
        raise ValueError('数量或单价格式不正确') from None
    if not out.is_finite() or out < 0 or out > Decimal('1000000000000'):
        raise ValueError('数量或单价必须是有效非负数')
    return out


def money(value):
    return str(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def signature(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def source_groups(details):
    groups = {}
    for record in details:
        f = record['fields']
        qty, price = decimal(f.get('数量')), decimal(f.get('单价_RMB'))
        if qty <= 0:
            raise ValueError('原出货明细数量异常，请先核对原单')
        order, part = str(f.get('客户订单号') or ''), str(f.get('智子料号') or '')
        key = signature([order, part, f.get('产品'), str(price.normalize()), f.get('关联订单')])[:24]
        if key not in groups:
            groups[key] = {'group_id': key, 'order_no': order, 'part_no': part,
                           'product': f.get('产品') or '', 'description_en': f.get('商品名称_英文') or '',
                           'customs_name': f.get('报关品名') or '', 'qty': Decimal(0),
                           'unit_price': str(price), 'source_detail_ids': []}
        groups[key]['qty'] += qty
        groups[key]['source_detail_ids'].append(record['record_id'])
    return [{**g, 'qty': str(g['qty'])} for g in groups.values()]


def validated_lines(groups, submitted):
    if not isinstance(submitted, list) or not 1 <= len(submitted) <= 200:
        raise ValueError('请填写1至200条请款明细')
    known = {g['group_id']: g for g in groups}
    totals = defaultdict(Decimal)
    lines = []
    for row in submitted:
        if not isinstance(row, dict) or row.get('group_id') not in known:
            raise ValueError('请款明细不属于原单，请重新载入')
        if row.get('qty') in (None, '') or row.get('unit_price') in (None, ''):
            raise ValueError('数量及单价必须明确填写，零单价请填写0')
        g = known[row['group_id']]
        qty, price = decimal(row.get('qty')), decimal(row.get('unit_price'))
        if qty <= 0 or qty.as_tuple().exponent < -6 or price.as_tuple().exponent < -12:
            raise ValueError('数量须大于0，数量最多6位、单价最多12位小数')
        item = str(row.get('po_line') or '').strip()
        if item and (not item.isascii() or not item.isdigit() or len(item) > 6):
            raise ValueError('采购单项次须为不超过6位的数字')
        totals[g['group_id']] += qty
        lines.append({**g, 'qty': str(qty), 'unit_price': str(price), 'po_line': item,
                      'amount': money(qty * price)})
    if any(totals[g['group_id']] != decimal(g['qty']) for g in groups):
        raise ValueError('每组料号及订单的数量合计必须与原出货一致；拆行不能增减原出货量')
    original = sum((decimal(g['qty']) * decimal(g['unit_price']) for g in groups), Decimal(0))
    revised = sum((decimal(r['amount']) for r in lines), Decimal(0))
    original = Decimal(money(original))
    return lines, money(original), money(revised), money_signed(revised - original)


def money_signed(value):
    return str(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def read_active(sb):
    rows, offset = [], 0
    while True:
        batch = sb.table('invoice_payment_claim').select('id,claim_no,source_id,source_invoice_no,issue_date,original_amount,amount,adjustment').eq('status', 'active').order('id').range(offset, offset + 499).execute().data or []
        rows.extend(batch)
        if len(batch) < 500:
            return {r['source_id']: r for r in rows}
        offset += len(batch)


def apply_receivable_claims(invoices, active):
    for row in invoices:
        claim = active.get(row['master_record_id'])
        if not claim:
            continue
        if abs(decimal(row['amount']) - decimal(claim['original_amount'])) > Decimal('.01'):
            raise ValueError('原INV金额已变化，请核对其请款重开单：' + claim['claim_no'])
        row.update(original_amount=row['amount'], amount=float(decimal(claim['amount'])),
                   claim_invoice_no=claim['claim_no'], claim_date=claim['issue_date'],
                   claim_adjustment=float(Decimal(str(claim['adjustment']))))
    return invoices
