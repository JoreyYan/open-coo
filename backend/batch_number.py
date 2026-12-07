"""Manual receipt numbers, independent of immutable warehouse record IDs.

Persist a bounded, leading tag in existing remark fields on both storage paths.
This also survives the inventory mirror's 300-character remark limit.
"""
import re
from datetime import datetime

_TAG = re.compile(r'\[入库批号:([^\[\]\r\n]+)\]')

def validate_number(value, required=True):
    if not isinstance(value, str):
        value = '' if value is None else None
    if value is None:
        raise ValueError('入库批号必须为文本')
    value = value.strip()
    if required and not value:
        raise ValueError('请填写入库批号')
    if value:
        if not re.fullmatch(r'[0-9]{8}', value) or value[-2:] == '00':
            raise ValueError('入库批号须为8位：YYMMDD加流水号01–99，例如26091901')
        try:
            datetime.strptime('20' + value[:6], '%Y%m%d')
        except ValueError:
            raise ValueError('入库批号中的年月日无效') from None
    return value

def read_number(*remarks):
    for remark in remarks:
        found = _TAG.search(str(remark or ''))
        if found:
            return found.group(1)
    return ''

def receipt_number(receipt_code, *remarks):
    """Existing receipt identifier is the fallback, never a client-supplied code."""
    return read_number(*remarks) or str(receipt_code or '').strip()

def _stored_number(value):
    if not isinstance(value, str) or len(value) > 100 or any(c in value for c in '[]\r\n'):
        raise ValueError('库存批号格式异常，请核对入库记录')
    return value.strip()

def with_number(remark, number, allow_stored=False):
    number = _stored_number(number or '') if allow_stored else validate_number(number, required=False)
    clean = _TAG.sub('', str(remark or '')).strip()
    return (f'[入库批号:{number}] ' + clean).strip() if number else clean

def prepare_inbound(data):
    number = validate_number(data.get('batch_number'))
    data['batch_number'] = number
    data['batch_remark'] = with_number(data.get('batch_remark'), number)
    data['remark'] = with_number(data.get('remark'), number)
    return number

def check_outbound(item, expected, required):
    # A historical receipt number may contain hyphens. Accept only the exact
    # authoritative value read from the selected inventory record.
    number = (_stored_number(item.get('batch_number')) if expected
              else validate_number(item.get('batch_number'), required=required))
    if expected and number != expected:
        raise ValueError('出库批号与所选库存的入库批号不一致，请重新选择批次')
    item['batch_number'] = number
    return number
