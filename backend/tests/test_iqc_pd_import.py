"""PD imports retain original reports and use the latest non-demo test per serial."""
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import iqc_pd_import as pd
import iqc_api
import pdtest_api
from iqc_standard_snapshot import fingerprint


class Query:
    def __init__(self, db, table):
        self.db, self.table_name = db, table
        self.filters, self.orders = [], []
        self.fields, self.window, self.change = '*', None, None

    def select(self, fields='*', **kwargs):
        self.fields = fields
        return self

    def eq(self, key, value):
        if key in ('checks', 'sampling', 'photos', 'files') and isinstance(value, str):
            value = json.loads(value)
        if key == 'spec_refs' and isinstance(value, str):
            value = json.loads('[' + value[1:-1] + ']')
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def is_(self, key, value):
        assert value == 'null'
        self.filters.append(lambda row: row.get(key) is None)
        return self

    def in_(self, key, values):
        self.filters.append(lambda row: row.get(key) in values)
        return self

    def ilike(self, key, value):
        self.filters.append(lambda row: value.strip('%').lower() in str(row.get(key) or '').lower())
        return self

    def gte(self, key, value):
        self.filters.append(lambda row: (row.get(key) or '') >= value)
        return self

    def order(self, key, desc=False, **kwargs):
        self.orders.append((key, desc))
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
        rows = [row for row in self.db.tables.get(self.table_name, []) if all(f(row) for f in self.filters)]
        for key, desc in reversed(self.orders):
            rows.sort(key=lambda row: row.get(key) or '', reverse=desc)
        total = len(rows)
        if self.window:
            rows = rows[slice(*self.window)]
        if self.change is not None:
            self.db.writes.append((self.table_name, copy.deepcopy(self.change), len(rows)))
            for row in rows:
                row.update(copy.deepcopy(self.change))
        result = copy.deepcopy(rows)
        if self.fields != '*':
            names = self.fields.split(',')
            projected = []
            for row in result:
                output = {}
                for name in names:
                    if ':' in name:
                        alias, expression = name.split(':', 1)
                        keys = expression.split('->')
                        value = row
                        for key in keys:
                            value = value.get(key) if isinstance(value, dict) else None
                        output[alias] = value
                    elif name in row:
                        output[name] = row[name]
                projected.append(output)
            result = projected
        return SimpleNamespace(data=result, count=total)


class StorageBucket:
    def __init__(self, storage, bucket):
        self.storage, self.bucket = storage, bucket

    def upload(self, path, payload, file_options=None):
        options = copy.deepcopy(file_options or {})
        self.storage.uploads.append((self.bucket, path, options))
        if self.storage.fail_upload:
            raise RuntimeError('upload unavailable')
        assert options.get('upsert') in (False, 'false')
        key = (self.bucket, path)
        if key in self.storage.files:
            raise RuntimeError('immutable object already exists')
        assert isinstance(payload, (bytes, bytearray))
        self.storage.files[key] = bytes(payload)
        return SimpleNamespace(path=path)

    def download(self, path):
        self.storage.downloads.append((self.bucket, path))
        if self.storage.fail_download:
            raise RuntimeError('download unavailable')
        raw = self.storage.files[(self.bucket, path)]
        return raw + b'corrupt' if self.storage.corrupt_download else bytes(raw)


class Storage:
    def __init__(self):
        self.files, self.uploads, self.downloads = {}, [], []
        self.fail_upload = self.fail_download = self.corrupt_download = False

    def from_(self, bucket):
        return StorageBucket(self, bucket)


class DB:
    def __init__(self, inspection, runs=(), known_product=True):
        self.tables = {
            'iqc_inspection': [copy.deepcopy(inspection)],
            'pdtest_runs': copy.deepcopy(list(runs)),
            'product_project': ([{'id': 'project', 'part_no': 'P-22', 'product_name': '22kW'}]
                                if known_product else []),
            'bom_position': ([{'id': 'position', 'product_name': '22kW'}] if known_product else []),
            'bom_position_subitem': ([{'position_id': 'position', 'subitem_code': 'ZB-PD',
                                      'approval_status': '已承认'}] if known_product else []),
        }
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


def inspection(judge='计数', **changes):
    checks = [{'category': '电气', 'item': f'电感-{index}', 'judge': '计量',
               'unit': 'uH', 'lower': 0, 'upper': 1000, 'pass': True,
               'samples': [str(index + sample / 10) for sample in range(36)]}
              for index in range(13)]
    checks.append({'category': '耐压', 'item': '局部放电（PD）', 'pin': 'PIN2或3—PIN6或5',
                   'judge': judge, 'unit': 'pC', 'upper': 10, 'lower': None,
                   'vl': 'II', 'samples': [], 'pass': None})
    return {'id': 'inspection', 'iqc_no': 'IQC-TEST', 'material_code': 'ZB-PD',
            'status': '待检', 'qty': 36, 'accepted_qty': None, 'rejected_qty': None,
            'result': None, 'standard_version': '1.2', 'checks': checks,
            'spec_refs': [], 'sampling': {'II|计数': {'n': 12}, 'II|计量': {'n': 9}}, **changes}


def run(letter='a', serial='26AK00012', sequence=1, judgment='PASS', status='complete',
        product='P-22', pc=0.0, demo=False):
    timestamp = f'2026-11-10T10:{sequence:02d}:00+00:00'
    recipe = {'method': 3, 'stages': [{'stage': 1, 'voltage_v': 2100, 'frequency_hz': 50,
                                      'test_s': 7, 'pd_max_limit_pc': 10}]}
    return {'run_id': letter * 32, 'serial': serial, 'started_at': timestamp, 'ended_at': timestamp,
            'judgment': judgment, 'status': status, 'product_code': product, 'demo': demo,
            'pd_max_pc': pc, 'digest': letter * 64, 'method': 3, 'company': '智子',
            'line': 'PD', 'station': '工位1', 'sample_count': 5,
            'document': {'schema_version': 1, 'record': {'id': letter * 32, 'serial': serial,
                          'status': status, 'recipe': recipe,
                          'report': {'raw': 'immutable instrument output'}}}}


def body(row, ids, mode='replace', **changes):
    return {'run_ids': ids, 'standard_fingerprint': fingerprint(row), 'mode': mode,
            'confirm_test_conditions': True, **changes}


def stored(db):
    return db.tables['iqc_inspection'][0]


def pd_item(row):
    return row['checks'][13]


def manifest(db, row=None):
    reference = pd_item(row or stored(db))['source_manifest']
    raw = db.storage.files[(reference['bucket'], reference['path'])]
    return json.loads(raw.decode('utf-8'))


def source_records(db, row=None):
    return manifest(db, row)['source_records']


def rewrite_manifest(db, mutation):
    reference = pd_item(stored(db))['source_manifest']
    document = manifest(db)
    mutation(document)
    raw = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    db.storage.files[(reference['bucket'], reference['path'])] = raw
    reference['sha256'] = hashlib.sha256(raw).hexdigest()


def test_candidates_use_latest_fail_instead_of_earlier_pass():
    row = inspection()
    latest = run('b', sequence=2, judgment='FAIL', pc=40)
    db = DB(row, [run('a'), latest])
    result = pd.candidate_payload(db, row)
    assert result['success'] is True
    assert len(result['items']) == 1
    candidate = result['items'][0]
    assert candidate['run_id'] == latest['run_id']
    assert candidate['judgment'] == 'FAIL'
    assert candidate['pd_max_pc'] == 40
    assert candidate['retested'] is True
    assert candidate['run_count'] == 2
    assert candidate['importable'] is True
    assert db.writes == []


@pytest.mark.parametrize('status,judgment', [('interrupted', 'UNKNOWN'), ('error', 'UNKNOWN'),
                                            ('complete', 'UNKNOWN'), ('stop_unknown', 'UNKNOWN')])
def test_latest_incomplete_or_unknown_blocks_import_without_falling_back(status, judgment):
    row = inspection()
    old = run('a')
    latest = run('b', sequence=2, status=status, judgment=judgment)
    db = DB(row, [old, latest])
    candidate = pd.candidate_payload(db, row)['items'][0]
    assert candidate['run_id'] == latest['run_id']
    assert candidate['importable'] is False
    assert candidate['blocked_reason']
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [old['run_id']]))
    assert db.writes == []


def test_demo_runs_are_excluded_even_when_newer_than_real_run():
    row = inspection()
    real, demo = run('a'), run('b', sequence=2, judgment='FAIL', demo=True)
    db = DB(row, [real, demo])
    result = pd.candidate_payload(db, row)
    assert [r['run_id'] for r in result['items']] == [real['run_id']]
    assert result['items'][0]['run_count'] == 1
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [demo['run_id']]))


def test_counting_import_retains_original_evidence_and_all_existing_fqc_values():
    row = inspection()
    runs = [run('a'), run('b', serial='26AK00020', sequence=2, judgment='FAIL', pc=21.5)]
    db = DB(row, runs)
    original = copy.deepcopy(row)
    raw_runs = copy.deepcopy(db.tables['pdtest_runs'])
    result = pd.import_pd_tests(db, row, body(row, [r['run_id'] for r in runs]))
    assert result['success'] is True
    assert stored(db)['checks'][:13] == original['checks'][:13]
    assert sum(len(c['samples']) for c in stored(db)['checks'][:13]) == 468
    assert {key: stored(db)[key] for key in ('qty', 'accepted_qty', 'rejected_qty', 'result')} == {
        key: original[key] for key in ('qty', 'accepted_qty', 'rejected_qty', 'result')}
    target = pd_item(stored(db))
    assert sorted(target['samples']) == ['FAIL', 'PASS']
    assert target['pass'] is False
    assert 'source_records' not in target
    assert len(source_records(db)) == 2
    sources = {r['run_id']: r for r in source_records(db)}
    for source in runs:
        evidence = sources[source['run_id']]
        assert evidence['serial'] == source['serial']
        assert evidence['digest'] == source['digest']
        assert evidence['pd_max_pc'] == source['pd_max_pc']
        assert evidence['recipe'] == source['document']['record']['recipe']
        assert source['run_id'] in evidence['report_url']
    assert db.tables['pdtest_runs'] == raw_runs
    assert result['standard_fingerprint'] == fingerprint(row)


def test_only_latest_completed_run_for_each_serial_can_be_imported():
    row = inspection()
    old = run('a')
    latest = run('b', sequence=2, judgment='FAIL', pc=21)
    db = DB(row, [old, latest])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [old['run_id']]))
    result = pd.import_pd_tests(db, row, body(row, [latest['run_id']]))
    assert result['success'] is True
    assert pd_item(stored(db))['samples'] == ['FAIL']


@pytest.mark.parametrize('given', [None, '', 'stale'])
def test_fingerprint_is_required_and_must_match(given):
    row = inspection()
    record = run()
    db = DB(row, [record])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']], standard_fingerprint=given))
    assert db.writes == []


@pytest.mark.parametrize('status', ['已完成', '已入库'])
def test_finished_inspections_are_immutable(status):
    row = inspection(status=status)
    record = run()
    db = DB(row, [record])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    assert db.writes == []


def test_ambiguous_pd_item_is_rejected_instead_of_copying_to_multiple_fields():
    row = inspection()
    row['checks'].append(copy.deepcopy(pd_item(row)))
    db = DB(row, [run()])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, ['a' * 32]))
    assert db.writes == []


def test_pd_peak_is_not_imported_into_hipot_or_insulation_resistance():
    row = inspection()
    row['checks'][13].update(item='绝缘电阻（IR）')
    db = DB(row, [run()])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, ['a' * 32]))
    assert db.writes == []


def test_known_product_mismatch_cannot_be_overridden_by_confirmation():
    row = inspection()
    record = run(product='P-67')
    db = DB(row, [record])
    candidate = pd.candidate_payload(db, row)['items'][0]
    assert candidate['importable'] is False
    assert candidate['product_match'] == 'mismatch'
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']], confirm_unmapped_product=True))
    assert db.writes == []


@pytest.mark.parametrize('record_product,known_product', [(None, True), ('P-22', False)])
def test_unknown_association_requires_an_explicit_confirmation(record_product, known_product):
    row = inspection()
    record = run(product=record_product)
    db = DB(row, [record], known_product=known_product)
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    result = pd.import_pd_tests(db, row, body(row, [record['run_id']], confirm_unmapped_product=True))
    assert result['success'] is True


def test_measuring_import_uses_real_pc_and_the_inspection_limits():
    row = inspection(judge='计量')
    records = [run('a', pc=0), run('b', serial='26AK00020', sequence=2, pc=12)]
    db = DB(row, records)
    result = pd.import_pd_tests(db, row, body(row, [r['run_id'] for r in records]))
    assert result['success'] is True
    target = pd_item(stored(db))
    assert sorted(float(v) for v in target['samples']) == [0, 12]
    assert target['pass'] is False
    assert target['upper'] == 10


@pytest.mark.parametrize('pc', [None, float('nan'), float('inf'), False, -1])
def test_measuring_import_rejects_missing_or_invalid_peak_values(pc):
    row = inspection(judge='计量')
    record = run(pc=pc)
    db = DB(row, [record])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    assert db.writes == []


def test_measuring_import_rejects_a_different_unit_instead_of_guessing_conversion():
    row = inspection(judge='计量')
    pd_item(row)['unit'] = 'mA'
    record = run()
    db = DB(row, [record])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    assert db.writes == []


def test_cas_conflict_does_not_overwrite_a_concurrent_fqc_import():
    row = inspection()
    record = run()
    db = DB(row, [record])
    db.before_update = lambda db: stored(db)['checks'][0]['samples'].append('999')
    with pytest.raises(pd.PdImportError) as error:
        pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    assert error.value.status == 409
    assert stored(db)['checks'][0]['samples'][-1] == '999'
    assert pd_item(stored(db))['samples'] == []


def test_append_replaces_the_same_serial_with_its_latest_run_without_double_counting():
    row = inspection(qty=1)
    first = run('a')
    db = DB(row, [first])
    pd.import_pd_tests(db, row, body(row, [first['run_id']]))
    latest = run('b', sequence=2, judgment='FAIL', pc=25)
    db.tables['pdtest_runs'].append(latest)
    current = copy.deepcopy(stored(db))
    pd.import_pd_tests(db, current, body(current, [latest['run_id']], mode='append'))
    target = pd_item(stored(db))
    assert target['samples'] == ['FAIL']
    assert len(source_records(db)) == 1
    assert source_records(db)[0]['run_id'] == latest['run_id']


def test_append_cannot_leave_an_old_pass_when_a_new_unknown_run_exists():
    row = inspection()
    first = run('a')
    db = DB(row, [first])
    pd.import_pd_tests(db, row, body(row, [first['run_id']]))
    latest = run('b', sequence=2, judgment='UNKNOWN', status='interrupted')
    second_serial = run('c', serial='26AK00020', sequence=3)
    db.tables['pdtest_runs'] += [latest, second_serial]
    current = copy.deepcopy(stored(db))
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, current, body(current, [second_serial['run_id']], mode='append'))
    assert pd_item(stored(db))['samples'] == ['PASS']


def test_append_does_not_guess_serials_for_existing_manual_samples():
    row = inspection()
    pd_item(row)['samples'] = ['PASS']
    record = run()
    db = DB(row, [record])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']], mode='append'))
    assert db.writes == []


def test_append_adds_a_different_serial_while_retaining_verified_existing_evidence():
    row = inspection()
    first = run('a')
    second = run('b', serial='26AK00020', sequence=2, judgment='FAIL', pc=18)
    db = DB(row, [first, second])
    pd.import_pd_tests(db, row, body(row, [first['run_id']]))
    current = copy.deepcopy(stored(db))
    pd.import_pd_tests(db, current, body(current, [second['run_id']], mode='append'))
    target = pd_item(stored(db))
    assert target['samples'] == ['PASS', 'FAIL']
    assert [r['run_id'] for r in source_records(db)] == [first['run_id'], second['run_id']]


def test_equal_start_times_are_blocked_instead_of_guessing_test_order():
    row = inspection()
    first, second = run('a'), run('b', judgment='FAIL')
    db = DB(row, [first, second])
    candidate = pd.candidate_payload(db, row)['items'][0]
    assert candidate['importable'] is False
    assert candidate['blocked_reason']
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [candidate['run_id']]))
    assert db.writes == []


def test_corrected_serial_metadata_does_not_rewrite_the_original_report():
    row = inspection()
    record = run()
    record['document']['record']['serial'] = 'original-scan'
    db = DB(row, [record])
    original = copy.deepcopy(db.tables['pdtest_runs'])
    pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    source = source_records(db)[0]
    assert source['serial'] == record['serial']
    assert source['original_serial'] == 'original-scan'
    assert source['digest'] == record['digest']
    assert db.tables['pdtest_runs'] == original


@pytest.mark.parametrize('ids', [[], ['invalid'], ['a' * 32, 'a' * 32]])
def test_selection_requires_distinct_valid_run_ids(ids):
    row = inspection()
    db = DB(row, [run()])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, ids))
    assert db.writes == []


def test_two_runs_of_one_serial_cannot_count_as_two_samples():
    row = inspection()
    first, second = run('a'), run('b', sequence=2)
    db = DB(row, [first, second])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [first['run_id'], second['run_id']]))
    assert db.writes == []


def test_string_confirmation_is_not_explicit_boolean_confirmation():
    row = inspection()
    record = run(product=None)
    db = DB(row, [record])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']], confirm_unmapped_product='true'))
    assert db.writes == []


def test_measuring_import_requires_limits_from_the_inspection_snapshot():
    row = inspection(judge='计量')
    pd_item(row).update(lower=None, upper=None)
    db = DB(row, [run()])
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, ['a' * 32]))
    assert db.writes == []


def test_history_limit_fails_closed_without_selecting_from_a_truncated_history(monkeypatch):
    row = inspection()
    db = DB(row, [run('a'), run('b', serial='26AK00020', sequence=2)])
    monkeypatch.setattr(pd, 'MAX_UNIT_RUNS', 1)
    with pytest.raises(pd.PdImportError):
        pd.candidate_payload(db, row)
    assert db.writes == []


def test_selected_unique_serial_count_cannot_exceed_the_inspection_quantity():
    row = inspection(qty=1)
    records = [run('a'), run('b', serial='26AK00020', sequence=2)]
    db = DB(row, records)
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [r['run_id'] for r in records]))
    assert db.writes == []


def test_append_combined_unique_serial_count_cannot_exceed_the_inspection_quantity():
    row = inspection(qty=1)
    first, second = run('a'), run('b', serial='26AK00020', sequence=2)
    db = DB(row, [first, second])
    pd.import_pd_tests(db, row, body(row, [first['run_id']]))
    current = copy.deepcopy(stored(db))
    writes_before = len(db.writes)
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, current, body(current, [second['run_id']], mode='append'))
    assert stored(db) == current
    assert len(db.writes) == writes_before


@pytest.mark.parametrize('confirmed', [False, None, 'true'])
def test_import_requires_explicit_test_conditions_confirmation(confirmed):
    row = inspection()
    record = run()
    db = DB(row, [record])
    payload = body(row, [record['run_id']], confirm_test_conditions=confirmed)
    if confirmed is None:
        payload.pop('confirm_test_conditions')
    with pytest.raises(pd.PdImportError) as error:
        pd.import_pd_tests(db, row, payload)
    assert error.value.status == 409
    assert error.value.details['needs_conditions_confirmation'] is True
    assert db.writes == []


def test_candidate_separates_actual_instrument_conditions_from_the_iqc_configuration():
    row = inspection()
    pd_item(row).update(condition='本单约定条件', note='需由品质核对工况', nominal='10')
    record = run()
    db = DB(row, [record])
    payload = pd.candidate_payload(db, row)
    configured = payload['pd_item']['configured_conditions']
    actual = payload['items'][0]['actual_conditions']
    assert configured == {key: pd_item(row).get(key) for key in
                          ('condition', 'pin', 'note', 'nominal', 'lower', 'upper', 'unit')}
    assert configured['condition'] == '本单约定条件'
    assert actual['method'] == 3
    assert actual['stages'][0]['voltage_v'] == 2100
    assert actual['stages'][0]['test_s'] == 7
    assert actual == record['document']['record']['recipe']
    assert 'equivalent' not in actual
    assert db.writes == []


def test_conditions_review_uses_the_verified_actor_and_preserves_both_condition_sets():
    row = inspection()
    pd_item(row).update(condition='本单约定条件', note='按本单标准核对')
    record = run()
    db = DB(row, [record])
    payload = body(row, [record['run_id']], by='pretend-admin@example.invalid')
    result = pd.import_pd_tests(db, row, payload, actor='qa@example.invalid')
    assert result['success'] is True
    review = source_records(db)[0]['conditions_review']
    assert review['by'] == 'qa@example.invalid'
    assert review['confirmed'] is True
    assert review['configured'] == {key: pd_item(row).get(key) for key in
                                    ('condition', 'pin', 'note', 'nominal', 'lower', 'upper', 'unit')}
    assert review['actual'] == record['document']['record']['recipe']
    assert datetime.fromisoformat(review['at'].replace('Z', '+00:00')).tzinfo is not None


@pytest.mark.parametrize('recipe', [{}, {'method': 3}, {'stages': []}, {'method': 3, 'stages': []},
                                    {'stages': [{'stage': 1, 'voltage_v': 2100, 'test_s': 7}]}])
def test_missing_original_conditions_block_import_without_inventing_test_parameters(recipe):
    row = inspection()
    record = run()
    record['document']['record']['recipe'] = recipe
    db = DB(row, [record])
    candidate = pd.candidate_payload(db, row)['items'][0]
    assert candidate['importable'] is False
    assert candidate['blocked_reason']
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    assert db.writes == []


def test_days_filter_preserves_complete_retest_history_before_filtering_latest_results(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = cls(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
            return fixed if tz is not None else fixed.replace(tzinfo=None)

    monkeypatch.setattr(pd, 'datetime', FixedDatetime)
    row = inspection()
    old_pass = run('a')
    old_pass.update(started_at='2026-11-01T10:00:00+00:00', ended_at='2026-11-01T10:00:07+00:00')
    latest_fail = run('b', sequence=2, judgment='FAIL', pc=25)
    latest_fail.update(started_at='2026-11-11T10:00:00+00:00', ended_at='2026-11-11T10:00:07+00:00')
    old_serial = run('c', serial='26AK00020', sequence=3)
    old_serial.update(started_at='2026-11-01T11:00:00+00:00', ended_at='2026-11-01T11:00:07+00:00')
    db = DB(row, [old_pass, latest_fail, old_serial])
    recent = pd.candidate_payload(db, row, days='1')
    assert recent['total'] == 1
    candidate = recent['items'][0]
    assert candidate['run_id'] == latest_fail['run_id']
    assert candidate['judgment'] == 'FAIL'
    assert candidate['run_count'] == 2
    assert candidate['passed_then_failed'] is True
    assert candidate['retested'] is True
    assert pd.candidate_payload(db, row, days='all')['total'] == 2


def seeded_import(judge='计数'):
    row = inspection(judge=judge, qty=1)
    row['sampling']['II|计数']['n'] = 1
    record = run()
    db = DB(row, [record])
    pd.import_pd_tests(db, row, body(row, [record['run_id']]), actor='qa@example.invalid')
    return db, copy.deepcopy(stored(db)), record


def test_manifest_pointer_is_compact_and_its_storage_object_is_verified_and_owned():
    original = inspection(qty=1)
    record = run()
    db = DB(original, [record])
    pd.import_pd_tests(db, original, body(original, [record['run_id']]), actor='qa@example.invalid')
    target = pd_item(stored(db))
    reference = target['source_manifest']
    assert 'source_records' not in target
    assert set(reference) == {'schema_version', 'kind', 'bucket', 'path', 'sha256', 'records'}
    assert reference['schema_version'] == 1
    assert reference['kind'] == 'soai.iqc.pd-import'
    assert reference['bucket'] == 'tech-docs'
    assert reference['path'].startswith('iqc/insp/inspection/pd-import/')
    raw = db.storage.files[(reference['bucket'], reference['path'])]
    assert hashlib.sha256(raw).hexdigest() == reference['sha256']
    assert len(json.dumps(reference)) < 400
    assert db.storage.uploads[0][2]['upsert'] in (False, 'false')
    document = manifest(db)
    assert document['inspection_id'] == original['id']
    assert document['material_code'] == original['material_code']
    assert document['standard_fingerprint'] == fingerprint(original)
    assert document['actor'] == 'qa@example.invalid'
    assert document['previous_manifest'] is None
    assert document['previous_item'] == pd_item(original)
    evidence = pd.read_pd_evidence(db, stored(db))
    assert evidence['manifest'] == document
    assert evidence['source_manifest'] == reference
    assert evidence['samples_aligned'] is True
    assert evidence['alignment_message'] is None


@pytest.mark.parametrize('failure', ['fail_upload', 'fail_download', 'corrupt_download'])
def test_storage_save_or_readback_failure_does_not_write_the_inspection(failure):
    row = inspection()
    record = run()
    db = DB(row, [record])
    setattr(db.storage, failure, True)
    with pytest.raises(pd.PdImportError) as error:
        pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    assert error.value.status == 503
    assert stored(db) == row
    assert db.writes == []


def test_append_creates_a_new_manifest_and_preserves_old_evidence_byte_for_byte():
    db, current, _ = seeded_import()
    previous_pointer = copy.deepcopy(pd_item(current)['source_manifest'])
    old_key = (previous_pointer['bucket'], previous_pointer['path'])
    old_raw = db.storage.files[old_key]
    second = run('b', serial='26AK00020', sequence=2)
    db.tables['pdtest_runs'].append(second)
    current['qty'] = 2
    stored(db)['qty'] = 2
    pd.import_pd_tests(db, current, body(current, [second['run_id']], mode='append'))
    newer = manifest(db)
    new_pointer = pd_item(stored(db))['source_manifest']
    assert new_pointer['path'] != previous_pointer['path']
    assert newer['previous_manifest'] == previous_pointer
    assert newer['previous_item'] == pd_item(current)
    assert db.storage.files[old_key] == old_raw
    assert len(newer['source_records']) == 2
    assert len(db.storage.files) == 2


def test_cas_failure_after_upload_keeps_the_original_pointer_and_samples():
    db, current, _ = seeded_import()
    old_pointer = copy.deepcopy(pd_item(current)['source_manifest'])
    old_key = (old_pointer['bucket'], old_pointer['path'])
    old_raw = db.storage.files[old_key]
    second = run('b', serial='26AK00020', sequence=2)
    db.tables['pdtest_runs'].append(second)
    current['qty'] = 2
    stored(db)['qty'] = 2
    db.before_update = lambda db: stored(db)['checks'][0]['samples'].append('99')
    with pytest.raises(pd.PdImportError) as error:
        pd.import_pd_tests(db, current, body(current, [second['run_id']], mode='append'))
    assert error.value.status == 409
    assert pd_item(stored(db))['source_manifest'] == old_pointer
    assert pd_item(stored(db))['samples'] == ['PASS']
    assert stored(db)['checks'][0]['samples'][-1] == '99'
    assert db.storage.files[old_key] == old_raw
    assert len(db.storage.files) == 2  # The unattached object is safe to audit or reclaim later.


def test_replacement_manifest_preserves_an_entire_preexisting_manual_item():
    row = inspection()
    pd_item(row).update(samples=['FAIL'], **{'pass': False, 'evidence_note': '现场原记录',
                                        'source_records': [{'legacy': 'original note'}]})
    before = copy.deepcopy(pd_item(row))
    record = run()
    db = DB(row, [record])
    pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    assert manifest(db)['previous_item'] == before
    assert manifest(db)['previous_manifest'] is None
    assert 'source_records' not in pd_item(stored(db))


@pytest.mark.parametrize('change', [
    {'bucket': 'foreign-bucket'},
    {'path': 'https://untrusted.example/manifest.json'},
    {'path': 'iqc/insp/foreign-inspection/pd-import/' + 'a' * 32 + '.json'},
    {'path': 'iqc/insp/inspection/pd-import/../' + 'a' * 32 + '.json'},
    {'path': 'iqc/insp/inspection/pd-import/%2e%2e/' + 'a' * 32 + '.json'},
    {'schema_version': True}, {'kind': 'foreign-kind'}, {'records': True},
    {'sha256': 'not-a-sha256'},
])
def test_foreign_or_malformed_descriptors_are_rejected_before_storage_access(change):
    db, current, _ = seeded_import()
    pd_item(current)['source_manifest'].update(change)
    before_downloads = len(db.storage.downloads)
    with pytest.raises(pd.PdImportError) as error:
        pd.read_pd_evidence(db, current)
    assert error.value.status == 409
    assert len(db.storage.downloads) == before_downloads


def test_manifest_hash_mismatch_is_rejected_without_changing_iqc_data():
    db, current, _ = seeded_import()
    reference = pd_item(current)['source_manifest']
    db.storage.files[(reference['bucket'], reference['path'])] += b'changed'
    writes_before = len(db.writes)
    with pytest.raises(pd.PdImportError) as error:
        pd.read_pd_evidence(db, current)
    assert error.value.status == 409
    assert stored(db) == current
    assert len(db.writes) == writes_before


@pytest.mark.parametrize('mutation', [
    lambda d: d.update(schema_version=True),
    lambda d: d.update(kind='different-kind'),
    lambda d: d.update(inspection_id='other-inspection'),
    lambda d: d.update(material_code='other-material'),
    lambda d: d['pd_item'].update(item='耐压'),
    lambda d: d['pd_item'].update(pin='other-pin'),
    lambda d: d.update(source_records=[]),
    lambda d: d.update(samples=[]),
    lambda d: d['source_records'][0].update(sample='FAIL'),
    lambda d: d['source_records'][0].update(digest='not-a-sha256'),
])
def test_manifest_schema_ownership_and_internal_sample_alignment_are_verified(mutation):
    db, _, _ = seeded_import()
    rewrite_manifest(db, mutation)
    current = copy.deepcopy(stored(db))
    writes_before = len(db.writes)
    with pytest.raises(pd.PdImportError) as error:
        pd.read_pd_evidence(db, current)
    assert error.value.status == 409
    assert stored(db) == current
    assert len(db.writes) == writes_before


def test_manual_changes_leave_original_evidence_readable_but_block_append():
    db, current, _ = seeded_import()
    original_manifest = manifest(db)
    pd_item(stored(db))['samples'] = ['FAIL']
    current = copy.deepcopy(stored(db))
    evidence = pd.read_pd_evidence(db, current)
    assert evidence['manifest'] == original_manifest
    assert evidence['samples_aligned'] is False
    assert evidence['alignment_message']
    second = run('b', serial='26AK00020', sequence=2)
    db.tables['pdtest_runs'].append(second)
    current['qty'] = 2
    stored(db)['qty'] = 2
    uploads_before, writes_before = len(db.storage.uploads), len(db.writes)
    with pytest.raises(pd.PdImportError) as error:
        pd.import_pd_tests(db, current, body(current, [second['run_id']], mode='append'))
    assert error.value.status == 409
    assert len(db.storage.uploads) == uploads_before
    assert len(db.writes) == writes_before


@pytest.mark.parametrize('method', [True, False])
def test_boolean_method_is_not_accepted_as_an_actual_instrument_method(method):
    row = inspection()
    record = run()
    record['document']['record']['recipe']['method'] = method
    db = DB(row, [record])
    candidate = pd.candidate_payload(db, row)['items'][0]
    assert candidate['importable'] is False
    with pytest.raises(pd.PdImportError):
        pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    assert db.writes == []


def test_validate_accepts_unchanged_imported_evidence_and_canonical_legacy_counts():
    db, current, _ = seeded_import()
    writes_before = len(db.writes)
    assert pd.validate_pd_evidence(db, current, copy.deepcopy(current['checks'])) is None
    submitted = copy.deepcopy(current['checks'])
    pd_item({'checks': submitted})['samples'] = ['OK']
    assert pd.validate_pd_evidence(db, current, submitted) is None
    assert len(db.writes) == writes_before


@pytest.mark.parametrize('mutation', [
    lambda c: c.update(samples=['FAIL']),
    lambda c: c['source_manifest'].update(sha256='0' * 64),
    lambda c: c.pop('source_manifest'),
    lambda c: c.update(source_records=[{'fake': 'source'}]),
    lambda c: c.update(source_type='manual'),
])
def test_validate_rejects_submitted_sample_or_provenance_changes(mutation):
    db, current, _ = seeded_import()
    submitted = copy.deepcopy(current['checks'])
    mutation(pd_item({'checks': submitted}))
    writes_before = len(db.writes)
    with pytest.raises(pd.PdImportError) as error:
        pd.validate_pd_evidence(db, current, submitted)
    assert error.value.status == 409
    assert len(db.writes) == writes_before


def test_validate_rejects_a_pointer_injected_without_an_import_operation():
    db, imported, _ = seeded_import()
    row = inspection(qty=1)
    submitted = copy.deepcopy(row['checks'])
    pd_item({'checks': submitted})['source_manifest'] = pd_item(imported)['source_manifest']
    with pytest.raises(pd.PdImportError):
        pd.validate_pd_evidence(db, row, submitted)


def test_validate_rejects_a_new_inline_source_record_without_an_import_operation():
    row = inspection()
    db = DB(row)
    submitted = copy.deepcopy(row['checks'])
    pd_item({'checks': submitted})['source_records'] = [{'run_id': 'a' * 32}]
    with pytest.raises(pd.PdImportError):
        pd.validate_pd_evidence(db, row, submitted)


@pytest.mark.parametrize('status,judgment', [('complete', 'FAIL'), ('interrupted', 'UNKNOWN'),
                                            ('complete', 'UNKNOWN')])
def test_validate_rejects_a_newer_failure_or_unknown_test(status, judgment):
    db, current, _ = seeded_import()
    db.tables['pdtest_runs'].append(run('b', sequence=2, judgment=judgment, status=status, pc=30))
    writes_before = len(db.writes)
    with pytest.raises(pd.PdImportError) as error:
        pd.validate_pd_evidence(db, current, copy.deepcopy(current['checks']))
    assert error.value.status == 409
    assert len(db.writes) == writes_before


def test_validate_rejects_changed_configuration_applied_to_an_old_conditions_review():
    db, current, _ = seeded_import()
    pd_item(current)['condition'] = 'different conditions'
    with pytest.raises(pd.PdImportError):
        pd.validate_pd_evidence(db, current, copy.deepcopy(current['checks']))


@pytest.mark.parametrize('status,judgment', [('complete', 'FAIL'), ('interrupted', 'UNKNOWN')])
def test_validate_rejects_ambiguous_same_time_runs_even_if_imported_pass_sorts_first(status, judgment):
    row = inspection(qty=1)
    passed = run('b', sequence=1)
    db = DB(row, [passed])
    pd.import_pd_tests(db, row, body(row, [passed['run_id']]))
    current = copy.deepcopy(stored(db))
    db.tables['pdtest_runs'].append(run('a', sequence=1, status=status, judgment=judgment, pc=30))
    assert pd.candidate_payload(db, current)['items'][0]['importable'] is False
    writes_before = len(db.writes)
    with pytest.raises(pd.PdImportError) as error:
        pd.validate_pd_evidence(db, current, copy.deepcopy(current['checks']))
    assert error.value.status == 409
    assert len(db.writes) == writes_before


@pytest.mark.parametrize('fraction', ['1', '12', '123', '1234', '12345', '123456'])
def test_database_timestamps_with_variable_fractional_precision_keep_their_instant(fraction):
    source = '2026-11-10T10:00:00.' + fraction + '+00:00'
    padded = '2026-11-10T10:00:00.' + fraction.ljust(6, '0') + '+00:00'
    assert pd._time_key({'started_at': source}) == pd._time_key({'started_at': padded})


def test_validate_without_imported_pd_evidence_does_not_access_storage_or_pd_tables(monkeypatch):
    row = inspection()
    db = DB(row)
    monkeypatch.setattr(db, 'table', lambda *args: pytest.fail('unnecessary PD database read'))
    monkeypatch.setattr(db.storage, 'from_', lambda *args: pytest.fail('unnecessary storage read'))
    assert pd.validate_pd_evidence(db, row, copy.deepcopy(row['checks'])) is None


def test_duplicate_serials_in_a_manifest_are_rejected_even_when_counts_match():
    db, _, _ = seeded_import()

    def duplicate(document):
        document['source_records'].append(copy.deepcopy(document['source_records'][0]))
        document['samples'].append(document['samples'][0])

    rewrite_manifest(db, duplicate)
    pd_item(stored(db))['source_manifest']['records'] = 2
    with pytest.raises(pd.PdImportError):
        pd.read_pd_evidence(db, stored(db))


def test_validate_accepts_ng_as_the_legacy_spelling_of_an_imported_fail():
    row = inspection(qty=1)
    record = run(judgment='FAIL', pc=40)
    db = DB(row, [record])
    pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    current = copy.deepcopy(stored(db))
    submitted = copy.deepcopy(current['checks'])
    pd_item({'checks': submitted})['samples'] = ['NG']
    assert pd.validate_pd_evidence(db, current, submitted) is None


@pytest.fixture
def endpoint(monkeypatch):
    row = inspection()
    record = run()
    db = DB(row, [record])
    app = Flask(__name__)
    app.register_blueprint(iqc_api.iqc_bp)
    monkeypatch.setattr(iqc_api, '_sb', lambda: db)
    monkeypatch.setattr(pdtest_api, '_reader_auth', lambda: True)
    monkeypatch.setattr(iqc_api, '_pd_import_actor', lambda: 'qa@example.invalid')
    return app.test_client(), db, row, record


def test_pd_endpoints_reuse_reader_auth_before_accessing_any_data(endpoint, monkeypatch):
    client, db, row, record = endpoint
    monkeypatch.setattr(pdtest_api, '_reader_auth', lambda: False)
    monkeypatch.setattr(iqc_api, '_sb', lambda: pytest.fail('unauthorized database access'))
    listed = client.get('/api/erp/iqc/inspection/pd-candidates')
    imported = client.post('/api/erp/iqc/inspection/import-pd-tests', json=body(row, [record['run_id']]))
    evidence = client.get('/api/erp/iqc/inspection/pd-evidence')
    assert listed.status_code == imported.status_code == evidence.status_code == 401
    assert listed.json['success'] is imported.json['success'] is evidence.json['success'] is False
    assert db.writes == []


def test_authenticated_candidate_endpoint_returns_final_selection_without_writing(endpoint):
    client, db, row, record = endpoint
    response = client.get('/api/erp/iqc/inspection/pd-candidates')
    assert response.status_code == 200
    assert response.json['success'] is True
    assert response.json['pd_item']['index'] == 13
    assert response.json['items'][0]['run_id'] == record['run_id']
    assert response.json['inspection']['standard_fingerprint'] == fingerprint(row)
    assert db.writes == []


def test_import_endpoint_returns_updated_checks_and_preserves_other_inspection_fields(endpoint):
    client, db, row, record = endpoint
    response = client.post('/api/erp/iqc/inspection/import-pd-tests', json=body(row, [record['run_id']]))
    assert response.status_code == 200
    assert response.json['success'] is True
    assert response.json['checks'][13]['samples'] == ['PASS']
    assert response.json['checks'][:13] == row['checks'][:13]
    assert response.json['standard_fingerprint'] == fingerprint(row)
    assert stored(db)['result'] is None
    assert stored(db)['accepted_qty'] is None


def test_import_endpoint_uses_verified_actor_instead_of_request_body_by(endpoint):
    client, db, row, record = endpoint
    payload = body(row, [record['run_id']], by='fake-admin@example.invalid')
    response = client.post('/api/erp/iqc/inspection/import-pd-tests', json=payload)
    assert response.status_code == 200
    source = source_records(db)[0]
    assert source['conditions_review']['by'] == 'qa@example.invalid'
    assert source['conditions_review']['confirmed'] is True


def test_import_endpoint_rejects_unverified_actor_even_if_reader_check_passed(endpoint, monkeypatch):
    client, db, row, record = endpoint
    monkeypatch.setattr(iqc_api, '_pd_import_actor', lambda: None)
    response = client.post('/api/erp/iqc/inspection/import-pd-tests', json=body(row, [record['run_id']]))
    assert response.status_code == 401
    assert response.json['success'] is False
    assert db.writes == []


def test_import_endpoint_reports_unknown_association_confirmation_requirement(endpoint):
    client, db, row, record = endpoint
    db.tables['pdtest_runs'][0]['product_code'] = None
    response = client.post('/api/erp/iqc/inspection/import-pd-tests', json=body(row, [record['run_id']]))
    assert response.status_code == 409
    assert response.json['success'] is False
    assert response.json['needs_product_confirmation'] is True
    assert response.json['association']['material_code'] == row['material_code']
    assert db.writes == []


@pytest.mark.parametrize('url', ['/api/erp/iqc/missing/pd-candidates', '/api/erp/iqc/missing/import-pd-tests'])
def test_pd_endpoints_do_not_create_missing_inspections(endpoint, url):
    client, db, row, record = endpoint
    response = client.get(url) if url.endswith('pd-candidates') else client.post(url, json=body(row, [record['run_id']]))
    assert response.status_code == 404
    assert response.json['success'] is False
    assert db.writes == []


def test_import_endpoint_rejects_non_object_requests(endpoint):
    client, db, _, _ = endpoint
    response = client.post('/api/erp/iqc/inspection/import-pd-tests', json=[])
    assert response.status_code == 400
    assert response.json['success'] is False
    assert db.writes == []


def test_candidate_endpoint_rejects_invalid_pagination(endpoint):
    client, db, _, _ = endpoint
    response = client.get('/api/erp/iqc/inspection/pd-candidates?limit=0')
    assert response.status_code == 400
    assert response.json['success'] is False
    assert db.writes == []


def import_for_completion(db, record):
    row = stored(db)
    row['qty'] = 1
    row['sampling']['II|计数']['n'] = 1
    current = copy.deepcopy(row)
    pd.import_pd_tests(db, current, body(current, [record['run_id']]), actor='qa@example.invalid')
    return copy.deepcopy(stored(db))


def completion_body(row):
    return {'inspector': 'qa@example.invalid', 'result': '完全合格',
            'accepted_qty': row['qty'], 'rejected_qty': 0,
            'checks': copy.deepcopy(row['checks']), 'standard_fingerprint': fingerprint(row)}


def test_authenticated_evidence_endpoint_returns_verified_original_manifest(endpoint):
    client, db, row, record = endpoint
    pd.import_pd_tests(db, row, body(row, [record['run_id']]))
    writes_before = len(db.writes)
    response = client.get('/api/erp/iqc/inspection/pd-evidence')
    assert response.status_code == 200
    assert response.json['success'] is True
    assert response.json['manifest'] == manifest(db)
    assert response.json['source_manifest'] == pd_item(stored(db))['source_manifest']
    assert response.json['samples_aligned'] is True
    assert len(db.writes) == writes_before


def test_evidence_endpoint_reports_missing_manifest_without_guessing_a_source(endpoint):
    client, db, _, _ = endpoint
    response = client.get('/api/erp/iqc/inspection/pd-evidence')
    assert response.status_code == 409
    assert response.json['success'] is False
    assert db.writes == []
    assert db.storage.downloads == []


@pytest.mark.parametrize('mutation', [
    lambda c: c.update(samples=['FAIL']),
    lambda c: c['source_manifest'].update(sha256='0' * 64),
    lambda c: c.pop('source_manifest'),
    lambda c: c.update(source_records=[{'fake': 'source'}]),
])
def test_completion_endpoint_rejects_pd_changes_before_writing_or_quality_actions(endpoint, monkeypatch, mutation):
    client, db, _, record = endpoint
    current = import_for_completion(db, record)
    payload = completion_body(current)
    mutation(pd_item({'checks': payload['checks']}))
    monkeypatch.setattr(iqc_api, '_gen_issue_no', lambda *args: pytest.fail('unexpected quality issue'))
    monkeypatch.setattr(iqc_api, '_insert_drop_missing', lambda *args: pytest.fail('unexpected quality write'))
    writes_before = len(db.writes)
    response = client.post('/api/erp/iqc/inspection/complete', json=payload)
    assert response.status_code == 409
    assert response.json['success'] is False
    assert len(db.writes) == writes_before
    assert stored(db) == current


@pytest.mark.parametrize('status,judgment', [('complete', 'FAIL'), ('interrupted', 'UNKNOWN')])
def test_completion_endpoint_rechecks_latest_pd_result_before_releasing_inspection(endpoint, status, judgment):
    client, db, _, record = endpoint
    current = import_for_completion(db, record)
    db.tables['pdtest_runs'].append(run('b', sequence=2, status=status, judgment=judgment, pc=40))
    writes_before = len(db.writes)
    response = client.post('/api/erp/iqc/inspection/complete', json=completion_body(current))
    assert response.status_code == 409
    assert response.json['success'] is False
    assert len(db.writes) == writes_before
    assert stored(db)['status'] == '待检'


@pytest.mark.parametrize('sample', ['PASS', 'OK'])
def test_completion_endpoint_accepts_unchanged_evidence_and_legacy_count_spelling(endpoint, sample):
    client, db, _, record = endpoint
    current = import_for_completion(db, record)
    payload = completion_body(current)
    pd_item({'checks': payload['checks']})['samples'] = [sample]
    response = client.post('/api/erp/iqc/inspection/complete', json=payload)
    assert response.status_code == 200
    assert response.json['success'] is True
    assert stored(db)['status'] == '已完成'
    assert stored(db)['result'] == '完全合格'
    assert len(db.storage.files) == 1


@pytest.mark.parametrize('judge,evidence_status', [('计数', 'not_applicable'),
                                                  ('计数', 'historical_confirmation'),
                                                  ('计量', 'measured')])
def test_completion_cannot_relabel_an_imported_pd_failure_as_a_passing_item(endpoint, judge, evidence_status):
    client, db, _, _ = endpoint
    row = stored(db)
    row['qty'] = 1
    row['sampling']['II|' + judge]['n'] = 1
    pd_item(row)['judge'] = judge
    db.tables['pdtest_runs'][0].update(judgment='FAIL', pd_max_pc=40)
    record = db.tables['pdtest_runs'][0]
    original = copy.deepcopy(row)
    pd.import_pd_tests(db, original, body(original, [record['run_id']]))
    current = copy.deepcopy(stored(db))
    payload = completion_body(current)
    pd_item({'checks': payload['checks']}).update(evidence_status=evidence_status, **{'pass': True})
    writes_before = len(db.writes)
    response = client.post('/api/erp/iqc/inspection/complete', json=payload)
    assert response.status_code in (400, 409)
    assert response.json['success'] is False
    assert len(db.writes) == writes_before
    assert stored(db)['status'] == '待检'
