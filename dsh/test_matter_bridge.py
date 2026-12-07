"""Matter service authority comes from live execution leases and the verified directory."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from contextlib import closing
import unittest
from unittest.mock import patch

import matter_bridge as bridge
import matter_ingest


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.path = root / 'soai.sqlite'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE jobs(id TEXT,user_id TEXT,state TEXT,lease_until INTEGER,event_id TEXT,source TEXT,context_json TEXT,item_id TEXT)')
            db.execute('CREATE TABLE coo_open_item(id TEXT,ref TEXT)')
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,NULL)',
                ('job', 'employee', 'running', int(time.time() * 1000) + 60000, 'erp-task:T-20261113-001:1',
                 'feishu', json.dumps({'task_no': 'T-20261113-001'})))
        self.directory = root / 'identities.json'
        self.directory.write_text(json.dumps({'updated_at': time.time() * 1000, 'users': [
            {'id': 'employee', 'name': '真实员工', 'email': 'worker@example.com', 'roles': [], 'active': True}]}), encoding='utf-8')
        self.env = patch.dict(os.environ, SOAI_DSH_STATE=str(root), SOAI_DSH_IDENTITIES=str(self.directory),
                              SOAI_MATTER_WORK='on', SOAI_DAVID_AUTONOMY='on')
        self.env.start(); self.addCleanup(self.env.stop)
        self.request = {'matter_job_id': 'job', 'principal_id': 'employee',
            'matter_event_id': 'erp-task:T-20261113-001:1', 'matter_scope': 'employee', 'task_no': 'T-20261113-001'}

    def test_exact_assigned_task_gets_server_david_without_impersonating_employee(self):
        actor, source = bridge._actor(self.request)
        self.assertEqual(actor.surface, 'system')
        self.assertNotEqual(actor.email, 'worker@example.com')
        self.assertIsNone(source)

    def test_job_cannot_change_person_event_or_original_task(self):
        for key, value in [('principal_id', 'another'), ('matter_event_id', 'forged'),
                           ('task_no', 'T-20261113-002'), ('matter_scope', 'review')]:
            with self.subTest(key=key), self.assertRaises(PermissionError):
                bridge._actor({**self.request, key: value})

    def test_expired_lease_and_revoked_member_cannot_use_service_authority(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE jobs SET lease_until=1')
        with self.assertRaises(PermissionError): bridge._actor(self.request)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE jobs SET lease_until=?', (int(time.time() * 1000) + 60000,))
        data=json.loads(self.directory.read_text(encoding='utf-8'));data['users'][0]['active']=False
        self.directory.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(PermissionError): bridge._actor(self.request)

    def test_model_supplied_admin_roles_do_not_raise_real_employee_permissions(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE jobs SET context_json='{}'")
        with self.assertRaises(PermissionError):
            bridge._actor({**self.request, 'binding': {'email': 'admin@example.com', 'roles': ['admin']}})

    def test_server_grant_is_required_even_for_valid_assigned_task(self):
        with patch.dict(os.environ, SOAI_DAVID_AUTONOMY='off'), self.assertRaises(PermissionError):
            bridge._actor(self.request)

    def test_wecom_source_keeps_verified_bot_namespace_with_the_actual_sender(self):
        data = {'task_no': 'T-20261113-001', 'wecom_bot_id': 'bot-a', 'wecom_user_id': 'member-a'}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE jobs ADD COLUMN prompt TEXT DEFAULT '已推进'")
            db.execute("UPDATE jobs SET source='wecom',context_json=?", (json.dumps(data),))
        with patch.object(bridge.matter_import, 'link_directory_identity') as link:
            actor, source = bridge._actor(self.request)
        self.assertEqual(source['record']['wecom_bot_id'], 'bot-a')
        self.assertEqual(source['record']['sender_id'], 'member-a')
        link.assert_called_once_with(actor, 'employee', 'wecom', 'wecom-bot:bot-a', 'member-a')


class ImportSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        directory = self.root / 'identities.json'
        directory.write_text(json.dumps({'updated_at': time.time() * 1000, 'users': []}), encoding='utf-8')
        patch.dict(os.environ, SOAI_DSH_STATE=str(self.root), SOAI_DSH_IDENTITIES=str(directory)).start()
        patch.object(bridge.service, 'authorize').start()
        patch.object(bridge.matter_import, 'sync_registry', return_value={'success': True}).start()
        self.imports = patch.object(bridge.matter_import, 'import_progress', return_value={
            'errors': [{'task_no': 'T-20261113-001', 'error': 'rejected'}], 'invalid': []}).start()
        self.addCleanup(patch.stopall)
        self.tasks = [{'task_no': 'T-20261113-001'}, {'task_no': 'T-20261113-002'}]

    def test_one_failure_is_durable_and_only_holds_that_task_without_retrying_every_scan(self):
        result = bridge.sync_imports(self.tasks, [], object())
        self.assertEqual(result[0]['task_no'], self.tasks[0]['task_no'])
        self.assertTrue(bridge.service.history_import_held(self.tasks[0]['task_no']))
        self.assertFalse(bridge.service.history_import_held(self.tasks[1]['task_no']))
        bridge.sync_imports(self.tasks, [], object())
        self.assertEqual(self.imports.call_count, 1)
        path = self.root / 'matter-import.json'
        saved = json.loads(path.read_text(encoding='utf-8')); saved['attempt_at'] = 0
        path.write_text(json.dumps(saved), encoding='utf-8')
        self.imports.return_value = {'errors': [], 'invalid': []}
        self.assertEqual(bridge.sync_imports(self.tasks, [], object()), [])
        self.assertFalse(bridge.service.history_import_held(self.tasks[0]['task_no']))

    def test_history_or_task_scope_changes_retry_without_waiting_for_old_failure_timer(self):
        bridge.sync_imports(self.tasks[:1], [], object())
        self.imports.return_value = {'errors': [], 'invalid': []}
        bridge.sync_imports(self.tasks, [], object())
        bridge.sync_imports(self.tasks, [{'id': 'new', 'ref': self.tasks[0]['task_no'], 'history': []}], object())
        self.assertEqual(self.imports.call_count, 3)

    def test_unattributed_invalid_history_cannot_be_silently_discarded(self):
        self.imports.return_value = {'errors': [], 'invalid': [{'reason': 'not an object'}]}
        with self.assertRaisesRegex(RuntimeError, '任务号'):
            bridge.sync_imports(self.tasks, [], object())


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, SOAI_MATTER_WORK='on', SOAI_DAVID_AUTONOMY='on')
        self.env.start(); self.addCleanup(self.env.stop)

    def test_exact_existing_reference_links_original_time_and_rereads_business(self):
        row={'message_id':'om_real','text':'T-20261113-001 供应商已回复交期',
             'msg_time':'2026-11-10T05:00:00Z','created_at':'2026-11-13T00:00:00Z','sender_id':'ou_actual'}
        with patch.object(matter_ingest.store, 'select', return_value=[{'task_no':'T-20261113-001'}]), \
             patch.object(matter_ingest.repository, 'get_receipt', return_value=None), \
             patch.object(matter_ingest.repository, 'append_event') as append, \
             patch.object(matter_ingest.service, 'verify') as verify:
            result=matter_ingest.messages([row])
            self.assertEqual(result, {'linked':1,'checked':1})
            event=append.call_args.args[1]
            self.assertIsNone(event['occurred_at'])
            self.assertEqual(event['payload']['original_sent_at'],row['msg_time'])
            self.assertEqual(event['payload']['record']['message_id'],'om_real')
            self.assertTrue(event['source']['source_id'].startswith('om_real:version:'))
            self.assertEqual(event['source']['actor_id'],'ou_actual')
            self.assertNotEqual(event['kind'],'trusted_observation')
            verify.assert_called_once()

    def test_same_product_or_supplier_without_task_ref_is_not_guessed_into_a_matter(self):
        with patch.object(matter_ingest.store, 'select') as select:
            self.assertEqual(matter_ingest.messages([{'message_id':'om_a','text':'北磁 ZZ-H2500011 正在催'}]),
                             {'linked':0,'checked':0})
            select.assert_not_called()

    def test_saved_message_with_failed_verification_can_resume_without_duplicate_event(self):
        with patch.object(matter_ingest.store,'select',return_value=[{'task_no':'T-20261113-001'}]), \
             patch.object(matter_ingest.repository,'get_receipt',return_value={'result':{}}), \
             patch.object(matter_ingest.repository,'append_event') as append, \
             patch.object(matter_ingest.service,'verify') as verify:
            matter_ingest.messages([{'message_id':'om_a','text':'T-20261113-001 已推进'}])
            append.assert_not_called();verify.assert_called_once()

    def test_edited_message_preserves_both_versions_and_creates_new_evidence_key(self):
        receipts, events, verifications = {}, [], []
        def append(task, event, actor, key):
            events.append((task, event, key))
            receipts[key] = {'request': {'event': event}, 'result': {'event': {'id': key}}}
            return receipts[key]['result']
        original = {'message_id': 'om_edited', 'text': 'T-20261113-001 已完成50件',
                    'msg_time': '2026-11-10T05:00:00Z', 'sender_id': 'ou_real',
                    'created_at': '2026-11-13T00:00:00Z'}
        with patch.object(matter_ingest.store, 'select', return_value=[{'task_no': 'T-20261113-001'}]), \
             patch.object(matter_ingest.repository, 'get_receipt', side_effect=lambda key: receipts.get(key)), \
             patch.object(matter_ingest.repository, 'append_event', side_effect=append), \
             patch.object(matter_ingest.service, 'verify', side_effect=lambda *args, **kwargs: verifications.append(args[2])):
            self.assertEqual(matter_ingest.messages([original]), {'linked': 1, 'checked': 1})
            edited = {**original, 'text': 'T-20261113-001 更正：仅完成5件'}
            self.assertEqual(matter_ingest.messages([edited]), {'linked': 1, 'checked': 1})
            unchanged = {**edited, 'created_at': '2026-11-14T00:00:00Z', 'poll_seen_at': '2026-11-14T01:00:00Z'}
            self.assertEqual(matter_ingest.messages([unchanged]), {'linked': 0, 'checked': 1})
        self.assertEqual(len(events), 2)
        self.assertNotEqual(events[0][2], events[1][2])
        self.assertNotEqual(events[0][1]['source']['source_id'], events[1][1]['source']['source_id'])
        self.assertEqual(events[0][1]['payload']['record']['text'], original['text'])
        self.assertEqual(events[1][1]['payload']['record']['text'], edited['text'])
        self.assertEqual(events[1][1]['payload']['record']['message_id'], original['message_id'])
        self.assertIsNone(events[1][1]['occurred_at'])
        self.assertEqual(events[1][1]['payload']['original_sent_at'], original['msg_time'])
        self.assertNotEqual(verifications[0], verifications[1])
        self.assertEqual(verifications[1], verifications[2])

    def test_new_message_version_verification_failure_can_retry_without_losing_evidence(self):
        saved = {}
        def append(task, event, actor, key):
            saved[key] = {'result': {'event': {'id': key}}}
        row = {'message_id': 'om_retry', 'text': 'T-20261113-001 更正为5件'}
        with patch.object(matter_ingest.store, 'select', return_value=[{'task_no': 'T-20261113-001'}]), \
             patch.object(matter_ingest.repository, 'get_receipt', side_effect=lambda key: saved.get(key)), \
             patch.object(matter_ingest.repository, 'append_event', side_effect=append) as write, \
             patch.object(matter_ingest.service, 'verify', side_effect=[RuntimeError('temporary'), {}]) as verify:
            with self.assertRaisesRegex(RuntimeError, 'temporary'):
                matter_ingest.messages([row])
            self.assertEqual(matter_ingest.messages([row]), {'linked': 0, 'checked': 1})
            write.assert_called_once()
            self.assertEqual(verify.call_args_list[0].args[2], verify.call_args_list[1].args[2])


if __name__ == '__main__':
    unittest.main()
