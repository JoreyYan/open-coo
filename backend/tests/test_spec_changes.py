# -*- coding: utf-8 -*-
"""一次下发改了什么:新增/删除的测试项、改了的限值、顶层开关。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from spec_changes import spec_changes, changes_text  # noqa: E402

V3 = {'product_code': 'ZZ-H2500011', 'product_name': '切换式谐振电感变压器', 'require_core_number': False,
      'test_items': [
          {'test_type': 'Dcr', 'pins': '2-3', 'unit': 'mOhm', 'lower_limit': None, 'upper_limit': 24.5, 'symbol': 'H'},
          {'test_type': 'Lk', 'pins': '6-5', 'unit': 'uH', 'lower_limit': 5.19935, 'upper_limit': 5.61, 'symbol': 'F'},
          {'test_type': 'Q', 'pins': '2-3', 'unit': '', 'lower_limit': 200, 'upper_limit': None, 'symbol': 'J'}]}


def test_the_ntc_item_added_on_2026_12_01_reads_as_one_addition():
    v4 = {**V3, 'test_items': V3['test_items'] + [
        {'test_type': 'Dcr', 'pins': '7-8', 'unit': 'Ohm', 'lower_limit': 1500, 'upper_limit': 160000, 'symbol': 'N'}]}
    c = spec_changes(V3, v4)
    assert c == {'added': ['Dcr_7-8'], 'removed': [], 'changed': [], 'other': []}
    assert changes_text(c) == '新增 Dcr_7-8'


def test_a_changed_limit_names_the_item_the_field_and_both_values():
    new = {**V3, 'require_core_number': True, 'test_items': [
        V3['test_items'][0],
        {**V3['test_items'][1], 'upper_limit': 5.637},
        # Q_2-3 删掉了
    ]}
    c = spec_changes(V3, new)
    assert c['added'] == [] and c['removed'] == ['Q_2-3']
    assert c['changed'] == [{'item': 'Lk_6-5', 'field': 'upper_limit', 'from': 5.61, 'to': 5.637}]
    assert c['other'] == [{'field': 'require_core_number', 'from': False, 'to': True}]
    assert changes_text(c) == '删除 Q_2-3；Lk_6-5 的 upper_limit 5.61 → 5.637；require_core_number 有改动'


def test_resaving_the_same_spec_is_not_a_change():
    # 页面保存时数字会变成 200.0、空上限会变成 '' —— 这些不算改动;说明文字和产品名也不算
    same = {**V3, 'product_name': '改了个名字', 'test_items': [
        {**V3['test_items'][0], 'lower_limit': '', 'description': '原边'},
        V3['test_items'][1],
        {**V3['test_items'][2], 'lower_limit': 200.0, 'upper_limit': ''}]}
    c = spec_changes(V3, same)
    assert c == {'added': [], 'removed': [], 'changed': [], 'other': []}
    assert changes_text(c) == '内容未变'


def test_first_deployment_lists_every_item_as_added():
    c = spec_changes(None, V3)
    assert c['added'] == ['Dcr_2-3', 'Lk_6-5', 'Q_2-3'] and c['other'] == [] and c['changed'] == []
