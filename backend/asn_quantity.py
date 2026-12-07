"""Validation for purchase ASN quantity amendments; mutations use one database RPC."""
from decimal import Decimal, InvalidOperation


def packing(body):
    values = {}
    for key in ('total_pcs', 'boxes', 'packs_per_box', 'pcs_per_pack'):
        try:
            n = Decimal(str(body.get(key)))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError('数量、箱数和包装数量必须为正数') from None
        if not n.is_finite() or n <= 0 or n > 1000000000:
            raise ValueError('数量、箱数和包装数量必须为有效正数')
        if key in ('boxes', 'packs_per_box') and n != n.to_integral_value():
            raise ValueError('箱数、每箱包数必须为整数')
        if n != n.quantize(Decimal('0.001')):
            raise ValueError('数量最多保留三位小数')
        values[key] = n
    total, boxes, ppb, ppp = (values[k] for k in ('total_pcs', 'boxes', 'packs_per_box', 'pcs_per_pack'))
    last = total - (boxes - 1) * ppb * ppp
    if not 0 < last <= ppb * ppp:
        raise ValueError('装箱数量不匹配，请按实际数量调整箱数、每箱包数和每包数量')
    return {**{k: int(v) if k in ('boxes', 'packs_per_box') else float(v)
               for k, v in values.items()}, 'last_box_pcs': float(last)}


def editable(row):
    if row.get('kind') == '返修回货':
        raise ValueError('返修回货请按原退回单流程处理，本次仅支持采购到货申报')
    if row.get('status') not in ('已申报', '已发货'):
        raise ValueError('仅尚未收货或转IQC的采购申报可以编辑数量')
    if not row.get('po_record_id') or not row.get('material_code'):
        raise ValueError('该申报缺少采购单或物料编码，请先核对关联信息')
