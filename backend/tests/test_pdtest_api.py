"""PD ingestion contract: atomic replay, data isolation, raw verdicts and reader auth."""
import copy
import hashlib
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import pytest
from flask import Flask

spec = importlib.util.spec_from_file_location('pd_api_contract', Path(__file__).parents[1] / 'pdtest_api.py')
pd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pd)


class Query:
    def __init__(self, db):
        self.db = db; self.filters = []; self.fields = '*'; self.lo = 0; self.hi = 999999
        self.payload = None
    def select(self, fields='*', **kw): self.fields = fields; return self
    def eq(self, key, value): self.filters.append(lambda r: r.get(key) == value); return self
    def ilike(self, key, value): self.filters.append(lambda r: value.strip('%').lower() in r.get(key, '').lower()); return self
    def gte(self, key, value): self.filters.append(lambda r: r.get(key, '') >= value); return self
    def limit(self, n): self.hi = n - 1; return self
    def range(self, lo, hi): self.lo, self.hi = lo, hi; return self
    def order(self, *a, **kw): return self
    def insert(self, payload): self.payload = copy.deepcopy(payload); return self
    def execute(self):
        if self.payload is not None:
            if self.payload['run_id'] in self.db.rows: raise RuntimeError('duplicate')
            self.db.rows[self.payload['run_id']] = self.payload
            return SimpleNamespace(data=[self.payload], count=1)
        rows = [copy.deepcopy(r) for r in self.db.rows.values() if all(f(r) for f in self.filters)]
        total = len(rows)
        rows = rows[self.lo:self.hi + 1]
        if self.fields != '*': rows = [{k: r[k] for k in self.fields.split(',') if k in r} for r in rows]
        return SimpleNamespace(data=rows, count=total)


class DB:
    def __init__(self): self.rows = {}
    def table(self, name): assert name == 'pdtest_runs'; return Query(self)


def document(demo=False, run_id='a' * 32):
    timestamp = datetime.now(timezone.utc).isoformat()
    return {'schema_version': 1, 'record': {'id': run_id, 'serial': 'PD-001', 'demo': demo,
        'started_at': timestamp, 'ended_at': timestamp, 'status': 'complete',
        'recipe': {'method': 3, 'stages': [{'stage': 1, 'voltage_v': 1000}]},
        'context': {'station': 'PD局放'},
        'report': {'raw': '3,"Pass",1,2e-12', 'fields': [
            {'name': 'Judgment', 'value': 'Pass', 'valid': True},
            {'name': 'PD Maximum', 'value': '2e-12', 'valid': True}]}},
        'samples': [{'time': timestamp, 'elapsed_s': .2, 'voltage_v': 1000,
                     'current_a': 1e-5, 'pd_max_pc': 1.2, 'pd_average_pc': .8}]}


def envelope(doc):
    digest = hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                      separators=(',', ':')).encode()).hexdigest()
    return {'document': doc, 'sha256': digest}


@pytest.fixture
def setup(monkeypatch):
    app = Flask(__name__); app.register_blueprint(pd.pdtest_bp)
    db = DB(); monkeypatch.setattr(pd, '_sb', lambda: db)
    monkeypatch.setattr(pd, '_reader_auth', lambda: True)
    monkeypatch.delenv('PDTEST_INGEST_TOKEN', raising=False)
    return app.test_client(), db


def test_idempotent_retry_and_receipt_excludes_measurements(setup):
    client, db = setup; body = envelope(document())
    a = client.post('/api/pdtest/ingest', json=body)
    b = client.post('/api/pdtest/ingest', json=body)
    assert a.status_code == b.status_code == 200
    assert a.json == b.json
    assert len(db.rows) == 1
    receipt = client.get('/api/pdtest/receipt/' + 'a' * 32).json
    assert set(receipt) == {'ok', 'run_id', 'sha256', 'sample_count', 'stored'}
    assert receipt['sha256'] == body['sha256']
    assert db.rows['a' * 32]['pd_max_pc'] == 2


def test_recipe_revision_requested_and_readback_configs_retained_exactly(setup):
    client, db = setup
    doc = document()
    recipe = doc['record']['recipe']
    recipe.update(module_model='A195004', open_correction_enabled=False)
    recipe['stages'][0].update(pd_range=2, pd_count=3, pd_max_pc=10, pd_average_pc=5,
                               current_high_a=.0001, current_low_a=0, flashover_a=0,
                               rise_s=.3,test_s=2.5,fall_s=.3,delay_s=0,pause_s=None)
    doc['record']['configuration'] = {'status':'verified', 'persist_instrument':True,
        'preset':{'id':'b'*32,'name':'22kW PD','revision':3,'digest':'c'*64},
        'requested_recipe':copy.deepcopy(recipe), 'readback_recipe':copy.deepcopy(recipe)}
    assert client.post('/api/pdtest/ingest',json=envelope(doc)).status_code == 200
    result = client.get('/api/erp/pdtest/run/'+'a'*32).json['run']['document']
    assert result == doc
    assert result['record']['configuration']['preset']['revision'] == 3


def test_conflicting_payload_cannot_overwrite(setup):
    client, db = setup; doc = document()
    assert client.post('/api/pdtest/ingest', json=envelope(doc)).status_code == 200
    doc['record']['serial'] = 'OTHER'
    assert client.post('/api/pdtest/ingest', json=envelope(doc)).status_code == 409
    assert db.rows['a' * 32]['serial'] == 'PD-001'


def test_bad_digest_rejected_without_writes(setup):
    client, db = setup; body = envelope(document()); body['sha256'] = '0' * 64
    assert client.post('/api/pdtest/ingest', json=body).status_code == 400
    assert not db.rows


@pytest.mark.parametrize('serial', ['26AK00151', '26AK0015', '26AK001500', '26ZZ00150', '26AK0015X'])
@pytest.mark.parametrize('demo', [False, True])
def test_new_invalid_finished_serials_never_enter_erp(setup, serial, demo):
    client, db = setup
    doc = document(demo=demo); doc['record']['serial'] = serial
    result = client.post('/api/pdtest/ingest', json=envelope(doc))
    assert result.status_code == 400 and '成品码' in result.json['error']
    assert not db.rows


@pytest.mark.parametrize('serial,expected', [('26AK00150', '26AK00150'),
    ('26ak00150', '26AK00150'), ('TEST-001', 'TEST-001')])
def test_new_serial_assignment_keeps_original_document_and_digest(setup, serial, expected):
    client, db = setup
    doc = document(); doc['record']['serial'] = serial
    body = envelope(doc)
    assert client.post('/api/pdtest/ingest', json=body).status_code == 200
    row = db.rows['a' * 32]
    assert row['serial'] == expected and row['document'] == doc and row['digest'] == body['sha256']


def test_corrected_historical_scan_replays_receipt_without_overwriting_assignment(setup):
    client, db = setup
    doc = document(); doc['record']['serial'] = '26AK00151'
    body = envelope(doc)
    old = pd.validate(body)
    old['serial'] = '26AK00150'
    db.rows[old['run_id']] = copy.deepcopy(old)
    result = client.post('/api/pdtest/ingest', json=body)
    assert result.status_code == 200 and result.json['sha256'] == body['sha256']
    assert db.rows[old['run_id']] == old
    detail = client.get('/api/erp/pdtest/run/' + old['run_id']).json['run']
    assert detail['serial'] == '26AK00150'
    assert detail['document']['record']['serial'] == '26AK00151'
    assert detail['document'] == doc
    conflicting = copy.deepcopy(doc); conflicting['record']['serial'] = '26AK00150'
    assert client.post('/api/pdtest/ingest', json=envelope(conflicting)).status_code == 409
    assert db.rows[old['run_id']] == old


@pytest.mark.parametrize('edit', [
    lambda d: d['record'].update(status='running'),
    lambda d: d['record'].update(demo='false'),
    lambda d: d['record'].update(report={}),
    lambda d: d['record'].update(report='bad'),
    lambda d: d['samples'][0].update(pd_max_pc=True),
    lambda d: d['samples'][0].update(time='2026-10-16T12:00:00'),
    lambda d: d['record']['recipe'].update(method=9),
])
def test_invalid_documents_never_write(setup, edit):
    client, db = setup; doc = document(); edit(doc)
    assert client.post('/api/pdtest/ingest', json=envelope(doc)).status_code == 400
    assert not db.rows


def test_stopped_and_invalid_judgment_never_become_pass(setup):
    client, db = setup; doc = document()
    doc['record']['status'] = 'stopped'
    assert client.post('/api/pdtest/ingest', json=envelope(doc)).status_code == 200
    assert db.rows['a' * 32]['judgment'] == 'UNKNOWN'
    doc = document(run_id='b' * 32); doc['record']['report']['fields'][0]['valid'] = False
    client.post('/api/pdtest/ingest', json=envelope(doc))
    assert db.rows['b' * 32]['judgment'] == 'UNKNOWN'


def test_demo_is_separate_and_all_points_and_fields_survive(setup):
    client, db = setup
    for demo, key in ((False, 'a' * 32), (True, 'b' * 32)):
        assert client.post('/api/pdtest/ingest', json=envelope(document(demo, key))).status_code == 200
    assert client.get('/api/erp/pdtest/runs?days=all').json['total'] == 1
    assert client.get('/api/erp/pdtest/runs?days=all&demo=1').json['items'][0]['demo'] is True
    detail = client.get('/api/erp/pdtest/run/' + 'a' * 32).json['run']['document']
    assert detail == db.rows['a' * 32]['document']
    assert len(detail['samples']) == 1
    assert len(detail['record']['report']['fields']) == 2


def test_reader_and_optional_ingest_token_checks(setup, monkeypatch):
    client, db = setup; monkeypatch.setattr(pd, '_reader_auth', lambda: False)
    assert client.get('/api/erp/pdtest/runs').status_code == 401
    assert client.get('/api/erp/pdtest/run/' + 'a' * 32).status_code == 401
    monkeypatch.setenv('PDTEST_INGEST_TOKEN', 'test-only')
    assert client.post('/api/pdtest/ingest', json=envelope(document())).status_code == 401
    assert client.post('/api/pdtest/ingest', json=envelope(document()), headers={'X-Ingest-Token': 'test-only'}).status_code == 200


def test_list_pagination(setup):
    client, db = setup
    for key in ('a' * 32, 'b' * 32, 'c' * 32):
        client.post('/api/pdtest/ingest', json=envelope(document(False, key)))
    page = client.get('/api/erp/pdtest/runs?days=all&limit=2').json
    assert page['total'] == 3 and len(page['items']) == 2 and page['has_more']
    assert len(client.get('/api/erp/pdtest/runs?days=all&limit=2&page=1').json['items']) == 1


def test_instrument_fail_reasons_are_failures(setup):
    assert [pd.verdict(v) for v in ('Pass', ' pass ', 'PD High Fail', 'Current High Fail', 'Fail', '', 'Testing')] == \
        ['PASS', 'PASS', 'FAIL', 'FAIL', 'FAIL', 'UNKNOWN', 'UNKNOWN']
    client, db = setup
    for key, value in (('a' * 32, 'PD High Fail'), ('b' * 32, 'Current High Fail')):
        doc = document(run_id=key); doc['record']['report']['fields'][0]['value'] = value
        assert client.post('/api/pdtest/ingest', json=envelope(doc)).status_code == 200
        assert db.rows[key]['judgment'] == 'FAIL'


def test_judgment_recomputed_from_stored_report():
    doc = document(); doc['record']['report']['fields'][0]['value'] = 'PD High Fail'
    assert pd.judgment_of(doc) == 'FAIL'
    doc['record']['report']['fields'][0]['valid'] = False
    assert pd.judgment_of(doc) == 'UNKNOWN'
    stopped = document(); stopped['record']['status'] = 'stopped'
    assert pd.judgment_of(stopped) == 'UNKNOWN'
    assert pd.judgment_of(document()) == 'PASS'


def unit_run(serial, run_id, when, verdict):
    doc = document(run_id=run_id)
    doc['record']['serial'] = serial
    doc['record']['started_at'] = doc['record']['ended_at'] = when
    doc['record']['report']['fields'][0]['value'] = verdict
    return envelope(doc)


def test_units_group_by_serial_and_last_test_decides(setup):
    client, db = setup
    for serial, rid, when, verdict in (
            ('26AK00295', 'a' * 32, '2026-10-25T08:37:43+00:00', 'Pass'),
            ('26AK00295', 'b' * 32, '2026-10-25T14:51:29+00:00', 'PD High Fail'),
            ('26AK00295', 'c' * 32, '2026-10-25T14:51:47+00:00', 'PD High Fail'),
            ('26AK00073', 'd' * 32, '2026-10-25T14:49:58+00:00', 'PD High Fail'),
            ('26AK00073', 'e' * 32, '2026-10-25T14:52:10+00:00', 'Pass'),
            ('26AK00036', 'f' * 32, '2026-10-25T14:50:47+00:00', 'Pass')):
        assert client.post('/api/pdtest/ingest', json=unit_run(serial, rid, when, verdict)).status_code == 200
    page = client.get('/api/erp/pdtest/units?days=all&limit=2').json
    assert page['total'] == 3 and page['has_more'] and len(page['items']) == 2
    assert [u['serial'] for u in page['items']] == ['26AK00073', '26AK00295']
    s = page['summary']
    assert (s['units'], s['runs'], s['final_pass'], s['final_fail'], s['passed_then_failed'], s['failed_then_passed']) == \
        (3, 6, 2, 1, 1, 1)
    unit = next(u for u in page['items'] if u['serial'] == '26AK00295')
    assert unit['final_judgment'] == 'FAIL' and unit['passed_then_failed'] and not unit['failed_then_passed']
    assert [r['run_id'] for r in unit['runs']] == ['c' * 32, 'b' * 32, 'a' * 32]
    assert (unit['tests'], unit['pass_count'], unit['fail_count']) == (3, 1, 2)
    assert 'document' not in unit['runs'][0]
    retested = next(u for u in page['items'] if u['serial'] == '26AK00073')
    assert retested['final_judgment'] == 'PASS' and retested['failed_then_passed']
    one = client.get('/api/erp/pdtest/units?days=all&q=26AK00036').json
    assert one['total'] == 1 and one['items'][0]['tests'] == 1


def test_units_need_erp_login(setup, monkeypatch):
    client, db = setup; monkeypatch.setattr(pd, '_reader_auth', lambda: False)
    assert client.get('/api/erp/pdtest/units').status_code == 401


def test_rejudge_plan_only_lists_rows_that_disagree_with_their_report():
    import sys
    sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
    pd_rejudge = pytest.importorskip('pd_rejudge', reason='一次性脚本目录 backend/scripts 不在公开版里')
    rows = [{'run_id': '1', 'serial': 'A', 'judgment': 'UNKNOWN', 'status': 'complete', 'demo': False,
             'fields': [{'name': 'Judgment', 'value': 'PD High Fail', 'valid': True}]},
            {'run_id': '2', 'serial': 'B', 'judgment': 'PASS', 'status': 'complete', 'demo': False,
             'fields': [{'name': 'Judgment', 'value': 'Pass', 'valid': True}]},
            {'run_id': '3', 'serial': 'C', 'judgment': 'UNKNOWN', 'status': 'stopped', 'demo': False, 'fields': []}]
    assert [(c[0], c[3], c[4]) for c in pd_rejudge.plan(rows)] == [('1', 'UNKNOWN', 'FAIL')]
