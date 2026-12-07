"""Purchase price parsing and snapshots. No inventory or payment mutations."""
import hashlib
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from po_qty import _text, po_line_rows, link_ids


def number(value, label='单价', optional=False):
    if optional and value in (None, ''): return None
    try: n = Decimal(str(value).strip())
    except (InvalidOperation, ValueError): raise ValueError(label+'格式不正确') from None
    if not n.is_finite() or n < 0 or n > Decimal('1000000000000'):
        raise ValueError(label+'必须是有效非负数')
    return n


def price(value):
    n=number(value)
    if n != n.quantize(Decimal('.000001')): raise ValueError('单价最多保留六位小数')
    return n


def tax(value):
    s=_text(value).strip() or '0'
    n=number(s[:-1] if s.endswith('%') else s,'税率')
    if s.endswith('%'): n/=100
    if n>1: raise ValueError('税率不明确，请先核对原订单税率')
    return n


def amount(qty, unit_price, rate):
    return str((number(qty,'数量')*number(unit_price)*(1+rate)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP))


def pricing(value, basis, rate):
    if basis not in ('net','gross'):raise ValueError('请选择含税价或未税价')
    entered=number(value);rate=tax(rate)
    if entered!=entered.quantize(Decimal('.000000000001')):raise ValueError('单价最多保留十二位小数')
    net=(entered/(1+rate)).quantize(Decimal('.000000000001'),rounding=ROUND_HALF_UP) if basis=='gross' else entered
    return {'input_price':str(entered),'basis':basis,'tax_rate':str(rate),'net_price':str(net)}


def fingerprint(snapshot):
    # Feishu attachment download URLs expire and are reissued without editing
    # the order. Keep the immutable file identity and all business fields.
    def stable(v):
        if isinstance(v,list):return [stable(x) for x in v]
        if isinstance(v,dict):
            return {k:stable(x) for k,x in v.items()
                    if not (v.get('file_token') and k in ('url','tmp_url'))}
        return v
    data={'fields':stable(snapshot['fields'])} if set(snapshot)=={'fields'} else snapshot
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False,separators=(',',':'),default=str).encode()).hexdigest()


def legacy_lines(fields):
    """Fail closed for historical multi-line fields whose alignment is ambiguous."""
    rows=po_line_rows(fields)
    quantities=_text(fields.get('数量')).replace('，',',').split(',')
    if len(quantities)!=len(rows) or any(not x.strip() for x in quantities):
        raise ValueError('历史订单数量与物料行数不一致，请先核对原单')
    raw=_text(fields.get('单价')).replace('，',',').strip()
    prices=raw.split(',') if raw else ['']*len(rows)
    if len(prices)==1: prices*=len(rows)
    if len(prices)!=len(rows): raise ValueError('历史订单单价与物料行数不一致')
    for i,r in enumerate(rows):
        r['qty']=str(number(quantities[i],'数量'))
        p=number(prices[i].strip(),'单价',optional=True)
        r['unit_price']=None if p is None else str(p)
    return rows


def legacy_patch(fields, line_no, new_price, pricing_info=None):
    rows=legacy_lines(fields)
    if line_no<1 or line_no>len(rows): raise ValueError('订单物料行不存在')
    rows[line_no-1]['unit_price']=str(number(new_price))
    if any(r['unit_price'] is None for r in rows):
        raise ValueError('其他物料行尚未填写单价，请先核对原单')
    rate=tax(pricing_info['tax_rate'] if pricing_info else fields.get('税率'))
    amounts=[amount(r['qty'],r['unit_price'],rate) for r in rows]
    if pricing_info and pricing_info['basis']=='gross':
        amounts[line_no-1]=amount(rows[line_no-1]['qty'],pricing_info['input_price'],Decimal(0))
    result={'单价':','.join(r['unit_price'] for r in rows),'金额(含税)':','.join(amounts)}
    if pricing_info:result['税率']=float(rate)
    return result
