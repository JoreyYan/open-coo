"""Legacy procurement execution and cost migration, with no production access."""
import ast
import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask, jsonify, request

sys.path.insert(0, str(Path(__file__).parents[1]))
import legacy_tables as L
import erp_local_model as M
import po_draft_api as D


def field(fid, name, kind, **properties):
    return {'field_id': fid, 'field_name': name, 'type': kind, 'property': properties or None}


def lookup(result):
    return (f'bitable::$table[{L.PURCHASE_TABLE}].FILTER(CurrentValue.$column[pno]='
            f'bitable::$table[{L.EXECUTION_TABLE}].$field[eno]).$column[{result}].LISTCOMBINE()')


EXEC_FIELDS = [field('eno', '订单号', 1), field('due', '交期', 5), field('progress', '交期进展', 1),
               field('item', '采购标的', 19, formula=lookup('item')),
               field('qty', '采购数量', 19, formula=lookup('qty')),
               field('status', '到货状态', 19, formula=lookup('status'))]
COST_FIELDS = [field('product', '产品', 18, table_id='products'),
               field('cost', '综合成本_含税', 2), field('margin', '目标毛利率(%)', 2)]


def test_snapshot_preserves_ids_order_and_metadata_but_recomputes_lookup():
    rec = {'record_id': 'recSource', 'created_time': 10, 'last_modified_time': 20,
           'created_by': {'id': 'u'}, 'fields': {'订单号': 'PO-1', '交期': 30, '采购数量': ['9']}}
    original = copy.deepcopy(rec)
    result = L.prepare_snapshot(L.EXECUTION_TABLE, EXEC_FIELDS, [rec])
    assert rec == original
    assert result['schema']['fields'] == EXEC_FIELDS
    row = result['records'][0]
    assert (row['record_id'], row['table_id'], row['pos']) == ('recSource', L.EXECUTION_TABLE, 1)
    assert (row['created_time'], row['last_modified_time'], row['created_by']) == (10, 20, {'id': 'u'})
    assert row['fields'] == {'订单号': 'PO-1', '交期': 30}


@pytest.mark.parametrize('records', [[{'record_id': ''}], [{'record_id': 'recA'}, {'record_id': 'recA'}]])
def test_snapshot_rejects_missing_or_duplicate_ids(records):
    with pytest.raises(ValueError, match='记录ID'):
        L.prepare_snapshot(L.COST_TABLE, COST_FIELDS, records)


def test_snapshot_rejects_missing_schema_and_unsupported_lookup():
    with pytest.raises(ValueError, match='必要字段'):
        L.prepare_snapshot(L.COST_TABLE, COST_FIELDS[:1], [])
    broken = copy.deepcopy(EXEC_FIELDS)
    broken[-1]['property']['formula'] = 'UNKNOWN()'
    with pytest.raises(M.FieldError, match='不支持'):
        L.prepare_snapshot(L.EXECUTION_TABLE, broken, [])


def test_replay_preserves_cost_numbers_and_product_link():
    product = M.Table('products', '产品型号', [field('name', '产品名称', 1)])
    targets = {'products': [{'record_id': 'recP', 'fields': {'产品名称': 'Product'}}]}
    source = [{'record_id': 'recC', 'fields': {'产品': [{'record_ids': ['recP'], 'table_id': 'products',
                'text': 'Product', 'text_arr': ['Product'], 'type': 'text'}],
                '综合成本_含税': '12.5', '目标毛利率(%)': '30'}}]
    assert L.replay_snapshot(L.COST_TABLE, COST_FIELDS, source, {'products': product}, targets)['differences'] == 0


def test_replay_excludes_deleted_history_but_keeps_cancelled_active_order():
    purchase = M.Table(L.PURCHASE_TABLE, '采购表', [field('pno', '订单号', 1), field('item', '物料', 1),
        field('qty', '数量', 1), field('status', '到货', 3, options=[{'name': '未到货', 'id': 'optOpen'}])])
    cancelled_active = {'record_id': 'recActive', 'fields': {'订单号': 'PO-1', '物料': 'Part',
                         '数量': '7', '到货': '未到货', '备注': '[已取消]'}}
    text = lambda value: [{'text': value, 'type': 'text'}]
    source = [{'record_id': 'recExec', 'fields': {'订单号': 'PO-1', '采购标的': text('Part'),
                '采购数量': text('7'), '到货状态': ['optOpen']}}]
    result = L.replay_snapshot(L.EXECUTION_TABLE, EXEC_FIELDS, source,
        {L.PURCHASE_TABLE: purchase}, {L.PURCHASE_TABLE: [cancelled_active]})
    assert result['differences'] == 0
    deleted = {'record_id': 'recDeleted', 'fields': {'订单号': 'PO-1', '数量': '99'}}
    result = L.replay_snapshot(L.EXECUTION_TABLE, EXEC_FIELDS, source,
        {L.PURCHASE_TABLE: purchase}, {L.PURCHASE_TABLE: [cancelled_active, deleted]})
    assert result['differences'] > 0
    assert all(set(x) == {'record_id', 'field'} for x in result['examples'])


def execution_engine(rows):
    return SimpleNamespace(get=Mock(return_value={'fields': {'订单号': 'PO-1'}}), update=Mock(),
                           external=SimpleNamespace(rows=Mock(return_value=rows), forget=Mock()))


def test_eta_updates_all_matching_rows_before_execution_and_retry_skips_applied():
    rows = [{'record_id': 'recA', 'fields': {'订单号': 'PO-1', '交货日期': 10}},
            {'record_id': 'recB', 'fields': {'订单号': 'PO-1', '交货日期': 20}},
            {'record_id': 'recOther', 'fields': {'订单号': 'PO-2', '交货日期': 30}}]
    eng = execution_engine(rows)
    update = Mock()
    result = L.update_execution('recExec', {'交期': 20}, engine=eng, purchase_update=update, actor='user')
    assert result == {'po_synced': True, 'updated_purchase_ids': ['recA']}
    update.assert_called_once_with('recA', {'交货日期': 20}, expected_raw=rows[0]['fields'],
                                   actor='user', via='procurement-execution')
    eng.external.forget.assert_called_once()
    eng.update.assert_called_once_with(L.EXECUTION_TABLE, 'recExec', {'交期': 20})


def test_missing_po_does_not_partially_change_execution_eta():
    eng = execution_engine([])
    update = Mock()
    with pytest.raises(ValueError, match='未找到'):
        L.update_execution('recExec', {'交期': 20}, engine=eng, purchase_update=update, actor='user')
    update.assert_not_called()
    eng.update.assert_not_called()


def test_purchase_failure_reports_confirmed_and_unconfirmed_ids_without_starting_execution():
    eng = execution_engine([{'record_id': rid, 'fields': {'订单号': 'PO-1'}} for rid in ('recA', 'recB')])
    update = Mock(side_effect=[{}, RuntimeError('connection lost')])
    with pytest.raises(L.ExecutionUpdateError) as caught:
        L.update_execution('recExec', {'交期': 20}, engine=eng, purchase_update=update, actor='user')
    assert caught.value.phase == 'purchase'
    assert caught.value.updated_purchase_ids == ['recA']
    assert caught.value.unconfirmed_purchase_id == 'recB'
    assert '未发起更新' in str(caught.value)
    eng.update.assert_not_called()
    eng.external.forget.assert_called_once()


def test_execution_failure_does_not_claim_that_eta_or_execution_was_rolled_back():
    eng = execution_engine([{'record_id': 'recA', 'fields': {'订单号': 'PO-1'}}])
    eng.update.side_effect = RuntimeError('readback failed after write')
    with pytest.raises(L.ExecutionUpdateError) as caught:
        L.update_execution('recExec', {'交期': 20}, engine=eng, purchase_update=Mock(), actor='user')
    assert caught.value.phase == 'execution'
    assert caught.value.updated_purchase_ids == ['recA']
    assert '结果待核' in str(caught.value)


def test_progress_only_does_not_need_or_modify_purchase():
    eng = execution_engine([])
    update = Mock()
    assert not L.update_execution('recExec', {'交期进展': '已确认'}, engine=eng,
                                  purchase_update=update, actor='user')['po_synced']
    eng.external.rows.assert_not_called()
    update.assert_not_called()
    eng.update.assert_called_once_with(L.EXECUTION_TABLE, 'recExec', {'交期进展': '已确认'})


def test_kingdee_only_updates_purchase_truth_without_creating_a_shadow_execution_field():
    row = {'record_id': 'recPO', 'fields': {'订单号': 'PO-1'}}
    eng, update = execution_engine([row]), Mock()
    result = L.update_execution('recExec', {'金蝶订单号': 'CGDD-260610-000123'},
                                engine=eng, purchase_update=update, actor='buyer', expected_kingdee_order_nos=[])
    update.assert_called_once_with('recPO', {'金蝶订单号': 'CGDD-260610-000123'},
                                   expected_raw=row['fields'], actor='buyer', via='procurement-execution')
    assert result['updated_purchase_ids'] == ['recPO']
    eng.update.assert_not_called()


def test_kingdee_and_eta_share_the_existing_purchase_revision_receipt():
    row = {'record_id': 'recPO', 'fields': {'订单号': 'PO-1'}}
    eng, update = execution_engine([row]), Mock()
    L.update_execution('recExec', {'金蝶订单号': 'CGDD-260610-000123', '交期': 20},
                       engine=eng, purchase_update=update, actor='buyer', expected_kingdee_order_nos=[])
    assert update.call_args.args[1] == {'金蝶订单号': 'CGDD-260610-000123', '交货日期': 20}
    eng.update.assert_called_once_with(L.EXECUTION_TABLE, 'recExec', {'交期': 20})


@pytest.mark.parametrize('fields', [{}, {'交期': True}, {'交期': -1}, {'采购数量': '9'}])
def test_invalid_execution_edit_is_rejected_before_read_or_write(fields):
    eng = execution_engine([])
    with pytest.raises(ValueError):
        L.update_execution('recExec', fields, engine=eng, purchase_update=Mock(), actor='user')
    eng.get.assert_not_called()


def response(payload):
    return SimpleNamespace(json=lambda: payload, raise_for_status=lambda: None)


def test_local_execution_creation_does_not_depend_on_frozen_feishu_automation(monkeypatch):
    monkeypatch.setenv('ERP_TABLES_WRITE', 'local')
    monkeypatch.setenv('EXEC_ROW_BY_ERP', '0')
    get = Mock(side_effect=[response({'code': 0, 'data': {'items': []}}),
                            response({'code': 0, 'data': {'items': EXEC_FIELDS}})])
    post = Mock(return_value=response({'code': 0}))
    monkeypatch.setattr(D.requests, 'get', get)
    monkeypatch.setattr(D.requests, 'post', post)
    D._create_exec_row('local-token', 'PO-1', {'item_desc': 'Part', 'qty': 10})
    assert post.call_args.kwargs['json']['fields'] == {'订单号': 'PO-1'}


def test_local_creation_checks_later_pages_and_does_not_duplicate_existing_order(monkeypatch):
    monkeypatch.setenv('ERP_TABLES_WRITE', 'local')
    get = Mock(side_effect=[response({'code': 0, 'data': {'items': [], 'has_more': True, 'page_token': 'next'}}),
                           response({'code': 0, 'data': {'items': [{'fields': {'订单号': 'PO-1'}}]}})])
    post = Mock()
    monkeypatch.setattr(D.requests, 'get', get)
    monkeypatch.setattr(D.requests, 'post', post)
    D._create_exec_row('local-token', 'PO-1', {})
    post.assert_not_called()
    assert get.call_args.kwargs['params']['page_token'] == 'next'


def execution_endpoint(monkeypatch, eng, purchase_update, who=lambda: 'user@example.test'):
    """Register the actual api.py handler without importing startup schedulers."""
    import erp_local
    monkeypatch.setenv('ERP_TABLES_WRITE', 'local')
    monkeypatch.setattr(erp_local, 'engine', lambda: eng)
    monkeypatch.setitem(sys.modules, 'purchase_history', SimpleNamespace(update_record=purchase_update))
    monkeypatch.setitem(sys.modules, 'ww_kitting_api', SimpleNamespace(actor=who))
    path = Path(__file__).parents[1] / 'api.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    handler = next(node for node in tree.body
                   if isinstance(node, ast.FunctionDef) and node.name == 'update_procurement_execution')
    app = Flask(__name__)
    context = {'app': app, 'request': request, 'jsonify': jsonify,
               'get_tenant_token': Mock(side_effect=AssertionError('Local route must not request Feishu token'))}
    exec(compile(ast.Module(body=[handler], type_ignores=[]), str(path), 'exec'), context)
    return app.test_client()


def test_actual_local_execution_route_uses_revision_service_and_verified_actor(monkeypatch):
    eng = execution_engine([{'record_id': 'recPO', 'fields': {'订单号': 'PO-1'}}])
    revision = Mock()
    client = execution_endpoint(monkeypatch, eng, revision)
    result = client.put('/api/erp/procurement/execution/recExec', json={'delivery_date_ms': 20})
    assert result.status_code == 200 and result.json['po_synced'] is True
    assert revision.call_args.kwargs['actor'] == 'user@example.test'


def test_actual_local_execution_route_accepts_confirmed_kingdee_list_and_rejects_candidates(monkeypatch):
    eng = execution_engine([{'record_id': 'recPO', 'fields': {'订单号': 'PO-1'}}])
    revision = Mock()
    client = execution_endpoint(monkeypatch, eng, revision)
    ok = client.put('/api/erp/procurement/execution/recExec',
                    json={'kingdee_order_nos': ['CGDD-260610-000123'], 'expected_kingdee_order_nos': []})
    assert ok.status_code == 200
    assert revision.call_args.args[1] == {'金蝶订单号': 'CGDD-260610-000123'}
    revision.reset_mock()
    bad = client.put('/api/erp/procurement/execution/recExec',
                     json={'kingdee_order_nos': ['可能 CGDD-260610-000123'], 'expected_kingdee_order_nos': []})
    assert bad.status_code == 400
    revision.assert_not_called()


def test_stale_visible_legacy_reference_list_is_a_conflict_before_any_write(monkeypatch):
    eng = execution_engine([{'record_id': 'recPO', 'fields': {
        '订单号': 'PO-1', '金蝶订单号': 'CGDD-260610-000123,CGDD-260611-000124'}}])
    revision = Mock()
    client = execution_endpoint(monkeypatch, eng, revision)
    response = client.put('/api/erp/procurement/execution/recExec', json={
        'kingdee_order_nos': ['CGDD-260610-000123', 'CGDD-260612-000125'],
        'expected_kingdee_order_nos': ['CGDD-260610-000123'], 'delivery_date_ms': 20})
    assert response.status_code == 409
    revision.assert_not_called()
    eng.update.assert_not_called()


def test_reference_edit_requires_visible_snapshot_before_loading_execution():
    eng = execution_engine([])
    with pytest.raises(ValueError, match='原编号快照'):
        L.update_execution('recExec', {'金蝶订单号': 'CGDD-260610-000123'},
                           engine=eng, purchase_update=Mock(), actor='buyer')
    eng.get.assert_not_called()


def test_actual_execution_route_exposes_partial_receipt(monkeypatch):
    eng = execution_engine([{'record_id': 'recPO', 'fields': {'订单号': 'PO-1'}}])
    eng.update.side_effect = RuntimeError('readback failure')
    client = execution_endpoint(monkeypatch, eng, Mock())
    result = client.put('/api/erp/procurement/execution/recExec', json={'delivery_date_ms': 20})
    assert result.status_code == 503 and result.json['success'] is False
    assert result.json['phase'] == 'execution'
    assert result.json['updated_purchase_ids'] == ['recPO']
    assert result.json['requires_verification'] is True


def test_actual_execution_route_requires_login_before_writing(monkeypatch):
    eng = execution_engine([])
    def unauthenticated():
        raise PermissionError('请先登录')
    client = execution_endpoint(monkeypatch, eng, Mock(), unauthenticated)
    result = client.put('/api/erp/procurement/execution/recExec', json={'delivery_progress': 'Ready'})
    assert result.status_code == 401
    eng.update.assert_not_called()
