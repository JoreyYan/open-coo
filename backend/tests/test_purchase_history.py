"""Exercise legacy purchase revisions without real databases or Feishu writes."""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.tests.test_md_write import FakeSB  # noqa: E402
import master_data as md  # noqa: E402
import purchase_history as history  # noqa: E402


class DatabaseError(Exception):
    def __init__(self, message, code='P0001'):
        super().__init__(message)
        self.code, self.message = code, message


class HistoryDB(FakeSB):
    """Transaction test double; SQL is separately executable in a local database."""
    def __init__(self):
        super().__init__()
        self.calls, self.unavailable, self.fail_after_header = [], False, False

    def rpc(self, name, params):
        assert name == history.RPC
        self.calls.append(copy.deepcopy(params))

        def execute():
            if self.unavailable:
                raise DatabaseError('function not found', 'PGRST202')
            with self.lock:
                original = copy.deepcopy(self.db)
                try:
                    audit = self.db.setdefault('purchase_order_change', [])
                    old = next((x for x in audit if x['id'] == params['p_id']), None)
                    if old:
                        if (old['record_id'], old['input_patch'], old['actor'], old['via']) != (
                                params['p_record'], params['p_patch'], params['p_actor'], params['p_via']):
                            raise DatabaseError('同一操作 ID 不能用于不同的采购修订')
                        return SimpleNamespace(data={'id': old['record_id'], 'record_id': old['record_id'],
                                                     'fields': old['raw_after'], 'reused': True})
                    row = next(x for x in self.db['purchase_order'] if x['feishu_record_id'] == params['p_record'])
                    if row['raw'] != params['p_expected']:
                        raise DatabaseError('采购单已被其他操作修改')
                    before = copy.deepcopy(row)
                    row.update(copy.deepcopy(params['p_header']), raw=copy.deepcopy(params['p_raw']))
                    if self.fail_after_header:
                        raise DatabaseError('simulated item failure', 'XX000')
                    all_items = self.db['purchase_order_item']
                    own = [x for x in all_items if x['po_id'] == row['id']]
                    for proposed in params['p_items']:
                        current = next((x for x in own if x['line_no'] == proposed['line_no']), None)
                        if current is None:
                            current = {'id': str(uuid4()), 'po_id': row['id']}
                            all_items.append(current)
                        current.update(copy.deepcopy(proposed))
                    keep = {x['line_no'] for x in params['p_items']}
                    self.db['purchase_order_item'] = [x for x in all_items if x['po_id'] != row['id'] or x['line_no'] in keep]
                    audit.append({'id': params['p_id'], 'record_id': params['p_record'],
                                  'input_patch': params['p_patch'], 'raw_before': before['raw'],
                                  'raw_after': params['p_raw'], 'actor': params['p_actor'], 'via': params['p_via']})
                    return SimpleNamespace(data={'id': params['p_record'], 'record_id': params['p_record'],
                                                 'fields': params['p_raw'], 'reused': False})
                except Exception:
                    self.db = original
                    raise
        return SimpleNamespace(execute=execute)


@pytest.fixture
def db(monkeypatch):
    state = HistoryDB()
    raw = {'订单号': '00000329-PO', '采购标的': [{'record_ids': ['recZ1', 'recZ2'],
           'text': 'Capacitor A,Capacitor B'}], '数量': '100,200', '单价': '1.25,2.5',
           '型号规格': 'A,B', '单位': 'pcs', '供应商': 'Supplier', '采购目的': '量产',
           '是否到货': '未到货', '付款状态': '待开单', '备注': 'Keep this original remark',
           '采购主体': '苏州示例科技科技有限公司', '收货地址': 'Suzhou', '税率': 0.13}
    types = {'订单号': 1005, '采购标的': 18, '数量': 1, '单价': 1, '型号规格': 1, '单位': 1,
             '供应商': 1, '采购目的': 3, '是否到货': 3, '付款状态': 3, '备注': 1,
             '采购主体': 3, '收货地址': 1, '税率': 2, '金额(含税)': 1, '采购单': 17,
             '交货日期': 5, '交期进展': 1, '金蝶订单号': 1, '交易币种': 20}
    choices = {'采购目的': ['量产'], '是否到货': ['未到货', '部分到货'], '付款状态': ['待开单'],
               '采购主体': ['苏州示例科技科技有限公司', '陕西示例科技科技有限公司']}
    state.db['erp_table'] = [{'table_id': history.PURCHASE_TABLE,
                              'fields': [{'field_name': key, 'type': value,
                                          'property': {'options': [{'name': option} for option in choices.get(key, [])]}}
                                         for key, value in types.items()]}]
    state.db['erp_record'] = [{'table_id': history.PURCHASE_TABLE, 'record_id': 'recPO1', 'deleted_at': None}]
    state.db['purchase_order'] = [{'id': 'po-1', 'feishu_record_id': 'recPO1', 'raw': raw,
                                   'received_total': 17, 'order_no': '00000329-PO'},
                                  {'id': 'po-other', 'feishu_record_id': 'recOther', 'raw': {'订单号': 'other'}}]
    state.db['purchase_order_item'] = [
        {'id': 'item-1', 'po_id': 'po-1', 'line_no': 1, 'qty': '100', 'unit_price': '1.25',
         'subitem_record_id': 'recZ1', 'item_name': 'Capacitor A', 'zb_code': 'ZB-1'},
        {'id': 'item-2', 'po_id': 'po-1', 'line_no': 2, 'qty': '200', 'unit_price': '2.5',
         'subitem_record_id': 'recZ2', 'item_name': 'Capacitor B', 'zb_code': 'ZB-2'},
        {'id': 'item-other', 'po_id': 'po-other', 'line_no': 1, 'unit_price': '99'},
    ]
    monkeypatch.setattr(md, 'native_records', lambda table: [
        {'record_id': 'recZ1', 'fields': {'产品名称': 'Capacitor A', '物料编号': 'ZB-1'}},
        {'record_id': 'recZ2', 'fields': {'产品名称': 'Capacitor B', '物料编号': 'ZB-2'}},
    ])
    return state


def test_price_raw_normalized_rows_and_audit_apply_together_preserving_ids(db):
    old = copy.deepcopy(db.db['purchase_order'][0]['raw'])
    unrelated = copy.deepcopy(db.db['purchase_order_item'][2])
    result = history.update_record('recPO1', {'单价': '1.500000000001,2.5'}, db,
                                   expected_raw=old, actor='buyer@example.com', via='price-editor')
    assert result['record_id'] == 'recPO1'
    assert db.db['purchase_order'][0]['received_total'] == 17
    assert db.db['purchase_order_item'][0]['id'] == 'item-1'
    assert db.db['purchase_order_item'][0]['unit_price'] == '1.500000000001'
    assert db.db['purchase_order_item'][1]['unit_price'] == '2.5'
    assert db.db['purchase_order_item'][2] == unrelated
    assert len(db.db['purchase_order_change']) == 1
    assert db.db['purchase_order_change'][0]['raw_before'] == old


def test_scientific_numeric_text_does_not_change_meaning_during_normalization(db):
    history.update_record('recPO1', {'单价': '1e3,2.5'}, db)
    assert db.db['purchase_order_item'][0]['unit_price'] == '1E+3'
    assert db.db['purchase_order_item'][0]['amount'] == '100000.00'


def test_due_date_state_and_buyer_changes_preserve_other_raw_fields(db):
    raw = copy.deepcopy(db.db['purchase_order'][0]['raw'])
    history.update_record('recPO1', {'交货日期': 1794009600000, '是否到货': '部分到货',
                                    '采购主体': '陕西示例科技科技有限公司', '收货地址': 'Xuzhou'}, db)
    saved = db.db['purchase_order'][0]
    assert saved['arrival_status'] == '部分到货'
    assert saved['raw']['采购标的'] == raw['采购标的']
    assert saved['raw']['交货日期'] == 1794009600000
    assert saved['raw']['收货地址'] == 'Xuzhou'
    assert db.calls[0]['p_actor'] == 'erp-service'


def test_stale_snapshot_and_reused_id_with_different_payload_are_conflicts(db):
    old = copy.deepcopy(db.db['purchase_order'][0]['raw'])
    operation = str(uuid4())
    history.update_record('recPO1', {'交期进展': 'Confirmed'}, db, expected_raw=old, operation_id=operation)
    before = copy.deepcopy(db.db)
    with pytest.raises(history.PurchaseHistoryError) as stale:
        history.update_record('recPO1', {'交期进展': 'Changed'}, db, expected_raw=old)
    assert stale.value.status == 409 and db.db == before
    with pytest.raises(history.PurchaseHistoryError) as reused:
        history.update_record('recPO1', {'交期进展': 'Different'}, db, operation_id=operation)
    assert reused.value.status == 409 and db.db == before


def test_same_operation_retry_has_no_duplicate_mutation_or_audit(db):
    raw = copy.deepcopy(db.db['purchase_order'][0]['raw'])
    operation = str(uuid4())
    first = history.update_record('recPO1', {'交期进展': 'Confirmed'}, db,
                                  expected_raw=raw, operation_id=operation)
    second = history.update_record('recPO1', {'交期进展': 'Confirmed'}, db,
                                   expected_raw=raw, operation_id=operation)
    assert first['fields'] == second['fields'] and second['reused'] is True
    assert len(db.db['purchase_order_change']) == 1


def test_transaction_failure_does_not_leave_changed_raw_or_items(db):
    before = copy.deepcopy(db.db)
    db.fail_after_header = True
    with pytest.raises(history.PurchaseHistoryError) as failure:
        history.update_record('recPO1', {'单价': '3,4'}, db)
    assert failure.value.status == 503 and db.db == before


@pytest.mark.parametrize('patch', [{'unknown': 'x'}, {'订单号': 'new'}, {'交易币种': 'USD'},
                                  {'单价': 'NaN'}, {'交货日期': float('inf')}, {'是否到货': 'unregistered'}])
def test_unknown_generated_and_nonfinite_fields_fail_before_write(db, patch):
    before = copy.deepcopy(db.db)
    with pytest.raises(history.PurchaseHistoryError):
        history.update_record('recPO1', patch, db)
    assert not db.calls and db.db == before


def test_removed_legacy_record_is_not_resurrected(db):
    db.db['erp_record'] = [{'table_id': history.PURCHASE_TABLE, 'record_id': 'recPO1', 'deleted_at': 'removed'}]
    with pytest.raises(history.PurchaseHistoryError) as removed:
        history.update_record('recPO1', {'交期进展': 'new'}, db)
    assert removed.value.status == 409 and not db.calls


def test_missing_active_index_does_not_resurrect_an_orphan_raw_order(db):
    db.db['erp_record'] = []
    with pytest.raises(history.PurchaseHistoryError) as missing:
        history.update_record('recPO1', {'交期进展': 'new'}, db)
    assert missing.value.status == 503 and missing.value.code == 'PURCHASE_ACTIVE_INDEX_NOT_READY'
    assert not db.calls


def test_missing_rpc_returns_explicit_migration_error_without_fallback(db):
    before = copy.deepcopy(db.db)
    db.unavailable = True
    with pytest.raises(history.PurchaseHistoryError) as missing:
        history.update_record('recPO1', {'交货日期': None}, db)
    assert missing.value.code == 'PURCHASE_REVISION_NOT_READY'
    assert 'purchase_history.sql' in str(missing.value) and db.db == before


def test_attachment_revision_requires_a_stored_object_and_keeps_file_identity(db):
    with pytest.raises(history.PurchaseHistoryError, match='对象存储'):
        history.update_record('recPO1', {'采购单': [{'file_token': 'file-local'}]}, db)
    assert not db.calls
    db.db['erp_file'] = [{'file_token': 'file-local', 'name': 'revised.pdf', 'size': 123,
                          'bucket': 'erp-files', 'storage_path': 'po/revised.pdf'}]
    history.update_record('recPO1', {'采购单': [{'file_token': 'file-local'}]}, db)
    assert db.db['purchase_order'][0]['raw']['采购单'][0] == {
        'file_token': 'file-local', 'name': 'revised.pdf', 'size': 123}


def test_header_audit_supplies_verified_actor_and_rejects_forged_marker(db):
    operation = str(uuid4())
    old = copy.deepcopy(db.db['purchase_order'][0]['raw'])
    patch = {'采购主体': '陕西示例科技科技有限公司', '收货地址': 'Xuzhou',
             '备注': old['备注'] + '\n[主体修改:' + operation + ']'}
    with pytest.raises(history.PurchaseHistoryError, match='审批记录不存在'):
        history.update_record('recPO1', patch, db)
    db.db['po_header_change'] = [{'id': operation, 'source': 'legacy', 'po_key': 'recPO1',
                                  'status': 'pending', 'actor': 'verified@example.com',
                                  'buyer': patch['采购主体'], 'ship_addr': patch['收货地址'],
                                  'snapshot': {'fields': old}}]
    history.update_record('recPO1', patch, db)
    assert db.calls[-1]['p_id'] == operation
    assert db.calls[-1]['p_actor'] == 'verified@example.com'
    assert db.calls[-1]['p_via'] == 'po-header-audit'
    history.update_record('recPO1', patch, db)
    assert len(db.db['purchase_order_change']) == 1


def test_price_audit_cannot_be_used_for_a_different_price(db):
    from po_prices import legacy_patch
    operation = str(uuid4())
    old = copy.deepcopy(db.db['purchase_order'][0]['raw'])
    db.db['po_price_change'] = [{'id': operation, 'source': 'legacy', 'po_key': 'recPO1',
                                 'status': 'pending', 'actor': 'verified@example.com', 'line_no': 1,
                                 'new_price': '1.5', 'snapshot': {'fields': old}}]
    patch = {**legacy_patch(old, 1, '1.5'), '备注': old['备注'] + '\n[单价修改:' + operation + ']'}
    wrong = {**patch, '单价': '9,2.5'}
    with pytest.raises(history.PurchaseHistoryError, match='已核准内容'):
        history.update_record('recPO1', wrong, db)
    assert not db.calls
    history.update_record('recPO1', patch, db)
    assert db.calls[-1]['p_actor'] == 'verified@example.com'


def test_kingdee_references_update_raw_column_and_audit_without_changing_our_identity(db):
    before_items = copy.deepcopy(db.db['purchase_order_item'])
    history.update_record('recPO1', {'金蝶订单号': 'CGDD-260610-000123,CGDD-260611-000124,CGDD-260610-000123'},
                          db, actor='verified@example.com')
    row = db.db['purchase_order'][0]
    assert row['order_no'] == row['raw']['订单号'] == '00000329-PO'
    assert row['received_total'] == 17 and row['feishu_record_id'] == 'recPO1'
    assert row['kingdee_order_nos'] == ['CGDD-260610-000123', 'CGDD-260611-000124']
    assert row['raw']['金蝶订单号'] == 'CGDD-260610-000123,CGDD-260611-000124'
    assert [item['id'] for item in db.db['purchase_order_item']] == [item['id'] for item in before_items]
    assert db.db['purchase_order_change'][-1]['input_patch'] == {'金蝶订单号': row['raw']['金蝶订单号']}


def test_invalid_or_candidate_kingdee_reference_does_not_start_revision(db):
    before = copy.deepcopy(db.db)
    with pytest.raises(history.PurchaseHistoryError, match='格式'):
        history.update_record('recPO1', {'金蝶订单号': '候选 CGDD-260610-000123'}, db)
    assert db.db == before and not db.calls
