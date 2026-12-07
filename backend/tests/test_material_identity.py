"""Material identity reads preserve real codes, evidence, uncertainty and write authentication."""
from copy import deepcopy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import material_codes as mc
import material_codes_api as api
import md_write
import role_api
from erp_catalog_api import erp_catalog_bp


class ReadDB:
    def __init__(self):
        self.rows = {
            'md_material': [
                {'code': '11010001', 'name': '22kW绕组PCB', 'source': 'base-list-2026-10', 'disabled': False},
                {'code': '11010002', 'name': '候选PCB', 'source': 'base-list-2026-10', 'disabled': False},
                {'code': '10020001', 'name': '同名磁芯', 'disabled': False},
                {'code': '13070001', 'name': '未挂内部编号的新号', 'disabled': False},
                {'code': '14010001', 'name': '停用物料', 'disabled': True},
            ],
            'md_material_zb': [
                {'id': 1, 'material_code': '11010001', 'zb_code': 'ZB-000199', 'confidence': '确定', 'confirmed_at': None, 'confirmed_by': None},
                {'id': 2, 'material_code': '11010002', 'zb_code': 'ZB-000012', 'confidence': '较可能', 'note': '版本待核'},
                {'id': 3, 'material_code': '10020001', 'zb_code': 'ZB-000060', 'confidence': '确定'},
                {'id': 4, 'material_code': '10020001', 'zb_code': 'ZB-000061', 'confidence': '确定'},
                {'id': 5, 'material_code': '14010001', 'zb_code': 'ZBR-000003', 'confidence': '确定'},
            ],
            'md_subitem': [
                {'id': 'old-199', 'zb_code': 'ZB-000199', 'name': '22kw绕组PCB-V9pro', 'maker_part_no': None, 'active': True},
                {'id': 'old-12', 'zb_code': 'ZB-000012', 'name': '旧PCB', 'maker_part_no': 'NF36056A', 'active': True},
                {'id': 'old-60', 'zb_code': 'ZB-000060', 'name': '同名磁芯', 'maker_part_no': 'CORE-A', 'active': True},
                {'id': 'old-61', 'zb_code': 'ZB-000061', 'name': '同名磁芯', 'maker_part_no': 'CORE-B', 'active': True},
                {'id': 'old-70', 'zb_code': 'ZB-000070', 'name': '没有正式新号', 'maker_part_no': 'UNMAPPED-A', 'active': True},
            ],
            'subitem_profile': [{'zb_code': 'ZB-000199', 'maker_part_no': 'NF36063AAS'}],
            'rd_subitem': [{'code': 'ZBR-000003', 'name': '粘接磁芯加工', 'maker_part_no': 'RD-MODEL'}],
        }
        self.reads = []
        self.failed = None
        self.bad_count = False

    def table(self, name):
        db = self
        class Query:
            def select(self, columns, **kwargs):
                assert columns == '*' and kwargs == {'count': 'exact'}
                return self
            def order(self, key):
                self.key = key
                return self
            def range(self, start, end):
                self.start, self.end = start, end
                return self
            def execute(self):
                db.reads.append((name, self.start, self.end))
                if db.failed == name:
                    raise TimeoutError('unavailable')
                rows = sorted(db.rows[name], key=lambda row: row[self.key])
                return SimpleNamespace(data=deepcopy(rows[self.start:self.end + 1]), count=None if db.bad_count else len(rows))
        return Query()


@pytest.fixture
def db():
    return ReadDB()


@pytest.fixture
def client(monkeypatch, db):
    monkeypatch.setenv('COO_KEY', 'verified-service-key')
    monkeypatch.setenv('SOAI_ERP_SERVICE_EMAIL', 'david@example.invalid')
    monkeypatch.setenv('SOAI_ERP_WRITE', 'off')
    monkeypatch.setattr(mc, '_sb', lambda: db)
    monkeypatch.setattr(role_api, 'authoritative_name', lambda email: 'Junyu' if email == 'junyu@example.invalid' else '')
    monkeypatch.setattr(role_api, 'get_role', lambda _role: [])
    app = Flask(__name__)
    app.register_blueprint(api.material_codes_bp)
    app.register_blueprint(erp_catalog_bp)
    return app.test_client()


def employee_headers(**extra):
    return {'X-COO-Key': 'verified-service-key', 'X-Actor-Email': 'junyu@example.invalid',
            'X-Actor-Surface': 'feishu', **extra}


@pytest.mark.parametrize('query', ['NF36063AAS', '11010001', 'zb-199', '１１０１０００１', 'ＺＢ－１９９'])
def test_exact_factory_formal_and_internal_queries_resolve_same_record_without_writing(db, query):
    before = deepcopy(db.rows)
    result = mc.lookup(query, sb=db)
    assert result['complete'] and result['total'] == 1 and result['next_offset'] is None
    item = result['items'][0]
    assert item['formal_material_code'] == item['display_code'] == '11010001'
    assert item['internal_zb_code'] == 'ZB-000199'
    assert item['maker_part_numbers'] == [{'value': 'NF36063AAS', 'source': 'subitem_profile.maker_part_no'}]
    assert item['mapping_confidence'] == '确定' and item['mapping_status'] == 'confirmed'
    assert item['confirmed_at'] is None and item['confirmed_by'] is None
    assert not item['kingdee_source_verified'] and not item['needs_verification']
    assert db.rows == before


def test_short_factory_prefix_is_candidate_not_an_automatic_version_alias(db):
    item = mc.lookup('NF36063A', sb=db)['items'][0]
    assert item['query_match'] == 'candidate' and item['needs_verification']
    assert item['display_code'] is None and item['formal_material_code'] == '11010001'
    assert item['mapping_confidence'] == '确定'
    assert any(e['kind'] == 'prefix' for e in item['match_basis'])


def test_conflicting_md_and_profile_models_remain_visible(db):
    db.rows['md_subitem'][0]['maker_part_no'] = 'NF36056A'
    item = mc.lookup('NF36063AAS', sb=db)['items'][0]
    assert item['maker_part_no_conflict'] and item['needs_verification']
    assert item['display_code'] is None
    assert {p['value'] for p in item['maker_part_numbers']} == {'NF36056A', 'NF36063AAS'}


def test_many_to_many_and_names_do_not_choose_one_internal_variant(db):
    result = mc.lookup('同名磁芯', limit=1, sb=db)
    assert result['ambiguous'] and result['total'] == 2 and result['next_offset'] == 1
    next_page = mc.lookup('同名磁芯', offset=1, limit=1, sb=db)
    assert next_page['next_offset'] is None
    assert {result['items'][0]['internal_zb_code'], next_page['items'][0]['internal_zb_code']} == {'ZB-000060', 'ZB-000061'}
    assert mc.lookup('10020001', sb=db)['total'] == 2
    assert result['items'][0]['query_match'] == 'candidate' and result['items'][0]['display_code'] is None


def test_even_a_unique_exact_name_is_not_a_model_or_version_identity(db):
    result = mc.lookup('22kW绕组PCB', sb=db)
    assert result['total'] == 1
    assert result['items'][0]['query_match'] == 'candidate'
    assert result['items'][0]['display_code'] is None


def test_unconfirmed_mapping_does_not_become_a_resolved_formal_code(db):
    item = mc.lookup('NF36056A', sb=db)['items'][0]
    assert item['mapping_status'] == 'candidate' and item['mapping_note'] == '版本待核'
    assert item['formal_material_code'] == '11010002' and item['display_code'] is None
    assert item['mapping_confidence'] == '较可能'


def test_disabled_and_unmapped_and_unlinked_records_are_distinct(db):
    disabled = mc.lookup('RD-MODEL', sb=db)['items'][0]
    assert disabled['mapping_status'] == 'disabled' and disabled['disabled'] and disabled['display_code'] is None
    assert disabled['internal_zb_code'] == 'ZBR-000003'
    missing = mc.lookup('ZB-70', sb=db)['items'][0]
    assert missing['mapping_status'] == 'unmapped' and missing['formal_material_code'] is None
    assert missing['display_code'] is None
    unlinked = mc.lookup('13070001', sb=db)['items'][0]
    assert unlinked['mapping_status'] == 'unlinked' and unlinked['internal_zb_code'] is None
    assert unlinked['display_code'] == '13070001'


def test_inactive_internal_item_and_orphan_mapping_are_not_usable(db):
    db.rows['md_subitem'][0]['active'] = False
    inactive = mc.lookup('NF36063AAS', sb=db)['items'][0]
    assert inactive['mapping_status'] == 'disabled' and inactive['display_code'] is None
    db.rows['md_subitem'].pop(0)
    orphan = mc.lookup('ZB-199', sb=db)['items'][0]
    assert orphan['mapping_status'] == 'candidate' and not orphan['subitem_available']


@pytest.mark.parametrize('table', ['md_material', 'md_material_zb', 'md_subitem', 'subitem_profile', 'rd_subitem'])
def test_source_failure_is_not_a_successful_no_mapping_answer(db, table):
    db.failed = table
    with pytest.raises(mc.MaterialError) as error:
        mc.lookup('NF36063AAS', sb=db)
    assert error.value.status == 503


def test_counted_source_paging_and_result_paging_are_complete_and_separate(db):
    db.rows['md_material'] = [{'code': str(20000000 + i), 'name': '批量物料'} for i in range(1003)]
    db.rows['md_material_zb'] = []
    result = mc.lookup('批量物料', offset=998, limit=5, sb=db)
    assert result['complete'] and result['total'] == 1003 and len(result['items']) == 5
    assert result['next_offset'] is None
    assert result['source_counts']['md_material'] == 1003
    assert ('md_material', 1000, 1999) in db.reads
    db.bad_count = True
    with pytest.raises(mc.MaterialError):
        mc.lookup('批量物料', sb=db)


def test_duplicate_normalized_profile_identity_is_an_explicit_failure(db):
    db.rows['subitem_profile'].append({'zb_code': 'zb199', 'maker_part_no': 'OTHER-VERSION'})
    with pytest.raises(mc.MaterialError) as error:
        mc.lookup('NF36063AAS', sb=db)
    assert error.value.status == 503


def test_unknown_query_is_empty_only_after_all_sources_succeeded(db):
    result = mc.lookup('NOT-A-REAL-MODEL', sb=db)
    assert result['success'] and result['complete'] and result['total'] == 0
    assert set(result['sources_checked']) == set(db.rows)


def test_real_employee_service_headers_can_read_but_cannot_write(client, db):
    response = client.get('/api/erp/materials/lookup?q=NF36063AAS', headers=employee_headers())
    assert response.status_code == 200 and response.json['items'][0]['display_code'] == '11010001'
    snapshot = deepcopy(db.rows)
    assert client.post('/api/erp/materials', headers=employee_headers(), json={'values': {'code': '12345678', 'name': 'No'}}).status_code == 401
    assert client.post('/api/erp/materials/11010001/zb', headers=employee_headers(), json={'zb_code': 'ZB-000070'}).status_code == 401
    assert db.rows == snapshot


def test_configured_david_background_read_does_not_require_write_feature(client):
    headers = employee_headers(**{'X-Actor-Surface': 'system', 'X-Actor-Email': 'david@example.invalid', 'X-SOAI-ERP-Principal': 'david'})
    assert client.get('/api/erp/materials/lookup?q=11010001', headers=headers).status_code == 200
    headers.pop('X-SOAI-ERP-Principal')
    assert client.get('/api/erp/materials/lookup?q=11010001', headers=headers).status_code == 403


@pytest.mark.parametrize('headers,status', [({}, 401),
    ({'X-Actor-Email': 'junyu@example.invalid', 'X-Actor-Roles': 'admin'}, 401),
    (employee_headers(**{'X-COO-Key': 'wrong'}), 401),
    (employee_headers(**{'X-Actor-Email': 'unknown@example.invalid', 'X-Actor-Roles': 'admin'}), 403),
    (employee_headers(**{'X-Actor-Surface': 'system', 'X-Actor-Email': 'other@example.invalid', 'X-SOAI-ERP-Principal': 'david'}), 403)])
def test_anonymous_fake_role_and_wrong_service_identity_do_not_read(client, db, headers, status):
    response = client.get('/api/erp/materials/lookup?q=11010001', headers=headers)
    assert response.status_code == status and response.json['complete'] is False
    assert not db.reads


def test_verified_browser_jwt_still_works_without_trusting_display_headers(client, monkeypatch):
    auth = Mock()
    auth.get_user.side_effect = lambda token: SimpleNamespace(user=SimpleNamespace(email='reader@example.invalid') if token == 'real-user-jwt' else None)
    monkeypatch.setattr(md_write, '_sb', lambda: SimpleNamespace(auth=auth))
    response = client.get('/api/erp/materials/lookup?q=11010001', headers={'Authorization': 'Bearer real-user-jwt', 'X-Actor-Roles': 'admin'})
    assert response.status_code == 200
    assert client.get('/api/erp/materials/lookup?q=11010001', headers={'Authorization': 'Bearer fake-jwt'}).status_code == 401


def test_unreadable_source_response_and_validation_are_explicit(client, db):
    db.failed = 'subitem_profile'
    response = client.get('/api/erp/materials/lookup?q=NF36063AAS', headers=employee_headers())
    assert response.status_code == 503 and response.json['success'] is False and response.json['complete'] is False
    for query in ('', 'q=x&limit=0', 'q=x&offset=-1', 'q=x&limit=nope'):
        assert client.get('/api/erp/materials/lookup?' + query, headers=employee_headers()).status_code == 400


def test_dynamic_catalog_explains_the_actual_lookup_and_source_limit(client):
    response = client.get('/api/erp/_catalog', headers={'X-COO-Key': 'verified-service-key'})
    route = next(row for row in response.json['routes'] if row['path'] == '/api/erp/materials/lookup')
    for word in ('正式料号', '新料号', '厂牌', '厂家料号', '金蝶', 'q=', 'next_offset'):
        assert word in route['doc']
