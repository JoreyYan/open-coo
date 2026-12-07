"""Exercise the real Flask routes with isolated source rows; SQL transactions are rehearsed separately."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flask import Flask
import full_inspection_api as api
import iqc_api
from full_inspection import digest
from full_inspection_report import build_template

ID = '10000000-0000-4000-8000-000000000001'
ACTOR = 'operator@example.invalid'


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.orders = db, table, [], []
        self.maximum, self.offset = None, 0
    def select(self, _): return self
    def eq(self, key, value): self.filters.append(lambda r: r.get(key) == value); return self
    def in_(self, key, values): self.filters.append(lambda r: r.get(key) in values); return self
    def is_(self, key, _): self.filters.append(lambda r: r.get(key) is None); return self
    def order(self, key, desc=False): self.orders.append((key, desc)); return self
    def limit(self, value): self.maximum = value; return self
    def range(self, start, end): self.offset, self.maximum = start, end - start + 1; return self
    def execute(self):
        rows = [deepcopy(r) for r in self.db.tables.get(self.table, []) if all(f(r) for f in self.filters)]
        for key, reverse in reversed(self.orders): rows.sort(key=lambda r: str(r.get(key) or ''), reverse=reverse)
        return SimpleNamespace(data=rows[self.offset:self.offset + self.maximum if self.maximum is not None else None])


class Database:
    def __init__(self):
        self.tables = {}; self.files = {}
        self.storage = SimpleNamespace(from_=lambda _: self)
    def upload(self, path, raw, _):
        if path in self.files: raise ValueError('immutable file exists')
        self.files[path] = raw
    def download(self, path): return self.files[path]
    def table(self, name): return Query(self, name)


def row():
    return {'id': ID, 'inspection_kind': 'full', 'status': '全检中', 'qty': 2, 'full_revision': 1,
            'material_code': 'P-22', 'serial_numbers': [], 'checks': [
                {'item': '电感', 'pin': 'PIN2—PIN3', 'category': '电气', 'judge': '计量', 'lower': 60, 'upper': 70},
                {'item': 'PD局部放电', 'category': '电气', 'judge': '计数'},
                {'item': '耐压', 'judge': '计数'}]}


class Routes(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__); self.app.register_blueprint(api.full_inspection_bp); self.app.register_blueprint(iqc_api.iqc_bp)
        self.client = self.app.test_client(); self.db = Database(); self.inspection = row()
        self.db.tables.update(iqc_inspection=[self.inspection], full_inspection_operation=[],
                              product_project=[{'part_no': 'P-22', 'product_name': '22kW'}])
        self.auth = patch.object(iqc_api, '_pd_import_actor', return_value=ACTOR).start()
        patch.object(api, '_sb', return_value=self.db).start()
        patch.object(iqc_api, '_sb', return_value=self.db).start()
        patch.object(api, '_current').start()
        self.calls = []
        self.apply = patch.object(api, '_apply', side_effect=self.saved).start()
        self.addCleanup(patch.stopall)

    def saved(self, inspection, data, action, values):
        self.calls.append((deepcopy(data), action, deepcopy(values)))
        return {'success': True, 'inspection': {**inspection, **values}}

    def post(self, action, **data):
        return self.client.post(f'/api/erp/full-inspections/{ID}/{action}', json={
            'operation_id': str(uuid4()), 'revision': 1, **data})

    def test_unauthenticated_requests_stop_before_database_access(self):
        self.auth.return_value = None
        with patch.object(api, '_sb', side_effect=AssertionError('unauthorized read')):
            self.assertEqual(self.client.get('/api/erp/full-inspections').status_code, 401)
            self.assertEqual(self.post('cells', cells=[]).status_code, 401)

    def test_claim_checks_quantity_and_original_standard_before_any_write(self):
        self.assertEqual(self.post('claim', quantity=1).status_code, 400)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.post('claim', quantity=2).status_code, 200)
        self.assertEqual(self.calls[-1][1:], ('claim', {'quantity': 2}))

    def test_preflight_does_not_require_a_login_or_read_business_data(self):
        self.auth.return_value = None
        with patch.object(api, '_sb', side_effect=AssertionError('preflight read')):
            response = self.client.options(f'/api/erp/full-inspections/{ID}/cells')
        self.assertEqual(response.status_code, 200)
        self.auth.assert_not_called()

    def test_no_missing_measurements_are_released(self):
        response = self.post('complete')
        self.assertEqual(response.status_code, 400)
        self.assertIn('未登记', response.json['error'])
        self.apply.assert_not_called()

    def test_body_cannot_impersonate_the_operator_or_write_fake_source_references(self):
        response = self.post('cells', actor='forged', cells=[{'serial': 'A', 'item_index': 0, 'value': '65',
                            'evidence': {'kind': 'electrical', 'record_id': 'invented'}}])
        self.assertEqual(response.status_code, 200)
        source = self.calls[-1][2]['checks'][0]['sample_sources'][0]
        self.assertEqual(source['actor'], ACTOR)
        self.assertEqual(source['kind'], 'manual')
        self.assertNotIn('record_id', source)

    def test_electrical_import_rejects_earlier_pass_and_preserves_latest_failure(self):
        earlier = {'id': 'old', 'record_number': 'A', 'timestamp': '2026-11-10T01:00:00+00:00',
                   'product_code': 'P-22', 'company': '工厂', 'line': '产线', 'station': '电性', 'overall': 'PASS', 'items': {'L_2-3(uH)': 65}}
        latest = {**earlier, 'id': 'new', 'timestamp': '2026-11-11T01:00:00+00:00', 'overall': 'FAIL'}
        self.db.tables['test_records'] = [earlier, latest]
        self.assertEqual(self.post('import-electrical', record_ids=['old'], confirm_batch=True).status_code, 409)
        self.assertEqual(self.calls, [])
        response = self.post('import-electrical', record_ids=['new'], confirm_batch=True)
        self.assertEqual(response.status_code, 200)
        patch_value = self.calls[-1][2]
        self.assertEqual(patch_value['serial_numbers'], ['A'])
        self.assertEqual(patch_value['checks'][0]['sample_sources'][0]['instrument_result'], 'FAIL')

    def test_electrical_wrong_product_and_invalid_selection_are_rejected(self):
        self.db.tables['test_records'] = [{'id': 'one', 'record_number': 'A', 'product_code': 'OTHER', 'overall': 'PASS'}]
        self.assertEqual(self.post('import-electrical', record_ids=['one'], confirm_batch=True).status_code, 409)
        self.assertEqual(self.post('import-electrical', record_ids=[{}], confirm_batch=True).status_code, 400)
        self.apply.assert_not_called()

    def test_electrical_process_variant_keeps_the_registered_product_family_without_matching_siblings(self):
        record = {'id': 'one', 'record_number': 'A', 'product_code': 'P-22-磁芯检', 'overall': 'PASS',
                  'timestamp': '2026-11-11T01:00:00+00:00', 'items': {'L_2-3(uH)': 65}}
        self.db.tables['test_records'] = [record]
        self.assertEqual(self.post('import-electrical', record_ids=['one'], confirm_batch=True).status_code, 200)
        record['product_code'] = 'P-220'
        self.assertEqual(self.post('import-electrical', record_ids=['one'], confirm_batch=True).status_code, 409)

    def test_pd_import_requires_explicit_conditions_and_latest_complete_run(self):
        old_id, new_id = 'a' * 32, 'b' * 32
        older = {'run_id': old_id, 'serial': 'A', 'product_code': 'P-22', 'demo': False,
            'started_at': '2026-11-10T01:00:00+00:00', 'status': 'complete', 'judgment': 'PASS',
            'recipe': {'method': 1, 'stages': [{'voltage_v': 1000}]}, 'digest': 'c' * 64}
        latest = {**older, 'run_id': new_id, 'started_at': '2026-11-11T01:00:00+00:00', 'judgment': 'FAIL'}
        self.db.tables['pdtest_runs'] = [older, latest]
        self.assertEqual(self.post('import-pd', run_ids=[new_id], confirm_batch=True).status_code, 400)
        self.assertEqual(self.post('import-pd', run_ids=[old_id], confirm_batch=True, confirm_test_conditions=True).status_code, 409)
        self.assertEqual(self.post('import-pd', run_ids=[new_id], confirm_batch=True, confirm_test_conditions=True).status_code, 200)
        source = self.calls[-1][2]['checks'][1]['sample_sources'][0]
        self.assertEqual(source['record_id'], new_id)
        self.assertEqual(source['conditions_confirmed_by'], ACTOR)

    def test_csv_offline_import_joins_by_serial_and_rejects_positional_or_duplicate_rows(self):
        for content in ['行号,3.耐压 []\n1,PASS', 'SN,3.耐压 []\nA,PASS\nA,FAIL']:
            response = self.client.post(f'/api/erp/full-inspections/{ID}/import-file', data={
                'file': (BytesIO(content.encode()), 'offline.csv'), 'revision': '1', 'operation_id': str(uuid4())})
            self.assertEqual(response.status_code, 400)
        content = 'SN,3.耐压 []\nB,PASS\nA,FAIL'
        response = self.client.post(f'/api/erp/full-inspections/{ID}/import-file', data={
            'file': (BytesIO(content.encode()), 'offline.csv'), 'revision': '1', 'operation_id': str(uuid4())})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.calls[-1][2]['serial_numbers'], ['B', 'A'])
        self.assertEqual(self.calls[-1][2]['checks'][2]['samples'], ['PASS', 'FAIL'])

    def test_saved_operation_returns_original_receipt_even_after_the_work_was_completed(self):
        op = str(uuid4()); body = {'operation_id': op, 'revision': 1}
        self.db.tables['full_inspection_operation'] = [{'operation_id': op,
            'request': {'actor': ACTOR, 'request': {'path': f'/api/erp/full-inspections/{ID}/complete', 'body': deepcopy(body)}},
            'result': {'success': True, 'inspection': {'id': ID, 'status': '已完成'}}}]
        response = self.client.post(f'/api/erp/full-inspections/{ID}/complete', json=body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['inspection']['status'], '已完成')
        self.apply.assert_not_called()
        body['revision'] = 2
        self.assertEqual(self.client.post(f'/api/erp/full-inspections/{ID}/complete', json=body).status_code, 409)

    def test_iqc_completion_endpoint_cannot_bypass_full_inspection_requirements(self):
        response = self.client.post(f'/api/erp/iqc/{ID}/complete', json={'result': '完全合格'})
        self.assertEqual(response.status_code, 409)
        self.assertIn('全检', response.json['error'])

    def test_poll_metadata_does_not_change_the_measurement_fingerprint(self):
        record = {'id': 'one', 'items': {'L_2-3(uH)': 65}, 'timestamp': '2026-11-11T01:00:00+00:00'}
        self.assertEqual(api._electrical_digest(record), api._electrical_digest({**record, 'ingested_at': 'later'}))
        self.assertNotEqual(api._electrical_digest(record), api._electrical_digest({**record, 'items': {'L_2-3(uH)': 75}}))


if __name__ == '__main__': unittest.main()
