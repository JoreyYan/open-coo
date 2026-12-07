"""BOM writes use exact active master identities and preserve distinct approval stages."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
import bom_binding_api as bom
import master_data
import erp_write_api
from erp_write_context import delegate, delegated_actor


class Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.filters, self.window, self.write = [], None, None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def in_(self, key, values):
        self.filters.append(lambda row: row.get(key) in values)
        return self

    def order(self, *_args, **_kwargs):
        return self

    def range(self, start, end):
        self.window = (start, end + 1)
        return self

    def insert(self, value):
        self.write = ('insert', deepcopy(value))
        return self

    def update(self, value):
        self.write = ('update', deepcopy(value))
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        selected = [row for row in rows if all(check(row) for check in self.filters)]
        if self.write:
            self.db.writes += 1
            action, value = self.write
            if action == 'insert':
                value['id'] = max([row['id'] for row in rows] or [0]) + 1
                rows.append(value)
                selected = [value]
            else:
                for row in selected:
                    row.update(value)
        if self.window:
            selected = selected[slice(*self.window)]
        return SimpleNamespace(data=deepcopy(selected))


class DB:
    def __init__(self):
        self.tables = {'bom_position': [], 'bom_position_subitem': []}
        self.writes = 0

    def table(self, name):
        return Query(self, name)


@pytest.fixture
def env(monkeypatch):
    db = DB()
    masters = {
        bom._PRODUCT: [{'record_id': 'p1', 'fields': {'产品名称': '4kV产品', '产品料号': 'ZZ-H260029A'}}],
        bom._SUBITEM: [{'record_id': 's1', 'fields': {'物料编号': 'ZB-000227', '产品名称': '铝壳171mm'}}],
    }
    disabled = {bom._PRODUCT: set(), bom._SUBITEM: set()}
    monkeypatch.setattr(bom, 'SupabaseManager', lambda: SimpleNamespace(client=db))
    monkeypatch.setattr(bom, '_master_rows', lambda table: deepcopy(masters[table]))
    monkeypatch.setattr(master_data, 'disabled_ids', lambda table: disabled[table])
    app = Flask(__name__)
    app.register_blueprint(bom.bom_bp)
    app.register_blueprint(erp_write_api.erp_write_bp)
    return db, masters, disabled, app.test_client()


def test_create_resolves_id_without_name_and_preserves_it_on_update(env):
    db, _masters, _disabled, client = env
    response = client.post('/api/erp/bom/position', json={'product_id': 'p1', 'position_name': '铝壳', 'unit_qty': 1})
    assert response.status_code == 200
    row = response.json['position']
    assert row['product_feishu_id'] == 'p1' and row['product_name'] == '4kV产品'
    assert client.put('/api/erp/bom/position/1', json={'unit_qty': 2}).status_code == 200
    assert db.tables['bom_position'][0]['product_feishu_id'] == 'p1'


def test_duplicate_product_code_requires_explicit_record(env):
    db, masters, _disabled, client = env
    masters[bom._PRODUCT].append({'record_id': 'p2', 'fields': {'产品名称': '4kV东拓产品', '产品料号': 'ZZ-H260029A'}})
    body = {'product_code': 'ZZ-H260029A', 'position_name': '磁芯', 'unit_qty': 2}
    response = client.post('/api/erp/bom/position', json=body)
    assert response.status_code == 409 and len(response.json['product_candidates']) == 2
    assert db.writes == 0
    response = client.post('/api/erp/bom/position', json={**body, 'product_id': 'p2'})
    assert response.status_code == 200 and response.json['position']['product_feishu_id'] == 'p2'


@pytest.mark.parametrize('fields', [
    {'product_id': 'p1', 'product_name': '相似4kV产品'},
    {'product_id': 'p1', 'product_code': 'ZZ-H999999A'},
    {'product_id': 'p1', 'product_feishu_id': 'p2'},
    {'product_name': '4kV'},
    {'product_id': ''},
])
def test_inconsistent_or_fuzzy_product_selectors_never_create(env, fields):
    db, _masters, _disabled, client = env
    response = client.post('/api/erp/bom/position', json={**fields, 'position_name': '磁芯', 'unit_qty': 2})
    assert response.status_code in (400, 409) and db.writes == 0


def test_disabled_product_is_not_a_write_target(env):
    db, _masters, disabled, client = env
    disabled[bom._PRODUCT].add('p1')
    response = client.post('/api/erp/bom/position', json={'product_id': 'p1', 'position_name': '磁芯', 'unit_qty': 2})
    assert response.status_code == 409 and db.writes == 0


@pytest.mark.parametrize('quantity', [None, '', 0, -1, True, '125mm长', 'NaN', float('inf')])
def test_blank_or_text_quantities_are_not_defaulted_to_one(env, quantity):
    db, _masters, _disabled, client = env
    response = client.post('/api/erp/bom/position', json={'product_id': 'p1', 'position_name': '胶带', 'unit_qty': quantity})
    assert response.status_code == 400 and db.writes == 0


def test_delegated_create_requires_quantity_but_existing_ui_default_survives(env):
    db, _masters, _disabled, client = env
    body = {'product_feishu_id': 'p1', 'product_name': '4kV产品', 'position_name': '铝壳'}
    with delegate({'email': 'coo@example.invalid'}):
        response = client.post('/api/erp/bom/position', json=body)
    assert response.status_code == 400 and db.writes == 0
    response = client.post('/api/erp/bom/position', json=body)
    assert response.status_code == 200 and response.json['position']['unit_qty'] == 1


def test_exact_id_query_keeps_legacy_name_and_code_candidates_separate(env):
    db, _masters, _disabled, client = env
    db.tables['bom_position'] = [
        {'id': 1, 'product_feishu_id': 'p1', 'product_name': '旧名称', 'position_name': 'PCB'},
        {'id': 2, 'product_feishu_id': None, 'product_name': '乐马旧产品名', 'position_code': 'ZZ-H260029A-01'},
        {'id': 3, 'product_feishu_id': None, 'product_name': '乐马旧产品名', 'position_name': '胶水'},
        {'id': 4, 'product_feishu_id': 'other', 'product_name': '4kV产品'},
    ]
    response = client.get('/api/erp/bom/positions?product_id=p1')
    assert response.status_code == 200
    assert [row['id'] for row in response.json['positions']] == [1]
    assert [row['id'] for row in response.json['legacy_candidates']] == [2, 3]
    assert response.json['legacy_candidates_bound'] is False and db.writes == 0
    legacy = client.get('/api/erp/bom/positions?product=乐马旧产品名')
    assert legacy.status_code == 200 and len(legacy.json['positions']) == 2
    assert legacy.json['product_identity_verified'] is False


def test_binding_reuses_existing_and_does_not_approve_the_material(env):
    db, _masters, _disabled, client = env
    db.tables['bom_position'] = [{'id': 1, 'product_feishu_id': 'p1', 'product_name': '4kV产品'}]
    body = {'product_id': 'p1', 'subitem_code': 'ZB-000227', 'subitem_name': '铝壳171mm'}
    first = client.post('/api/erp/bom/position/1/subitem', json=body)
    second = client.post('/api/erp/bom/position/1/subitem', json=body)
    assert first.status_code == second.status_code == 200
    assert first.json['subitem']['approval_status'] == '未送审'
    assert first.json['product_id'] == 'p1' and first.json['approval_changed'] is False
    assert second.json['reused'] is True and len(db.tables['bom_position_subitem']) == 1


@pytest.mark.parametrize('patch', [
    {'product_id': 'other'}, {'subitem_name': '铝壳118mm'},
    {'subitem_code': 'ZBR-000061'}, {'subitem_code': 'ZB-999999'}, {'approval_status': '已承认'},
])
def test_binding_rejects_wrong_product_version_or_requisition_without_writing(env, patch):
    db, _masters, _disabled, client = env
    db.tables['bom_position'] = [{'id': 1, 'product_feishu_id': 'p1', 'product_name': '4kV产品'}]
    response = client.post('/api/erp/bom/position/1/subitem', json={'subitem_code': 'ZB-000227', **patch})
    assert response.status_code in (400, 409) and db.writes == 0


def test_explicit_product_does_not_rebind_legacy_position_or_change_owner(env):
    db, _masters, _disabled, client = env
    db.tables['bom_position'] = [{'id': 9, 'product_feishu_id': None, 'product_name': '旧名称', 'unit_qty': 1}]
    response = client.put('/api/erp/bom/position/9', json={'product_id': 'p1', 'unit_qty': 2})
    assert response.status_code == 409 and db.writes == 0
    assert db.tables['bom_position'][0]['product_feishu_id'] is None


def test_native_authority_reads_masters_without_a_feishu_token(monkeypatch):
    monkeypatch.setattr(master_data, 'authority', lambda: 'md')
    monkeypatch.setattr(master_data, 'native_records', lambda table: [{'record_id': 'native', 'fields': {}}])
    monkeypatch.setattr(bom, '_token', lambda: pytest.fail('native master read must not request Feishu auth'))
    assert bom._master_rows(bom._PRODUCT)[0]['record_id'] == 'native'


def test_exact_target_reads_require_auth_and_include_parent_product(env):
    db, _masters, _disabled, client = env
    db.tables['bom_position'] = [{'id': 1, 'product_feishu_id': 'p1', 'product_name': '4kV产品'}]
    db.tables['bom_position_subitem'] = [{'id': 2, 'position_id': 1, 'subitem_code': 'ZB-000227', 'approval_status': '未送审'}]
    assert client.get('/api/erp/bom/position/1').status_code == 401
    assert client.get('/api/erp/bom/subitem/2').status_code == 401
    with delegate({'email': 'coo@example.invalid'}):
        position = client.get('/api/erp/bom/position/1')
        binding = client.get('/api/erp/bom/subitem/2')
    assert position.status_code == binding.status_code == 200
    assert position.json['position']['subitems'][0]['id'] == 2
    assert binding.json['position']['product_feishu_id'] == 'p1'
    assert db.writes == 0


def test_binding_update_preserves_position_identity_and_approval_is_separate(env):
    db, _masters, _disabled, client = env
    db.tables['bom_position'] = [{'id': 1, 'product_feishu_id': 'p1', 'product_name': '4kV产品'}]
    db.tables['bom_position_subitem'] = [{'id': 2, 'position_id': 1, 'subitem_code': 'ZB-000227', 'approval_status': '未送审'}]
    rejected = client.put('/api/erp/bom/subitem/2', json={'product_id': 'other', 'approval_status': '已承认'})
    assert rejected.status_code == 409 and db.writes == 0
    accepted = client.put('/api/erp/bom/subitem/2', json={'product_id': 'p1', 'version': 'V2.0'})
    assert accepted.status_code == 200
    row = accepted.json['subitem']
    assert row['position_id'] == 1 and row['approval_status'] == '未送审'


def test_binding_update_rejects_unknown_status_and_fake_active_type(env):
    db, _masters, _disabled, client = env
    db.tables['bom_position'] = [{'id': 1, 'product_feishu_id': 'p1', 'product_name': '4kV产品'}]
    db.tables['bom_position_subitem'] = [{'id': 2, 'position_id': 1, 'subitem_code': 'ZB-000227'}]
    for body in ({'approval_status': '已自动通过'}, {'is_active': 'false'}, {'subitem_name': '118mm铝壳'}):
        assert client.put('/api/erp/bom/subitem/2', json=body).status_code in (400, 409)
    assert db.writes == 0


class ReceiptBucket:
    def __init__(self):
        self.objects = {}

    def download(self, path):
        if path not in self.objects:
            error = RuntimeError('not found')
            error.status_code = 404
            raise error
        return self.objects[path]

    def upload(self, path, data, options):
        assert options['upsert'] == 'false'
        if path in self.objects:
            raise RuntimeError('duplicate')
        self.objects[path] = data


def _broker_values(operation, body, key, params=None):
    return {'operation': operation, 'body': body, 'path_params': params or {}, 'operation_id': key,
            'source': {'quote': '创建准确产品BOM位置，用量1；挂已核对的铝壳子件，不代承认',
                       'session_id': 'verified-session', 'human_instruction': True, 'surface': 'erp'}}


def _broker_execute(app, bucket, values):
    who = {'email': 'operator@example.invalid', 'name': 'Operator', 'principal': '', 'roles': ['admin'],
           'surface': 'erp', 'id': 'c381970c-615b-4c49-9536-e4db8ff73721'}
    with app.app_context():
        prepared = erp_write_api.prepare(values, who, bucket)
        return erp_write_api.execute({key: prepared[key] for key in ('prepared_id', 'fingerprint')}, who, bucket)


def test_actual_bom_routes_execute_through_the_broker_with_exact_parent_and_pending_approval(env):
    db, _masters, _disabled, client = env
    bucket = ReceiptBucket()
    created = _broker_execute(client.application, bucket, _broker_values('POST /api/erp/bom/position',
        {'product_id': 'p1', 'position_name': '铝壳', 'unit_qty': 1}, 'create-bom-position-verified'))
    assert created['state'] == 'confirmed'
    assert db.tables['bom_position'][0]['product_feishu_id'] == 'p1'
    linked = _broker_execute(client.application, bucket, _broker_values('POST /api/erp/bom/position/<int:pos_id>/subitem',
        {'product_id': 'p1', 'subitem_code': 'ZB-000227'}, 'bind-bom-material-verified', {'pos_id': 1}))
    assert linked['state'] == 'confirmed' and linked['result']['data']['approval_changed'] is False
    assert db.tables['bom_position_subitem'][0]['approval_status'] == '未送审'
    changed = _broker_execute(client.application, bucket, _broker_values('PUT /api/erp/bom/position/<int:pos_id>',
        {'product_id': 'p1', 'unit_qty': 2}, 'update-bom-quantity-verified', {'pos_id': 1}))
    assert changed['state'] == 'confirmed'
    assert db.tables['bom_position'][0]['product_feishu_id'] == 'p1'
    assert delegated_actor() is None


def test_explicit_bom_validation_rejection_does_not_block_a_new_corrected_intent(env):
    db, _masters, _disabled, client = env
    bucket = ReceiptBucket()
    rejected = _broker_execute(client.application, bucket, _broker_values('POST /api/erp/bom/position',
        {'product_id': 'p1', 'position_name': '胶带', 'unit_qty': None}, 'invalid-bom-quantity-intent'))
    assert rejected['state'] == 'rejected' and rejected['effect_state'] == 'not_started'
    assert db.writes == 0
    corrected = _broker_execute(client.application, bucket, _broker_values('POST /api/erp/bom/position',
        {'product_id': 'p1', 'position_name': '胶带', 'unit_qty': 1}, 'corrected-bom-quantity-intent'))
    assert corrected['state'] == 'confirmed' and db.writes == 1
