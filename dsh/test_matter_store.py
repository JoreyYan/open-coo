"""Matter input failures stop before RPC; writes use one server operation and no Feishu."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
import matter_schema as schema
import matter_store as repository

TASK = 'T-20261113-001'
OP = '11111111-1111-4111-8111-111111111111'
PARTY = '22222222-2222-4222-8222-222222222222'
EVENT = '33333333-3333-4333-8333-333333333333'
FP = 'a' * 64
ACTOR = {'principal_id': 'service:david', 'name': 'David'}
PLAN = {'schema_version': 1, 'goal': '发布原约定标准', 'scope': '核实磁芯标准',
        'objects': [{'id': 'standard', 'kind': 'erp', 'label': '北磁工位标准',
                     'locator': {'endpoint': '/api/erp/line/parameters', 'station': 'dongci'}}],
        'criteria': [{'id': 'published', 'description': '原标准已发布', 'scope_quote': '核实磁芯标准',
                      'object_id': 'standard', 'checks': [{'path': '/status', 'operator': 'eq', 'expected': 'published'}]}],
        'roles': [{'party_id': PARTY, 'role': 'owner'}], 'dependencies': [], 'commitments': []}
NORMAL = {'schema_version': 1, 'kind': 'progress', 'occurred_at': None,
          'source': {'channel': 'feishu', 'source_id': 'om_original'}, 'payload': {'text': '正在核对'}}
OBSERVATION = {'schema_version': 1, 'kind': 'trusted_observation', 'occurred_at': '2026-11-13T09:00:00+08:00',
               'source': {'channel': 'erp', 'source_id': 'read-one'},
               'payload': {'object_id': 'standard', 'task_fingerprint': FP, 'observation': {'status': 'published'}}}
VERIFICATION = {'schema_version': 1, 'task_epoch': 0, 'evidence_fingerprint': FP, 'summary': '标准已发布，依据工位版本v10',
                'results': [{'criterion_id': 'published', 'result': 'met', 'source_event_ids': [EVENT], 'note': '实时读取'}]}


class MatterSchemaTests(unittest.TestCase):
    def test_plan_roundtrip_preserves_original_scope_and_concrete_checks(self):
        self.assertEqual(schema.plan(PLAN), PLAN)
        self.assertIsNot(schema.plan(PLAN), PLAN)

    def test_empty_unknown_duplicate_and_dangling_plans_reject(self):
        variations = []
        for key, value in [('schema_version', 2), ('criteria', []), ('scope', ''), ('unexpected', True),
                           ('dependencies', [{}]), ('roles', PLAN['roles'] * 2)]:
            row = copy.deepcopy(PLAN); row[key] = value; variations.append(row)
        row = copy.deepcopy(PLAN); row['criteria'][0]['checks'] = []; variations.append(row)
        row = copy.deepcopy(PLAN); row['criteria'][0]['object_id'] = 'unknown'; variations.append(row)
        row = copy.deepcopy(PLAN); row['objects'] *= 2; variations.append(row)
        row = copy.deepcopy(PLAN); row['criteria'][0]['checks'][0]['operator'] = 'eval'; variations.append(row)
        row = copy.deepcopy(PLAN); row['criteria'][0]['checks'][0]['path'] = 'status'; variations.append(row)
        row = copy.deepcopy(PLAN); row['criteria'][0]['checks'][0]['expected'] = float('nan'); variations.append(row)
        for row in variations:
            with self.subTest(row=row), self.assertRaises(schema.MatterError):
                schema.plan(row)

    def test_channel_identity_does_not_merge_by_display_name(self):
        party = {'kind': 'employee', 'external_key': 'directory:stable-one', 'display_name': '同名员工',
                 'source': {'system': 'directory', 'record_id': 'stable-one', 'verified_at': '2026-11-13T01:00:00Z'}}
        identities = [{'channel': 'wecom', 'namespace': 'corp-one', 'external_id': 'encrypted-one',
                       'verified_at': '2026-11-13T01:00:00Z', 'source': {'system': 'directory', 'record_id': 'stable-one'}}]
        self.assertEqual(schema.party(party, identities), (party, identities))
        with self.assertRaises(schema.MatterError):
            schema.party({**party, 'source': {**party['source'], 'system': 'mail_from'}}, identities)
        with self.assertRaises(schema.MatterError):
            schema.party(party, identities * 2)

    def test_ordinary_events_cannot_attest_verification_or_trusted_observations(self):
        self.assertEqual(schema.event(NORMAL), NORMAL)
        self.assertEqual(schema.event(OBSERVATION, trusted=True), OBSERVATION)
        for kind in ('verification', 'trusted_observation', 'plan_saved'):
            with self.subTest(kind=kind), self.assertRaises(schema.MatterError):
                schema.event({**NORMAL, 'kind': kind})
        with self.assertRaises(schema.MatterError):
            schema.event({**NORMAL, 'occurred_at': '2026-11-13T09:00:00'})
        failure = copy.deepcopy(OBSERVATION); failure['payload']['observation'] = {'error': 'ERP unavailable'}
        self.assertEqual(schema.event(failure, trusted=True), failure)

    def test_verification_requires_evidence_and_unique_complete_result_ids(self):
        self.assertEqual(schema.verification(VERIFICATION), VERIFICATION)
        for change in ({'source_event_ids': []}, {'source_event_ids': [{}]}, {'source_event_ids': [EVENT, EVENT]},
                       {'result': 'passed'}, {'result': True}):
            row = copy.deepcopy(VERIFICATION); row['results'][0].update(change)
            with self.subTest(change=change), self.assertRaises(schema.MatterError):
                schema.verification(row)
        unknown = copy.deepcopy(VERIFICATION); unknown['results'][0].update(result='unknown', source_event_ids=[])
        self.assertEqual(schema.verification(unknown), unknown)


class MatterRepositoryTests(unittest.TestCase):
    def test_import_history_pages_all_events_without_writes_and_rejects_unconfigured_storage(self):
        with patch.object(repository.store, 'select', side_effect=[[{'id': str(i)} for i in range(200)], []]) as read:
            self.assertEqual(len(repository.imported_events([TASK])), 200)
        self.assertEqual([call.args[1]['offset'] for call in read.call_args_list], ['0', '200'])
        self.request.assert_not_called()
        self.ready.return_value = False
        with self.assertRaisesRegex(schema.MatterError, 'not configured'):
            repository.imported_events([TASK])

    def setUp(self):
        self.response = Mock(status_code=200)
        self.response.json.return_value = {'success': True, 'receipt': 'saved'}
        self.request = patch.object(repository.requests, 'post', return_value=self.response).start()
        self.ready = patch.object(repository.store, 'ok', return_value=True).start()
        self.url = patch.object(repository.store, 'URL', 'https://database.invalid').start()
        self.headers = patch.object(repository.store, '_h', return_value={'Authorization': 'test-only'}).start()
        self.addCleanup(patch.stopall)

    def payload(self):
        return json.loads(self.request.call_args.kwargs['data'])

    def test_save_plan_is_one_atomic_rpc_preserving_task_identity(self):
        result = repository.save_plan(TASK, PLAN, 0, FP, ACTOR, OP)
        self.assertTrue(result['success'])
        self.request.assert_called_once()
        self.assertTrue(self.request.call_args.args[0].endswith('/rpc/coo_matter_save_plan'))
        self.assertEqual(self.payload()['p_task_no'], TASK)
        self.assertEqual(self.payload()['p_plan'], PLAN)
        self.assertEqual(self.payload()['p_expected_task_fingerprint'], FP)
        self.assertNotIn('status', self.payload())

    def test_invalid_plan_and_model_supplied_observation_never_call_network(self):
        with self.assertRaises(schema.MatterError):
            repository.save_plan(TASK, {**PLAN, 'criteria': []}, 0, FP, ACTOR, OP)
        with self.assertRaises(schema.MatterError):
            repository.append_event(TASK, OBSERVATION, ACTOR, OP)
        self.request.assert_not_called()

    def test_verification_is_one_rpc_with_explicit_close_and_cas(self):
        repository.record_verification(TASK, VERIFICATION, 1, FP, ACTOR, OP, close=True)
        self.assertTrue(self.payload()['p_close'])
        self.assertEqual(self.payload()['p_verification'], VERIFICATION)
        self.assertEqual(self.payload()['p_expected_revision'], 1)
        self.assertEqual(self.payload()['p_operation_id'], OP)

    def test_batch_summary_is_one_request_and_pagination_is_explicit(self):
        repository.summaries([TASK, 'T-20261113-002'])
        self.request.assert_called_once()
        self.assertEqual(self.payload()['p_task_nos'], [TASK, 'T-20261113-002'])
        repository.get_context(TASK, event_offset=50, event_limit=20)
        self.assertEqual(self.payload()['p_event_offset'], 50)
        self.assertEqual(self.payload()['p_event_limit'], 20)

    def test_unknown_result_or_unavailable_schema_is_not_success_or_fallback(self):
        self.response.status_code = 404
        self.response.json.return_value = {'code': 'PGRST202', 'message': 'sensitive inputs must not escape'}
        with self.assertRaisesRegex(schema.MatterError, 'PGRST202') as raised:
            repository.get_context(TASK)
        self.assertNotIn('sensitive', str(raised.exception))
        self.request.assert_called_once()
        self.response.status_code = 200; self.response.json.return_value = []
        with self.assertRaisesRegex(schema.MatterError, 'verified receipt'):
            repository.get_context(TASK)

    def test_completed_receipt_is_read_only_and_retains_request_for_scope_check(self):
        row = {'request': {'op': 'verify', 'task_no': TASK, 'actor': ACTOR},
               'result': {'success': True, 'task_no': TASK, 'verification': {'closed': True}}}
        response = Mock(status_code=200); response.json.return_value = [row]
        with patch.object(repository.requests, 'get', return_value=response) as read:
            self.assertEqual(repository.get_receipt(OP), row)
            self.assertEqual(read.call_args.kwargs['params']['select'], 'request,result')
            response.json.return_value = []
            self.assertIsNone(repository.get_receipt(OP))
            response.json.return_value = [{'request': row['request'], 'result': None}]
            self.assertIsNone(repository.get_receipt(OP))
        self.request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
