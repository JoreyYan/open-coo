"""Revise historical purchase orders in Supabase without replacing their identity.

The database RPC applies raw fields, normalized rows and the audit entry in one
transaction. No Feishu request or nontransactional write fallback is permitted.
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import copy
import hashlib
import json
import math
import os
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import UUID, uuid5, NAMESPACE_URL

from po_qty import _text, link_ids
from po_references import FIELD as KINGDEE_FIELD, kingdee_order_nos

PURCHASE_TABLE = site_config.get('PURCHASE_TABLE_ID')
RPC = 'apply_purchase_history_change'
SQL_HINT = '历史采购修订需要负责人执行 backend/sql/purchase_history.sql；尚未修改采购单'
WRITABLE_TYPES = {1, 2, 3, 4, 5, 7, 11, 15, 17, 18}


class PurchaseHistoryError(ValueError):
    """A rejected or unconfirmed purchase revision, suitable for an API response."""

    def __init__(self, message, status=400, code='PURCHASE_REVISION_INVALID'):
        super().__init__(message)
        self.status, self.code = status, code


def _client():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _rows(sb, table, **filters):
    query = sb.table(table).select('*')
    for key, value in filters.items():
        query = query.eq(key, value)
    return query.execute().data or []


def _schema(sb, table_id):
    rows = _rows(sb, 'erp_table', table_id=table_id)
    if len(rows) != 1 or not isinstance(rows[0].get('fields'), list):
        raise PurchaseHistoryError('采购字段定义尚未迁移，请先核对 Supabase 表结构', 503)
    return {field['field_name']: field for field in rows[0]['fields']}


def _link_value(sb, definition, value):
    target = (definition.get('property') or {}).get('table_id')
    ids = value if isinstance(value, list) and all(isinstance(x, str) for x in value) else link_ids(value)
    if (not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids)
            or len(ids) != len(set(ids))):
        raise PurchaseHistoryError('采购关联字段必须使用唯一 record_id 列表')
    if not ids:
        elements = value if isinstance(value, list) else [value]
        explicit_empty = all(isinstance(item, dict) and
                             ('record_ids' in item or 'link_record_ids' in item) and
                             not (item.get('record_ids') or item.get('link_record_ids')) for item in elements)
        if value not in (None, [], '') and not explicit_empty:
            raise PurchaseHistoryError('采购关联字段必须使用 record_id，不能按名称猜测')
        return [{'record_ids': None, 'table_id': target, 'text': None, 'text_arr': [], 'type': 'text'}]
    from master_data import TABLES, native_records
    if target not in TABLES:
        raise PurchaseHistoryError('该采购关联目标尚未切换主数据，不能自动改写', 503)
    records = {record['record_id']: record for record in native_records(target)}
    if any(record_id not in records for record_id in ids):
        raise PurchaseHistoryError('采购关联记录不存在或已删除，请重新选择')
    primary = next((name for name, field in _schema(sb, target).items() if field.get('is_primary')), None)
    if not primary:
        raise PurchaseHistoryError('关联目标缺少主字段定义，不能自动改写', 503)
    names = [_text(records[record_id]['fields'].get(primary)) for record_id in ids]
    return [{'record_ids': ids, 'table_id': target, 'text': ','.join(names),
             'text_arr': names, 'type': 'text'}]


def _value(sb, definition, value):
    field_type = definition.get('type')
    if value is None:
        return None
    if field_type in (1, 3):
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise PurchaseHistoryError('文本或单选字段必须是文本')
        text = str(value)
        if field_type == 3 and text:
            options = (definition.get('property') or {}).get('options')
            if not isinstance(options, list):
                raise PurchaseHistoryError('单选选项定义尚未迁移，不能自动新增选项', 503)
            if text not in {option.get('name') for option in options}:
                raise PurchaseHistoryError('采购单选值不在已登记选项中，请先核对字段定义')
        return text
    if field_type in (2, 5):
        if isinstance(value, bool):
            raise PurchaseHistoryError('数值和日期字段不能使用布尔值')
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise PurchaseHistoryError('数值或日期格式不正确') from exc
        if not math.isfinite(number) or (field_type == 5 and (number < 0 or not number.is_integer())):
            raise PurchaseHistoryError('数值或日期必须是有效有限数值')
        return int(number) if field_type == 5 else number
    if field_type == 7:
        if not isinstance(value, bool):
            raise PurchaseHistoryError('勾选字段必须是布尔值')
        return value
    if field_type == 4:
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise PurchaseHistoryError('多选字段必须是文本列表')
        options = (definition.get('property') or {}).get('options')
        if value and not isinstance(options, list):
            raise PurchaseHistoryError('多选选项定义尚未迁移，不能自动新增选项', 503)
        if set(value) - {option.get('name') for option in options or []}:
            raise PurchaseHistoryError('采购多选值不在已登记选项中，请先核对字段定义')
        return value
    if field_type == 18:
        return _link_value(sb, definition, value)
    if field_type == 17:
        if not isinstance(value, list) or not all(isinstance(x, dict) and
                                                isinstance(x.get('file_token'), str) and x['file_token']
                                                for x in value):
            raise PurchaseHistoryError('附件必须引用已上传的 file_token')
        tokens = [attachment['file_token'] for attachment in value]
        files = (sb.table('erp_file').select('*').in_('file_token', tokens).execute().data or []) if tokens else []
        by_token = {file['file_token']: file for file in files}
        if any(not by_token.get(token, {}).get('storage_path') for token in tokens):
            raise PurchaseHistoryError('采购附件尚未完整保存到本地对象存储，不能登记失效附件', 409)
        return [{**attachment,
                 **({'name': by_token[attachment['file_token']].get('name'),
                     'size': by_token[attachment['file_token']].get('size')}
                    if attachment['file_token'] in by_token else {})} for attachment in value]
    if field_type == 11:
        if not isinstance(value, list) or not all(isinstance(x, dict) and isinstance(x.get('id'), str)
                                                for x in value):
            raise PurchaseHistoryError('人员字段必须使用已确认的人员 ID')
        return value
    if field_type == 15 and isinstance(value, (str, dict)):
        return value
    raise PurchaseHistoryError('该字段类型尚不支持本地采购修订')


def _number(value):
    if value in (None, ''):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        try:
            number = Decimal(re.sub(r'[^\d.\-]', '', str(value)))
        except InvalidOperation:
            return None
    return number if number.is_finite() else None


def _split(value):
    return [part.strip() for part in _text(value).split(',') if part.strip()]


def prepare_normalized(raw, existing_items, materials):
    """Project raw purchase fields with po_sync's established line alignment.

    Header receipt totals and item IDs are preserved by the database. Missing old
    master data may use the same existing item's name/code, never another item.
    Normalized item amounts remain quantity times the stored net unit price.
    """
    remark = _text(raw.get('备注'))
    order_date = raw.get('采购时间')
    if isinstance(order_date, list) and order_date:
        order_date = order_date[0]
    header = {'order_no': _text(raw.get('订单号')).strip(),
              'kingdee_order_nos': kingdee_order_nos(_text(raw.get(KINGDEE_FIELD))),
              'supplier': _text(raw.get('供应商')).strip(),
              'purpose': _text(raw.get('采购目的')).strip(),
              'arrival_status': _text(raw.get('是否到货')).strip(),
              'payment_status': _text(raw.get('付款状态')).strip(),
              'cancelled': '[已取消' in remark or _text(raw.get('草单状态')).strip() == '已驳回',
              'remark': remark[:2000],
              'order_date_ms': int(order_date) if isinstance(order_date, (int, float)) else None}
    ids, names = link_ids(raw.get('采购标的')), _split(raw.get('采购标的'))
    quantities, prices, specs = (_split(raw.get(key)) for key in ('数量', '单价', '型号规格'))
    previous = {int(item['line_no']): item for item in existing_items}
    items = []
    for index in range(max(len(ids), len(names), len(quantities), 1)):
        record_id = ids[index] if index < len(ids) else None
        old = previous.get(index + 1, {})
        material = materials.get(record_id) or (old if old.get('subitem_record_id') == record_id else {})
        quantity = _number(quantities[index]) if index < len(quantities) else None
        unit_price = _number(prices[index] if index < len(prices) else prices[0] if prices else None)
        items.append({'line_no': index + 1, 'subitem_record_id': record_id,
                      'item_name': material.get('name') or material.get('item_name') or
                                   (names[index] if index < len(names) else ''),
                      'zb_code': material.get('zb_code') or None,
                      'model_spec': specs[index] if index < len(specs) else specs[0] if len(specs) == 1 else None,
                      'qty': str(quantity) if quantity is not None else None,
                      'unit': _text(raw.get('单位')).strip() or None,
                      'unit_price': str(unit_price) if unit_price is not None else None,
                      'amount': str((quantity * unit_price).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))
                                if quantity is not None and unit_price is not None else None})
    return header, items


def _audit_identity(sb, record_id, patch, expected, schema, actor, via, operation_id):
    """Resolve responsibility from an existing approved header/price operation.

    Other callers supply a server-verified actor or are recorded as erp-service.
    No external display name is inferred from remarks or treated as a person.
    """
    markers = re.findall(r'\[(单价修改|主体修改):([0-9a-fA-F-]{36})\]', _text(patch.get('备注')))
    old_remark = _text(expected.get('备注'))
    added = [(kind, value) for kind, value in markers if f'[{kind}:{value}]' not in old_remark]
    if len(added) > 1:
        raise PurchaseHistoryError('一次采购修订不能混合多个审批操作')
    if not added and markers:
        receipt_id = str(UUID(markers[-1][1]))
        receipts = _rows(sb, 'purchase_order_change', id=receipt_id)
        if receipts and receipts[0].get('record_id') == record_id and receipts[0].get('input_patch') == patch:
            receipt = receipts[0]
            if actor and actor != receipt.get('actor'):
                raise PurchaseHistoryError('采购修订人员与原操作不一致', 409)
            return receipt_id, receipt['actor'], receipt['via']
    if added:
        kind, marker_id = added[0]
        marker_id = str(UUID(marker_id))
        table = 'po_price_change' if kind == '单价修改' else 'po_header_change'
        operations = _rows(sb, table, id=marker_id)
        if len(operations) != 1:
            raise PurchaseHistoryError('采购修改审批记录不存在，不能采信备注中的身份', 409)
        operation = operations[0]
        if (operation.get('source') != 'legacy' or operation.get('po_key') != record_id
                or operation.get('status') not in ('pending', 'applied') or not operation.get('actor')):
            raise PurchaseHistoryError('采购修改审批归属或状态不匹配', 409)
        if actor and actor != operation['actor']:
            raise PurchaseHistoryError('采购修订人员与已核准操作不一致', 409)
        if operation_id and str(UUID(str(operation_id))) != marker_id:
            raise PurchaseHistoryError('采购修订操作 ID 与审批记录不一致', 409)
        before = (operation.get('snapshot') or {}).get('fields')
        from po_prices import fingerprint, legacy_patch
        if not isinstance(before, dict) or fingerprint({'fields': before}) != fingerprint({'fields': expected}):
            raise PurchaseHistoryError('采购单已在审批后变化，请重新打开核对', 409)
        allowed = {'备注', '采购单'}
        if kind == '主体修改':
            allowed.update({'采购主体', '收货地址'})
            if patch.get('采购主体') != operation['buyer'] or patch.get('收货地址') != operation['ship_addr']:
                raise PurchaseHistoryError('采购主体或地址与审批内容不一致', 409)
        else:
            approved = legacy_patch(before, operation['line_no'], operation['new_price'],
                                    (operation.get('snapshot') or {}).get('pricing'))
            allowed.update(approved)
            for key, value in approved.items():
                if key not in schema or schema[key].get('type') not in WRITABLE_TYPES:
                    continue
                actual = patch.get(key, expected.get(key))
                if _value(sb, schema[key], actual) != _value(sb, schema[key], value):
                    raise PurchaseHistoryError('采购改价字段与已核准内容不一致', 409)
        if set(patch) - allowed:
            raise PurchaseHistoryError('审批修改中夹带了其他采购字段', 409)
        return marker_id, operation['actor'], 'po-price-audit' if kind == '单价修改' else 'po-header-audit'
    actor, via = actor or 'erp-service', via or 'purchase-table-adapter'
    if operation_id:
        return str(UUID(str(operation_id))), actor, via
    identity = json.dumps({'record_id': record_id, 'expected': expected, 'patch': patch,
                           'actor': actor, 'via': via}, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return str(uuid5(NAMESPACE_URL, hashlib.sha256(identity.encode()).hexdigest())), actor, via


def update_record(record_id, fields, sb=None, *, expected_raw=None, actor='', via='', operation_id=None):
    """Atomically revise one existing legacy purchase record through the SQL RPC.

    expected_raw is the caller's full source snapshot when available. Otherwise
    the current database snapshot is used as the compare-and-set condition.
    operation_id may be reused only for the same record and exact same patch.
    Unsupported/generated fields fail before any write; no record is recreated.
    """
    if not isinstance(record_id, str) or not re.fullmatch(r'rec[A-Za-z0-9]+', record_id):
        raise PurchaseHistoryError('历史采购记录 ID 无效')
    if not isinstance(fields, dict) or not fields:
        raise PurchaseHistoryError('采购修订必须提供非空字段对象')
    sb = sb or _client()
    schema = _schema(sb, PURCHASE_TABLE)
    for key in fields:
        if key not in schema or schema[key].get('type') not in WRITABLE_TYPES:
            raise PurchaseHistoryError(f'不能修改未知、公式或自动编号字段: {key}')
    normalized_patch = {key: _value(sb, schema[key], value) for key, value in fields.items()}
    if KINGDEE_FIELD in normalized_patch:
        try:
            normalized_patch[KINGDEE_FIELD] = ','.join(kingdee_order_nos(normalized_patch[KINGDEE_FIELD]))
        except ValueError as exc:
            raise PurchaseHistoryError(str(exc)) from exc
    for key in ('数量', '单价', '金额(含税)', '税率', '工程费', '治具费', '测试架费'):
        if key not in normalized_patch or normalized_patch[key] in (None, ''):
            continue
        for part in _text(normalized_patch[key]).replace('，', ',').split(','):
            try:
                value = Decimal(part.strip().removesuffix('%'))
            except InvalidOperation as exc:
                raise PurchaseHistoryError(f'{key} 必须使用明确的有限数值') from exc
            if not value.is_finite():
                raise PurchaseHistoryError(f'{key} 必须使用明确的有限数值')
    records = _rows(sb, 'purchase_order', feishu_record_id=record_id)
    if len(records) != 1:
        raise PurchaseHistoryError('历史采购单不存在或记录不唯一，不能修订', 404)
    current = records[0]
    tombstones = _rows(sb, 'erp_record', table_id=PURCHASE_TABLE, record_id=record_id)
    if len(tombstones) != 1:
        raise PurchaseHistoryError('历史采购活跃清单尚未完整迁移，不能仅凭旧 raw 修订', 503,
                                   'PURCHASE_ACTIVE_INDEX_NOT_READY')
    if any(row.get('deleted_at') for row in tombstones):
        raise PurchaseHistoryError('该历史采购单已移除，不能恢复或修订', 409)
    raw = current.get('raw')
    if not isinstance(raw, dict) or (expected_raw is not None and not isinstance(expected_raw, dict)):
        raise PurchaseHistoryError('历史采购原始字段不完整，请先核对', 409)
    expected = copy.deepcopy(raw if expected_raw is None else expected_raw)
    proposed = {**copy.deepcopy(expected), **normalized_patch}
    try:
        json.dumps(proposed, ensure_ascii=False, allow_nan=False)
        operation, actor, via = _audit_identity(sb, record_id, normalized_patch, expected, schema,
                                               actor, via, operation_id)
    except PurchaseHistoryError:
        raise
    except (ValueError, TypeError) as exc:
        raise PurchaseHistoryError('采购修订字段或操作 ID 无效') from exc
    existing_items = _rows(sb, 'purchase_order_item', po_id=current['id'])
    from master_data import SUBITEM, native_records
    materials = {record['record_id']: {'name': _text(record['fields'].get('产品名称')),
                                      'zb_code': _text(record['fields'].get('物料编号'))}
                 for record in native_records(SUBITEM)}
    header, items = prepare_normalized(proposed, existing_items, materials)
    try:
        result = sb.rpc(RPC, {'p_id': operation, 'p_record': record_id, 'p_expected': expected,
                             'p_patch': normalized_patch, 'p_raw': proposed, 'p_header': header,
                             'p_items': items, 'p_actor': actor, 'p_via': via}).execute().data
    except Exception as exc:
        code = str(getattr(exc, 'code', ''))
        if code in ('PGRST202', 'PGRST205', '42883', '42P01'):
            raise PurchaseHistoryError(SQL_HINT, 503, 'PURCHASE_REVISION_NOT_READY') from exc
        if code in ('P0001', '40001', '23505'):
            raise PurchaseHistoryError(str(getattr(exc, 'message', '') or exc), 409,
                                       'PURCHASE_REVISION_CONFLICT') from exc
        raise PurchaseHistoryError('采购修订结果尚未确认，请按操作 ID 核对后重试：' + operation,
                                   503, 'PURCHASE_REVISION_UNCONFIRMED') from exc
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    if not isinstance(result, dict) or result.get('record_id') != record_id or not isinstance(result.get('fields'), dict):
        raise PurchaseHistoryError('采购修订返回不完整，请先核对操作 ID：' + operation,
                                   503, 'PURCHASE_REVISION_UNCONFIRMED')
    return result
