"""Standard releases align pending lots while preserving evidence and finalized reports."""
import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import iqc_api
from iqc_standard_snapshot import conditional_update, fingerprint, has_evidence, update_info


ITEM = {'category': '电气', 'item': 'L(uH) 2-3', 'unit': 'uH', 'pin': '2-3',
        'lower': 10, 'upper': 12, 'nominal': '11', 'tol_type': '±值', 'tol_val': '1',
        'vl': 'II', 'judge': '计量'}


def standard(code='ZB-1', version='1.2', **changes):
    return {'id': code, 'scope_type': 'material', 'scope_key': code, 'version': version,
            'items': [{**ITEM, **changes}], 'spec_refs': ['SOAI-QS-001 §8.1'], 'sheet_token': 'sheet'}


def inspection(identity='lot', code='ZB-1', version='1.1', **changes):
    snap = iqc_api._snapshot_from_standard(standard(code, version), 1)
    return {'id': identity, 'iqc_no': identity, 'material_code': code, 'qty': 1,
            'status': '待检', **snap, **changes}


class Query:
    def __init__(self, db, table):
        self.db, self.table_name = db, table
        self.filters, self.change, self.window = [], None, None

    def select(self, *args):
        return self

    def eq(self, key, value):
        if key in ('checks', 'sampling', 'photos', 'files') and isinstance(value, str):
            value = json.loads(value)
        if key == 'spec_refs' and isinstance(value, str):
            value = json.loads('[' + value[1:-1] + ']')
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def is_(self, key, value):
        self.filters.append(lambda row: row.get(key) is None)
        return self

    def in_(self, key, values):
        self.filters.append(lambda row: row.get(key) in values)
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, count):
        self.window = (0, count)
        return self

    def range(self, start, end):
        self.window = (start, end + 1)
        return self

    def update(self, changes):
        self.change = copy.deepcopy(changes)
        return self

    def execute(self):
        if self.change is not None and self.db.before_update:
            hook, self.db.before_update = self.db.before_update, None
            hook(self.db)
        rows = [r for r in self.db.tables.get(self.table_name, []) if all(f(r) for f in self.filters)]
        if self.window:
            rows = rows[slice(*self.window)]
        if self.change is not None:
            self.db.writes.append((self.table_name, copy.deepcopy(self.change), len(rows)))
            for row in rows:
                row.update(copy.deepcopy(self.change))
        return SimpleNamespace(data=copy.deepcopy(rows))


class DB:
    def __init__(self, inspections=(), standards=()):
        self.tables = {'iqc_inspection': copy.deepcopy(list(inspections)),
                       'iqc_standard': copy.deepcopy(list(standards))}
        self.before_update, self.writes = None, []
        self.storage = Storage()

    def table(self, name):
        return Query(self, name)

    def rpc(self, name, params):
        assert name == 'iqc_update_if_unchanged'
        assert {'status', 'checks'} <= set(params['p_expected'])
        query = Query(self, 'iqc_inspection').update(params['p_changes']).eq('id', params['p_id'])
        for key, value in params['p_expected'].items():
            query.eq(key, value)
        return query


class Storage:
    def __init__(self):
        self.objects = {}
        self.fail_upload = False
        self.corrupt_download = False

    def from_(self, bucket):
        assert bucket == 'tech-docs'
        return self

    def upload(self, path, raw, options):
        if self.fail_upload:
            raise RuntimeError('archive unavailable')
        assert path not in self.objects
        self.objects[path] = raw

    def download(self, path):
        return b'corrupt' if self.corrupt_download else self.objects[path]

    def get_public_url(self, path):
        return 'https://storage.example.invalid/' + path


class SnapshotTests(unittest.TestCase):
    def test_fingerprint_ignores_measurements_and_explicit_verdicts(self):
        original = inspection()
        edited = copy.deepcopy(original)
        edited['checks'][0].update(samples=['0'], value=0, evidence_status='not_applicable', **{'pass': False})
        self.assertEqual(fingerprint(original), fingerprint(edited))

    def test_same_version_changed_limits_are_an_update(self):
        row = inspection(version='1.2')
        latest = iqc_api._snapshot_from_standard(standard(upper=15), 1)
        info = update_info(row, latest)
        self.assertTrue(info['changed'])
        self.assertTrue(info['can_reapply'])
        self.assertEqual(info['current'], info['latest'])

    def test_real_evidence_including_zero_and_false_allows_archived_alignment(self):
        for change in ({'samples': [0]}, {'samples': ['0']}, {'value': 0}, {'value': False},
                       {'pass': False}, {'pass': True}, {'evidence_status': 'not_applicable'},
                       {'evidence_status': 'pending_spec'}, {'evidence_status': 'supplier_report'},
                       {'evidence_note': '已查看报告'}, {'src_key': 'Lx_2-3(uH)'}):
            with self.subTest(change=change):
                row = inspection()
                row['checks'][0].update(change)
                self.assertTrue(has_evidence(row))
                self.assertTrue(update_info(row, iqc_api._snapshot_from_standard(standard(), 1))['can_reapply'])

    def test_blank_input_cells_do_not_count_as_measurements(self):
        row = inspection()
        row['checks'][0].update(samples=['', '  ', None], value='', **{'pass': None})
        self.assertFalse(has_evidence(row))

    def test_disposition_and_uploaded_evidence_are_protected(self):
        for field, value in [('accepted_qty', 0), ('rejected_qty', 0), ('result', '完全合格'),
                             ('photos', ['photo']), ('files', [{'file_url': 'report'}])]:
            with self.subTest(field=field):
                self.assertTrue(has_evidence(inspection(**{field: value})))

    def test_conditional_write_rejects_concurrent_measurement_and_status(self):
        for change in ({'status': '已完成'}, {'checks': [{**ITEM, 'samples': ['11']}]}):
            with self.subTest(change=change):
                original = inspection()
                db = DB([original])
                db.before_update = lambda db: db.tables['iqc_inspection'][0].update(change)
                self.assertIsNone(conditional_update(db, original, {'standard_version': '1.2'}))
                self.assertEqual(db.tables['iqc_inspection'][0]['standard_version'], '1.1')

    def test_shared_template_refreshes_all_pending_lots_and_preserves_finalized_history(self):
        empty = inspection('empty')
        filled = inspection('filled')
        filled['checks'][0]['samples'] = ['0']
        done = inspection('done', status='已完成')
        inbound = inspection('inbound', status='已入库')
        other_material = inspection('other-material', 'ZB-2')
        unrelated = inspection('unrelated', 'ZB-3')
        db = DB([empty, filled, done, inbound, other_material, unrelated])
        stats = iqc_api._refresh_pending_inspections(db, [standard(), standard('ZB-2')])
        self.assertEqual((stats['refreshed'], stats['archived']), (3, 3))
        by_id = {r['id']: r for r in db.tables['iqc_inspection']}
        self.assertEqual(by_id['empty']['standard_version'], '1.2')
        self.assertEqual(by_id['filled']['checks'][0]['samples'], ['0'])
        self.assertEqual(by_id['filled']['standard_version'], '1.2')
        receipt = by_id['filled']['files'][0]
        original_snapshot = json.loads(db.storage.objects[receipt['path']])['before_snapshot']
        self.assertEqual(original_snapshot['checks'], filled['checks'])
        for original in (done, inbound, unrelated):
            self.assertEqual(by_id[original['id']], original)

    def test_refresh_counts_concurrent_conflict_without_losing_samples(self):
        row = inspection()
        db = DB([row])
        db.before_update = lambda db: db.tables['iqc_inspection'][0]['checks'][0].update(samples=['11'])
        stats = iqc_api._refresh_pending_inspections(db, [standard()])
        self.assertEqual(stats['conflicts'], 1)
        self.assertEqual(db.tables['iqc_inspection'][0]['checks'][0]['samples'], ['11'])


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.row = inspection()
        self.db = DB([self.row], [standard()])
        self.patcher = patch.object(iqc_api, '_sb', return_value=self.db)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def call(self, function, body=None, **kwargs):
        with self.app.test_request_context(json=body):
            response = function(**kwargs)
        if isinstance(response, tuple):
            return response[0].get_json(), response[1]
        return response.get_json(), response.status_code

    def test_detail_refreshes_empty_lot_and_returns_snapshot_info(self):
        body, code = self.call(iqc_api.iqc_detail, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertEqual(body['inspection']['standard_version'], '1.2')
        self.assertEqual(body['inspection']['standard_fingerprint'], body['standard_update']['fingerprint'])
        self.assertFalse(body['standard_update']['changed'])

    def test_detail_preserves_completed_lots(self):
        for status in ('已完成', '已入库'):
            with self.subTest(status=status):
                row = inspection(status=status)
                row['checks'][0]['samples'] = ['11']
                self.db.tables['iqc_inspection'] = [copy.deepcopy(row)]
                body, code = self.call(iqc_api.iqc_detail, iqc_id='lot')
                self.assertEqual(code, 200)
                self.assertEqual(body['inspection']['standard_version'], '1.1')
                self.assertTrue(body['standard_update']['changed'])
                self.assertFalse(body['standard_update']['can_reapply'])
                self.assertEqual(self.db.tables['iqc_inspection'][0], row)

    def test_detail_aligns_filled_pending_lot_with_archived_original(self):
        self.db.tables['iqc_inspection'][0]['checks'][0].update(samples=['11'], **{'pass': True})
        body, code = self.call(iqc_api.iqc_detail, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertFalse(body['standard_update']['changed'])
        self.assertEqual(body['inspection']['checks'][0]['samples'], ['11'])
        self.assertTrue(body['inspection']['checks'][0]['pass'])
        self.assertEqual(len(body['inspection']['files']), 1)

    def test_detail_does_not_overwrite_concurrent_measurement(self):
        self.db.before_update = lambda db: db.tables['iqc_inspection'][0]['checks'][0].update(samples=['11'])
        body, code = self.call(iqc_api.iqc_detail, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertEqual(body['inspection']['checks'][0]['samples'], ['11'])
        self.assertEqual(body['inspection']['standard_version'], '1.1')

    def test_list_discloses_latest_version_without_rewriting_history(self):
        body, code = self.call(iqc_api.iqc_list)
        self.assertEqual(code, 200)
        self.assertEqual(body['items'][0]['standard_update']['latest'], '1.2')
        self.assertTrue(body['items'][0]['standard_update']['can_reapply'])
        self.assertEqual(self.db.writes, [])

    def test_reapply_rejects_stale_request(self):
        body, code = self.call(iqc_api.iqc_reapply_standard,
                               {'standard_fingerprint': 'wrong'}, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertFalse(body['success'])
        self.assertEqual(self.db.writes, [])

    def test_reapply_retains_explicit_false_and_zero_evidence(self):
        for change in ({'pass': False}, {'value': 0}):
            row = inspection()
            row['checks'][0].update(change)
            self.db.tables['iqc_inspection'] = [row]
            body, code = self.call(iqc_api.iqc_reapply_standard, {}, iqc_id='lot')
            self.assertEqual(code, 200)
            updated = self.db.tables['iqc_inspection'][0]
            for key, value in change.items():
                self.assertEqual(updated['checks'][0][key], value)
            self.assertEqual(len(updated['files']), 1)

    def test_archive_failure_or_corruption_does_not_modify_inspection(self):
        for flag in ('fail_upload', 'corrupt_download'):
            with self.subTest(flag=flag):
                setattr(self.db.storage, flag, True)
                before = copy.deepcopy(self.db.tables['iqc_inspection'][0])
                body, code = self.call(iqc_api.iqc_reapply_standard, {}, iqc_id='lot')
                self.assertEqual(code, 500)
                self.assertFalse(body['success'])
                self.assertEqual(self.db.tables['iqc_inspection'][0], before)
                self.assertEqual(self.db.writes, [])
                setattr(self.db.storage, flag, False)

    def test_repeated_reapply_does_not_create_duplicate_archive(self):
        self.call(iqc_api.iqc_reapply_standard, {}, iqc_id='lot')
        count = len(self.db.storage.objects)
        body, code = self.call(iqc_api.iqc_reapply_standard, {}, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertEqual(len(self.db.storage.objects), count)
        self.assertEqual(len(self.db.tables['iqc_inspection'][0]['files']), 1)

    def test_reapply_accepts_matching_fingerprint(self):
        body, code = self.call(iqc_api.iqc_reapply_standard,
                               {'standard_fingerprint': fingerprint(self.row)}, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertEqual(body['standard_version'], '1.2')
        self.assertEqual(body['standard_fingerprint'], fingerprint(self.db.tables['iqc_inspection'][0]))

    def complete_body(self, **changes):
        self.db.tables['iqc_standard'] = [standard(version=self.row['standard_version'])]
        checks = copy.deepcopy(self.row['checks'])
        checks[0].update(samples=['11'], **{'pass': True})
        return {'result': '完全合格', 'inspector': 'test@example.invalid',
                'accepted_qty': 1, 'rejected_qty': 0, 'checks': checks,
                'standard_fingerprint': fingerprint(self.row), **changes}

    def test_complete_blocks_old_open_page_after_standard_refresh(self):
        old = self.complete_body()
        self.db.tables['iqc_standard'] = [standard(upper=13)]
        self.db.tables['iqc_inspection'][0].update(iqc_api._snapshot_from_standard(standard(upper=13), 1))
        body, code = self.call(iqc_api.iqc_complete, old, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertIn('快照', body['error'])
        self.assertEqual(self.db.writes, [])

    def test_complete_checks_criteria_even_for_client_without_fingerprint(self):
        payload = self.complete_body()
        payload.pop('standard_fingerprint')
        payload['checks'][0]['upper'] = 999
        body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertIn('规格', body['error'])
        self.assertEqual(self.db.writes, [])

    def test_complete_matching_snapshot_keeps_criteria_and_records_results(self):
        body, code = self.call(iqc_api.iqc_complete, self.complete_body(), iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertTrue(body['success'])
        row = self.db.tables['iqc_inspection'][0]
        self.assertEqual(row['status'], '已完成')
        self.assertEqual(row['standard_version'], '1.1')
        self.assertEqual(row['checks'][0]['samples'], ['11'])

    def test_complete_does_not_overwrite_concurrent_import(self):
        self.db.before_update = lambda db: db.tables['iqc_inspection'][0]['checks'][0].update(samples=['10'])
        body, code = self.call(iqc_api.iqc_complete, self.complete_body(), iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertFalse(body['success'])
        self.assertEqual(self.db.tables['iqc_inspection'][0]['checks'][0]['samples'], ['10'])

    def test_completion_conflict_has_no_quality_issue_or_notification_side_effect(self):
        payload = self.complete_body(result='不合格', accepted_qty=0, rejected_qty=1)
        payload['checks'][0]['pass'] = False
        self.db.before_update = lambda db: db.tables['iqc_inspection'][0].update(status='已入库')
        with patch.object(iqc_api, '_gen_issue_no', return_value='QI-TEST'), \
                patch.object(iqc_api, '_insert_drop_missing') as create, \
                patch.dict(sys.modules, {'quality_issue_doc': SimpleNamespace(ensure_doc_safe=lambda *args: self.fail('notification'))}):
            body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertFalse(body['success'])
        create.assert_not_called()

    def test_failed_inspection_creates_issue_after_committing_its_snapshot(self):
        payload = self.complete_body(result='不合格', accepted_qty=0, rejected_qty=1)
        payload['checks'][0]['pass'] = False
        calls = []

        def create(*args):
            self.assertEqual(self.db.tables['iqc_inspection'][0]['status'], '已完成')
            self.assertEqual(self.db.tables['iqc_inspection'][0]['issue_no'], 'QI-TEST')
            calls.append('issue')

        with patch.object(iqc_api, '_gen_issue_no', return_value='QI-TEST'), \
                patch.object(iqc_api, '_infer_product_code', return_value=None), \
                patch.object(iqc_api, '_insert_drop_missing', side_effect=create), \
                patch.dict(sys.modules, {'quality_issue_doc': SimpleNamespace(ensure_doc_safe=lambda *args: calls.append('notify'))}):
            body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertTrue(body['success'])
        self.assertEqual(calls, ['issue', 'notify'])

    def test_quality_issue_insert_failure_restores_original_inspection(self):
        payload = self.complete_body(result='不合格', accepted_qty=0, rejected_qty=1)
        payload['checks'][0]['pass'] = False
        with patch.object(iqc_api, '_gen_issue_no', return_value='QI-TEST'), \
                patch.object(iqc_api, '_infer_product_code', return_value=None), \
                patch.object(iqc_api, '_insert_drop_missing', side_effect=RuntimeError('insert failed')), \
                patch.dict(sys.modules, {'quality_issue_doc': SimpleNamespace(ensure_doc_safe=lambda *args: self.fail('notification'))}):
            body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 500)
        self.assertFalse(body['success'])
        self.assertTrue(body['inspection_rolled_back'])
        restored = self.db.tables['iqc_inspection'][0]
        for key, value in self.row.items():
            self.assertEqual(restored[key], value)
        self.assertIsNone(restored['result'])
        self.assertIsNone(restored['completed_at'])
        self.assertIsNone(restored['issue_no'])

    def test_insert_committed_before_response_failure_is_not_repeated(self):
        payload = self.complete_body(result='不合格', accepted_qty=0, rejected_qty=1)
        payload['checks'][0]['pass'] = False
        calls = []

        def insert(db, table, row):
            self.db.tables.setdefault('quality_issue', []).append(copy.deepcopy(row))
            calls.append('insert')
            raise RuntimeError('response lost after commit')

        with patch.object(iqc_api, '_gen_issue_no', return_value='QI-TEST'), \
                patch.object(iqc_api, '_infer_product_code', return_value=None), \
                patch.object(iqc_api, '_insert_drop_missing', side_effect=insert), \
                patch.dict(sys.modules, {'quality_issue_doc': SimpleNamespace(ensure_doc_safe=lambda *args: calls.append('notify'))}):
            body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertTrue(body['success'])
        self.assertEqual(calls, ['insert', 'notify'])
        self.assertEqual(len(self.db.tables['quality_issue']), 1)
        self.assertEqual(self.db.tables['iqc_inspection'][0]['status'], '已完成')

    def test_retry_repairs_missing_quality_issue_with_the_existing_number(self):
        self.db.tables['iqc_inspection'][0]['issue_no'] = 'QI-EXISTING'
        payload = self.complete_body(result='不合格', accepted_qty=0, rejected_qty=1)
        payload['checks'][0]['pass'] = False
        with patch.object(iqc_api, '_gen_issue_no') as generate, \
                patch.object(iqc_api, '_infer_product_code', return_value=None), \
                patch.object(iqc_api, '_insert_drop_missing') as insert, \
                patch.dict(sys.modules, {'quality_issue_doc': SimpleNamespace(ensure_doc_safe=lambda *args: None)}):
            body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertEqual(body['issue_no'], 'QI-EXISTING')
        generate.assert_not_called()
        self.assertEqual(insert.call_args.args[2]['issue_no'], 'QI-EXISTING')

    def test_unknown_issue_outcome_returns_recovery_state_without_success(self):
        payload = self.complete_body(result='不合格', accepted_qty=0, rejected_qty=1)
        payload['checks'][0]['pass'] = False
        with patch.object(iqc_api, '_gen_issue_no', return_value='QI-TEST'), \
                patch.object(iqc_api, '_infer_product_code', return_value=None), \
                patch.object(iqc_api, '_insert_drop_missing', side_effect=RuntimeError('lost response')), \
                patch.object(iqc_api, '_quality_issue_exists', side_effect=RuntimeError('read unavailable')):
            body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 500)
        self.assertFalse(body['success'])
        self.assertTrue(body['recovery_required'])
        self.assertEqual(body['issue_no'], 'QI-TEST')

    def test_failed_issue_rollback_does_not_overwrite_a_concurrent_edit(self):
        payload = self.complete_body(result='不合格', accepted_qty=0, rejected_qty=1)
        payload['checks'][0]['pass'] = False

        def insert(*args):
            self.db.tables['iqc_inspection'][0]['checks'][0]['samples'] = ['12']
            raise RuntimeError('insert failed')

        with patch.object(iqc_api, '_gen_issue_no', return_value='QI-TEST'), \
                patch.object(iqc_api, '_infer_product_code', return_value=None), \
                patch.object(iqc_api, '_insert_drop_missing', side_effect=insert):
            body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertFalse(body['success'])
        self.assertTrue(body['recovery_required'])
        self.assertEqual(self.db.tables['iqc_inspection'][0]['checks'][0]['samples'], ['12'])

    def test_import_rejects_stale_page_before_reading_test_records(self):
        body, code = self.call(iqc_api.iqc_import_tests,
                               {'record_ids': ['record'], 'standard_fingerprint': 'wrong'}, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertFalse(body['success'])
        self.assertEqual(self.db.writes, [])

    def test_import_preserves_snapshot_and_cas_protects_samples(self):
        self.db.tables['iqc_standard'] = [standard(version=self.row['standard_version'])]
        self.db.tables['test_records'] = [{'id': 'record', 'timestamp': '2026-11-10',
                                         'items': {'Lx_2-3(uH)': 11}, 'overall': 'PASS'}]
        payload = {'record_ids': ['record'], 'standard_fingerprint': fingerprint(self.row)}
        body, code = self.call(iqc_api.iqc_import_tests, payload, iqc_id='lot')
        self.assertEqual(code, 200)
        self.assertEqual(body['checks'][0]['samples'], ['11.0'])
        self.assertEqual(body['standard_fingerprint'], fingerprint(self.row))
        self.db.before_update = lambda db: db.tables['iqc_inspection'][0].update(status='已完成')
        body, code = self.call(iqc_api.iqc_import_tests, payload, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertEqual(self.db.tables['iqc_inspection'][0]['status'], '已完成')

    def test_import_rejects_not_yet_aligned_published_standard(self):
        body, code = self.call(iqc_api.iqc_import_tests, {'record_ids': ['record']}, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertIn('现行标准', body['error'])
        self.assertEqual(self.db.writes, [])

    def test_complete_rejects_not_yet_aligned_published_standard(self):
        payload = self.complete_body()
        self.db.tables['iqc_standard'] = [standard(version='1.2')]
        body, code = self.call(iqc_api.iqc_complete, payload, iqc_id='lot')
        self.assertEqual(code, 409)
        self.assertIn('现行标准', body['error'])
        self.assertEqual(self.db.writes, [])

    def test_sync_returns_refresh_counts_for_linked_materials(self):
        std = self.db.tables['iqc_standard'][0]
        values = [['版本', '1.2'], [], [], [],
                  ['类别', '检验项', '单位', '条件', '标称', '误差类型', '误差值', 'VL', '判定', '备注'],
                  ['电气', 'L(uH) 2-3', 'uH', '', '11', '±值', '1', 'II', '计量', '']]
        replies = [SimpleNamespace(json=lambda: {'code': 0, 'data': {'sheets': [{'sheet_id': 'tab'}]}}),
                   SimpleNamespace(json=lambda: {'code': 0, 'data': {'valueRange': {'values': values}}})]
        with patch.object(iqc_api, '_feishu_tok', return_value='test'), patch.object(iqc_api._rq, 'get', side_effect=replies):
            body, code = self.call(iqc_api.iqc_standards_sync,
                                   {'scope_type': 'material', 'scope_key': std['scope_key']})
        self.assertEqual(code, 200)
        self.assertEqual(body['inspections']['refreshed'], 1)
        self.assertEqual(self.db.tables['iqc_inspection'][0]['standard_version'], '1.2')

    def test_sync_rejects_unrecognized_nonempty_judgment_mode_without_writing(self):
        values = [['版本', '1.3'], [], [], [],
                  ['类别', '检验项', '单位', '条件', '标称', '误差类型', '误差值', 'VL', '判定', '备注'],
                  ['电气', 'L(uH) 2-3', 'uH', '', '11', '±值', '1', 'II', '随意判断', '']]
        replies = [SimpleNamespace(json=lambda: {'code': 0, 'data': {'sheets': [{'sheet_id': 'tab'}]}}),
                   SimpleNamespace(json=lambda: {'code': 0, 'data': {'valueRange': {'values': values}}})]
        with patch.object(iqc_api, '_feishu_tok', return_value='test'), patch.object(iqc_api._rq, 'get', side_effect=replies):
            body, code = self.call(iqc_api.iqc_standards_sync,
                                   {'scope_type': 'material', 'scope_key': 'ZB-1'})
        self.assertEqual(code, 400)
        self.assertIn('计量或计数', body['error'])
        self.assertEqual(self.db.writes, [])

    def test_sync_makes_blank_judgment_defaults_explicit_in_items(self):
        values = [['版本', '1.3'], [], [], [],
                  ['类别', '检验项', '单位', '条件', '标称', '误差类型', '误差值', 'VL', '判定', '备注'],
                  ['电气', 'L(uH) 2-3', 'uH', '', '11', '±值', '1', 'II', '', ''],
                  ['外观', '外观检查', '', '', '', '目视', '', 'II', '', '']]
        replies = [SimpleNamespace(json=lambda: {'code': 0, 'data': {'sheets': [{'sheet_id': 'tab'}]}}),
                   SimpleNamespace(json=lambda: {'code': 0, 'data': {'valueRange': {'values': values}}})]
        with patch.object(iqc_api, '_feishu_tok', return_value='test'), patch.object(iqc_api._rq, 'get', side_effect=replies):
            body, code = self.call(iqc_api.iqc_standards_sync,
                                   {'scope_type': 'material', 'scope_key': 'ZB-1'})
        self.assertEqual(code, 200)
        self.assertEqual([item['judge'] for item in body['items']], ['计量', '计数'])

    def test_standard_configuration_list_includes_each_item_judgment_mode(self):
        body, code = self.call(iqc_api.iqc_standards)
        self.assertEqual(code, 200)
        configured = next(row for row in body['items'] if row['scope_key'] == 'ZB-1')
        self.assertEqual(configured['items'], self.db.tables['iqc_standard'][0]['items'])
        self.assertEqual(configured['items'][0]['judge'], '计量')


if __name__ == '__main__':
    unittest.main()
