# -*- coding: utf-8 -*-
"""spec_check:等效 n 缺符号、符号重复时拒绝保存(2026-10-22 恒通磁芯检 v5 符号全空、一下午没有 N 值)"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from spec_check import spec_problems, effective_symbol  # noqa: E402


def _item(t, pins, symbol=None, **kw):
    it = {'test_type': t, 'pins': pins, **kw}
    if symbol is not ...:
        it['symbol'] = symbol
    return it


def _cfg(items, enable=True, vars_=None):
    return {'test_items': items, 'enable_eq_n': enable,
            'eq_n_vars': vars_ if vars_ is not None else {'l_raw': 'A', 'lk_raw': 'B', 'l_aux': 'C'}}


def test_blank_symbols_with_eq_n_rejected():
    # 恒通磁芯检 v5 的样子:每项都有 symbol 键但是空串,最后一项是 null
    items = [_item('Turn', '2-3', ''), _item('Lx', '2-3', ''), _item('Lx', '6-5', ''),
             _item('Lk', '2-3', ''), _item('Lk', '6-5', None)]
    p = spec_problems(_cfg(items))
    assert len(p) == 3 and all('等效 n' in x for x in p)
    assert any('符号 A' in x for x in p) and any('符号 B' in x for x in p) and any('符号 C' in x for x in p)


def test_symbols_present_pass():
    items = [_item('Turn', '2-3', ''), _item('Lx', '2-3', 'A'), _item('Lx', '6-5', 'c'),
             _item('Lk', '2-3', ' b '), _item('Lk', '6-5', None)]
    assert spec_problems(_cfg(items)) == []


def test_eq_n_off_ignores_symbols():
    assert spec_problems(_cfg([_item('Lx', '2-3', '')], enable=False)) == []


def test_duplicate_symbol_rejected_even_without_eq_n():
    items = [_item('Lx', '2-3', 'A'), _item('Lk', '2-3', 'a')]
    p = spec_problems(_cfg(items, enable=False))
    assert len(p) == 1 and '重复' in p[0] and 'Lx_2-3' in p[0] and 'Lk_2-3' in p[0]


def test_custom_letters_followed():
    items = [_item('Lx', '1-2', 'X'), _item('Lk', '1-2', 'Y'), _item('Lx', '4-3', 'Z')]
    assert spec_problems(_cfg(items, vars_={'l_raw': 'x', 'lk_raw': 'Y', 'l_aux': 'Z'})) == []
    p = spec_problems(_cfg(items))   # 默认要 A/B/C,这里没有
    assert len(p) == 3


def test_missing_symbol_key_uses_position_like_station():
    # 工位:测试项没有 symbol 这个键时按位置补 A、B、C…
    items = [_item('Lx', '2-3', ...), _item('Lk', '2-3', ...), _item('Lx', '6-5', ...)]
    assert [effective_symbol(it, i) for i, it in enumerate(items)] == ['A', 'B', 'C']
    assert spec_problems(_cfg(items)) == []


def test_bad_config_shape():
    assert spec_problems(None) == ['规格内容格式不对']
