"""Read confirmed historical material supplements embedded in work-order notes.

These records document historical receipt/return facts without creating stock
movements or replacing warehouse issue records. The trace API publishes business
fields only; material audit notes and work-order free text remain private.
"""
import json
import math
from datetime import datetime

START = '[SOAI-MATERIAL-HISTORY:1]'
END = '[/SOAI-MATERIAL-HISTORY:1]'
_QUANTITIES = ('planned_qty', 'received_qty', 'returned_qty', 'net_retained_qty')


def _text(value, field, required=False):
    if value is None and not required:
        return ''
    if not isinstance(value, str) or len(value) > 3000 or (required and not value.strip()):
        raise ValueError(f'历史物料补录的 {field} 无效')
    return value.strip()


def read_history(note, ww_no):
    """Return a validated supplement for this order, or None without a block.

    Malformed, duplicated or differently bound blocks raise ValueError so the
    trace can show a warning alongside independently readable warehouse records.
    """
    if not isinstance(note, str) or (START not in note and END not in note):
        return None
    if note.count(START) != 1 or note.count(END) != 1:
        raise ValueError('历史物料补录区块重复或不完整')
    begin, end = note.index(START) + len(START), note.index(END)
    if end < begin:
        raise ValueError('历史物料补录区块顺序错误')
    try:
        raw = json.loads(note[begin:end])
    except (ValueError, TypeError) as error:
        raise ValueError('历史物料补录不是有效 JSON') from error
    if not isinstance(raw, dict) or type(raw.get('schema_version')) is not int or raw['schema_version'] != 1:
        raise ValueError('历史物料补录版本无效')
    if raw.get('ww_no') != ww_no:
        raise ValueError('历史物料补录与当前委外批次不符')
    out = {'schema_version': 1, 'ww_no': ww_no}
    for field in ('record_id', 'recorded_at', 'confirmed_by', 'source', 'scope_note'):
        out[field] = _text(raw.get(field), field, required=True)
    try:
        recorded_at = datetime.fromisoformat(out['recorded_at'].replace('Z', '+00:00'))
        if recorded_at.tzinfo is None:
            raise ValueError('missing timezone')
    except ValueError as error:
        raise ValueError('历史物料补录登记时间必须带时区') from error
    materials = raw.get('materials')
    if not isinstance(materials, list) or not 1 <= len(materials) <= 200:
        raise ValueError('历史物料补录须有 1–200 条物料')
    out['materials'] = []
    seen = set()
    movement_keys = set()
    for row in materials:
        if not isinstance(row, dict):
            raise ValueError('历史物料明细无效')
        item = {key: _text(row.get(key), key, required=True) for key in ('material_code', 'name')}
        if item['material_code'] in seen:
            raise ValueError('历史物料补录料号重复')
        seen.add(item['material_code'])
        for field in _QUANTITIES:
            if field not in row or row[field] is None:
                continue
            value = row[field]
            try:
                valid = type(value) in (int, float) and math.isfinite(value) and value >= 0
            except OverflowError:
                valid = False
            if not valid:
                raise ValueError('历史物料数量须为非负有限数字')
            item[field] = value
        received, returned = item.get('received_qty'), item.get('returned_qty')
        if received is not None and returned is not None:
            net = received - returned
            if net < 0 or ('net_retained_qty' in item and abs(item['net_retained_qty'] - net) > 1e-6):
                raise ValueError('历史物料实收、退回与净留用数量不一致')
            item['net_retained_qty'] = net
        elif 'net_retained_qty' in item:
            raise ValueError('净留用数量缺少实收或退回依据')
        batch = _text(row.get('batch_number'), 'batch_number')
        kind = row.get('batch_kind')
        if batch:
            if kind not in ('historical_aggregation', 'supplier'):
                raise ValueError('历史物料批号必须注明归集或供应商批号')
            item.update(batch_number=batch, batch_kind=kind)
        elif kind:
            raise ValueError('历史物料批号类型缺少批号')
        for field in ('note', 'reference_note', 'internal_note', 'unit'):
            if row.get(field) is not None:
                item[field] = _text(row[field], field)
        for field in ('source_movements', 'related_movements'):
            if field not in row:
                continue
            keys = row[field]
            if not isinstance(keys, list) or len(keys) > 200:
                raise ValueError('历史出库关联须为最多200条原流水编号')
            for key in keys:
                if not isinstance(key, str) or not key.strip() or len(key) > 200 or key in movement_keys:
                    raise ValueError('历史出库流水编号无效或重复')
                movement_keys.add(key)
            item[field] = keys
        out['materials'].append(item)
    return out


def public_history(history):
    """Project customer-visible material facts without internal audit notes."""
    if history is None:
        return None
    fields = ('material_code', 'name', 'unit', *_QUANTITIES, 'batch_number', 'batch_kind')
    return {'schema_version': history['schema_version'], 'ww_no': history['ww_no'],
            'materials': [{key: row[key] for key in fields if key in row} for row in history['materials']]}
