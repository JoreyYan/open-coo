"""Business evidence, rather than reminders or verbal confirmations, governs closure."""
import copy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
import identity
import matter_service as service
import matter_schema as schema
import matter_verifier as verifier
import matter_tools

TASK = 'T-20261113-001'
FP = 'a' * 64
ACTOR = identity.Actor(email='david@example.com', name='David', surface='system')
PLAN = {'schema_version': 1, 'goal': '完成348件IQC入库', 'scope': '完成348件IQC入库',
        'objects': [{'id': 'iqc', 'kind': 'erp', 'label': 'IQC-20260924-004',
                     'locator': {'path': '/api/erp/iqc/one'}}],
        'criteria': [{'id': 'received', 'description': '348件已入库', 'scope_quote': '348件IQC入库',
                      'object_id': 'iqc', 'checks': [
                          {'path': '/status', 'operator': 'eq', 'expected': '已入库'},
                          {'path': '/accepted_qty', 'operator': 'gte', 'expected': 348}]}],
        'roles': [], 'dependencies': [], 'commitments': []}


def context():
    return {'success': True, 'task': {'task_no': TASK, 'title': PLAN['goal'], 'status': 'proposed'},
            'matter': {'task_no': TASK, 'revision': 1, 'task_epoch': 0, 'plan': copy.deepcopy(PLAN)},
            'task_fingerprint': FP, 'events': [], 'parties': [], 'latest_verification': None}


class FakeRepository:
    def __init__(self):
        self.current = context()
        self.receipts = {}
        self.observations = []
        self.verifications = []

    def get_context(self, *_args, **_kwargs):
        return copy.deepcopy(self.current)

    def get_receipt(self, key):
        return copy.deepcopy(self.receipts.get(key))

    def append_observation(self, task, event, actor, key):
        self.observations.append(copy.deepcopy(event))
        receipt = {'event': {**event, 'id': key}}
        self.receipts[key] = {'request': {'task_no': task, 'actor': actor}, 'result': receipt}
        return receipt

    def record_verification(self, task, value, revision, fingerprint, actor, key, close=False):
        schema.verification(value)
        self.verifications.append(copy.deepcopy(value))
        all_met = all(r['result'] == 'met' for r in value['results'])
        closed = close and all_met
        last = {**value, 'all_met': all_met, 'closed': closed, 'current': True,
                'recorded_at': '2026-11-13T00:00:00Z'}
        self.current['latest_verification'] = last
        if closed:
            self.current['task']['status'] = 'done'
        receipt = {'verification': last}
        self.receipts[key] = {'request': {'task_no': task, 'actor': actor}, 'result': receipt}
        return receipt


class EvidenceTests(unittest.TestCase):
    def test_persisted_legacy_record_selector_is_audited_without_aborting_task_snapshot(self):
        import data_tools
        repo = FakeRepository()
        repo.current['task_no'] = TASK
        repo.current['matter']['plan']['objects'][0] = {
            'id': 'iqc', 'kind': 'record', 'label': 'old saved plan',
            'locator': {'table': 'iqc_inspection', 'key': 'iqc_no', 'value': 'IQC-20260924-004',
                        'select': {'path': '/items', 'match': {'/accepted_qty': 348}}}}
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), \
                patch.object(service, 'repository', repo), \
                patch.object(service, '_summaries', return_value={'items': [repo.current]}), \
                patch.object(service, 'history_import_held', return_value=False), \
                patch.object(data_tools, 'supabase_query') as read:
            snapshot = service.snapshot([repo.current['task']], ACTOR)
        read.assert_not_called()
        self.assertEqual(snapshot[0]['matter_summary']['verification']['state'], 'unverifiable')
        self.assertEqual(repo.verifications[0]['results'][0]['result'], 'unknown')
        self.assertIn('列选择字符串', repo.verifications[0]['summary'])
        self.assertEqual(repo.current['task']['status'], 'proposed')

    def test_nested_equality_never_treats_numeric_flags_as_booleans(self):
        check = {'path': '/record', 'operator': 'eq', 'expected': {'items': [{'approved': True}]}}
        self.assertFalse(verifier.compare({'record': {'items': [{'approved': 1}]}}, check)['met'])
        self.assertTrue(verifier.compare({'record': {'items': [{'approved': True}]}}, check)['met'])
        self.assertTrue(verifier.equal({'quantity': [10.0]}, {'quantity': [10]}))
        self.assertFalse(verifier.equal({'quantity': [float('inf')]}, {'quantity': [float('inf')]}))

    def test_nested_membership_keeps_boolean_and_numeric_values_distinct(self):
        check = {'path': '/record', 'operator': 'in', 'expected': [[1], {'approved': True}]}
        self.assertFalse(verifier.compare({'record': [True]}, check)['met'])
        self.assertFalse(verifier.compare({'record': {'approved': 1}}, check)['met'])
        self.assertTrue(verifier.compare({'record': {'approved': True}}, check)['met'])

    def test_nested_selection_match_cannot_select_numeric_boolean_lookalike(self):
        selector = {'path': '/items', 'match': {'/identity': {'approved': True}}}
        lookalike = {'identity': {'approved': 1}, 'status': 'done'}
        with self.assertRaises(verifier.EvidenceUnavailable):
            verifier.selected({'items': [lookalike]}, selector)
        correct = {'identity': {'approved': True}, 'status': 'open'}
        self.assertEqual(verifier.selected({'items': [lookalike, correct]}, selector), correct)

    def test_encoded_self_task_paths_are_rejected_before_http(self):
        import data_tools
        with patch.object(data_tools, 'erp_get', side_effect=AssertionError('Forbidden path reached HTTP')) as read:
            for path in ('/api/erp/harness/%74asks', '/api/erp/harness%2Ftasks', '/api/erp/coo/matters',
                         '/api/erp/iqc/record', '/api/erp/deploy/%70aram'):
                with self.subTest(path=path), self.assertRaises(verifier.EvidenceUnavailable):
                    verifier.read_object({'kind': 'erp', 'locator': {'path': path}}, ACTOR)
            read.assert_not_called()

    def test_record_requires_one_actual_row_and_exact_server_count(self):
        import data_tools
        obj = {'kind': 'record', 'locator': {'table': 'iqc_inspection', 'key': 'iqc_no', 'value': 'IQC-20260924-004'}}
        actual = {'iqc_no': 'IQC-20260924-004', 'status': '已入库', 'accepted_qty': 348}
        with patch.object(data_tools, 'supabase_query', return_value={'total': 1, 'items': [actual]}) as read:
            self.assertEqual(verifier.read_object(obj, ACTOR), actual)
            self.assertEqual(read.call_args.args[0]['filters'], [{'column': 'iqc_no', 'op': 'eq', 'value': 'IQC-20260924-004'}])
            self.assertEqual(read.call_args.args[0]['limit'], 2)
            for response in ({'total': 0, 'items': []}, {'total': None, 'items': [actual]},
                             {'total': 2, 'items': [actual]}, {'total': 1, 'items': [actual, actual]},
                             {'total': 1, 'items': [actual], 'truncated': True}):
                read.return_value = response
                with self.subTest(response=response), self.assertRaises(verifier.EvidenceUnavailable):
                    verifier.read_object(obj, ACTOR)

    def test_duplicate_product_code_cannot_close_one_suppliers_product(self):
        import data_tools
        obj = {'kind': 'record', 'locator': {'table': 'md_product', 'key': 'product_code', 'value': 'ZZ-H2500011'}}
        rows = [{'id': 'dongci', 'product_code': 'ZZ-H2500011', 'status': 'approved'},
                {'id': 'tiantong', 'product_code': 'ZZ-H2500011', 'status': 'pending'}]
        with patch.object(data_tools, 'supabase_query', return_value={'total': 2, 'items': rows}):
            with self.assertRaisesRegex(verifier.EvidenceUnavailable, '唯一'):
                verifier.read_object(obj, ACTOR)
        criterion = {'id': 'approved', 'object_id': 'product', 'description': '原产品已批准',
                     'select': {'path': '/items', 'match': {'/product_code': 'ZZ-H2500011'}},
                     'checks': [{'path': '/status', 'operator': 'eq', 'expected': 'approved'}]}
        result = verifier.evaluate({'criteria': [criterion]}, {'product': {'event_id': 'original-event', 'value': {'items': rows}}})
        self.assertEqual(result[0]['result'], 'unknown')
        self.assertEqual(result[0]['source_event_ids'], [])

    def test_patrol_signoff_uses_exact_report_and_preserves_missing_signoff(self):
        import data_tools
        report_id = '94aac8ed-ac34-464f-84ea-8b8f6ce6f03b'
        obj = {'kind': 'record', 'locator': {'table': 'quality_patrol', 'key': 'id', 'value': report_id}}
        actual = {'id': report_id, 'patrol_date': '2026-10-15', 'scope': 'all', 'status': '已签核',
                  'signed_by': 'quality@example.com', 'signed_at': '2026-10-19T05:07:03Z'}
        criterion = {'id': 'signed', 'object_id': 'patrol', 'description': '原报告已签核', 'checks': [
            {'path': '/patrol_date', 'operator': 'eq', 'expected': '2026-10-15'},
            {'path': '/scope', 'operator': 'eq', 'expected': 'all'},
            {'path': '/status', 'operator': 'eq', 'expected': '已签核'},
            {'path': '/signed_by', 'operator': 'exists'},
            {'path': '/signed_at', 'operator': 'exists'}]}
        with patch.object(data_tools, 'supabase_query') as read:
            for changes, expected in (({}, 'met'), ({'status': '待签核'}, 'not_met'),
                                      ({'signed_at': None}, 'not_met'), ({'signed_by': ''}, 'not_met'),
                                      ({'patrol_date': '2026-10-16'}, 'not_met')):
                with self.subTest(changes=changes):
                    read.return_value = {'total': 1, 'items': [{**actual, **changes}]}
                    observation = verifier.read_object(obj, ACTOR)
                    result = verifier.evaluate({'criteria': [criterion]}, {
                        'patrol': {'event_id': 'patrol-observation', 'value': observation}})
                    self.assertEqual(result[0]['result'], expected)
                    self.assertEqual(read.call_args.args[0]['filters'], [
                        {'column': 'id', 'op': 'eq', 'value': report_id}])

    def test_patrol_date_alone_cannot_select_a_report_across_scopes(self):
        import data_tools
        obj = {'kind': 'record', 'locator': {
            'table': 'quality_patrol', 'key': 'patrol_date', 'value': '2026-10-15'}}
        with patch.object(data_tools, 'supabase_query') as read:
            with self.assertRaises(verifier.EvidenceUnavailable):
                verifier.read_object(obj, ACTOR)
            read.assert_not_called()

    def test_exact_record_selection_rejects_duplicate_and_other_lot(self):
        selector = {'path': '/items', 'match': {'/iqc_no': 'IQC-20260924-004'}}
        expected = {'iqc_no': 'IQC-20260924-004', 'qty': 348}
        self.assertEqual(verifier.selected({'items': [expected, {'iqc_no': 'OTHER'}]}, selector), expected)
        for rows in ([], [expected, expected], [{'iqc_no': 'OTHER', 'qty': 348}]):
            with self.subTest(rows=rows), self.assertRaises(verifier.EvidenceUnavailable):
                verifier.selected({'items': rows}, selector)

    def test_boolean_and_missing_quantity_are_not_numeric_proof(self):
        check = {'path': '/qty', 'operator': 'gte', 'expected': 1}
        for value in (None, True, '348', float('nan')):
            with self.subTest(value=value), self.assertRaises(verifier.EvidenceUnavailable):
                verifier.compare({'qty': value}, check)
        self.assertFalse(verifier.equal(True, 1))
        self.assertFalse(verifier.compare({}, {'path': '/qty', 'operator': 'exists'})['met'])

    def test_error_or_partial_api_never_proves_completion(self):
        for value in ({'truncated': True}, {'has_more': True}, {'partial': True}, {'error': 'failed'},
                      {'success': False}, {'http_status': 403}, '200 OK'):
            with self.subTest(value=value), self.assertRaises(verifier.EvidenceUnavailable):
                verifier.complete_source(value)

    def test_dependency_task_cannot_refer_to_self(self):
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), patch.object(service.repository, 'get_context', return_value=context()):
            plan = copy.deepcopy(PLAN)
            plan['dependencies'] = [TASK]
            with self.assertRaisesRegex(schema.MatterError, '自己'):
                service.save_plan(TASK, plan, 1, FP, ACTOR, 'self')

    def test_new_oral_confirmation_cannot_be_added_outside_original_scope(self):
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), patch.object(service.repository, 'get_context', return_value=context()):
            plan = copy.deepcopy(PLAN)
            plan['criteria'][0]['scope_quote'] = '要求冯岩专门回复David确认'
            with self.assertRaisesRegex(schema.MatterError, '原事项'):
                service.save_plan(TASK, plan, 1, FP, ACTOR, 'extra')

    def test_unregistered_dependency_cannot_be_silently_ignored(self):
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), patch.object(service.repository, 'get_context', return_value=context()):
            plan = copy.deepcopy(PLAN)
            plan['dependencies'] = ['T-20261113-002']
            with self.assertRaisesRegex(schema.MatterError, '依赖事项'):
                service.save_plan(TASK, plan, 1, FP, ACTOR, 'dependency')

    def test_disabled_feature_does_not_fallback_to_unverified_closure(self):
        with patch.dict(os.environ, SOAI_MATTER_WORK='off'), self.assertRaises(schema.MatterError):
            service.context(TASK, ACTOR)

    def test_cross_channel_evidence_rejects_unprivileged_member(self):
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), self.assertRaises(PermissionError):
            service.context(TASK, identity.Actor(email='worker@example.com', name='Worker', surface='erp'))


class ClosureTests(unittest.TestCase):
    def test_snapshot_skips_only_held_task_and_marks_it_unverifiable(self):
        first = context(); second = context()
        second['task_no'] = second['task']['task_no'] = 'T-20261113-002'
        first['task_no'] = TASK
        with patch.object(service, '_summaries', return_value={'items': [first, second]}), \
                patch.object(service, 'history_import_held', side_effect=lambda number: number == TASK), \
                patch.object(service, 'verify', return_value={'context': second}) as verify:
            result = service.snapshot([first['task'], second['task']], ACTOR)
        verify.assert_called_once()
        self.assertEqual(verify.call_args.args[0], 'T-20261113-002')
        self.assertEqual(result[0]['matter_summary']['verification']['unmet_criteria'][0]['id'], 'history_import')

    def test_history_import_hold_prevents_even_a_previously_verified_task_from_closing(self):
        with patch.object(service, 'history_import_held', return_value=True), \
                patch.object(service.repository, 'get_receipt') as receipt:
            result = service.verify(TASK, ACTOR, 'held-check')
        self.assertFalse(result['closure']['closed'])
        self.assertEqual(result['context']['verification']['state'], 'unverifiable')
        self.assertEqual(result['context']['verification']['unmet_criteria'][0]['id'], 'history_import')
        receipt.assert_not_called()

    def setUp(self):
        self.repo = FakeRepository()
        self.env = patch.dict(os.environ, SOAI_MATTER_WORK='on')
        self.env.start()
        self.repo_patch = patch.object(service, 'repository', self.repo)
        self.repo_patch.start()
        self.reader = patch.object(verifier, 'read_object', return_value={'status': '已入库', 'accepted_qty': 348}).start()
        self.addCleanup(patch.stopall)

    def test_completed_business_closes_proposed_without_requesting_another_reply(self):
        result = service.verify(TASK, ACTOR, 'one')
        self.assertTrue(result['closure']['closed'])
        self.assertEqual(result['context']['task']['status'], 'done')
        self.assertEqual(result['verification']['state'], 'satisfied')
        self.assertEqual(self.repo.observations[0]['payload']['observation']['accepted_qty'], 348)

    def test_commitment_or_partial_arrival_keeps_original_matter_open_with_gap(self):
        self.reader.return_value = {'status': '待检', 'accepted_qty': 200, 'note': '供应商答应全部到货'}
        result = service.verify(TASK, ACTOR, 'two')
        self.assertFalse(result['closure']['closed'])
        self.assertEqual(result['verification']['state'], 'incomplete')
        self.assertEqual(result['verification']['unmet_criteria'][0]['id'], 'received')

    def test_no_plan_cannot_close(self):
        self.repo.current['matter']['plan'] = {}
        result = service.verify(TASK, ACTOR, 'three')
        self.assertEqual(result['verification']['state'], 'unplanned')
        self.assertFalse(result['closure']['closed'])
        self.reader.assert_not_called()

    def test_unavailable_source_is_audited_as_unknown(self):
        self.reader.side_effect = verifier.EvidenceUnavailable('源暂时不可读')
        result = service.verify(TASK, ACTOR, 'four')
        self.assertEqual(result['verification']['state'], 'unverifiable')
        self.assertFalse(result['closure']['closed'])
        self.assertEqual(self.repo.verifications[0]['results'][0]['source_event_ids'], [])

    def test_lost_close_reply_reuses_receipt_without_requery_or_second_close(self):
        first = service.verify(TASK, ACTOR, 'retry')
        second = service.verify(TASK, ACTOR, 'retry')
        self.assertEqual(first['closure'], second['closure'])
        self.reader.assert_called_once()
        self.assertEqual(len(self.repo.verifications), 1)

    def test_reopened_task_does_not_reuse_previous_completed_claim(self):
        service.verify(TASK, ACTOR, 'reopen')
        self.repo.current['task']['status'] = 'open'
        self.repo.current['latest_verification']['current'] = False
        result = service.verify(TASK, ACTOR, 'reopen')
        self.assertFalse(result['closure']['closed'])
        self.assertEqual(result['verification']['state'], 'unverifiable')

    def test_actual_progress_changes_evidence_even_when_still_incomplete(self):
        self.reader.return_value = {'status': '待检', 'accepted_qty': 100}
        service.verify(TASK, ACTOR, 'progress1')
        self.reader.return_value = {'status': '待检', 'accepted_qty': 200}
        service.verify(TASK, ACTOR, 'progress2')
        first, second = self.repo.verifications
        self.assertNotEqual(first['evidence_fingerprint'], second['evidence_fingerprint'])
        self.assertEqual(first['results'][0]['result'], second['results'][0]['result'])
        self.assertNotEqual(self.repo.observations[0]['source']['source_id'], self.repo.observations[1]['source']['source_id'])

    def test_unchanged_read_keeps_business_evidence_fingerprint_stable(self):
        self.reader.return_value = {'status': '待检', 'accepted_qty': 100}
        service.verify(TASK, ACTOR, 'stable1')
        service.verify(TASK, ACTOR, 'stable2')
        self.assertEqual(self.repo.verifications[0]['evidence_fingerprint'], self.repo.verifications[1]['evidence_fingerprint'])


class SourceTests(unittest.TestCase):
    def test_multiline_email_quote_preserves_words_and_original_bytes(self):
        body = '已进仓\r\n单据已收到\r\n航班已订'
        bound = {'channel': 'email', 'source_id': 'original', 'record': {'quote': body}}
        args = {'task_no': TASK, 'channel': 'email', 'source_id': 'original',
                'quote': '已进仓\n单据已收到', 'relationship': '已完成进仓'}
        with patch.object(service, 'context', return_value=context()), \
                patch.object(matter_tools.repository, 'append_event', return_value={'event': {}}) as append, \
                patch.object(service, 'verify'):
            matter_tools.link(args, {'actor': ACTOR, 'matter_source': bound}, 'key')
            payload = append.call_args.args[1]['payload']
            self.assertEqual(payload['record']['quote'], body)
            self.assertEqual(payload['quote'], args['quote'])
            for changed in ['已进仓\n单据已寄出', '已进仓\n航班已订']:
                with self.assertRaisesRegex(schema.MatterError, '引用不在'):
                    matter_tools.link({**args, 'quote': changed}, {'actor': ACTOR, 'matter_source': bound}, 'key2')
            append.assert_called_once()

    def test_link_compares_prior_originals_on_the_same_matter_before_recording_progress(self):
        prior = '5cb2d51b-bc38-40e3-a193-da67d490820b'
        args = {'task_no': TASK, 'channel': 'wecom', 'source_id': 'chat-one', 'quote': '收到B版',
                'relationship': '旧档案为AAS，B版适用性待核', 'related_event_ids': [prior.upper()]}
        bound = {'channel': 'wecom', 'source_id': 'chat-one', 'record': {'text': '收到B版'}}
        with patch.object(service, 'context', return_value=context()), \
                patch.object(matter_tools.store, 'select', return_value=[]) as lookup, \
                patch.object(matter_tools.repository, 'append_event') as append, patch.object(service, 'verify') as verify:
            with self.assertRaisesRegex(schema.MatterError, '当前事项'):
                matter_tools.link(args, {'actor': ACTOR, 'matter_source': bound}, 'op')
            append.assert_not_called()
            verify.assert_not_called()
            lookup.return_value = [{'id': prior}]
            append.return_value = {'event': {'id': 'saved'}}
            result = matter_tools.link(args, {'actor': ACTOR, 'matter_source': bound}, 'op')
            self.assertEqual(lookup.call_args.args[1]['task_no'], 'eq.' + TASK)
            self.assertNotIn('historical_review', lookup.call_args.args[1]['kind'])
            self.assertEqual(append.call_args.args[1]['payload']['related_event_ids'], [prior])
            self.assertEqual(result['event']['id'], 'saved')
            verify.assert_called_once()

    def test_occurrence_time_uses_message_time_not_import_timestamp(self):
        self.assertEqual(matter_tools._occurred({'msg_time': '2026-11-01T00:00:00Z',
                                               'created_at': '2026-11-13T00:00:00Z'}), '2026-11-01T00:00:00Z')

    def test_mail_from_or_model_text_cannot_forge_a_stored_source(self):
        with self.assertRaisesRegex(schema.MatterError, '真实入口'):
            matter_tools.source_record({'channel': 'email', 'source_id': 'made-up'}, {'actor': ACTOR}, context())


if __name__ == '__main__':
    unittest.main()
