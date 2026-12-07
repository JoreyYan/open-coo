"""Validate confirmed Kingdee references without changing our purchase identity."""
import re

FIELD = '金蝶订单号'
MAX_REFERENCES = 20
MAX_INPUT_LENGTH = 2048
_NUMBER = re.compile(r'CGDD-[0-9]{6}-[0-9]{6}')


class PoReferenceConflict(ValueError):
    """A caller's visible reference snapshot is stale; no alias edit was made."""
    status = 409


def kingdee_order_nos(value):
    """Return unique, ordered confirmed references; blank input clears the list.

    API callers may supply a string list or comma/newline-separated text. This
    parser never extracts candidates from descriptions or replaces an old PO.
    """
    if value is None or value == '':
        return []
    if isinstance(value, str):
        if len(value) > MAX_INPUT_LENGTH:
            raise ValueError('金蝶订单号内容过长')
        values = re.split(r'[,，\r\n]+', value)
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        if len(value) > MAX_REFERENCES or sum(map(len, value)) > MAX_INPUT_LENGTH:
            raise ValueError(f'每张采购单最多登记 {MAX_REFERENCES} 个金蝶订单号')
        values = value
    else:
        raise ValueError('金蝶订单号必须是文本或文本列表')
    out = []
    for item in values:
        number = item.strip()
        if not number:
            continue
        if not _NUMBER.fullmatch(number):
            raise ValueError('金蝶订单号格式必须为 CGDD-六位数字-六位数字')
        if number not in out:
            out.append(number)
    if len(out) > MAX_REFERENCES:
        raise ValueError(f'每张采购单最多登记 {MAX_REFERENCES} 个金蝶订单号')
    return out


def reference_fields(fields):
    """Read the dedicated historical/native projection, never remarks."""
    from po_qty import _text
    value = fields.get(FIELD)
    if isinstance(value, list) and any(isinstance(item, dict) for item in value):
        value = _text(value)
    return kingdee_order_nos(value)
