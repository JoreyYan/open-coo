"""A rejected plan cannot freeze unrelated work; unknown writes require exact durable evidence."""
import copy
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from contextlib import closing
import unittest
from unittest.mock import Mock, patch

import requests
from jsonschema import Draft202012Validator, ValidationError
import worker
import matter_bridge as bridge
from test_matter_service import ACTOR, FP, PLAN, TASK, context, service, schema


def arguments():
    return {'task_no': TASK, 'plan': copy.deepcopy(PLAN), 'expected_revision': 1,
            'expected_task_fingerprint': FP}


class PlanRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, SOAI_MATTER_WORK='on')
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_typo_is_rejected_before_context_or_any_write(self):
        args = arguments()
        args['plan']['criteria'][0]['checks'][0]['op'] = args['plan']['criteria'][0]['checks'][0].pop('operator')
        with patch.object(service, 'context') as read, patch.object(service.repository, 'save_plan') as write:
            with self.assertRaises(schema.MatterError):
                service.save_plan(TASK, args['plan'], 1, FP, ACTOR, 'old-operation')
            read.assert_not_called()
            write.assert_not_called()

    def test_tool_schema_exposes_checks_and_rejects_missing_operator_and_wrong_expected_type(self):
        definition = next(t for t in bridge.matter_tools.TOOLS if t['name'] == 'save_matter_plan')
        validator = Draft202012Validator(definition['input_schema'])
        validator.check_schema(definition['input_schema'])
        validator.validate(arguments())
        for check in ({'path': '/status', 'op': 'eq', 'expected': 'done'},
                      {'path': '/qty', 'operator': 'gte', 'expected': '348'},
                      {'path': '/status', 'operator': 'eq'},
                      {'path': '/status', 'operator': 'in', 'expected': 'done'}):
            args = arguments()
            args['plan']['criteria'][0]['checks'] = [check]
            with self.subTest(check=check), self.assertRaises(ValidationError):
                validator.validate(args)
        args = arguments()
        args['plan']['criteria'][0]['checks'] = [{'path': '/signed_at', 'operator': 'exists'}]
        validator.validate(args)

    def test_exact_immutable_receipt_returns_original_write_result(self):
        args = arguments()
        expected = {'op': 'plan', 'task_no': TASK, 'plan': args['plan'], 'revision': 1,
                    'fingerprint': FP, 'actor': service.actor_record(ACTOR)}
        value = {'success': True, 'task_no': TASK, 'revision': 2, 'matter': {'plan': args['plan']}}
        with patch.object(service.repository, 'get_receipt', return_value={'request': expected, 'result': value}) as read, \
                patch.object(service.repository, 'save_plan') as write:
            result = service.plan_receipt(args, ACTOR, 'old-operation')
        read.assert_called_once_with(service.operation_id('plan', 'old-operation'))
        write.assert_not_called()
        self.assertEqual(result['effect_state'], 'confirmed')
        self.assertEqual(result['result'], value)
        self.assertEqual(result['arguments'], args)

    def test_different_actor_task_plan_or_cas_never_confirms_receipt(self):
        args = arguments()
        expected = {'op': 'plan', 'task_no': TASK, 'plan': args['plan'], 'revision': 1,
                    'fingerprint': FP, 'actor': service.actor_record(ACTOR)}
        value = {'success': True, 'task_no': TASK, 'matter': {'plan': args['plan']}}
        for key, bad in [('task_no', 'T-20261113-002'), ('actor', {}), ('plan', {}),
                         ('revision', True), ('fingerprint', 'b' * 64)]:
            with self.subTest(key=key), patch.object(service.repository, 'get_receipt', return_value={
                    'request': {**expected, key: bad}, 'result': value}):
                self.assertEqual(service.plan_receipt(args, ACTOR, 'old')['effect_state'], 'unknown')

    def test_invalid_original_plan_and_missing_receipt_is_safe_to_release(self):
        args = arguments()
        args['plan']['criteria'][0]['checks'][0]['op'] = 'eq'
        del args['plan']['criteria'][0]['checks'][0]['operator']
        with patch.object(service.repository, 'get_receipt', return_value=None), \
                patch.object(service, 'context') as read:
            result = service.plan_receipt(args, ACTOR, 'old-operation')
        self.assertEqual(result['effect_state'], 'not_started')
        self.assertIn('校验', result['reason'])
        read.assert_not_called()

    def test_valid_request_without_receipt_remains_unknown(self):
        with patch.object(service.repository, 'get_receipt', return_value=None):
            self.assertEqual(service.plan_receipt(arguments(), ACTOR, 'old')['effect_state'], 'unknown')

    def test_source_receipt_releases_only_the_saved_exact_link_without_claiming_closure(self):
        args = {'task_no': TASK, 'channel': 'feishu', 'source_id': 'om_existing',
                'quote': '已经补发6个', 'relationship': '原补发动作完成'}
        event = {'id': 'event-1', 'kind': 'source_linked',
                 'source': {'channel': args['channel'], 'source_id': args['source_id']},
                 'payload': {'quote': args['quote'], 'relationship': args['relationship']}}
        receipt = {'request': {'op': 'event', 'task_no': TASK, 'actor': service.actor_record(ACTOR)},
                   'result': {'event': event}}
        with patch.object(service.repository, 'get_receipt', return_value=receipt):
            result = service.write_receipt('link_matter_source', args, ACTOR, 'original')
            self.assertEqual(result['effect_state'], 'confirmed')
            self.assertTrue(result['result']['verification_pending'])
            changed = {**args, 'quote': 'changed'}
            self.assertEqual(service.write_receipt('link_matter_source', changed, ACTOR, 'original')['effect_state'], 'unknown')
            ids = ['5cb2d51b-bc38-40e3-a193-da67d490820b']
            linked = {**args, 'related_event_ids': [ids[0].upper()]}
            self.assertEqual(service.write_receipt('link_matter_source', linked, ACTOR, 'original')['effect_state'], 'unknown')
            event['payload']['related_event_ids'] = ids
            self.assertEqual(service.write_receipt('link_matter_source', linked, ACTOR, 'original')['effect_state'], 'confirmed')

    def test_review_of_existing_originals_is_repeatable_and_does_not_verify_or_close_the_task(self):
        ids = ['5cb2d51b-bc38-40e3-a193-da67d490820b', '1038a999-773f-41f9-ae9d-ad23cd467555']
        args = {'task_no': TASK, 'source_event_ids': ids, 'summary': 'AAS表已收，B版图纸适用性待核。'}
        tool = bridge.matter_tools
        with patch.object(tool.store, 'select', return_value=[{'id': i} for i in ids]), \
             patch.object(service.repository, 'append_event') as append, patch.object(service, 'verify') as verify:
            tool.execute('record_matter_summary', args, {'actor': ACTOR, 'operation_id': 'first'})
            event = append.call_args.args[1]
            tool.execute('record_matter_summary', {**args, 'source_event_ids': ids[::-1]},
                         {'actor': ACTOR, 'operation_id': 'second'})
            self.assertEqual(append.call_args.args[1], event)
            self.assertEqual(event['payload']['source_event_ids'], sorted(ids))
            verify.assert_not_called()
        receipt = {'request': {'op': 'event', 'trusted': False, 'task_no': TASK, 'actor': service.actor_record(ACTOR)},
                   'result': {'success': True, 'event': {**event, 'id': 'saved', 'task_no': TASK}}}
        with patch.object(service.repository, 'get_receipt', return_value=receipt):
            self.assertEqual(service.write_receipt('record_matter_summary', args, ACTOR, 'first')['effect_state'], 'confirmed')
            self.assertEqual(service.write_receipt('record_matter_summary', {**args, 'summary': '已承认'}, ACTOR, 'first')['effect_state'], 'unknown')

    def test_verification_receipt_cannot_report_an_old_close_after_reopening(self):
        args = {'task_no': TASK, 'close': True}
        receipt = {'request': {'op': 'verify', 'task_no': TASK, 'actor': service.actor_record(ACTOR), 'close': True},
                   'result': {'verification': {'closed': True}}}
        current = context()
        current['verification'] = {'state': 'incomplete', 'unmet_criteria': []}
        current['task']['status'] = 'open'
        with patch.object(service.repository, 'get_receipt', return_value=receipt), patch.object(service, 'context', return_value=current):
            result = service.write_receipt('verify_matter', args, ACTOR, 'original')
        self.assertEqual(result['effect_state'], 'confirmed')
        self.assertFalse(result['result']['closure']['closed'])

    def test_failed_receipt_read_never_proves_absence(self):
        args = arguments()
        args['plan'] = {}
        with patch.object(service.repository, 'get_receipt', side_effect=requests.Timeout('unavailable')):
            with self.assertRaises(requests.Timeout):
                service.plan_receipt(args, ACTOR, 'old')

    def test_bad_result_does_not_confirm_a_matching_request(self):
        args = arguments()
        expected = {'op': 'plan', 'task_no': TASK, 'plan': args['plan'], 'revision': 1,
                    'fingerprint': FP, 'actor': service.actor_record(ACTOR)}
        with patch.object(service.repository, 'get_receipt', return_value={'request': expected, 'result': {}}):
            self.assertEqual(service.plan_receipt(args, ACTOR, 'old')['effect_state'], 'unknown')

    def test_pending_plan_holds_only_its_own_background_verification(self):
        first = {**context(), 'task_no': TASK}
        second = copy.deepcopy(first)
        other = 'T-20261113-002'
        second['task_no'] = other
        second['task']['task_no'] = other
        with patch.object(service, '_summaries', return_value={'items': [first, second]}), \
                patch.object(service, 'verify', return_value={'context': second}) as verify:
            rows = service.snapshot([first['task'], second['task']], ACTOR, pending_plan_tasks={TASK})
        self.assertEqual(len(rows), 2)
        verify.assert_called_once()
        self.assertEqual(verify.call_args.args[0], other)


class ReceiptAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.path = root / 'soai.sqlite'
        self.args = arguments()
        original = {'name': 'save_matter_plan', 'args': self.args, 'user_id': 'employee', 'job_id': 'job'}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE jobs(id TEXT,user_id TEXT,state TEXT,lease_until INTEGER,event_id TEXT,source TEXT,context_json TEXT,item_id TEXT)')
            db.execute('CREATE TABLE coo_open_item(id TEXT,ref TEXT)')
            db.execute("CREATE TABLE effects(id TEXT,request_json TEXT,state TEXT DEFAULT 'pending')")
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,NULL)',
                       ('job', 'employee', 'done', 1, 'erp-task:' + TASK + ':1', 'feishu', json.dumps({'task_no': TASK})))
            db.execute('INSERT INTO effects(id,request_json) VALUES(?,?)', ('operation', json.dumps(original)))
        directory = root / 'identities.json'
        directory.write_text(json.dumps({'updated_at': time.time() * 1000, 'users': [
            {'id': 'employee', 'name': '真实员工', 'email': 'worker@example.com', 'roles': [], 'active': True}]}), encoding='utf-8')
        self.env = patch.dict(os.environ, SOAI_DSH_STATE=str(root), SOAI_DSH_IDENTITIES=str(directory),
                              SOAI_MATTER_WORK='on', SOAI_DAVID_AUTONOMY='on')
        self.env.start()
        self.addCleanup(self.env.stop)
        self.request = {'operation': 'matter_receipt', 'operation_id': 'operation',
                        'name': 'save_matter_plan', 'arguments': self.args}

    def test_ended_job_recovers_its_real_service_actor_without_a_live_lease(self):
        with patch.object(service, 'plan_receipt', return_value={'effect_state': 'unknown'}) as read:
            worker.run({**self.request, 'binding': {'email': 'forged@example.com', 'roles': ['admin']}})
        self.assertEqual(read.call_args.args[0], self.args)
        self.assertEqual(read.call_args.args[1].email, os.getenv('SOAI_ERP_SERVICE_EMAIL', 'david.zhang@example.com'))
        self.assertEqual(read.call_args.args[2], 'operation')

    def test_forged_arguments_or_missing_original_operation_are_rejected(self):
        for change in ({'operation_id': 'missing'}, {'name': 'verify_matter'},
                       {'arguments': {**self.args, 'expected_revision': 99}}):
            with self.subTest(change=change), patch.object(service, 'plan_receipt') as read, self.assertRaises(PermissionError):
                bridge.receipt({**self.request, **change})
            read.assert_not_called()

    def test_original_job_for_another_task_cannot_supply_authority(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE jobs SET context_json=?', (json.dumps({'task_no': 'T-20261113-002'}),))
        with self.assertRaises(PermissionError):
            bridge.receipt(self.request)

    def test_partial_source_and_verification_writes_are_not_released(self):
        for name in ('link_matter_source', 'verify_matter'):
            original = {'name': name, 'args': {'task_no': TASK}, 'user_id': 'employee', 'job_id': 'job'}
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('UPDATE effects SET request_json=?', (json.dumps(original),))
            with patch.object(service.repository, 'get_receipt', return_value=None):
                result = bridge.receipt({**self.request, 'name': name, 'arguments': original['args']})
            self.assertEqual(result['effect_state'], 'unknown')

    def test_ended_unplanned_verification_resumes_same_operation_instead_of_waiting_for_a_nonexistent_write(self):
        args = {'task_no': TASK, 'close': True}
        original = {'name': 'verify_matter', 'args': args, 'user_id': 'employee', 'job_id': 'job'}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE effects SET request_json=?', (json.dumps(original),))
        request = {**self.request, 'name': 'verify_matter', 'arguments': args}
        with patch.object(service, 'write_receipt', return_value={'effect_state': 'unknown'}), \
                patch.object(service, 'verify', return_value={'closure': {'closed': False}, 'verification': {'state': 'unplanned'}}) as verify:
            result = bridge.receipt(request, resume=True)
            self.assertEqual(result['effect_state'], 'confirmed')
            self.assertEqual(verify.call_args.args[0], TASK)
            self.assertEqual(verify.call_args.args[2], 'operation')
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE jobs SET state='running'")
            with self.assertRaises(PermissionError):
                bridge.receipt(request, resume=True)
        self.assertEqual(verify.call_count, 1)

    def test_stale_plan_or_task_without_its_original_receipt_is_not_resubmitted(self):
        for revision, fingerprint in [(2, FP), (1, 'b' * 64)]:
            with self.subTest(revision=revision), patch.object(service.repository, 'get_receipt', return_value=None) as read, \
                    patch.object(service, 'context', return_value={'matter': {'revision': revision}, 'task_fingerprint': fingerprint}), \
                    patch.object(service, 'save_plan') as write:
                result = bridge.receipt(self.request, resume=True)
            self.assertEqual(result['effect_state'], 'not_started')
            self.assertEqual(read.call_count, 2)
            write.assert_not_called()

    def test_concurrent_plan_change_rechecks_original_receipt(self):
        known = {'effect_state': 'confirmed', 'result': {'success': True}}
        with patch.object(service, 'plan_receipt', side_effect=[{'effect_state': 'unknown'}, known]) as read, \
                patch.object(service, 'context', return_value={'matter': {'revision': 1}, 'task_fingerprint': FP}), \
                patch.object(service, 'save_plan', side_effect=service.schema.MatterVersionConflict):
            self.assertEqual(bridge.receipt(self.request, resume=True), known)
        self.assertEqual(read.call_args.kwargs, {'superseded': True})

    def test_snapshot_holds_come_from_local_effects_not_caller_arguments(self):
        import task_board
        import task_progress
        import delivery_board
        with patch.object(task_board, 'read_table', return_value=[]), \
                patch.object(task_progress, 'read', return_value=[]), \
                patch.object(bridge, 'sync_imports'), \
                patch.object(service, 'snapshot', return_value=[]) as snapshot, \
                patch.object(delivery_board, 'sync', return_value=[]):
            worker.run({'operation': 'task_snapshot', 'matter_work': True,
                        'pending_plan_tasks': ['T-20261113-999']})
        self.assertEqual(snapshot.call_args.kwargs['pending_plan_tasks'], {TASK})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE effects SET state='done'")
        self.assertEqual(bridge.pending_plan_tasks(), set())


class MatterWriteOutcomeTests(unittest.TestCase):
    def test_business_conflict_releases_only_the_rejected_rpc(self):
        base = 'https://supabase.example.invalid'
        endpoint = base + '/rest/v1/rpc/coo_matter_save_plan'
        for previous, status, code, outcome in [(False, 409, 'PT409', 'not_started'),
                                                (True, 409, 'PT409', 'unknown'),
                                                (False, 409, '23505', 'unknown'),
                                                (False, 503, '40001', 'unknown')]:
            response = Mock(status_code=status, url=endpoint)
            response.json.return_value = {'code': code}
            def send(_request):
                if previous:
                    requests.post(base + '/rest/v1/rpc/coo_matter_append_event')
                service.repository._rpc('coo_matter_save_plan', {})
            with self.subTest(previous=previous, code=code), \
                    patch.object(service.repository.store, 'URL', base), patch.object(service.repository.store, 'ok', return_value=True), \
                    patch.object(service.repository.store, '_h', return_value={}), patch('worker.run', side_effect=send), \
                    patch('requests.sessions.Session.request', return_value=response):
                result = worker.execute({'operation': 'matter_tool', 'name': 'save_matter_plan'})
            self.assertEqual(result['effect_state'], outcome)
            if code == 'PT409':
                self.assertIn('get_matter_context', result['error'])

    def test_scope_rejection_after_readonly_context_is_not_an_unknown_write(self):
        args = arguments()
        args['plan']['criteria'][0]['scope_quote'] = '原交办里没有的要求'
        response = Mock(status_code=200)
        response.json.return_value = context()
        def save(_request):
            return service.save_plan(TASK, args['plan'], 1, FP, ACTOR, 'operation')
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), \
                patch.object(service.repository.store, 'URL', 'https://supabase.example.invalid'), \
                patch.object(service.repository.store, 'ok', return_value=True), \
                patch.object(service.repository.store, '_h', return_value={}), \
                patch('requests.sessions.Session.request', return_value=response) as http, \
                patch('worker.run', side_effect=save):
            result = worker.execute({'operation': 'matter_tool', 'name': 'save_matter_plan'})
        self.assertFalse(result['ok'])
        self.assertEqual(result['effect_state'], 'not_started')
        self.assertEqual(http.call_count, 1)
        self.assertTrue(http.call_args.args[2].endswith('/coo_matter_context'))

    def test_only_exact_trusted_readonly_post_is_exempt(self):
        base = 'https://supabase.example.invalid'
        for method, url in [('POST', base + '/rest/v1/rpc/coo_matter_save_plan'),
                            ('POST', 'https://other.example.invalid/rest/v1/rpc/coo_matter_context'),
                            ('POST', 'http://supabase.example.invalid/rest/v1/rpc/coo_matter_context'),
                            ('DELETE', base + '/rest/v1/rpc/coo_matter_context')]:
            def call(_request):
                requests.request(method, url)
                raise ValueError('failed')
            with self.subTest(method=method, url=url), \
                    patch.object(service.repository.store, 'URL', base), \
                    patch('requests.sessions.Session.request', return_value=Mock()), \
                    patch('worker.run', side_effect=call):
                self.assertEqual(worker.execute({'operation': 'matter_tool'})['effect_state'], 'unknown')

    def test_plan_typo_is_rejected_before_identity_linking(self):
        args = arguments()
        args['plan']['criteria'][0]['checks'][0]['op'] = 'eq'
        del args['plan']['criteria'][0]['checks'][0]['operator']
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), patch.object(bridge, '_actor') as actor:
            result = worker.execute({'operation': 'matter_tool', 'name': 'save_matter_plan', 'arguments': args})
        self.assertEqual(result['effect_state'], 'not_started')
        actor.assert_not_called()

    def test_compact_context_trims_redundant_observations_and_large_source_records(self):
        ctx = context()
        big_quote = '正文' * 3000
        ctx['events'] = [
            {'id': 'e-obs-1', 'kind': 'trusted_observation', 'source': {'channel': 'system', 'source_id': 'obj:1'},
             'payload': {'object_id': 'mail1', 'task_fingerprint': FP, 'observation': {'quote': big_quote}}},
            {'id': 'e-obs-2', 'kind': 'trusted_observation', 'source': {'channel': 'system', 'source_id': 'obj:2'},
             'payload': {'object_id': 'mail1', 'task_fingerprint': FP, 'observation': {'status': 'open', 'quote': big_quote}}},
            {'id': 'e-src-1', 'kind': 'source_linked', 'source': {'channel': 'email', 'source_id': 'soai-mail:abc'},
             'payload': {'quote': '关键原话', 'relationship': '进展', 'record': {'subject': '主题', 'quote': big_quote}}},
            *[{'id': f'e-v-{i}', 'kind': 'verification', 'source': {'channel': 'system', 'source_id': f'v:{i}'},
               'payload': {'all_met': False, 'closed': False, 'summary': f'summary-{i}' * 40, 'results': [{'id': 'c1'}]}}
              for i in range(5)],
        ]
        slim = service.compact_context(ctx)
        self.assertEqual(len(slim['events']), len(ctx['events']))
        self.assertTrue(slim['events'][0]['payload']['omitted_older_observation'])
        self.assertNotIn('omitted_older_observation', slim['events'][1]['payload'])
        self.assertEqual(slim['events'][1]['payload']['observation']['status'], 'open')
        self.assertTrue(slim['events'][1]['payload']['observation']['observation_trimmed'])
        self.assertEqual(slim['events'][2]['payload']['quote'], '关键原话')
        self.assertTrue(slim['events'][2]['payload']['record']['record_trimmed'])
        self.assertTrue(slim['events'][3]['payload']['omitted_older_details'])
        self.assertTrue(slim['events'][4]['payload']['omitted_older_details'])
        self.assertIn('results', slim['events'][5]['payload'])
        self.assertEqual(slim['context_compaction']['omitted_older_observations'], 1)
        self.assertEqual(slim['context_compaction']['omitted_older_verifications'], 2)

    def test_ended_interrupted_link_source_releases_when_already_linked_in_events(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        db_path = root / 'soai.sqlite'
        args = {'task_no': TASK, 'channel': 'email', 'source_id': 'soai-mail:' + 'a' * 64,
                'quote': '已补发', 'relationship': '进展'}
        original = {'name': 'link_matter_source', 'args': args, 'user_id': 'employee', 'job_id': 'job'}
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute('CREATE TABLE jobs(id TEXT,user_id TEXT,state TEXT,lease_until INTEGER,event_id TEXT,source TEXT,context_json TEXT,item_id TEXT)')
            db.execute('CREATE TABLE coo_open_item(id TEXT,ref TEXT)')
            db.execute("CREATE TABLE effects(id TEXT,request_json TEXT,state TEXT DEFAULT 'pending')")
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,NULL)',
                       ('job', 'employee', 'failed', 1, 'erp-task:' + TASK + ':1', 'feishu', json.dumps({'task_no': TASK})))
            db.execute('INSERT INTO effects(id,request_json) VALUES(?,?)', ('op-link', json.dumps(original)))
        directory = root / 'identities.json'
        directory.write_text(json.dumps({'updated_at': time.time() * 1000, 'users': [
            {'id': 'employee', 'name': '真实员工', 'email': 'worker@example.com', 'roles': [], 'active': True}]}), encoding='utf-8')
        req = {'operation': 'matter_recover', 'operation_id': 'op-link', 'name': 'link_matter_source', 'arguments': args}
        with patch.dict(os.environ, SOAI_DSH_STATE=str(root), SOAI_DSH_IDENTITIES=str(directory),
                        SOAI_MATTER_WORK='on', SOAI_DAVID_AUTONOMY='on'), \
                patch.object(service.repository, 'get_receipt', return_value=None):
            with patch.object(service.store, 'select', return_value=[]):
                self.assertEqual(bridge.receipt(req, resume=True)['effect_state'], 'unknown')
            with patch.object(service.store, 'select', return_value=[{'id': 'ev-existing'}]):
                res = bridge.receipt(req, resume=True)
                self.assertEqual(res['effect_state'], 'not_started')
                self.assertIn('已关联', res['reason'])


if __name__ == '__main__':
    unittest.main()
