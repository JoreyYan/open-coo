"""Versioned customer PO item data stored after the ordinary order remark.

No product identity is inferred from a description. Legacy remarks remain plain
text; malformed or unsupported metadata is exposed as a review warning on reads.
"""
import json
import math


ITEM_START = '[[SOAI_ORDER_ITEM:v1]]'
ITEM_END = '[[/SOAI_ORDER_ITEM]]'
_RESERVED = ('[[SOAI_ORDER_ITEM', '[[/SOAI_ORDER_ITEM')
_FIELDS = ('order_kind', 'item_description', 'customer_line_no', 'unit')
_KINDS = ('product', 'sample', 'tooling')


class OrderItemError(ValueError):
    """The requested item or its stored metadata cannot be interpreted safely."""


def _item_values(order_kind='product', item_description='', customer_line_no='', unit=''):
    values = dict(zip(_FIELDS, (order_kind, item_description, customer_line_no, unit)))
    for key, value in values.items():
        if not isinstance(value, str):
            raise OrderItemError(f'{key} 必须是文本')
        if any(marker in value for marker in _RESERVED):
            raise OrderItemError(f'{key} 含订单项元数据保留标记')
        values[key] = value.strip()
    if values['order_kind'] not in _KINDS:
        raise OrderItemError('order_kind 仅支持 product / sample / tooling')
    if values['order_kind'] in ('sample', 'tooling') and not values['item_description']:
        raise OrderItemError('样品 / 模具订单必须填写客户原文品名 item_description')
    return values


def encode_order_item_remark(remark='', *, order_kind='product', item_description='',
                             customer_line_no='', unit=''):
    """Append one v1 metadata block, preserving every character of normal remark.

    All four item values are text. A sample/tooling item requires its customer's
    description; internal product IDs and completed/shipped states are not stored
    in this block. The caller must not pass an already encoded remark.
    """
    if not isinstance(remark, str):
        raise OrderItemError('remark 必须是文本')
    if any(marker in remark for marker in _RESERVED):
        raise OrderItemError('普通备注不能含订单项元数据保留标记')
    values = _item_values(order_kind, item_description, customer_line_no, unit)
    payload = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return f'{remark}\n{ITEM_START}\n{payload}\n{ITEM_END}'


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise OrderItemError(f'订单项元数据字段重复: {key}')
        out[key] = value
    return out


def _reject_constant(value):
    raise OrderItemError(f'订单项元数据含无效数值: {value}')


def decode_order_item_remark(raw_remark):
    """Return ordinary remark and the four item fields; reject damaged blocks.

    A v1 block must occur once at the end, preceded by a newline. Unknown versions,
    extra fields, duplicate JSON keys and non-text item values are invalid. Plain
    legacy remarks default to product with unknown (empty) source fields and unit.
    """
    if not isinstance(raw_remark, str):
        raise OrderItemError('订单备注必须是文本')
    defaults = dict(zip(_FIELDS, ('product', '', '', '')))
    if not any(marker in raw_remark for marker in _RESERVED):
        return {**defaults, 'remark': raw_remark, 'item_metadata_status': 'legacy',
                'item_metadata_error': ''}
    separator = '\n' + ITEM_START + '\n'
    ending = '\n' + ITEM_END
    if (raw_remark.count(ITEM_START) != 1 or raw_remark.count(ITEM_END) != 1
            or not raw_remark.endswith(ending) or separator not in raw_remark):
        raise OrderItemError('订单项元数据版本或区块格式无效，请核对原始订单备注')
    remark, payload = raw_remark.split(separator, 1)
    payload = payload[:-len(ending)]
    if any(marker in remark or marker in payload for marker in _RESERVED):
        raise OrderItemError('订单项元数据重复或嵌套，请核对原始订单备注')
    try:
        values = json.loads(payload, object_pairs_hook=_unique_object,
                            parse_constant=_reject_constant)
    except (ValueError, TypeError, RecursionError) as exc:
        raise OrderItemError(f'订单项元数据 JSON 无效: {exc}') from exc
    if not isinstance(values, dict) or set(values) != set(_FIELDS):
        raise OrderItemError('订单项元数据字段不完整或包含未知字段')
    values = _item_values(**values)
    return {**values, 'remark': remark, 'item_metadata_status': 'valid',
            'item_metadata_error': ''}


def order_item_view(raw_remark, *, product_ids, product_name, part_no):
    """Project one list/detail item without exposing machine JSON as normal remark.

    Empty product links always suppress lookup part numbers. Damaged metadata
    stays visible as a review warning and does not become a product classification.
    """
    try:
        item = decode_order_item_remark(raw_remark)
    except OrderItemError as exc:
        positions = [raw_remark.find(marker) for marker in _RESERVED if marker in raw_remark]
        ordinary = raw_remark[:min(positions)].removesuffix('\n') if positions else ''
        item = dict(zip(_FIELDS, ('', '', '', '')))
        item.update(remark=ordinary, item_metadata_status='needs_review',
                    item_metadata_error=str(exc))
    return {**item, 'product_record_id': product_ids[0] if product_ids else '',
            'product': product_name if product_ids else '',
            'part_no': part_no if product_ids else ''}


def finite_order_number(value, field, *, allow_zero=False):
    """Parse quantity/price input, rejecting booleans, nonfinite and negative values."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise OrderItemError(f'{field} 必须是有效数值')
    try:
        number = float(value)
    except (ValueError, OverflowError) as exc:
        raise OrderItemError(f'{field} 必须是有效数值') from exc
    if not math.isfinite(number) or number < 0 or (not allow_zero and number == 0):
        requirement = '大于或等于 0 的有限数值' if allow_zero else '大于 0 的有限数值'
        raise OrderItemError(f'{field} 必须是{requirement}')
    return number


def shipped_quantity_view(raw_shipped, qty_total, finished):
    """Keep an unrecorded shipment total unknown; completion is not shipment proof.

    A closed order has no current remaining demand. An open order with no valid
    shipment total has unknown remaining quantity rather than an assumed zero.
    """
    try:
        shipped = finite_order_number(raw_shipped, '已出数量', allow_zero=True)
    except OrderItemError:
        shipped = None
    remain = (0 if finished == '订单完结' else
              max(qty_total - shipped, 0) if shipped is not None else None)
    return {'qty_shipped': shipped, 'qty_shipped_known': shipped is not None,
            'qty_remain': remain}
