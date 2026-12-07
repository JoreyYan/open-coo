"""Procurement execution and product-cost tables held by the ERP record store.

Source table, field and record IDs remain unchanged. This module prepares and
replays capture files without opening a database or making network requests;
erp_local owns the runtime adapter, persistence and computed-field evaluation.
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import copy
import os
from collections import Counter

import erp_local_model as M

EXECUTION_TABLE = site_config.get('PROCUREMENT_EXEC_TABLE_ID')
COST_TABLE = site_config.get('COST_TABLE_ID')
PURCHASE_TABLE = site_config.get('PURCHASE_TABLE_ID')
TABLES = {EXECUTION_TABLE: '采购执行', COST_TABLE: '产品成本'}

_REQUIRED = {
    EXECUTION_TABLE: {'订单号': M.T_TEXT, '交期': M.T_DATE, '交期进展': M.T_TEXT,
                      '采购标的': M.T_LOOKUP, '采购数量': M.T_LOOKUP, '到货状态': M.T_LOOKUP},
    COST_TABLE: {'产品': M.T_LINK, '综合成本_含税': M.T_NUMBER, '目标毛利率(%)': M.T_NUMBER},
}


def prepare_snapshot(table_id, fields, records):
    """Return existing erp_table/erp_record payloads; never write the database.

    Missing required fields, unsupported computations and duplicate source IDs
    reject the capture. Lookup values are recomputed from their target tables,
    rather than persisted as stale text. The caller must replay before import.
    """
    if table_id not in TABLES:
        raise ValueError('不属于采购执行或成本迁移表')
    table = M.Table(table_id, TABLES[table_id], fields)
    if len(table.by_id) != len(table.fields) or len(table.by_name) != len(table.fields):
        raise ValueError(f'{table.name}: 字段ID或名称重复')
    for name, kind in _REQUIRED[table_id].items():
        if name not in table.by_name or table.by_name[name]['type'] != kind:
            raise ValueError(f'{table.name}: 必要字段缺失或类型不符: {name}')
    M.check_supported(table)
    rows, seen = [], set()
    for pos, rec in enumerate(records, 1):
        rid = rec.get('record_id')
        if not isinstance(rid, str) or not rid or rid in seen:
            raise ValueError(f'{table.name}: 记录ID缺失或重复')
        seen.add(rid)
        rows.append({'table_id': table_id, 'record_id': rid,
                     'fields': M.from_feishu(table, rec.get('fields') or {}),
                     'created_time': int(rec.get('created_time') or 0),
                     'last_modified_time': int(rec.get('last_modified_time') or rec.get('created_time') or 0),
                     'created_by': copy.deepcopy(rec.get('created_by')),
                     'last_modified_by': copy.deepcopy(rec.get('last_modified_by')),
                     'pos': pos, 'deleted_at': None})
    return {'schema': {'table_id': table_id, 'name': table.name, 'local': True,
                       'fields': copy.deepcopy(fields)}, 'records': rows}


def replay_snapshot(table_id, fields, records, target_schemas, target_records, limit=20):
    """Compare a capture with ERP-computed values using explicit target snapshots.

    target_records must contain only active source records; cancelled orders are
    still active records. Tombstoned procurement history must be excluded by the
    caller. Examples contain IDs and field names, never business field values.
    """
    source = list(records)
    prepared = prepare_snapshot(table_id, fields, source)
    table = M.Table(table_id, TABLES[table_id], fields)
    tables = dict(target_schemas)
    tables[table_id] = table

    def target_rows(tid):
        if tid not in target_records:
            raise ValueError(f'缺少计算目标表快照: {tid}')
        return target_records[tid]

    def link_text(tid, rid):
        if tid not in tables:
            raise ValueError(f'缺少关联目标字段定义: {tid}')
        row = next((r for r in target_rows(tid) if r['record_id'] == rid), None)
        return M.display_text((row.get('fields') or {}).get(tables[tid].primary)) if row else None

    ctx = M.Context(tables, link_text, target_rows)
    differences, examples = Counter(), []
    for raw, stored in zip(source, prepared['records']):
        got = M.assemble(table, stored['fields'], ctx)
        original = raw.get('fields') or {}
        for name in set(got) | set(original):
            if not M.same_fields(got.get(name), original.get(name)):
                differences[name] += 1
                if len(examples) < limit:
                    examples.append({'record_id': raw['record_id'], 'field': name})
    return {'records': len(source), 'differences': sum(differences.values()),
            'field_diffs': dict(differences), 'examples': examples}


class ExecutionUpdateError(Exception):
    """A two-store execution edit failed; receipts identify completed PO edits."""

    def __init__(self, message, phase, updated_purchase_ids, status=503, unconfirmed_purchase_id=None):
        super().__init__(message)
        self.phase = phase
        self.updated_purchase_ids = list(updated_purchase_ids)
        self.status = status
        self.unconfirmed_purchase_id = unconfirmed_purchase_id


def update_execution(record_id, fields, *, engine, purchase_update, actor, expected_kingdee_order_nos=None):
    """Update execution progress and synchronize ETA through the PO revision service.

    All matching active historical PO rows are revised before the execution row.
    These writes cannot share a transaction. A failure returns confirmed PO IDs
    and the phase whose outcome needs checking; retry reads fresh rows and skips
    ETA values already applied. The caller must authenticate actor before this call.
    """
    from po_references import FIELD as KINGDEE_FIELD, kingdee_order_nos, reference_fields, PoReferenceConflict
    if not fields or set(fields) - {'交期', '交期进展', KINGDEE_FIELD}:
        raise ValueError('只允许修改采购执行交期、进展和金蝶订单号')
    fields = dict(fields)
    if KINGDEE_FIELD in fields:
        if expected_kingdee_order_nos is None:
            raise ValueError('修改金蝶订单号必须提供页面原编号快照，请刷新后重试')
        expected_references = kingdee_order_nos(expected_kingdee_order_nos)
        fields[KINGDEE_FIELD] = ','.join(kingdee_order_nos(fields[KINGDEE_FIELD]))
    if '交期' in fields and fields['交期'] is not None:
        if type(fields['交期']) is not int or fields['交期'] < 0:
            raise ValueError('交期必须是毫秒日期或留空')
    if '交期进展' in fields and not isinstance(fields['交期进展'], str):
        raise ValueError('交期进展必须是文本')
    execution = engine.get(EXECUTION_TABLE, record_id)
    purchase_rows = []
    if '交期' in fields or KINGDEE_FIELD in fields:
        order_no = M.display_text((execution.get('fields') or {}).get('订单号')).strip()
        if not order_no:
            raise ValueError('采购执行行缺少订单号，尚未修改交期')
        purchase_rows = [r for r in engine.external.rows(PURCHASE_TABLE)
                         if M.display_text((r.get('fields') or {}).get('订单号')).strip() == order_no]
        if not purchase_rows:
            raise ValueError('未找到对应的有效历史采购单，尚未修改交期')
    if KINGDEE_FIELD in fields:
        current_references = []
        for row in purchase_rows:
            for number in reference_fields(row.get('fields') or {}):
                if number not in current_references:
                    current_references.append(number)
        if current_references != expected_references:
            raise PoReferenceConflict('金蝶订单号已被其他操作修改，请刷新后重新核对；尚未修改')
    updated = []
    try:
        for row in purchase_rows:
            before = row.get('fields') or {}
            patch = {}
            if '交期' in fields and not M.same_fields(before.get('交货日期'), fields['交期']):
                patch['交货日期'] = fields['交期']
            if KINGDEE_FIELD in fields and not M.same_fields(before.get(KINGDEE_FIELD), fields[KINGDEE_FIELD]):
                patch[KINGDEE_FIELD] = fields[KINGDEE_FIELD]
            if not patch:
                continue
            purchase_update(row['record_id'], patch, expected_raw=before,
                            actor=actor, via='procurement-execution')
            updated.append(row['record_id'])
    except Exception as exc:
        raise ExecutionUpdateError('采购交期同步结果待核；执行行未发起更新，请刷新核对后重试',
                                   'purchase', updated, getattr(exc, 'status', 503), row['record_id']) from exc
    finally:
        if purchase_rows:
            engine.external.forget()
    try:
        execution_fields = {key: value for key, value in fields.items() if key != KINGDEE_FIELD}
        if execution_fields:
            engine.update(EXECUTION_TABLE, record_id, execution_fields)
    except Exception as exc:
        message = ('采购交期已同步，执行行更新结果待核；请刷新核对后重试'
                   if purchase_rows else '执行进展更新结果待核，请刷新核对后重试')
        raise ExecutionUpdateError(message, 'execution', updated, getattr(exc, 'status', 503)) from exc
    return {'po_synced': bool(purchase_rows), 'updated_purchase_ids': updated}
