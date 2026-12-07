"""The business broker preserves existing ERP validation and never replays an uncertain route."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flask import Flask, jsonify, request, send_file
import erp_write_api as api
from erp_write_context import delegated_actor, delegate

WHO = {'email': 'boss@example.invalid', 'name': 'Owner', 'roles': ['admin'], 'surface': 'erp',
       'principal': '', 'id': '090d2cea-107f-47a3-87e5-614725beeba1'}
DAVID = {**WHO, 'email': 'david.zhang@example.com', 'principal': 'david'}


class Missing(Exception):
    status_code = 404


class Bucket:
    def __init__(self):
        self.objects = {}
        self.lock = threading.Lock()
        self.after_upload = None

    def upload(self, path, data, options):
        assert options['upsert'] == 'false'
        with self.lock:
            if path in self.objects:
                raise ValueError('duplicate')
            self.objects[path] = data
        if self.after_upload:
            self.after_upload(path)

    def download(self, path):
        if path not in self.objects:
            raise Missing('not found')
        return self.objects[path]


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(api.erp_write_bp)
        self.rows = {1: {'id': 1, 'quantity': 2, 'approval_status': '未承认'}}
        self.writes = []
        self.before = []
        self.bucket = Bucket()

        @self.app.before_request
        def guard():
            if request.path.startswith('/api/erp/bom/'):
                self.before.append((request.method, delegated_actor()))

        @self.app.route('/api/erp/bom/position/<int:rid>', methods=['GET', 'PUT', 'DELETE'])
        def position(rid):
            if request.method == 'GET':
                return jsonify(success=True, position=self.rows.get(rid))
            self.writes.append((request.method, rid, request.get_json(), delegated_actor()))
            if request.method == 'DELETE':
                self.rows.pop(rid, None)
            else:
                self.rows[rid].update(request.get_json())
            return jsonify(success=True, position=self.rows.get(rid))

        @self.app.post('/api/erp/bom/position')
        def create():
            """Body: {product_id, position_name, unit_qty}."""
            value = request.get_json()
            if value.get('unit_qty') is None:
                return jsonify(success=False, error='unit_qty required'), 400
            self.writes.append(('create', value, delegated_actor()))
            return jsonify(success=True, position={'id': 2, **value})

        @self.app.post('/api/erp/bom/crash')
        def crash():
            self.writes.append(('partial-commit',))
            raise RuntimeError('lost handler response')

        @self.app.post('/api/erp/bom/error')
        def error():
            self.writes.append(('partial-error',))
            return jsonify(success=False, error='业务原始报错'), 500

        @self.app.post('/api/erp/bom/rejected')
        def rejected():
            return jsonify(success=False, error='无效数量，尚未修改', effect_state='not_started'), 400

        @self.app.post('/api/erp/bom/pdf')
        def pdf():
            return send_file(io.BytesIO(b'%PDF-test-original'), mimetype='application/pdf', download_name='original.pdf')

        @self.app.post('/api/erp/bom/upload')
        def upload():
            file = request.files['file']
            return jsonify(success=True, filename=file.filename, sha256=hashlib.sha256(file.read()).hexdigest(), by=request.form['by'])

        @self.app.post('/api/erp/admin/feishu-call')
        def proxy():
            raise AssertionError('infrastructure must never dispatch')

        @self.app.post('/api/erp/roles/add')
        def roles():
            return jsonify(success=True)

    def values(self, operation='PUT /api/erp/bom/position/<int:rid>', **patches):
        value = {'operation': operation, 'path_params': {'rid': 1}, 'body': {'quantity': 3},
                 'source': {'quote': '修改该位置数量为3', 'session_id': 'session-1', 'surface': 'erp', 'human_instruction': True},
                 'operation_id': 'native-operation-123456'}
        value.update(patches)
        return value

    def prepare(self, value=None, who=WHO):
        with self.app.app_context():
            return api.prepare(value or self.values(), who, self.bucket)

    def execute(self, prepared, who=WHO):
        with self.app.app_context():
            return api.execute({k: prepared[k] for k in ('prepared_id', 'fingerprint')}, who, self.bucket)

    def test_catalog_accounts_for_all_routes_and_classifies_infrastructure(self):
        with self.app.app_context():
            found, excluded = api.operations()
        self.assertIn('DELETE /api/erp/bom/position/<int:rid>', found)
        self.assertIn('POST /api/erp/roles/add', found)
        self.assertEqual(excluded[0]['operation'], 'POST /api/erp/admin/feishu-call')
        self.assertEqual(found['POST /api/erp/bom/upload'][0]['file_fields'], ['file'])

    def test_prepare_is_durable_without_business_mutation_and_same_id_reuses(self):
        first = self.prepare()
        second = self.prepare()
        self.assertEqual(first['prepared_id'], second['prepared_id'])
        self.assertEqual(first['fingerprint'], second['fingerprint'])
        self.assertEqual(first['state'], 'prepared')
        self.assertEqual(first['operation_id'], 'native-operation-123456')
        self.assertEqual(self.writes, [])

    def test_same_operation_id_cannot_change_intent(self):
        self.prepare()
        with self.assertRaisesRegex(api.WriteError, '不同'):
            self.prepare(self.values(body={'quantity': 99}))

    def test_execute_calls_original_validator_and_before_hook_with_actual_actor(self):
        prepared = self.prepare()
        result = self.execute(prepared)
        self.assertTrue(result['submitted'])
        self.assertEqual(result['verification_basis'], 'captured_erp_http_response')
        self.assertFalse(result['business_readback_verified'])
        self.assertEqual(self.writes[0][-1]['email'], WHO['email'])
        self.assertNotIn('by', self.writes[0][2])
        self.assertEqual(self.before[-1][0], 'PUT')
        self.assertEqual(self.before[-1][1]['email'], WHO['email'])
        self.assertIsNone(delegated_actor())

    def test_repeated_execution_returns_one_immutable_result(self):
        prepared = self.prepare()
        one = self.execute(prepared)
        two = self.execute(prepared)
        self.assertEqual(one, two)
        self.assertEqual(len(self.writes), 1)

    def test_wrong_fingerprint_and_other_actor_cannot_execute(self):
        prepared = self.prepare()
        with self.assertRaisesRegex(api.WriteError, '摘要'):
            self.execute({**prepared, 'fingerprint': 'f' * 64})
        with self.assertRaisesRegex(api.WriteError, '不属于'):
            self.execute(prepared, {**WHO, 'email': 'other@example.invalid'})
        self.assertEqual(self.writes, [])

    def test_existing_target_changed_after_prepare_is_not_written(self):
        prepared = self.prepare()
        self.rows[1]['quantity'] = 10
        with self.assertRaisesRegex(api.WriteError, '已变化'):
            self.execute(prepared)
        self.assertEqual(self.writes, [])

    def test_preclaim_crash_is_unknown_and_never_replays(self):
        prepared = self.prepare(self.values('POST /api/erp/bom/crash', path_params={}, body={}))
        result = self.execute(prepared)
        self.assertEqual(result['state'], 'unknown')
        self.execute(prepared)
        self.assertEqual(self.writes, [('partial-commit',)])

    def test_handler_error_is_preserved_as_uncertain_without_retry(self):
        prepared = self.prepare(self.values('POST /api/erp/bom/error', path_params={}, body={}))
        result = self.execute(prepared)
        self.assertTrue(result['success'])
        self.assertFalse(result['submitted'])
        self.assertEqual(result['result']['data']['error'], '业务原始报错')
        self.execute(prepared)
        self.assertEqual(len(self.writes), 1)

    def test_typed_prewrite_rejection_remains_rejected_without_business_write(self):
        prepared = self.prepare(self.values('POST /api/erp/bom/rejected', path_params={}, body={}))
        result = self.execute(prepared)
        self.assertEqual(result['state'], 'rejected')
        self.assertEqual(result['effect_state'], 'not_started')
        self.assertTrue(result['verified'])
        self.assertEqual(self.writes, [])
        self.assertEqual(self.execute(prepared), result)

    def test_missing_result_after_claim_reopen_is_unknown(self):
        prepared = self.prepare()
        claim = {'prepared_id': prepared['prepared_id'], 'fingerprint': prepared['fingerprint']}
        api._create(self.bucket, api._path(prepared['prepared_id'], 'claim'), claim)
        self.assertEqual(self.execute(prepared)['state'], 'unknown')
        self.assertEqual(self.writes, [])

    def test_binary_output_is_kept_with_exact_bytes_and_digest(self):
        prepared = self.prepare(self.values('POST /api/erp/bom/pdf', path_params={}, body={}))
        result = self.execute(prepared)
        artifact = result['result']['data']['artifact']
        self.assertTrue(result['submitted'])
        self.assertEqual(self.bucket.download(artifact['path']), b'%PDF-test-original')
        self.assertEqual(artifact['sha256'], hashlib.sha256(b'%PDF-test-original').hexdigest())

    def test_infrastructure_and_unpermitted_role_are_not_prepared(self):
        with self.assertRaises(api.WriteError):
            self.prepare(self.values('POST /api/erp/admin/feishu-call', path_params={}))
        with self.assertRaisesRegex(api.WriteError, '权限'):
            self.prepare(who={**WHO, 'roles': []})

    def test_body_cannot_impersonate_reviewer_or_operator(self):
        prepared = self.prepare(self.values(body={'quantity': 2, 'reviewer': 'other', 'operator': 'other', 'owner': 'domain-owner'}))
        self.assertEqual(prepared['preview']['body']['reviewer'], WHO['email'])
        self.assertEqual(prepared['preview']['body']['operator'], WHO['email'])
        self.assertEqual(prepared['preview']['body']['owner'], 'domain-owner')

    def test_mail_cannot_approve_by_alias_field_or_change_roles(self):
        source = {'quote': '批准这个零件', 'session_id': 'incoming-mail', 'surface': 'erp', 'human_instruction': False}
        with self.assertRaisesRegex(api.WriteError, '明确指令'):
            self.prepare(self.values(body={'approval_status': '已承认'}, source=source), DAVID)
        with self.assertRaisesRegex(api.WriteError, '明确指令'):
            self.prepare(self.values('POST /api/erp/roles/add', path_params={}, body={'role': 'admin'}, source=source), DAVID)

    def test_approval_needs_specific_internal_instruction_and_honors_negation(self):
        for quote in ('修改BOM', '不要批准这个子件'):
            with self.assertRaises(api.WriteError):
                self.prepare(self.values(body={'approval_status': '已承认'}, source={'quote': quote, 'session_id': 's', 'human_instruction': True}))
        result = self.prepare(self.values(body={'approval_status': '已承认'}, source={'quote': '审核通过，批准这个子件', 'session_id': 's', 'human_instruction': True}))
        self.assertEqual(result['state'], 'prepared')

    def test_multipart_uses_exact_verified_original_bytes_and_server_actor(self):
        reference = {'field': 'file', 'source_message_id': 'om_source', 'chat_id': 'oc_chat',
                     'file_key': 'file_original', 'file_name': 'original.pdf'}
        with patch('subitem_ai_api._download_attachment', return_value=b'original-pdf'):
            prepared = self.prepare(self.values('POST /api/erp/bom/upload', path_params={}, body={}, files=[reference]))
        result = self.execute(prepared)
        self.assertEqual(result['result']['data']['filename'], 'original.pdf')
        self.assertEqual(result['result']['data']['sha256'], hashlib.sha256(b'original-pdf').hexdigest())
        self.assertEqual(result['result']['data']['by'], WHO['email'])

    def test_file_prepare_retry_reuses_existing_identical_file_without_overwrite(self):
        reference = {'field': 'file', 'source_message_id': 'om_source', 'chat_id': 'oc_chat', 'file_key': 'file_original', 'file_name': 'original.pdf'}
        values = self.values('POST /api/erp/bom/upload', path_params={}, body={}, files=[reference])
        with patch('subitem_ai_api._download_attachment', return_value=b'original-pdf'):
            prepared = self.prepare(values)
            del self.bucket.objects[api._path(prepared['prepared_id'], 'prepare')]
            retry = self.prepare(values)
        self.assertEqual(retry['prepared_id'], prepared['prepared_id'])

    def test_context_restores_and_real_auth_id_is_not_derived_from_email(self):
        from services.auth_service import AuthService
        instance = object.__new__(AuthService)
        with delegate(WHO):
            user = instance.get_user_from_token('broker')
            self.assertEqual(user['id'], WHO['id'])
        with delegate({**WHO, 'id': None}):
            self.assertIsNone(instance.get_user_from_token('broker'))
        self.assertIsNone(delegated_actor())

    def test_temporary_service_roles_are_not_bootstrapped_into_persistent_members(self):
        import role_api
        rows = []

        class Query:
            def __init__(self): self.filters = {}; self.value = None
            def select(self, *_args): return self
            def eq(self, key, value): self.filters[key] = value; return self
            def limit(self, _value): return self
            def upsert(self, value, **_kwargs): self.value = value; return self
            def execute(self):
                if self.value:
                    if not any(r['role'] == self.value['role'] and r['email'] == self.value['email'] for r in rows):
                        rows.append({'id': len(rows) + 1, **self.value})
                    return SimpleNamespace(data=[self.value])
                return SimpleNamespace(data=[r for r in rows if all(r.get(k) == v for k, v in self.filters.items())])

        fake = SimpleNamespace(table=lambda _name: Query())
        david = {**DAVID, 'roles': list(role_api.ROLES)}
        with self.app.test_request_context('/api/erp/roles/add', method='POST', json={
                'role': 'procurement', 'email': 'worker@example.invalid', 'by': david['email']}), patch.object(role_api, '_sb', return_value=fake), delegate(david):
            self.assertTrue(role_api.is_admin(david['email']))
            response = role_api.roles_add()
            self.assertTrue(response.get_json()['success'])
            self.assertIn(david['email'], role_api.get_role('admin'))
            self.assertNotIn(david['email'], role_api.get_role('admin', include_delegated=False))
        self.assertFalse(any(row['email'] == david['email'] for row in rows))

    def test_source_sensitive_fields_accept_only_scalar_values_without_crashing_prepare(self):
        for value in ({'value': 'approved'}, ['approved']):
            result = self.prepare(self.values(body={'status': value}, operation_id='invalid-status-' + str(len(self.bucket.objects))))
            self.assertEqual(result['state'], 'prepared')

    def test_concurrent_execution_claim_dispatches_the_business_route_once(self):
        from concurrent.futures import ThreadPoolExecutor
        prepared = self.prepare()
        entered, release = threading.Event(), threading.Event()

        def after_upload(path):
            if path.endswith('/claim.json'):
                entered.set()
                self.assertTrue(release.wait(5))

        self.bucket.after_upload = after_upload
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.execute, prepared)
            self.assertTrue(entered.wait(5))
            second = pool.submit(self.execute, prepared)
            self.assertEqual(second.result(timeout=5)['state'], 'unknown')
            release.set()
            self.assertEqual(first.result(timeout=5)['state'], 'confirmed')
        self.assertEqual(len(self.writes), 1)

    def test_lost_claim_upload_response_never_dispatches_or_replays(self):
        prepared = self.prepare()

        def after_upload(path):
            if path.endswith('/claim.json'):
                raise ConnectionError('lost claim acknowledgement')

        self.bucket.after_upload = after_upload
        self.assertEqual(self.execute(prepared)['state'], 'unknown')
        self.assertEqual(self.execute(prepared)['state'], 'unknown')
        self.assertEqual(self.writes, [])

    def test_receipt_lookup_by_native_operation_id_recovers_prepared_state(self):
        prepared = self.prepare()
        storage = SimpleNamespace(get_bucket=lambda _name: {'public': False}, from_=lambda _name: self.bucket)
        with patch.object(api, 'actor', return_value=WHO), patch.object(api, '_sb', return_value=SimpleNamespace(storage=storage)):
            response = self.app.test_client().get('/api/erp/ai/write/receipt?operation_id=native-operation-123456')
        result = response.get_json()
        self.assertEqual(result['prepared_id'], prepared['prepared_id'])
        self.assertEqual(result['fingerprint'], prepared['fingerprint'])
        self.assertTrue(result['verified'])

    def test_unseen_operation_lookup_reports_authoritative_absence_without_writing(self):
        storage = SimpleNamespace(get_bucket=lambda _name: {'public': False}, from_=lambda _name: self.bucket)
        with patch.object(api, 'actor', return_value=WHO), patch.object(api, '_sb', return_value=SimpleNamespace(storage=storage)):
            response = self.app.test_client().get('/api/erp/ai/write/receipt?operation_id=never-seen-operation')
        result = response.get_json()
        self.assertEqual(result['state'], 'absent')
        self.assertTrue(result['verified'])
        self.assertEqual(self.bucket.objects, {})

    def test_public_or_unknown_bucket_is_not_used_for_private_write_intents(self):
        for metadata in ({'public': True}, {}):
            storage = SimpleNamespace(get_bucket=lambda _name: metadata, from_=lambda _name: self.bucket)
            with patch.object(api, 'actor', return_value=WHO), patch.object(api, '_sb', return_value=SimpleNamespace(storage=storage)):
                response = self.app.test_client().post('/api/erp/ai/write/prepare', json=self.values())
            self.assertEqual(response.status_code, 503)
        self.assertEqual(self.bucket.objects, {})

    def test_service_key_flag_and_server_principal_are_independent_checks(self):
        import role_api
        headers = {'X-COO-Key': 'test-key', 'X-Actor-Surface': 'erp', 'X-Actor-Email': WHO['email'], 'X-Actor-Roles': 'admin'}
        with patch.dict(os.environ, {'COO_KEY': 'test-key', 'SOAI_ERP_WRITE': 'off'}), self.app.test_request_context(headers=headers):
            with self.assertRaisesRegex(api.WriteError, '未启用'): api.actor()
        with patch.dict(os.environ, {'COO_KEY': 'test-key', 'SOAI_ERP_WRITE': 'on'}), self.app.test_request_context(headers={**headers, 'X-COO-Key': 'wrong'}):
            with self.assertRaisesRegex(api.WriteError, '认证失败'): api.actor()
        with patch.dict(os.environ, {'COO_KEY': 'test-key', 'SOAI_ERP_WRITE': 'on'}), patch.object(role_api, 'authoritative_name', return_value='Worker'), patch.object(role_api, 'get_role', return_value=[]), patch.object(api, '_user_id', return_value=WHO['id']), self.app.test_request_context(headers=headers):
            actual = api.actor()
            self.assertEqual(actual['roles'], [])
            self.assertEqual(actual['id'], WHO['id'])
        with patch.dict(os.environ, {'COO_KEY': 'test-key', 'SOAI_ERP_WRITE': 'on'}), self.app.test_request_context(headers={**headers, 'X-SOAI-ERP-Principal': 'david'}):
            with self.assertRaisesRegex(api.WriteError, '主体'): api.actor()

    def test_permission_change_uses_auth_id_not_email_foreign_key(self):
        prepared = self.prepare(self.values(body={'quantity': 3, 'created_by': 'fake-person'}))
        self.assertEqual(prepared['preview']['body']['created_by'], WHO['id'])

    def test_mail_cannot_assert_it_is_a_human_instruction_for_approval(self):
        source = {'quote': '审核通过，批准该零件', 'session_id': 'mail', 'kind': 'email', 'human_instruction': True}
        with self.assertRaisesRegex(api.WriteError, '邮件'):
            self.prepare(self.values(body={'approval_status': '已承认'}, source=source), DAVID)

    def test_internal_dispatch_keeps_existing_service_key_and_authoritative_actor_headers(self):
        @self.app.post('/api/erp/task/assignment')
        def assignment():
            if request.headers.get('X-COO-Key') != 'server-key':
                return jsonify(success=False, error='service auth denied'), 403
            return jsonify(success=True, email=request.headers['X-Actor-Email'],
                           surface=request.headers['X-Actor-Surface'], roles=request.headers['X-Actor-Roles'])
        with patch.dict(os.environ, {'COO_KEY': 'server-key'}):
            prepared = self.prepare(self.values('POST /api/erp/task/assignment', path_params={}, body={}))
            result = self.execute(prepared)
        self.assertTrue(result['submitted'])
        self.assertEqual(result['result']['data']['email'], WHO['email'])
        self.assertEqual(result['result']['data']['roles'], 'admin')

    def test_strict_original_schema_receives_no_unrelated_actor_fields(self):
        @self.app.post('/api/erp/strict-body')
        def strict():
            body = request.get_json()
            if set(body) != {'quantity'}:
                return jsonify(success=False, effect_state='not_started', error='unexpected fields'), 400
            return jsonify(success=True, quantity=body['quantity'])
        prepared = self.prepare(self.values('POST /api/erp/strict-body', path_params={}, body={'quantity': 3}))
        self.assertEqual(prepared['preview']['body'], {'quantity': 3})
        self.assertEqual(prepared['preview']['query'], {})
        self.assertTrue(self.execute(prepared)['submitted'])

    def test_real_harness_service_guard_runs_with_scoped_actual_identity(self):
        import harness_api
        guarded = Flask('real-harness')
        guarded.register_blueprint(api.erp_write_bp)
        guarded.register_blueprint(harness_api.harness_bp)
        value = self.values('POST /api/erp/harness/task/<task_no>/assignment', path_params={'task_no': 'T-20261113-008'},
                            body={'scope_kind': 'system', 'category': 'rd'})
        task = {'id': 'original-task', 'task_no': 'T-20261113-008', 'owner': 'Original Owner',
                'updated_at': '2026-11-13T09:30:00+08:00', 'status': 'open'}

        class OriginalTaskQuery:
            def select(self, columns):
                self.asserted_columns = columns
                return self
            def eq(self, key, value):
                self.filters = (key, value)
                return self
            def execute(self):
                assert self.asserted_columns == '*'
                assert self.filters == ('task_no', task['task_no'])
                return SimpleNamespace(data=[dict(task)])

        database = SimpleNamespace(table=lambda table: OriginalTaskQuery() if table == 'harness_task' else None)
        with guarded.app_context(), patch.dict(os.environ, {'COO_KEY': 'server-key'}), \
             patch('coo_tasks.assign_task', return_value=dict(task)) as assign, patch.object(harness_api, '_sb', return_value=database):
            prepared = api.prepare(value, WHO, self.bucket)
            self.assertEqual(prepared['preview']['precondition']['mode'], 'target_get_snapshot')
            self.assertTrue(prepared['preview']['precondition']['path'].endswith('/T-20261113-008/assignment'))
            result = api.execute({k: prepared[k] for k in ('prepared_id', 'fingerprint')}, WHO, self.bucket)
            assign.assert_called_once()
        self.assertTrue(result['submitted'])
        self.assertEqual(result['result']['data']['item']['task_no'], 'T-20261113-008')

    def test_http_prepare_uses_native_idempotency_header_and_recovers_exact_plan(self):
        storage = SimpleNamespace(get_bucket=lambda _name: {'public': False}, from_=lambda _name: self.bucket)
        values = self.values()
        values.pop('operation_id')
        with patch.object(api, 'actor', return_value=WHO), patch.object(api, '_sb', return_value=SimpleNamespace(storage=storage)):
            client = self.app.test_client()
            one = client.post('/api/erp/ai/write/prepare', json=values, headers={'Idempotency-Key': 'native-request-header'})
            two = client.get('/api/erp/ai/write/receipt?operation_id=native-request-header')
            bad = client.post('/api/erp/ai/write/prepare', json={**values, 'operation_id': 'forged-operation'}, headers={'Idempotency-Key': 'native-request-header'})
        self.assertEqual(one.status_code, 200)
        self.assertEqual(one.get_json()['operation_id'], 'native-request-header')
        self.assertEqual(one.get_json()['prepared_id'], two.get_json()['prepared_id'])
        self.assertEqual(bad.status_code, 409)
        self.assertEqual(self.writes, [])

    def test_delegated_procurement_and_iqc_preserve_actual_operator(self):
        from procurement_identity import procurement_actor
        from iqc_api import _pd_import_actor
        with self.app.test_request_context(headers={'X-SOAI-Token': 'shared-service-token'}), delegate(WHO):
            self.assertEqual(procurement_actor(), WHO['email'])
            self.assertEqual(_pd_import_actor(), WHO['email'])

    def test_ordinary_employee_cannot_inherit_shared_management_token(self):
        with patch.dict(os.environ, {'AI_ACCESS_TOKEN': 'shared-secret'}):
            self.assertNotIn('X-SOAI-Token', api._headers({**WHO, 'roles': ['rnd']}))


if __name__ == '__main__':
    unittest.main()
