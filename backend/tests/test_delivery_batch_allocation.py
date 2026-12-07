"""Actual shipment evidence stays with its batch before unassigned history uses FIFO."""
import copy
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parent))
import planning_fixture as fx

PO = '0100178723'
ORDER_ID = 'order178723'
NOW = datetime(2026, 11, 10, 12, tzinfo=fx.CN)


def batch(record_id, sequence, quantity, actual=0, actual_day=None):
    fields = {'客户订单号': PO, '项次': '10', '智子料号': 'SP-P1', '客户料号': 'M12-000235',
              '批次序号': sequence, '计划交付数量': quantity, '实际交付数量': actual,
              '计划交付日期': fx.ms(2026, 11, 2 if sequence == 1 else 5),
              '关联订单': fx.link(ORDER_ID)}
    if actual_day:
        fields['实际交付日期'] = fx.ms(2026, 11, actual_day)
    return fx.rec(record_id, **fields)


def detail(record_id, quantity, batches=(), *, order_no=PO, part='M12-000235', order_id=ORDER_ID):
    return fx.rec(record_id, 关联出货单=fx.link('invoice'), 客户订单号=order_no,
                  智子料号=part, 数量=str(quantity), 关联交付批次=fx.link(*batches) if batches else [],
                  关联订单=fx.link(order_id) if order_id else [])


def tables(quantity=100, batches=None, details=None, main_actual=0):
    source = copy.deepcopy(fx.feishu_tables())
    source[fx.dp._ORDER] = [fx.rec(ORDER_ID, 订单号码=PO, 客户=fx.link('customer1', text='Customer'),
        产品=fx.link('product1', text='P1'), 智子料号='SP-P1', 已出数量='0', **{'下单数量（QTY）': quantity})]
    source[fx.dp._DELIV] = [fx.rec('main', 客户订单号=PO, 项次='10', 智子料号='SP-P1',
        客户料号='M12-000235', 订单数量=quantity, 实际交付数量=main_actual,
        关联订单=fx.link(ORDER_ID), 客户需求日=fx.ms(2026, 11, 30))] + (
            batches if batches is not None else [batch('b1', 1, 75), batch('b2', 2, 25)])
    source[fx.dp._INV_MASTER] = [fx.rec('invoice', INVOICE号='01P2645401', 出货日期=fx.ms(2026, 11, 6))]
    source[fx.dp._INV_DETAIL] = details or []
    return source


@contextmanager
def mocked(source):
    with fx.mocked(tables=source):
        with patch.object(fx.dp, 'time', SimpleNamespace(time=lambda: NOW.timestamp())):
            yield


def demand(source):
    with mocked(source):
        ctx = fx.dp._planning_inputs('fixture-token')
    return [row for row in ctx['demand_by_product']['P1'] if row['order_no'] == PO and row['line_no'] == '10']


def row_for(rows, sequence):
    return next(row for row in rows if str(row['batch_no']) == str(sequence))


def current_case(main_actual=0):
    return tables(1000, batches=[batch('b1', 1, 700, 671, 2), batch('b2', 2, 25, 25, 5),
        batch('b3', 3, 200), batch('b4', 4, 62)], details=[
            detail('d3', 3, ['b2']), detail('d1', 1, ['b2']), detail('d21', 21, ['b2']),
        ], main_actual=main_actual)


def test_known671_and25_remain_with_their_batches_and_keep_order_remaining304():
    rows = demand(current_case())
    first, second = row_for(rows, 1), row_for(rows, 2)
    assert first['delivered'] == 671 and first['remain'] == 29
    assert second['delivered'] == 25 and second['remain'] == 0
    assert second['overdue'] is False
    assert second['ship_first'] == second['ship_last'] == fx.ms(2026, 11, 5)
    assert second['late_days'] == 0
    assert sum(row['remain'] for row in rows) == 304
    assert row_for(rows, 3)['remain'] == 200 and row_for(rows, 4)['remain'] == 62
    assert row_for(rows, None)['remain'] == 13


def test_later_batch_actual_without_invoice_is_not_consumed_by_earlier_batch():
    rows = demand(tables(batches=[batch('b1', 1, 75), batch('b2', 2, 25, 25, 5)]))
    assert row_for(rows, 1)['delivered'] == 0 and row_for(rows, 1)['remain'] == 75
    assert row_for(rows, 2)['delivered'] == 25 and row_for(rows, 2)['remain'] == 0
    assert sum(row['remain'] for row in rows) == 75


def test_later_batch_linked_invoice_without_actual_quantity_is_credited_once():
    rows = demand(tables(details=[detail('d25', 25, ['b2'])]))
    assert row_for(rows, 1)['delivered'] == 0 and row_for(rows, 1)['remain'] == 75
    assert row_for(rows, 2)['delivered'] == 25 and row_for(rows, 2)['remain'] == 0
    assert row_for(rows, 2)['ship_last'] == fx.ms(2026, 11, 6)
    assert sum(row['remain'] for row in rows) == 75


def test_main_aggregate_child_actual_and_matching_invoice_are_not_added_together():
    rows = demand(current_case(main_actual=696))
    assert sum(row['delivered'] for row in rows) == 696
    assert sum(row['remain'] for row in rows) == 304
    assert row_for(rows, 2)['delivered'] == 25


def test_unlinked_history_still_uses_fifo_and_retains_its_invoice_date():
    rows = demand(tables(details=[detail('legacy', 25)]))
    assert row_for(rows, 1)['delivered'] == 25 and row_for(rows, 1)['remain'] == 50
    assert row_for(rows, 1)['ship_first'] == row_for(rows, 1)['ship_last'] == fx.ms(2026, 11, 6)
    assert row_for(rows, 2)['delivered'] == 0 and row_for(rows, 2)['remain'] == 25
    assert sum(row['remain'] for row in rows) == 75


def test_reserved_linked_invoice_date_is_not_reused_for_unassigned_history():
    later_unlinked = detail('history10', 10)
    later_unlinked['fields']['关联出货单'] = fx.link('unlinkedInvoice')
    source = tables(details=[detail('linked25', 25, ['b2']), later_unlinked])
    source[fx.dp._INV_MASTER][0]['fields']['出货日期'] = fx.ms(2026, 11, 1)
    source[fx.dp._INV_MASTER].append(fx.rec('unlinkedInvoice', 出货日期=fx.ms(2026, 11, 6)))
    rows = demand(source)
    first, second = row_for(rows, 1), row_for(rows, 2)
    assert first['delivered'] == 10 and first['ship_first'] == first['ship_last'] == fx.ms(2026, 11, 6)
    assert second['delivered'] == 25 and second['ship_first'] == second['ship_last'] == fx.ms(2026, 11, 1)
    assert sum(row['delivered'] for row in rows) == 35
    assert sum(row['remain'] for row in rows) == 65


@pytest.mark.parametrize('mismatch', ['other_po', 'other_model', 'other_order_link', 'cancelled_master', 'cancelled_detail'])
def test_mismatched_or_cancelled_invoice_cannot_credit_the_linked_target_batch(mismatch):
    invoice_detail = detail('d25', 25, ['b2'])
    source = tables(details=[invoice_detail])
    fields = source[fx.dp._INV_DETAIL][0]['fields']
    if mismatch == 'other_po': fields['客户订单号'] = '0100199999'
    elif mismatch == 'other_model': fields['智子料号'] = 'SP-P2'
    elif mismatch == 'other_order_link': fields['关联订单'] = fx.link('differentOrder')
    elif mismatch == 'cancelled_master': source[fx.dp._INV_MASTER][0]['fields']['备注'] = '[已撤销]'
    else: fields['备注'] = '[已撤销]'
    rows = demand(source)
    assert row_for(rows, 2)['delivered'] == 0
    assert row_for(rows, 2)['remain'] == 25
    assert row_for(rows, 2)['ship_first'] is None and row_for(rows, 2)['ship_last'] is None


def test_unknown_batch_reference_falls_back_without_copying_invoice_quantity():
    rows = demand(tables(details=[detail('d25', 25, ['missingBatch'])]))
    assert sum(row['delivered'] for row in rows) == 25
    assert sum(row['remain'] for row in rows) == 75
    assert row_for(rows, 2)['delivered'] == 0


def test_one_detail_linked_to_multiple_batches_is_not_credited_in_full_to_each():
    rows = demand(tables(details=[detail('ambiguous25', 25, ['b2', 'b1'])]))
    assert sum(row['delivered'] for row in rows) == 25
    assert sum(row['remain'] for row in rows) == 75
    assert row_for(rows, 1)['delivered'] == 25
    assert row_for(rows, 2)['delivered'] == 0


def test_actual_above_batch_plan_is_not_hidden_or_relocated_to_another_batch():
    rows = demand(tables(batches=[batch('b1', 1, 80), batch('b2', 2, 20, 25, 5)]))
    assert row_for(rows, 2)['delivered'] == 25
    assert row_for(rows, 2)['remain'] == 0
    assert sum(row['remain'] for row in rows) == 75
    assert all(row['remain'] >= 0 for row in rows)


def test_batch_inherits_order_identity_and_parent_link_does_not_duplicate_one_invoice():
    source = tables(details=[detail('d25', 25, ['main', 'b2'])])
    source[fx.dp._DELIV][2]['fields']['关联订单'] = []
    rows = demand(source)
    assert row_for(rows, 2)['delivered'] == 25 and row_for(rows, 2)['remain'] == 0
    assert sum(row['delivered'] for row in rows) == 25


def test_unfinished_batch_due_today_is_not_overdue_before_the_chinese_day_ends():
    source = tables()
    source[fx.dp._DELIV][2]['fields']['计划交付日期'] = fx.ms(2026, 11, 10)
    second = row_for(demand(source), 2)
    assert second['remain'] == 25 and second['overdue'] is False


def test_real_planning_get_shows_completed_batch_without_false_overdue_flag():
    app = Flask(__name__)
    app.register_blueprint(fx.dp.delivery_bp)
    with mocked(current_case()):
        response = app.test_client().get('/api/erp/delivery/planning')
    assert response.status_code == 200
    data = response.get_json()
    assert data['success'] is True
    rows = [row for product in data['products'] for row in product['orders']
            if row['order_no'] == PO and row['line_no'] == '10']
    second = row_for(rows, 2)
    assert second['delivered'] == 25 and second['remain'] == 0
    assert second['overdue'] is False
    assert second['ship_last'] == fx.ms(2026, 11, 5)
    assert sum(row['remain'] for row in rows) == 304


def duplicate_parent_source(*, ambiguous=False, other_model=False):
    shipment_batch = batch('b2', 2, 25, 25 if ambiguous else 0, 5 if ambiguous else None)
    source = tables(batches=[shipment_batch], details=[detail('d25', 25, ['b2'],
        order_id=None if ambiguous else ORDER_ID)])
    other_order = copy.deepcopy(source[fx.dp._ORDER][0])
    other_order['record_id'] = 'otherOrder'
    other_main = copy.deepcopy(source[fx.dp._DELIV][0])
    other_main['record_id'] = 'otherMain'
    other_main['fields']['关联订单'] = fx.link('otherOrder')
    if other_model:
        other_order['fields'].update(产品=fx.link('product2', text='P2'), 智子料号='SP-P2')
        other_main['fields'].update(智子料号='SP-P2', 客户料号='CUST-P2')
    if ambiguous:
        shipment_batch['fields']['关联订单'] = []
    source[fx.dp._ORDER].append(other_order)
    source[fx.dp._DELIV].append(other_main)
    return source


def test_same_po_item_model_parents_credit_linked_batch_only_to_its_order_owner():
    rows = demand(duplicate_parent_source())
    assert sum(row['delivered'] for row in rows) == 25
    assert sum(row['remain'] for row in rows) == 175
    linked_batches = [row for row in rows if str(row['batch_no']) == '2']
    assert len(linked_batches) == 1
    assert linked_batches[0]['delivered'] == 25 and linked_batches[0]['remain'] == 0
    assert linked_batches[0]['ship_last'] == fx.ms(2026, 11, 6)
    assert all(row['ship_first'] is None and row['ship_last'] is None
               for row in rows if row['delivered'] == 0)


def test_ambiguous_parent_batch_is_group_history_once_without_leaking_dates_to_other_rows():
    rows = demand(duplicate_parent_source(ambiguous=True))
    assert sum(row['delivered'] for row in rows) == 25
    assert sum(row['remain'] for row in rows) == 175
    delivered = [row for row in rows if row['delivered'] > 0]
    assert len(delivered) == 1
    assert delivered[0]['ship_first'] == delivered[0]['ship_last'] == fx.ms(2026, 11, 5)
    assert all(row['ship_first'] is None and row['ship_last'] is None
               for row in rows if row['delivered'] == 0)


def test_same_po_item_different_models_do_not_share_the_batch_or_its_shipment():
    with mocked(duplicate_parent_source(other_model=True)):
        ctx = fx.dp._planning_inputs('fixture-token')
    first = [row for row in ctx['demand_by_product']['P1'] if row['order_no'] == PO]
    other = [row for row in ctx['demand_by_product']['P2'] if row['order_no'] == PO]
    assert sum(row['delivered'] for row in first) == 25
    assert sum(row['remain'] for row in first) == 75
    assert sum(row['delivered'] for row in other) == 0
    assert sum(row['remain'] for row in other) == 100
    assert all(str(row['batch_no']) != '2' for row in other)
    assert all(row['ship_first'] is None and row['ship_last'] is None for row in other)


@pytest.mark.parametrize('source_kind', ['actual', 'invoice', 'actual_with_main_aggregate'])
def test_independent_owned_and_unowned_batches_both_contribute_without_duplicating_main(source_kind):
    source = duplicate_parent_source()
    unowned = batch('unowned10', 3, 10, 0 if source_kind == 'invoice' else 10, 5)
    unowned['fields']['关联订单'] = []
    source[fx.dp._DELIV].append(unowned)
    if source_kind == 'invoice':
        source[fx.dp._INV_DETAIL].append(detail('extra10', 10, ['unowned10'], order_id=None))
    if source_kind == 'actual_with_main_aggregate':
        source[fx.dp._DELIV][0]['fields']['实际交付数量'] = 35
    rows = demand(source)
    assert sum(row['delivered'] for row in rows) == 35
    assert sum(row['remain'] for row in rows) == 165


def test_ambiguous_actual_only_history_keeps_its_date_without_inventing_an_owner():
    source = duplicate_parent_source(ambiguous=True)
    source[fx.dp._INV_DETAIL] = []
    rows = demand(source)
    assert sum(row['delivered'] for row in rows) == 25
    assert sum(row['remain'] for row in rows) == 175
    shipped = [row for row in rows if row['delivered'] > 0]
    assert len(shipped) == 1
    assert shipped[0]['ship_first'] == shipped[0]['ship_last'] == fx.ms(2026, 11, 5)


@pytest.mark.parametrize('source_kind', ['actual', 'invoice'])
def test_ambiguous_history_stays_on_its_known_item_instead_of_an_earlier_item(source_kind):
    source = duplicate_parent_source(ambiguous=True)
    if source_kind == 'invoice':
        source[fx.dp._DELIV][1]['fields']['实际交付数量'] = 0
        source[fx.dp._DELIV][1]['fields'].pop('实际交付日期')
    earlier_order = copy.deepcopy(source[fx.dp._ORDER][0])
    earlier_order['record_id'] = 'earlierOrder'
    earlier_main = copy.deepcopy(source[fx.dp._DELIV][0])
    earlier_main['record_id'] = 'earlierMain'
    earlier_main['fields'].update(项次='1', 关联订单=fx.link('earlierOrder'))
    source[fx.dp._ORDER].append(earlier_order)
    source[fx.dp._DELIV].insert(0, earlier_main)
    with mocked(source):
        ctx = fx.dp._planning_inputs('fixture-token')
    rows = [row for row in ctx['demand_by_product']['P1'] if row['order_no'] == PO]
    earlier = [row for row in rows if row['line_no'] == '1']
    current = [row for row in rows if row['line_no'] == '10']
    assert sum(row['delivered'] for row in earlier) == 0
    assert sum(row['remain'] for row in earlier) == 100
    assert all(row['ship_last'] is None for row in earlier)
    assert sum(row['delivered'] for row in current) == 25
    assert sum(row['remain'] for row in current) == 175
    assert sum(row['remain'] for row in rows) == 275
