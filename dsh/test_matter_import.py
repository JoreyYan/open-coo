"""Trusted registry IDs and historical provenance remain stable without changing tasks."""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
import matter_import as importer
import matter_schema as schema

ACTOR = {'principal_id': 'service:david', 'name': 'David'}
TASK = {'task_no': 'T-20261113-001', 'owner': '同名员工', 'status': 'done'}
USERS = [{'id': 'employee-one', 'name': '同名员工', 'email': 'ONE@example.com',
          'emails': ['one@example.com', 'alias@example.com'], 'feishuOpenId': 'ou_one', 'active': True,
          'roles': ['quality'], 'job_title': '源目录登记岗位',
          'token': 'must-never-be-imported'},
         {'id': 'employee-two', 'name': '同名员工', 'email': '', 'emails': [], 'active': True}]


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tables = {'coo_party': [], 'coo_party_identity': [],
                       'md_customer': [{'id': 'rec_customer', 'short_name': '客户甲', 'active': True}],
                       'md_supplier': [{'id': 'rec_supplier', 'name': '供应商甲', 'email': 'vendor@example.invalid', 'active': False}]}
        self.read = patch.object(importer.task_board, 'read_table', side_effect=lambda table: copy.deepcopy(self.tables[table])).start()
        self.saved = []
        self.write = patch.object(importer.repository, 'upsert_party', side_effect=self.upsert).start()
        self.clock = patch.object(importer, '_now', return_value='2026-11-13T01:00:00Z').start()
        self.addCleanup(patch.stopall)

    def upsert(self, party, identities, actor, operation_id):
        self.saved.append(copy.deepcopy((party, identities, actor, operation_id)))
        schema.party(party, identities)
        existing = next((row for row in self.tables['coo_party'] if row['id'] == party['id']), None)
        if existing:
            existing.update(copy.deepcopy(party))
        else:
            self.tables['coo_party'].append(copy.deepcopy(party))
        for identity in identities:
            key = (party['id'], identity['channel'], identity['namespace'], identity['external_id'])
            old = next((row for row in self.tables['coo_party_identity'] if
                        (row['party_id'], row['channel'], row['namespace'], row['external_id']) == key), None)
            if not old:
                self.tables['coo_party_identity'].append({'id': operation_id + identity['channel'] + identity['external_id'],
                                                         'party_id': party['id'], **copy.deepcopy(identity)})
        return {'success': True, 'party': copy.deepcopy(party),
                'identities': [copy.deepcopy(row) for row in self.tables['coo_party_identity'] if row['party_id'] == party['id']]}

    def test_same_names_are_separate_and_organization_email_never_becomes_employee(self):
        result = importer.sync_registry(ACTOR, USERS)
        self.assertTrue(result['success'])
        self.assertEqual(len(result['changed']), 4)
        employees = [p for p in result['parties'] if p['kind'] == 'employee']
        self.assertEqual(len(employees), 2)
        self.assertNotEqual(employees[0]['id'], employees[1]['id'])
        emails = [i['external_id'] for i in self.tables['coo_party_identity'] if i['channel'] == 'email']
        self.assertEqual(sorted(emails), ['alias@example.com', 'one@example.com'])
        self.assertNotIn('vendor@example.invalid', emails)
        self.assertFalse(next(p for p in result['parties'] if p['kind'] == 'supplier')['active'])
        self.assertEqual(employees[0]['profile'], {'roles': ['quality'], 'job_title': '源目录登记岗位'})
        self.assertNotIn('responsibilities', employees[0]['profile'])
        self.assertNotIn('must-never-be-imported', str(self.saved))

    def test_repeat_unchanged_registry_performs_no_writes_even_with_new_poll_time(self):
        first = importer.sync_registry(ACTOR, USERS)
        saved = len(self.saved)
        self.clock.return_value = '2026-11-14T01:00:00Z'
        second = importer.sync_registry(ACTOR, USERS)
        self.assertEqual(second['changed'], [])
        self.assertEqual(set(second['unchanged']), set(first['changed']))
        self.assertEqual(len(self.saved), saved)
        self.assertEqual(len(self.tables['coo_party']), 4)

    def test_changed_display_name_preserves_original_party_and_channel_ids(self):
        first = importer.sync_registry(ACTOR, USERS)
        original = next(p for p in first['parties'] if p['external_key'] == 'directory:employee-one')
        changed = copy.deepcopy(USERS); changed[0]['name'] = '登记新名称'
        second = importer.sync_registry(ACTOR, changed)
        self.assertEqual(second['changed'], [original['id']])
        self.assertEqual(len(self.tables['coo_party']), 4)

    def test_owner_role_only_resolves_one_active_verified_directory_employee(self):
        parties = importer.sync_registry(ACTOR, USERS)['parties']
        self.assertTrue(importer.owner_roles(TASK, parties)['unresolved'])
        parties[1]['active'] = False
        roles = importer.owner_roles(TASK, parties)
        self.assertFalse(roles['unresolved'])
        self.assertEqual(roles['roles'][0]['role'], 'owner')
        self.assertTrue(importer.owner_roles({**TASK, 'owner': '供应商甲'}, parties)['unresolved'])

    def test_duplicate_stable_directory_ids_reject(self):
        with self.assertRaises(schema.MatterError):
            importer.sync_registry(ACTOR, USERS + [USERS[0]])
        self.assertEqual(self.saved, [])

    def test_unknown_profile_fields_are_rejected_without_inventing_hr_data(self):
        users = copy.deepcopy(USERS); users[0]['profile'] = {'salary': 'not-supported'}
        with self.assertRaises(schema.MatterError):
            importer.sync_registry(ACTOR, users)
        self.assertEqual(self.saved, [])

    def test_full_legal_name_is_used_and_unnamed_legacy_rows_are_warnings(self):
        self.tables['md_supplier'].extend([
            {'id': 'supplier-full', 'name': ' ', 'full_name': '原件登记供应商全称', 'active': True},
            {'id': 'supplier-unnamed', 'name': None, 'full_name': None}])
        result = importer.sync_registry(ACTOR, USERS)
        self.assertTrue(result['success'])
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['invalid'], [{'table': 'md_supplier', 'record_id': 'supplier-unnamed',
                                             'reason': 'missing original ID or name'}])
        self.assertEqual(next(p for p in result['parties'] if p['external_key'] == 'md_supplier:supplier-full')['display_name'],
                         '原件登记供应商全称')


class ProgressImportTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        patch.object(importer.repository, 'imported_events', return_value=[]).start()
        def append(number, event, actor, operation):
            schema.event(event)
            self.calls.append(copy.deepcopy((number, event, actor, operation)))
            return {'event': {'id': operation}}
        patch.object(importer.repository, 'append_event', side_effect=append).start()
        self.addCleanup(patch.stopall)

    def test_meeting_report_retains_original_passage_link_and_sharing_message(self):
        url = 'https://example.feishu.cn/docx/AB123'
        source = {'channel': 'feishu', 'source_id': 'doc-passage:' + 'a' * 64,
                  'uri': url, 'message_id': 'om_share'}
        entry = {'kind': 'progress', 'text': '已完成优化', 'evidence': '卓胜已完成优化', 'source': source}
        importer.import_progress([TASK], [{'id': 'row', 'ref': TASK['task_no'], 'history': [entry]}], ACTOR)
        event = self.calls[0][1]
        self.assertEqual(event['kind'], 'imported_progress')
        self.assertEqual(event['source']['uri'], url)
        report = event['payload']['reports'][0]['report']
        self.assertEqual(report['evidence'], entry['evidence'])
        self.assertEqual(report['source_provenance'], source)

    def test_exact_reference_source_times_and_legacy_registration_are_preserved(self):
        before = copy.deepcopy(TASK)
        rows = [{'id': 'row-one', 'ref': TASK['task_no'], 'owner_name': '旧负责人', 'history': [
            {'kind': 'progress', 'text': '已发标准', 'by': '原汇报人', 'at': '2026-11-12T01:00:00Z',
             'waiting_on': '现场验证', 'source': {'channel': 'feishu', 'source_id': 'om_real',
                                                'occurred_at': '2026-11-11T09:00:00+08:00', 'actor_name': '真实发言人'}},
            {'kind': 'close', 'by': '旧AI', 'at': '2026-11-12T02:00:00Z', 'evidence': '旧模型认为完成'}]},
                {'id': 'unrelated', 'ref': TASK['task_no'] + '-suffix', 'history': [{'kind': 'progress', 'text': '不应匹配'}]}]
        result = importer.import_progress([TASK], rows, ACTOR)
        self.assertTrue(result['success'])
        self.assertEqual(TASK, before)
        self.assertEqual(TASK['status'], 'done')
        sourced = next(c[1] for c in self.calls if c[1]['kind'] == 'imported_progress')
        self.assertTrue(sourced['source']['source_id'].startswith('legacy-report:'))
        self.assertEqual(sourced['payload']['reports'][0]['report']['source_provenance']['source_id'], 'om_real')
        self.assertEqual(sourced['occurred_at'], '2026-11-11T09:00:00+08:00')
        self.assertEqual(sourced['payload']['reports'][0]['original_recorded_at'], '2026-11-12T01:00:00Z')
        self.assertEqual(sourced['payload']['reports'][0]['original_actor'], '原汇报人')
        legacy = next(c[1] for c in self.calls if c[1]['kind'] == 'legacy_note')
        self.assertIsNone(legacy['occurred_at'])
        self.assertNotIn('trusted_observation', str(self.calls))
        self.assertEqual(result['skipped'], ['unrelated'])

    def test_reimport_produces_identical_operation_and_source_ids(self):
        rows = [{'id': 'row-one', 'ref': TASK['task_no'], 'history': [{'kind': 'progress', 'at': '2026-11-12T01:00:00Z', 'text': '原文'}]}]
        importer.import_progress([TASK], rows, ACTOR)
        first = self.calls[-1]
        importer.import_progress([TASK], copy.deepcopy(rows), ACTOR)
        self.assertEqual(self.calls[-1], first)

    def test_duplicate_reports_are_deduplicated_but_new_reports_from_same_message_are_separate(self):
        event = {'kind': 'progress', 'text': '报告一', 'source': {'channel': 'feishu', 'source_id': 'om_one'}}
        rows = [{'id': 'row-one', 'ref': TASK['task_no'], 'history': [event, event, {**event, 'text': '报告二'}]}]
        importer.import_progress([TASK], rows, ACTOR)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.calls[0][1]['payload']['reports']), 1)
        self.assertNotEqual(self.calls[0][1]['source']['source_id'], self.calls[1][1]['source']['source_id'])
        self.assertEqual(self.calls[0][1]['kind'], 'imported_progress')

    def test_existing_group_is_preserved_and_only_missing_report_is_appended_across_restarts(self):
        first = {'kind': 'progress', 'text': '报告一', 'source': {'channel': 'feishu', 'source_id': 'om_one'}}
        rows = [{'id': 'row-one', 'ref': TASK['task_no'], 'history': [first]}]
        importer.import_progress([TASK], rows, ACTOR)
        event = copy.deepcopy(self.calls[0][1]); event['source']['source_id'] = 'om_one'
        stored = [{'id': 'original-group', 'task_no': TASK['task_no'], **event}]
        before = copy.deepcopy(stored)
        def append(number, event, actor, key):
            if any(e['source'] == event['source'] for e in stored):
                raise schema.MatterError('Source event reused with different content')
            stored.append({'id': key, 'task_no': number, **copy.deepcopy(event)})
            return {'event': {'id': key}}
        rows[0]['history'].append({**first, 'text': '报告二'})
        with patch.object(importer.repository, 'imported_events', side_effect=lambda _: copy.deepcopy(stored)), \
                patch.object(importer.repository, 'append_event', side_effect=append) as write:
            self.assertTrue(importer.import_progress([TASK], rows, ACTOR)['success'])
            self.assertTrue(importer.import_progress([TASK], list(reversed(rows)), {**ACTOR, 'name': '新登记名'})['success'])
            self.assertEqual(write.call_count, 1)
        self.assertEqual(stored[0], before[0])
        self.assertEqual(len(stored), 2)

    def test_failed_report_does_not_prevent_other_tasks_history_from_importing(self):
        rows = [{'id': str(i), 'ref': t, 'history': [{'text': str(i)}]}
                for i, t in enumerate([TASK['task_no'], 'T-20261113-002'])]
        with patch.object(importer.repository, 'append_event', side_effect=[schema.MatterError('rejected'), {'event': {'id': 'ok'}}]):
            result = importer.import_progress([TASK, {'task_no': 'T-20261113-002'}], rows, ACTOR)
        self.assertEqual(result['errors'][0]['task_no'], TASK['task_no'])
        self.assertEqual(result['imported'][0]['task_no'], 'T-20261113-002')

    def test_unknown_or_invalid_source_is_legacy_and_conflicts_are_reported(self):
        rows = [{'id': 'row-one', 'ref': TASK['task_no'], 'history': [
            {'kind': 'progress', 'text': '旧总结', 'source': {'channel': 'feishu', 'source_id': 'fake'}}, 'bad']}]
        result = importer.import_progress([TASK], rows, ACTOR)
        self.assertFalse(result['success'])
        self.assertEqual(self.calls[0][1]['kind'], 'legacy_note')
        with patch.object(importer.repository, 'append_event', side_effect=schema.MatterError('source conflict')):
            result = importer.import_progress([TASK], rows[:1], ACTOR)
            self.assertEqual(result['errors'][0]['error'], 'source conflict')


class DirectoryChannelTests(unittest.TestCase):
    def setUp(self):
        self.party = {'id': '22222222-2222-4222-8222-222222222222', 'kind': 'employee',
                      'external_key': 'directory:employee-one', 'display_name': '同名员工', 'active': True,
                      'profile': {'roles': ['quality'], 'job_title': '真实岗位'},
                      'source': {'system': 'directory', 'record_id': 'employee-one', 'verified_at': '2026-11-13T01:00:00Z'}}
        self.links = []
        patch.object(importer.store, 'ok', return_value=True).start()
        self.read = patch.object(importer.store, 'select', side_effect=lambda table, params:
            [copy.deepcopy(self.party)] if table == 'coo_party' else copy.deepcopy(self.links)).start()
        def upsert(party, identities, actor, operation):
            self.links = [{**identities[0], 'id': operation, 'party_id': self.party['id']}]
            return {'success': True, 'party': self.party, 'identities': self.links}
        self.write = patch.object(importer.repository, 'upsert_party', side_effect=upsert).start()
        self.addCleanup(patch.stopall)

    def link(self):
        return importer.link_directory_identity(ACTOR, 'employee-one', 'wecom', 'wecom-bot:real-bot', 'real-user')

    def test_real_channel_binding_keeps_profile_and_other_fields_and_reuses_repeat(self):
        result = self.link()
        self.assertFalse(result['reused'])
        self.assertEqual(result['party']['profile']['job_title'], '真实岗位')
        self.assertEqual(result['identity']['source']['record_id'], 'employee-one')
        payload = self.write.call_args.args[0]
        self.assertNotIn('profile', payload)
        self.assertNotIn('active', payload)
        self.assertTrue(self.link()['reused'])
        self.write.assert_called_once()
        query = self.read.call_args_list[0].args[1]
        self.assertEqual(query['external_key'], 'eq.directory:employee-one')
        self.assertNotIn('display_name', query)

    def test_conflicting_channel_or_unknown_employee_cannot_be_reassigned(self):
        self.links = [{'party_id': 'another-person'}]
        with self.assertRaisesRegex(schema.MatterError, 'another registered party'):
            self.link()
        self.write.assert_not_called()
        self.links = []
        self.party['source']['record_id'] = 'different-directory-id'
        with self.assertRaisesRegex(schema.MatterError, 'source does not match'):
            self.link()
        self.write.assert_not_called()


if __name__ == '__main__':
    unittest.main()
