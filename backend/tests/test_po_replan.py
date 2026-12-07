"""Consolidated supplier schedules replace supply without rewriting receipts."""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import po_replan as R


def source_plan():
    return {'id': str(uuid4()), 'version': 1, 'active': True, 'source_label': 'Supplier confirmation',
        'source_sha256': 'a' * 64, 'source_date': '2026-11-10', 'supplier_rid': 'recSupplier',
        'supplier_name': 'Supplier', 'covered_orders': [
            {'po_record_id': 'old1', 'po_no': '00000001-PO', 'subitem_record_id': 's_core',
             'zb': 'ZB-000010', 'baseline_received': 300}],
        'lines': [{'id': '1', 'source_row': 1, 'kingdee_order_nos': ['CGDD-261030-000001'],
            'original_order_nos': ['00000001-PO'], 'subitem_record_id': 's_core', 'zb': 'ZB-000010',
            'material_name': 'Core', 'material_code': '11010001', 'unit': 'pcs', 'source_qty': 600,
            'qty': 600, 'order_date': '2026-10-28', 'reply': '', 'our_reply': '', 'status': '已发货',
            'scheduled': [{'qty': 400, 'due_ms': 1794268800000, 'date_text': '11/10', 'precision': 'day'}]}]}


def test_new_plan_quantity_and_undated_tail_do_not_inherit_a_shared_cgdd_date():
    plan = source_plan()
    other = copy.deepcopy(plan['lines'][0])
    other.update(id='2', source_row=2, qty=300, source_qty=300, scheduled=[])
    plan['lines'].append(other)
    result = R.project_replans([plan], {'old1': {'s_core': 300}})
    assert result['covered_keys'] == {('old1', 's_core')}
    assert sum(row['remain'] for row in result['supply']) == 900
    assert sum(row['remain'] for row in result['supply'] if row['due'] is None) == 500
    assert next(row for row in result['lines'] if row['id'] == '2')['scheduled'][0]['due_ms'] is None


def test_two_kingdee_numbers_on_one_row_do_not_double_quantity():
    plan = source_plan()
    plan['lines'][0]['kingdee_order_nos'].append('CGDD-261030-000002')
    result = R.project_replans([plan], {'old1': {'s_core': 300}})
    assert sum(row['remain'] for row in result['supply']) == 600
    assert result['lines'][0]['effective_qty'] == 600


def test_one_source_row_cannot_be_imported_twice_under_different_ids():
    plan = source_plan()
    duplicate = copy.deepcopy(plan['lines'][0])
    duplicate['id'] = 'other'
    plan['lines'].append(duplicate)
    with pytest.raises(R.ReplanError, match='同一来源行'):
        R.validate_plan(plan)


def test_new_receipts_consume_earliest_dated_batch_before_undated_quantity():
    plan = source_plan()
    result = R.project_replans([plan], {'old1': {'s_core': 750}})
    assert result['lines'][0]['received_since_activation'] == 450
    assert result['lines'][0]['effective_qty'] == 150
    assert len(result['supply']) == 1 and result['supply'][0]['due'] is None
    assert result['supply'][0]['remain'] == 150


def test_reported_shipped_is_information_and_only_evidenced_baseline_arrival_is_consumed():
    plan = source_plan()
    line = plan['lines'][0]
    line.update(qty=2000, source_qty=2000, scheduled=[], reported_shipped_qty=1428,
                reported_unshipped_qty=572)
    assert R.project_replans([plan], {'old1': {'s_core': 300}})['lines'][0]['effective_qty'] == 2000
    line['baseline_consumed_qty'] = 1000
    result = R.project_replans([plan], {'old1': {'s_core': 500}})
    assert result['lines'][0]['effective_qty'] == 800
    assert result['lines'][0]['received_since_activation'] == 200
    assert result['lines'][0]['baseline_consumed_qty'] == 1000


def test_receipt_reversal_does_not_restore_old_supply_or_increase_source_quantity():
    result = R.project_replans([source_plan()], {'old1': {'s_core': 200}})
    assert result['lines'][0]['effective_qty'] == 600
    assert len(result['adjustments']) == 1


def test_excess_receipts_leave_zero_supply_with_a_review_record():
    result = R.project_replans([source_plan()], {'old1': {'s_core': 1000}})
    assert result['supply'] == [] and result['lines'][0]['effective_qty'] == 0
    assert result['adjustments'][0]['excess_received'] == 100


def test_overlapping_active_coverage_is_rejected():
    first, second = source_plan(), source_plan()
    with pytest.raises(R.ReplanError) as caught:
        R.project_replans([first, second], {})
    assert caught.value.status == 409


@pytest.mark.parametrize('change', ['overqty', 'negative', 'mismatched_material', 'missing_line', 'bad_date'])
def test_invalid_source_cannot_install_partial_or_guessed_supply(change):
    plan = source_plan()
    if change == 'overqty': plan['lines'][0]['scheduled'][0]['qty'] = 601
    if change == 'negative': plan['covered_orders'][0]['baseline_received'] = -1
    if change == 'mismatched_material': plan['lines'][0]['zb'] = 'ZB-000099'
    if change == 'missing_line': plan['lines'] = []
    if change == 'bad_date': plan['source_date'] = '2026-11-31'
    with pytest.raises(R.ReplanError):
        R.validate_plan(plan)


def test_rd_zbr_identity_remains_distinct():
    plan = source_plan()
    plan['covered_orders'][0]['zb'] = plan['lines'][0]['zb'] = 'ZBR-000045'
    assert R.project_replans([plan], {})['supply'][0]['zb'] == 'ZBR-000045'


def test_missing_replan_table_does_not_silently_restore_old_po_supply():
    client = Mock()
    client.table.side_effect = RuntimeError('missing relation')
    with pytest.raises(R.ReplanError) as caught:
        R.get_active_replans(client)
    assert caught.value.status == 503


def test_update_line_rejects_stale_version_before_calling_rpc(monkeypatch):
    plan = source_plan()
    monkeypatch.setattr(R, 'get_active_replans', lambda sb=None: [plan])
    replace = Mock()
    monkeypatch.setattr(R, 'replace_plan', replace)
    with pytest.raises(R.ReplanError) as caught:
        R.update_line(plan['id'], '1', {'qty': 700}, 0, 'buyer')
    assert caught.value.status == 409
    replace.assert_not_called()


def test_planning_and_monthly_inputs_share_canonical_supply_and_keep_original_po():
    sys.path.insert(0, str(Path(__file__).parent))
    import planning_fixture as fx
    plan = source_plan()
    plan['covered_orders'][0]['po_record_id'] = 'po1'
    with fx.mocked(sb_store={'po_replan': [plan]}):
        ctx = fx.dp._planning_inputs('fixture-token')
    assert 'po1' in ctx['purchase_map']
    assert ctx['intransit']['ZB-000010'] == 600
    assert sum(row['remain'] for row in ctx['intransit_pos']['ZB-000010']) == 600
    assert ctx['eta']['ZB-000010'] == 1794268800000
    assert {row.get('is_replan') for row in ctx['intransit_pos']['ZB-000010']} == {True}


def test_native_unique_material_uses_actual_receipts_without_adding_warehouse_again():
    sys.path.insert(0, str(Path(__file__).parent))
    import planning_fixture as fx
    plan = source_plan()
    plan['covered_orders'][0].update(po_record_id='erp:00000009-PO', po_no='00000009-PO',
        subitem_record_id='s_pcb', zb='ZB-000020', baseline_received=100)
    plan['lines'][0].update(subitem_record_id='s_pcb', zb='ZB-000020', original_order_nos=['00000009-PO'])
    native = copy.deepcopy(fx.ERP_POS)
    native[0]['fields']['实际到货数量'] = 150
    with fx.mocked(sb_store={'po_replan': [plan]}, erp_pos=native):
        ctx = fx.dp._planning_inputs('fixture-token')
    assert ctx['purchase_replan_lines'][0]['effective_qty'] == 550
    assert ctx['intransit']['ZB-000020'] == 550


def test_clearing_line_trace_keeps_header_coverage_and_never_revives_old_mrp_supply():
    sys.path.insert(0, str(Path(__file__).parent))
    import planning_fixture as fx
    plan = source_plan()
    plan['covered_orders'][0]['po_record_id'] = 'po1'
    plan['lines'][0]['original_order_nos'] = []
    with fx.mocked(sb_store={'po_replan': [plan]}):
        ctx = fx.dp._planning_inputs('fixture-token')
    assert ctx['intransit']['ZB-000010'] == 600
    assert ctx['purchase_replan_lines'][0]['mapping_status'] == 'pending'
    assert ctx['purchase_replan_lines'][0]['original_order_nos'] == []
    assert all(row['po_record_id'].startswith('replan:') for row in ctx['intransit_pos']['ZB-000010'])


def test_completed_historical373_can_be_line_trace_without_joining_supply_coverage():
    plan = source_plan()
    plan['lines'][0].update(original_order_nos=['00000373-PO'], mapping_status='matched',
                            mapping_note='Historical original document')
    normalized = R.validate_plan(plan)
    assert normalized['lines'][0]['original_order_nos'] == ['00000373-PO']
    result = R.project_replans([plan], {'old1': {'s_core': 300}})
    assert result['covered_keys'] == {('old1', 's_core')}
    assert result['covered_order_nos'] == {'00000001-PO'}
    assert result['lines'][0]['effective_qty'] == 600


def test_old_multiple_number_group_is_not_reported_as_a_row_level_match():
    plan = source_plan()
    plan['lines'][0]['original_order_nos'] = ['00000001-PO', '00000002-PO']
    normalized = R.validate_plan(plan)['lines'][0]
    assert normalized['mapping_status'] == 'legacy_group'
    assert normalized['original_order_nos'] == []
    assert normalized['candidate_order_nos'] == []
    assert normalized['mapping_note']
    assert R.validate_plan(plan)['covered_orders'] == R.validate_plan(source_plan())['covered_orders']


@pytest.mark.parametrize('patch', [
    {'original_order_nos': ['candidate 373']},
    {'original_order_nos': ['CGDD-261030-000005']},
    {'original_order_nos': ['00000373-PO'], 'mapping_status': 'confirmed'},
    {'original_order_nos': [], 'mapping_status': 'matched'},
    {'original_order_nos': ['00000373-PO'], 'mapping_status': 'pending'},
    {'original_order_nos': [], 'mapping_status': 'pending', 'candidate_order_nos': ['373?']},
])
def test_invalid_mapping_metadata_cannot_become_a_concrete_original_reference(patch):
    plan = source_plan()
    plan['lines'][0].update(patch)
    with pytest.raises(R.ReplanError):
        R.validate_plan(plan)
