"""Customer PO item identity, source remarks and unknown shipment quantities."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from order_items import (ITEM_END, ITEM_START, OrderItemError, decode_order_item_remark,
                         encode_order_item_remark, finite_order_number, order_item_view,
                         shipped_quantity_view)


def test_customer_description_and_multiline_remark_round_trip():
    remark = '客户约定\n第二行，含引号" 与反斜线\\\n\n'
    encoded = encode_order_item_remark(
        remark, order_kind='tooling', item_description='六分体磁芯\n右大L模具',
        customer_line_no='00010', unit='SET',
    )
    item = decode_order_item_remark(encoded)
    assert item == {'remark': remark, 'order_kind': 'tooling',
                    'item_description': '六分体磁芯\n右大L模具', 'customer_line_no': '00010',
                    'unit': 'SET', 'item_metadata_status': 'valid', 'item_metadata_error': ''}


def test_legacy_remark_has_no_invented_description_or_unit():
    assert decode_order_item_remark('普通备注\n') == {
        'remark': '普通备注\n', 'order_kind': 'product', 'item_description': '',
        'customer_line_no': '', 'unit': '', 'item_metadata_status': 'legacy',
        'item_metadata_error': '',
    }


def test_unlinked_item_drops_spurious_lookup_but_linked_name_stays_original():
    raw = encode_order_item_remark(order_kind='sample', item_description='客户原文 LLC 样品', unit='PCS')
    unlinked = order_item_view(raw, product_ids=[], product_name='污染的显示值', part_no='ZZ1ZZ2')
    assert (unlinked['product'], unlinked['part_no'], unlinked['product_record_id']) == ('', '', '')
    assert unlinked['item_description'] == '客户原文 LLC 样品'
    linked = order_item_view(raw, product_ids=['recProduct'], product_name='正式产品名', part_no='ZZ-1')
    assert (linked['product'], linked['part_no']) == ('正式产品名', 'ZZ-1')


def test_supported_metadata_requires_text_and_source_description():
    for fields in ({'order_kind': 'mold'}, {'order_kind': 'sample'},
                   {'order_kind': 'tooling', 'item_description': ' '},
                   {'customer_line_no': 10}, {'unit': None}):
        with pytest.raises(OrderItemError):
            encode_order_item_remark(**fields)


@pytest.mark.parametrize('raw', [
    '\n[[SOAI_ORDER_ITEM:v2]]\n{}\n' + ITEM_END,
    '\n' + ITEM_START + '\n{broken}\n' + ITEM_END,
    '\n' + ITEM_START + '\n{}\n' + ITEM_END,
    '\n' + ITEM_START + '\n[]\n' + ITEM_END,
    '\n' + ITEM_START + '\n{"order_kind":"product","order_kind":"sample",'
    '"item_description":"原文品名","customer_line_no":"10","unit":"PCS"}\n' + ITEM_END,
    encode_order_item_remark() + '\n普通文字追加到尾块后',
    encode_order_item_remark() + '\n' + encode_order_item_remark(),
    '\n' + ITEM_START + '\n' + json.dumps({'order_kind': 'product', 'item_description': '',
                                           'customer_line_no': '', 'unit': '', 'unknown': 1}) + '\n' + ITEM_END,
])
def test_corrupt_metadata_is_a_review_warning_without_machine_json(raw):
    with pytest.raises(OrderItemError):
        decode_order_item_remark(raw)
    view = order_item_view('普通备注\n' + raw, product_ids=[], product_name='', part_no='')
    assert view['item_metadata_status'] == 'needs_review'
    assert view['item_metadata_error']
    assert 'SOAI_ORDER_ITEM' not in view['remark'] and 'order_kind' not in view['remark']
    assert view['order_kind'] == ''


def test_encode_rejects_a_second_metadata_block_in_normal_remark():
    with pytest.raises(OrderItemError):
        encode_order_item_remark(encode_order_item_remark())


@pytest.mark.parametrize('value', [None, True, False, [], {}, 'NaN', 'inf', float('-inf'), -1, 0, ''])
def test_quantity_rejects_non_positive_or_non_finite_input(value):
    with pytest.raises(OrderItemError):
        finite_order_number(value, '下单数量')


def test_free_sample_price_and_numeric_text_are_valid():
    assert finite_order_number(0, '单价', allow_zero=True) == 0
    assert finite_order_number('33', '下单数量') == 33


@pytest.mark.parametrize('raw', ['', ' ', 'invalid', 'NaN'])
def test_closed_history_does_not_claim_unrecorded_shipment(raw):
    assert shipped_quantity_view(raw, 120, '订单完结') == {
        'qty_shipped': None, 'qty_shipped_known': False, 'qty_remain': 0,
    }
    assert shipped_quantity_view(raw, 120, '未完结')['qty_remain'] is None


def test_actual_zero_shipped_is_distinct_from_unknown():
    assert shipped_quantity_view('0', 4, '未完结') == {
        'qty_shipped': 0, 'qty_shipped_known': True, 'qty_remain': 4,
    }
