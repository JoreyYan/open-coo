"""Customer PO items use the native ERP adapter and private files end to end.

The real order blueprint sends its existing HTTP-shaped calls through erp_local.
Only storage, atomic RPC and the auth/private-storage transport use memory fixtures.
"""
import copy
import io
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import pytest
from flask import Flask
from requests.models import Response

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from tests.test_erp_local import F, T_ORDER, env, rows, turn_on  # noqa: E402, F401
import erp_local as local  # noqa: E402
import order_api as api  # noqa: E402
from order_items import decode_order_item_remark  # noqa: E402
import planning_fixture as planning  # noqa: E402


@pytest.fixture
def native_order_client(env, monkeypatch):
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    monkeypatch.setenv('FEISHU_TABLES_READ', 'mirror')
    monkeypatch.setenv('FEISHU_APP_ID', 'fixture-app')
    monkeypatch.setenv('FEISHU_APP_SECRET', 'fixture-secret')
    schema = next(row for row in env.sb.db['erp_table'] if row['table_id'] == T_ORDER)
    schema['fields'] = copy.deepcopy(schema['fields']) + [
        F('poNo', '订单号码', 1), F('poPrice', '单价（RMB）', 1),
        F('poDone', '是否完结', 3, options=[{'name': '未完结'}, {'name': '订单完结'}]),
        F('poRemark', '备注', 1), F('poTerms', 'PAYMENT TERMS', 3, options=[{'name': 'TADV'}]),
    ]
    env.store._schema = None
    turn_on(monkeypatch, 'local')
    original_transport = local._orig_send

    def transport(adapter, request, *args, **kwargs):
        parsed = urlparse(request.url)
        if parsed.hostname == 'store.example':
            bucket, path = unquote(parsed.path).lstrip('/').split('/', 1)
            response = Response()
            response.status_code = 200
            response._content = env.sb.files[(bucket, path)]
            response.headers['Content-Type'] = 'application/pdf'
            response.request = request
            return response
        return original_transport(adapter, request, *args, **kwargs)

    with monkeypatch.context() as scope:
        scope.setattr(local, '_orig_send', transport)
        app = Flask(__name__)
        app.register_blueprint(api.order_bp)
        yield app.test_client(), env


def test_native_edit_keeps_order_identity_and_rejects_stale_or_unsafe_writes(native_order_client, monkeypatch):
    client, state = native_order_client
    monkeypatch.setattr('middleware.auth_middleware.AuthService', lambda: SimpleNamespace(
        get_user_from_token=lambda token: {'id': 'test-editor'} if token == 'test-session' else None))
    headers = {'Authorization': 'Bearer test-session'}
    original = client.post('/api/erp/orders/create', json={
        'order_no': 'PO-EDIT', 'customer_record_id': 'cu1', 'order_kind': 'sample',
        'customer_line_no': '00010', 'item_description': '客戶原品名', 'qty_total': 2,
        'unit_price': 5, 'unit': 'EA', 'remark': 'original note',
    })
    assert original.status_code == 200, original.json
    rid = original.json['record_id']
    url = f'/api/erp/orders/{rid}'
    before = client.get(url).json['order']
    assert before['customer_record_id'] == 'cu1'
    assert isinstance(before['edit_version'], int)
    update = {'edit_version': before['edit_version'], 'qty_total': 3, 'unit_price': 8,
              'remark': 'corrected note'}

    assert client.put(url, json=update).status_code == 401
    result = client.put(url, json=update, headers=headers)
    assert result.status_code == 200, result.json
    after = client.get(url).json['order']
    assert (after['record_id'], after['order_no'], after['customer_line_no']) == (rid, 'PO-EDIT', '00010')
    assert (after['order_kind'], after['item_description'], after['unit']) == ('sample', '客戶原品名', 'EA')
    assert (after['amount'], after['remark']) == (24, 'corrected note')
    assert client.put(url, json=update, headers=headers).status_code == 409

    changed = client.put(url, json={'edit_version': after['edit_version'], 'order_kind': 'tooling',
                                   'item_description': '磁芯模具', 'unit': 'SET'}, headers=headers)
    assert changed.status_code == 200, changed.json
    tooling = client.get(url).json['order']
    assert (tooling['order_kind'], tooling['item_description'], tooling['unit']) == ('tooling', '磁芯模具', 'SET')

    state.eng.update(T_ORDER, rid, {'已出数量': '2'})
    version = client.get(url).json['order']['edit_version']
    result = client.put(url, json={'edit_version': version, 'qty_total': 1}, headers=headers)
    assert result.status_code == 400 and '已出货' in result.json['error']
    result = client.put(url, json={'edit_version': version, 'order_kind': 'sample'}, headers=headers)
    assert result.status_code == 409 and '交付或出货' in result.json['error']


@pytest.mark.parametrize('kind,unit', [('tooling', 'SET'), ('sample', 'PCS')])
def test_native_nonproduct_create_attach_read_and_plan_scope(native_order_client, kind, unit):
    client, state = native_order_client
    body = {'order_no': 'PO-NATIVE-' + kind, 'customer_record_id': 'cu1',
            'product_record_id': '', 'order_kind': kind, 'item_description': '客户原文工程品名',
            'customer_line_no': '00010', 'unit': unit, 'qty_total': 2, 'unit_price': 0,
            'order_date': '2026/11/10', 'payment_terms': 'TADV', 'remark': '原件为准\n保留备注'}
    created = client.post('/api/erp/orders/create', json=body)
    assert created.status_code == 200, created.json
    rid = created.json['record_id']
    assert rid.startswith('recL')
    stored = rows(state, T_ORDER)[rid]
    assert not stored['fields'].get('产品')
    metadata = decode_order_item_remark(stored['fields']['备注'])
    assert metadata['order_kind'] == kind and metadata['customer_line_no'] == '00010'
    assert metadata['item_description'] == body['item_description'] and metadata['unit'] == unit
    assert metadata['remark'] == body['remark']

    # Both the existing legacy attachment and the newly uploaded original survive append.
    state.sb.files[('feishu-mirror', 'orders/existing.pdf')] = b'%PDF-existing'
    state.store.save_file({'file_token': 'boxPriorPO', 'name': 'existing.pdf', 'size': 13,
        'mime': 'application/pdf', 'bucket': 'feishu-mirror', 'storage_path': 'orders/existing.pdf'})
    state.eng.update(T_ORDER, rid, {'订单附件': [{'file_token': 'boxPriorPO'}]})
    pdf = b'%PDF-customer-original'
    uploaded = client.post('/api/erp/orders/' + rid + '/attachment',
        data={'files': (io.BytesIO(pdf), 'customer-po.pdf')}, content_type='multipart/form-data')
    assert uploaded.status_code == 200 and uploaded.json['total'] == 2, uploaded.json
    token = uploaded.json['uploaded'][0]['file_token']
    assert token.startswith('erpfile_')
    file_row = state.store.files([token])[token]
    assert file_row['bucket'] == 'erp-files' and file_row['storage_path']
    assert state.sb.files[('erp-files', file_row['storage_path'])] == pdf
    downloaded = client.get('/api/erp/orders/download-attachment', query_string={'file_token': token})
    assert downloaded.status_code == 200 and downloaded.data == pdf

    detail = client.get('/api/erp/orders/' + rid).json['order']
    listed = next(row for row in client.get('/api/erp/orders/list').json['orders'] if row['record_id'] == rid)
    for record in (detail, listed):
        assert record['order_kind'] == kind and record['customer_line_no'] == '00010'
        assert record['product_record_id'] == record['product'] == record['part_no'] == ''
        assert record['qty_total'] == 2 and record['qty_shipped'] == 0 and record['qty_remain'] == 2
        assert {a['file_token'] for a in record['attachments']} == {'boxPriorPO', token}

    # Feed the actually stored/read item into the planner's existing complete fixture.
    record = state.eng.get(T_ORDER, rid)
    assert not planning.dp._is_production_order(planning.dp._order_item(record['fields']))
    with planning.mocked():
        before = planning.dp._planning_inputs('fixture-token')
    tables = copy.deepcopy(planning.feishu_tables())
    tables[planning.dp._ORDER].append(record)
    with planning.mocked(tables=tables):
        after = planning.dp._planning_inputs('fixture-token')
    assert after['orders_by_product'] == before['orders_by_product']
    assert after['demand_by_product'] == before['demand_by_product']
    assert state.sb.operations
    assert not any('/bitable/' in url or '/drive/' in url for _, url in state.fs.calls)
