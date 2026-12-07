"""Confirmed external PO identities stay separate from internal purchase IDs."""
import ast
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from po_references import kingdee_order_nos, reference_fields


def test_references_are_deduplicated_without_reordering_and_empty_clears():
    first, second = 'CGDD-260610-000123', 'CGDD-260611-000124'
    assert kingdee_order_nos(f' {second}，{first}\n{second} ') == [second, first]
    assert kingdee_order_nos([second, first, second]) == [second, first]
    assert kingdee_order_nos('') == kingdee_order_nos([]) == kingdee_order_nos(None) == []
    assert reference_fields({'金蝶订单号': [{'text': first}], '备注': second}) == [first]
    assert reference_fields({'备注': first}) == []


@pytest.mark.parametrize('value', [True, 1, {}, [None], ['00000329-PO'], 'CGDD-260610-123',
                                  'candidate CGDD-260610-000123', 'cgdd-260610-000123',
                                  ['CGDD-260610-000123'] * 21, 'x' * 2049])
def test_invalid_or_unbounded_references_are_rejected(value):
    with pytest.raises(ValueError):
        kingdee_order_nos(value)


def load_functions(names, context):
    path = Path(__file__).parents[1] / 'rd_purchase_api.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), context)
    return context


def test_native_projection_retains_our_number_and_exposes_confirmed_references():
    context = load_functions({'_po_fields'}, {'datetime': datetime})
    out = context['_po_fields']({'order_no': '00000329-PO',
                                 'kingdee_order_nos': ['CGDD-260610-000123']}, [])
    assert out['订单号'] == '00000329-PO'
    assert out['金蝶订单号'] == 'CGDD-260610-000123'


def test_native_update_validates_before_reading_database_and_never_replaces_order_no(monkeypatch):
    monkeypatch.setitem(sys.modules, 'ww_kitting_api', SimpleNamespace(actor=lambda: 'buyer'))
    class Query:
        def __init__(self):
            self.saved = None
        def select(self, *args): return self
        def eq(self, *args): return self
        def update(self, data):
            self.saved = data
            return self
        def execute(self):
            return SimpleNamespace(data=[{'id': 'uuid', 'order_no': '00000329-PO', 'updated_at': 'before'}])
    q = Query()
    context = load_functions({'update_po'}, {'_sb': lambda: SimpleNamespace(table=lambda _: q), '_now': lambda: 'now'})
    update = context['update_po']
    assert not update('erp:00000329-PO', {'kingdee_order_nos': 'candidate CGDD-260610-000123',
                                        'expected_kingdee_order_nos': []})[0]
    assert q.saved is None
    assert update('erp:00000329-PO', {'kingdee_order_nos': ['CGDD-260610-000123'],
                                    'expected_kingdee_order_nos': [], 'order_no': 'bad'})[0]
    assert q.saved == {'kingdee_order_nos': ['CGDD-260610-000123'], 'updated_at': 'now'}


def test_native_reference_update_requires_verified_actor_before_database_access(monkeypatch):
    def unauthenticated():
        raise PermissionError('请先登录')
    monkeypatch.setitem(sys.modules, 'ww_kitting_api', SimpleNamespace(actor=unauthenticated))
    def forbidden():
        raise AssertionError('database accessed before authentication')
    update = load_functions({'update_po'}, {'_sb': forbidden})['update_po']
    with pytest.raises(PermissionError, match='登录'):
        update('erp:00000329-PO', {'kingdee_order_nos': ['CGDD-260610-000123']})


def test_native_reference_snapshot_cannot_overwrite_a_newer_alias_list(monkeypatch):
    from unittest.mock import Mock
    from po_references import PoReferenceConflict
    monkeypatch.setitem(sys.modules, 'ww_kitting_api', SimpleNamespace(actor=lambda: 'buyer'))
    q = Mock()
    q.select.return_value = q.eq.return_value = q
    q.execute.return_value = SimpleNamespace(data=[{'id': 'uuid', 'updated_at': 'before',
        'kingdee_order_nos': ['CGDD-260610-000123', 'CGDD-260611-000124']}])
    update = load_functions({'update_po'}, {'_sb': lambda: SimpleNamespace(table=lambda _: q)})['update_po']
    with pytest.raises(PoReferenceConflict) as caught:
        update('erp:00000329-PO', {'kingdee_order_nos': ['CGDD-260610-000123', 'CGDD-260612-000125'],
                                  'expected_kingdee_order_nos': ['CGDD-260610-000123']})
    assert caught.value.status == 409
    q.update.assert_not_called()
