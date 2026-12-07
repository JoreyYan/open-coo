"""Procurement views share receipt allocation and authenticated audit identities."""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
import po_replan_views as views
import procurement_identity as identity
import ww_kitting_api


def source_plan():
    return {
        'id': '11111111-1111-4111-8111-111111111111', 'version': 3,
        'source_label': 'Supplier confirmation', 'source_sha256': 'a' * 64,
        'source_date': '2026-11-10', 'supplier_rid': 'supplier1',
        'supplier_name': 'PCB Supplier',
        'covered_orders': [{
            'po_record_id': 'erp:old1', 'po_no': '00000001-PO',
            'subitem_record_id': 'pcb1', 'zb': 'ZB-000199',
            'baseline_received': 1120,
        }],
        'lines': [{
            'id': 'source14', 'source_row': 14,
            'kingdee_order_nos': ['CGDD-261030-000005'],
            'original_order_nos': ['00000001-PO'],
            'subitem_record_id': 'pcb1', 'zb': 'ZB-000199',
            'material_name': 'Winding PCB', 'material_code': '11010001',
            'unit': 'pcs', 'source_qty': 2000, 'qty': 2000,
            'baseline_consumed_qty': 1120, 'order_date': '2026-08-19',
            'reply': 'Remaining unshipped 572pcs', 'our_reply': '',
            'status': '已发货', 'reported_shipped_qty': 1428,
            'reported_unshipped_qty': 572, 'scheduled': [],
        }],
    }


def warehouse(qty, *, po='erp:old1', material='pcb1', revoked=False):
    return {'record_id': 'batch1', 'fields': {
        '关联采购订单': [{'record_ids': [po]}],
        '物料': [{'record_ids': [material]}], '入库数量': str(qty),
        '批次备注': '[已撤销]' if revoked else '',
    }}


def native(qty, *, codes=('ZB-000199',), pdf=True):
    fields = {'实际到货数量': qty}
    if pdf:
        fields['_pdf_lines'] = [{'zb_code': code} for code in codes]
    else:
        fields['_zb_codes'] = list(codes)
    return {'record_id': 'erp:old1', 'fields': fields}


def purchase(*, codes=('ZB-000199',)):
    row = native(1120, codes=codes)
    row['fields'].update(订单号='00000001-PO', _erp_po=True)
    return row


@pytest.mark.parametrize('warehouse_qty,native_qty,expected', [
    (1120, 1120, 1120), (1120, 1428, 1428), (1428, 1120, 1428),
])
def test_native_same_material_uses_maximum_of_two_receipt_representations(
        warehouse_qty, native_qty, expected):
    by_material, totals = views.received_maps(
        [source_plan()], [warehouse(warehouse_qty)], [native(native_qty)])
    assert totals['erp:old1'] == expected
    assert by_material['erp:old1']['pcb1'] == expected


@pytest.mark.parametrize('pdf', [True, False])
def test_native_unique_material_can_use_pdf_or_explicit_zb_identity(pdf):
    by_material, _ = views.received_maps(
        [source_plan()], [], [native(1428, pdf=pdf)])
    assert by_material['erp:old1']['pcb1'] == 1428


@pytest.mark.parametrize('codes', [
    ('ZB-000198',), ('ZB-000199', 'ZB-000198'), (),
])
def test_native_unknown_or_different_material_does_not_allocate_whole_po_receipts(codes):
    by_material, totals = views.received_maps(
        [source_plan()], [warehouse(1120)], [native(9000, codes=codes)])
    assert by_material['erp:old1']['pcb1'] == 1120
    assert totals['erp:old1'] == 1120


def test_native_multi_material_coverage_does_not_assign_header_receipts_to_one_material():
    plan = source_plan()
    plan['covered_orders'].append({
        'po_record_id': 'erp:old1', 'po_no': '00000001-PO',
        'subitem_record_id': 'pcb2', 'zb': 'ZB-000198', 'baseline_received': 0,
    })
    by_material, _ = views.received_maps([plan], [warehouse(1120)], [native(9000)])
    assert by_material['erp:old1']['pcb1'] == 1120
    assert by_material['erp:old1'].get('pcb2', 0) == 0


def test_revoked_and_unlinked_warehouse_receipts_do_not_consume_a_covered_material():
    rows = [warehouse(1000), warehouse(120), warehouse(500, revoked=True),
            warehouse(800, po='unrelated'), warehouse(700, material='unrelated')]
    no_po = warehouse(900)
    no_po['fields']['关联采购订单'] = []
    rows.append(no_po)
    by_material, _ = views.received_maps([source_plan()], rows, [])
    assert by_material['erp:old1']['pcb1'] == 1120
    result = views.read_projection(rows, [], [source_plan()])
    assert result['lines'][0]['effective_qty'] == 880


@pytest.mark.parametrize('received_qty', [1120, 1428])
def test_stored_and_assembled_links_produce_identical_receipts_and_remaining_supply(received_qty):
    plan = source_plan()
    plan['covered_orders'][0].update(po_record_id='recPurchase1', subitem_record_id='recPcb1')
    plan['lines'][0]['subitem_record_id'] = 'recPcb1'
    assembled = warehouse(received_qty, po='recPurchase1', material='recPcb1')
    stored = copy.deepcopy(assembled)
    stored['fields']['关联采购订单'] = ['recPurchase1']
    stored['fields']['物料'] = ['recPcb1']
    assembled_maps = views.received_maps([plan], [assembled], [])
    stored_maps = views.received_maps([plan], [stored], [])
    assert stored_maps == assembled_maps
    assert stored_maps[0]['recPurchase1']['recPcb1'] == received_qty
    assert stored_maps[1]['recPurchase1'] == received_qty
    stored_projection = views.read_projection([stored], [], [plan])
    assert stored_projection == views.read_projection([assembled], [], [plan])
    assert stored_projection['lines'][0]['effective_qty'] == 2000 - received_qty


def test_source_quantity_reported_shipments_and_evidenced_receipts_remain_separate():
    plan = source_plan()
    before = copy.deepcopy(plan)
    projection = views.read_projection([warehouse(1120)], [], [plan])
    row, = views.execution_rows(projection)
    assert row['qty'] == '2000'
    assert row['source_qty'] == 2000
    assert row['unit'] == 'pcs'
    assert row['open_qty'] == 880
    assert row['actual_qty'] == '1120'
    assert row['reported_shipped_qty'] == 1428
    assert row['reported_unshipped_qty'] == 572
    assert row['arrival_status'] == '已发货'
    assert row['delivery_date_ms'] is None
    assert row['scheduled'][0]['remain'] == 880
    assert plan == before


def test_only_new_verified_receipts_reduce_remaining_supply_after_activation():
    projection = views.read_projection([warehouse(1428)], [native(1428)], [source_plan()])
    row, = views.execution_rows(projection)
    assert row['qty'] == '2000' and row['source_qty'] == 2000
    assert row['open_qty'] == 572 and row['actual_qty'] == '1428'
    assert projection['lines'][0]['received_since_activation'] == 308


def test_reported_shipped_without_evidenced_baseline_does_not_reduce_supply():
    plan = source_plan()
    plan['covered_orders'][0]['baseline_received'] = 0
    plan['lines'][0]['baseline_consumed_qty'] = 0
    row, = views.execution_rows(views.read_projection([], [], [plan]))
    assert row['qty'] == '2000' and row['open_qty'] == 2000
    assert row['actual_qty'] == ''
    assert row['reported_shipped_qty'] == 1428


def test_current_edit_quantity_does_not_overwrite_original_source_quantity():
    plan = source_plan()
    plan['lines'][0]['qty'] = 1800
    row, = views.execution_rows(views.read_projection([warehouse(1120)], [], [plan]))
    assert row['qty'] == '1800' and row['source_qty'] == 2000
    assert row['actual_qty'] == '1120' and row['open_qty'] == 680


def test_undated_source_row_does_not_inherit_due_date_from_same_cgdd():
    plan = source_plan()
    another = copy.deepcopy(plan['lines'][0])
    another.update(id='source15', source_row=15, qty=500, source_qty=500,
                   baseline_consumed_qty=0,
                   scheduled=[{'qty': 500, 'due_ms': 1795449600000,
                               'date_text': '11/24', 'precision': 'day'}])
    plan['lines'].append(another)
    rows = views.execution_rows(views.read_projection([warehouse(1120)], [], [plan]))
    undated = next(row for row in rows if row['source_row'] == 14)
    dated = next(row for row in rows if row['source_row'] == 15)
    assert undated['delivery_date_ms'] is None
    assert undated['scheduled'][0]['due_ms'] is None
    assert dated['delivery_date_ms'] == 1795449600000
    assert sum(row['open_qty'] for row in rows) == 1380


def test_overlay_keeps_original_history_and_adds_each_source_row_once():
    plan = source_plan()
    plan['lines'][0]['kingdee_order_nos'].append('CGDD-261030-000006')
    execution = [
        {'record_id': 'execution1', 'order_no': '00000001-PO', 'qty': '3960'},
        {'record_id': 'execution2', 'order_no': 'unrelated', 'qty': '50'},
    ]
    before = copy.deepcopy(execution)
    projection = views.read_projection([warehouse(1120)], [], [plan])
    result = views.overlay_execution(execution, projection, [purchase()])
    assert len(result) == 3
    assert result[0] == {**execution[0], 'superseded_by_replan': True,
                         'kingdee_order_nos': ['CGDD-261030-000005', 'CGDD-261030-000006']}
    assert result[1] == execution[1]
    row, = [item for item in result if item.get('is_replan')]
    assert row['qty'] == '2000' and row['open_qty'] == 880
    assert row['kingdee_order_nos'] == ['CGDD-261030-000005', 'CGDD-261030-000006']
    assert execution == before


def test_partial_native_po_keeps_original_execution_visible():
    plan = source_plan()
    projection = views.read_projection([warehouse(1120)], [], [plan])
    execution = [{'record_id': 'execution1', 'order_no': '00000001-PO', 'qty': '3960,40'}]
    result = views.overlay_execution(
        execution, projection, [purchase(codes=('ZB-000199', 'ZB-000198'))])
    assert result[0]['partially_replanned'] is True
    assert not result[0].get('superseded_by_replan')
    assert result[0]['qty'] == '3960,40'


def test_legacy_po_requires_every_actual_material_link_before_whole_order_archived():
    plan = source_plan()
    plan['covered_orders'][0]['po_record_id'] = 'recPo1'
    projection = views.read_projection([warehouse(1120, po='recPo1')], [], [plan])
    fields = {'订单号': '00000001-PO', '采购标的': [{'record_ids': ['pcb1']}], '数量': '3960'}
    row = {'record_id': 'recPo1', 'fields': fields}
    assert views.fully_covered_orders(projection, [row]) == {'00000001-PO'}
    fields.update(采购标的=[{'record_ids': ['pcb1', 'pcb2']}], 数量='3960,40')
    assert views.fully_covered_orders(projection, [row]) == set()


def test_no_active_replan_preserves_existing_execution_rows():
    execution = [{'record_id': 'execution1', 'order_no': '00000001-PO', 'qty': '3960'}]
    projection = views.read_projection([], [], [])
    assert views.overlay_execution(execution, projection) == execution
    assert projection['supply'] == []


@pytest.mark.parametrize('fully_covered', [False, True])
def test_monthly_schedule_removes_old_batches_only_when_whole_po_is_covered(monkeypatch, fully_covered):
    import po_batch_api
    import po_replan
    import delivery_plan_api

    plan = source_plan()
    first_day = po_batch_api.dt.date.today().replace(day=1).isoformat()
    batches = [{
        'order_no': '00000001-PO', 'exec_record_id': 'other-material-execution',
        'item_desc': 'Uncovered capacitor', 'plan_date': first_day,
        'plan_qty': 40, 'received_qty': 0,
    }]
    query = Mock()
    query.table.return_value = query
    query.select.return_value = query
    query.gte.return_value = query
    query.order.return_value = query
    query.limit.return_value = query
    query.execute.return_value = SimpleNamespace(data=batches)
    monkeypatch.setattr(po_batch_api, '_sb', lambda: query)
    monkeypatch.setattr(po_replan, 'get_active_replans', lambda: [plan])
    def records(table, _token):
        if table == delivery_plan_api._WAREHOUSE:
            return [warehouse(1120)]
        if table == delivery_plan_api._PURCHASE:
            codes = ('ZB-000199',) if fully_covered else ('ZB-000199', 'ZB-000198')
            return [purchase(codes=codes)]
        raise AssertionError('Unexpected table read')

    monkeypatch.setattr(delivery_plan_api, '_list_records', records)
    monkeypatch.setattr(delivery_plan_api, '_erp_pos', lambda: [])
    monkeypatch.setattr(delivery_plan_api, '_token', lambda: 'unused-fixture-token')
    app = Flask(__name__)
    app.register_blueprint(po_batch_api.po_batch_bp)
    response = app.test_client().get('/api/erp/po-batch/schedule')
    assert response.status_code == 200
    data = response.get_json()
    if fully_covered:
        assert 'Uncovered capacitor' not in data['grid']
    else:
        assert data['grid']['Uncovered capacitor'][first_day[:7]]['plan'] == 40
    assert sum(row['remain'] for row in data['undated_replans']) == 880


def test_valid_service_token_uses_fixed_service_actor_not_client_headers(monkeypatch):
    monkeypatch.setenv('AI_ACCESS_TOKEN', 'valid-service-token')
    session_actor = Mock(side_effect=AssertionError('service authentication must not use a session'))
    monkeypatch.setattr(ww_kitting_api, 'actor', session_actor)
    with Flask(__name__).test_request_context(headers={
            'X-SOAI-Token': 'valid-service-token', 'X-Actor-Email': 'forged@example.com',
            'X-Actor-Name': 'forged-name'}):
        assert identity.procurement_actor() == 'soai-service'
    session_actor.assert_not_called()


@pytest.mark.parametrize('expected,supplied', [
    ('valid-service-token', 'wrong-token'), ('', ''), ('', 'wrong-token'),
    ('valid-service-token', ''),
])
def test_missing_or_wrong_service_token_cannot_authenticate_forged_actor(
        monkeypatch, expected, supplied):
    monkeypatch.setenv('AI_ACCESS_TOKEN', expected)
    with Flask(__name__).test_request_context(headers={
            'X-SOAI-Token': supplied, 'X-Actor-Email': 'forged@example.com',
            'X-Actor-Name': 'forged-name'}):
        with pytest.raises(PermissionError, match='登录已过期'):
            identity.procurement_actor()


def test_canonical_main_number_is_cgdd_even_for_an_older_frontend():
    plan = source_plan()
    plan['lines'][0]['kingdee_order_nos'].append('CGDD-261030-000006')
    row, = views.execution_rows(views.read_projection([warehouse(1120)], [], [plan]))
    assert row['order_no'] == 'CGDD-261030-000005 / CGDD-261030-000006'
    assert row['original_order_nos'] == ['00000001-PO']
    assert row['mapping_status'] == 'inferred'
    assert row['covered_order_nos'] == ['00000001-PO']


def test_date_text_is_explicit_china_day_without_utc_one_day_shift():
    plan = source_plan()
    due = int(views.datetime(2026, 11, 18, tzinfo=views.CHINA).timestamp() * 1000)
    plan['lines'][0]['scheduled'] = [{'qty': 2000, 'due_ms': due,
                                     'date_text': '11月18日', 'precision': 'day'}]
    row, = views.execution_rows(views.read_projection([warehouse(1120)], [], [plan]))
    assert row['order_date_text'] == '2026-08-19'
    assert row['due_date_text'] == '2026-11-18'
    assert row['scheduled'][0]['due_date_text'] == '2026-11-18'
    assert row['scheduled'][0]['date_text'] == '11月18日'


def test_distinct_row_relationships_do_not_union_every_kingdee_number_onto_each_old_po():
    plan = source_plan()
    plan['covered_orders'].append({'po_record_id': 'erp:old2', 'po_no': '00000002-PO',
        'subitem_record_id': 'pcb1', 'zb': 'ZB-000199', 'baseline_received': 0})
    second = copy.deepcopy(plan['lines'][0])
    second.update(id='source15', source_row=15, qty=500, source_qty=500, baseline_consumed_qty=0,
                  original_order_nos=['00000002-PO'], kingdee_order_nos=['CGDD-261030-000006'])
    plan['lines'].append(second)
    another_purchase = purchase()
    another_purchase['record_id'] = 'erp:old2'
    another_purchase['fields']['订单号'] = '00000002-PO'
    execution = [
        {'record_id': 'exec1', 'order_no': '00000001-PO'},
        {'record_id': 'exec2', 'order_no': '00000002-PO',
         'kingdee_order_nos': ['CGDD-261030-000005', 'CGDD-261030-000006']},
    ]
    result = views.overlay_execution(execution,
        views.read_projection([warehouse(1120)], [], [plan]), [purchase(), another_purchase])
    assert result[0]['kingdee_order_nos'] == ['CGDD-261030-000005']
    assert result[1]['kingdee_order_nos'] == ['CGDD-261030-000006']
    canonical = [row for row in result if row.get('is_replan')]
    assert [row['original_order_nos'] for row in canonical] == [['00000001-PO'], ['00000002-PO']]


def test_trace373_does_not_archive_it_or_expand_covered_orders():
    plan = source_plan()
    plan['lines'][0].update(original_order_nos=['00000373-PO'], mapping_status='matched')
    historical = purchase()
    historical['record_id'] = 'erp:old373'
    historical['fields']['订单号'] = '00000373-PO'
    projection = views.read_projection([warehouse(1120)], [], [plan])
    assert views.fully_covered_orders(projection, [purchase(), historical]) == {'00000001-PO'}
    result = views.overlay_execution([
        {'record_id': 'exec1', 'order_no': '00000001-PO'},
        {'record_id': 'exec373', 'order_no': '00000373-PO'},
    ], projection, [purchase(), historical])
    assert result[0]['superseded_by_replan'] is True
    assert result[0]['kingdee_order_nos'] == []
    assert result[1]['kingdee_order_nos'] == ['CGDD-261030-000005']
    assert not result[1].get('superseded_by_replan') and not result[1].get('partially_replanned')


def test_receipt_conflict_can_show_historical373_trace_without_confirming_external_alias():
    plan = source_plan()
    plan['lines'][0].update(original_order_nos=['00000373-PO'], mapping_status='conflict',
        mapping_note='Historical source identified; whether the same shipment has arrived remains disputed.')
    projection = views.read_projection([warehouse(1120)], [], [plan])
    row, = views.execution_rows(projection)
    assert row['original_order_nos'] == ['00000373-PO']
    assert row['mapping_status'] == 'conflict' and row['mapping_note']
    assert projection['covered_order_nos'] == {'00000001-PO'}
    result = views.overlay_execution([{'record_id': 'exec373', 'order_no': '00000373-PO'}], projection)
    assert not result[0].get('kingdee_order_nos')
    assert not result[0].get('superseded_by_replan')


def test_legacy_group_hides_row_numbers_but_keeps_header_archiving_independent():
    plan = source_plan()
    plan['lines'][0]['original_order_nos'].append('00000002-PO')
    projection = views.read_projection([warehouse(1120)], [], [plan])
    result = views.overlay_execution([
        {'record_id': 'exec1', 'order_no': '00000001-PO',
         'kingdee_order_nos': ['CGDD-261030-000005']},
    ], projection, [purchase()])
    assert result[0]['superseded_by_replan'] is True
    assert result[0]['kingdee_order_nos'] == []
    canonical = result[1]
    assert canonical['original_order_nos'] == [] and canonical['candidate_order_nos'] == []
    assert canonical['mapping_status'] == 'legacy_group' and canonical['mapping_note']
    assert canonical['covered_order_nos'] == ['00000001-PO']
    assert canonical['open_qty'] == 880


def test_wrong_service_token_still_requires_verified_erp_session_identity(monkeypatch):
    monkeypatch.setenv('AI_ACCESS_TOKEN', 'valid-service-token')
    get_user = Mock(return_value=SimpleNamespace(user=SimpleNamespace(email='actual@example.com')))
    monkeypatch.setattr(ww_kitting_api, '_sb', lambda: SimpleNamespace(auth=SimpleNamespace(get_user=get_user)))
    with Flask(__name__).test_request_context(headers={
            'Authorization': 'Bearer actual-session-token', 'X-SOAI-Token': 'wrong-token',
            'X-Actor-Email': 'forged@example.com'}):
        assert identity.procurement_actor() == 'actual@example.com'
    get_user.assert_called_once_with('actual-session-token')
