"""工位测试记录直推接收端(test_ingest_api)契约测试。

全部离线:假 Supabase 客户端 + 禁用 socket 连接,不碰生产库、不碰飞书。
"""

import io
import json
import socket
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask


BACKEND = Path(__file__).parents[1]
sys.path.insert(0, str(BACKEND))

import test_ingest_api as api


NOW_MS = int(datetime(2026, 9, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
DAY_MS = 86400 * 1000
MIN_MS = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
# 2026-09-17T03:04:05.987Z:毫秒部分必须被舍掉
T_MS = int(datetime(2026, 9, 17, 3, 4, 5, tzinfo=timezone.utc).timestamp() * 1000) + 987
T_ISO = '2026-09-17T03:04:05+00:00'

ROW_KEYS = {
    'feishu_record_id', 'feishu_table_id', 'timestamp', 'product_code',
    'serial_code', 'record_number', 'core_number',
    'company', 'line', 'station', 'deployment_id',
    'overall', 'items',
}
FORBIDDEN_KEYS = {
    'identifier', 'is_valid', 'is_core_inspection', 'id', 'inserted_at',
    'calibration_id', 'app_version', 'upload_id', 'test_time_ms',
}


# ── 假 Supabase ────────────────────────────────────────────

class FakeQuery:
    def __init__(self, database, table):
        self.database = database
        self.table = table
        self.filters = []
        self.negate_next = False
        self.operation = 'select'
        self.payload = None
        self.on_conflict = None
        self.ordering = None
        self.row_limit = None
        self.row_range = None

    def select(self, _fields='*', **_kw):
        self.operation = 'select'
        return self

    def _add(self, op, key, value):
        self.filters.append((op, key, value, self.negate_next))
        self.negate_next = False
        return self

    def eq(self, key, value):
        return self._add('eq', key, value)

    def neq(self, key, value):
        return self._add('neq', key, value)

    def is_(self, key, value):
        return self._add('is', key, value)

    def gte(self, key, value):
        return self._add('gte', key, value)

    def lte(self, key, value):
        return self._add('lte', key, value)

    @property
    def not_(self):
        self.negate_next = True
        return self

    def order(self, key, desc=False):
        self.ordering = (key, desc)
        return self

    def limit(self, value):
        self.row_limit = value
        return self

    def range(self, start, end):
        self.row_range = (start, end)
        return self

    def upsert(self, rows, on_conflict=None, **_kw):
        self.operation = 'upsert'
        self.payload = deepcopy(rows)
        self.on_conflict = on_conflict
        return self

    def update(self, row):
        self.operation = 'update'
        self.payload = deepcopy(row)
        return self

    def _matches(self, row):
        for op, key, expected, negate in self.filters:
            value = row.get(key)
            if op == 'eq':
                ok = value == expected
            elif op == 'neq':
                ok = value != expected
            elif op == 'gte':
                ok = value is not None and str(value) >= str(expected)
            elif op == 'lte':
                ok = value is not None and str(value) <= str(expected)
            else:  # is
                ok = value is None if expected == 'null' else value == expected
            if negate:
                ok = not ok
            if not ok:
                return False
        return True

    def execute(self):
        db = self.database
        db.calls.append({'table': self.table, 'op': self.operation,
                         'payload': deepcopy(self.payload), 'on_conflict': self.on_conflict})
        rows = db.tables.setdefault(self.table, [])
        if self.operation == 'upsert':
            if db.errors:
                raise db.errors.pop(0)
            batch = self.payload if isinstance(self.payload, list) else [self.payload]
            # 模拟真实链路整批失败:postgrest/httpx 按 UTF-8 编码请求体(孤立代理项编码不出来),
            # Postgres text/jsonb 存不了 NUL(22P05)
            body = json.dumps(batch, ensure_ascii=False).encode('utf-8')
            if b'\\u0000' in body:
                raise Exception("{'code': '22P05', 'message': 'unsupported Unicode escape sequence'}")
            for r in batch:                      # 先整批检查列,模拟 PostgREST 整批失败
                for col in r:
                    if col in db.missing_columns:
                        raise Exception(
                            "{'code': 'PGRST204', 'message': \"Could not find the '%s' column "
                            "of '%s' in the schema cache\"}" % (col, self.table))
            keys = [k.strip() for k in (self.on_conflict or '').split(',') if k.strip()]
            for r in batch:
                existing = next((x for x in rows if keys and all(x.get(k) == r.get(k) for k in keys)), None)
                if existing:
                    existing.update(deepcopy(r))
                else:
                    db.counter += 1
                    saved = deepcopy(r)
                    saved.setdefault('id', f'{self.table}-{db.counter}')
                    rows.append(saved)
            return SimpleNamespace(data=deepcopy(batch))
        matched = [r for r in rows if self._matches(r)]
        if self.operation == 'update':
            for r in matched:
                r.update(deepcopy(self.payload))
            return SimpleNamespace(data=deepcopy(matched))
        result = deepcopy(matched)
        if self.ordering:
            key, desc = self.ordering
            result.sort(key=lambda r: str(r.get(key) or ''), reverse=desc)
        if self.row_range:
            result = result[self.row_range[0]:self.row_range[1] + 1]
        if self.row_limit is not None:
            result = result[:self.row_limit]
        return SimpleNamespace(data=result)


class FakeDatabase:
    def __init__(self, tables=None):
        self.tables = deepcopy(tables or {})
        self.calls = []
        self.errors = []
        self.missing_columns = set()
        self.counter = 0

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, name, params):
        if name == 'sync_feishu_test_batch':
            rows = params['p_rows']
            def sync():
                self.table('test_records').upsert(rows, on_conflict='feishu_record_id').execute()
                return SimpleNamespace(data=len(rows))
            return SimpleNamespace(execute=sync)
        if name == 'production_label_page':
            page = [] if params['p_after'] else self.tables['label_page']
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=page))
        raise AssertionError(name)

    def upserts(self):
        return [c for c in self.calls if c['op'] == 'upsert']


# ── fixtures / helpers ─────────────────────────────────────

@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """禁网 + 固定时钟 + 默认不许碰数据库(需要库的用例用 db fixture 覆盖)"""
    def _no_network(*_a, **_k):
        raise AssertionError('测试禁止访问网络')

    def _no_db():
        raise AssertionError('这个用例不应该写库')

    monkeypatch.setattr(socket.socket, 'connect', _no_network)
    monkeypatch.setattr(socket.socket, 'connect_ex', _no_network)
    monkeypatch.setattr(socket, 'create_connection', _no_network)
    monkeypatch.setattr(api, '_now_ms', lambda: NOW_MS)
    monkeypatch.setattr(api, '_sb', _no_db)


@pytest.fixture
def db(monkeypatch):
    database = FakeDatabase()
    monkeypatch.setattr(api, '_sb', lambda: database)
    return database


@pytest.fixture
def client():
    app = Flask(__name__)
    app.register_blueprint(api.test_ingest_bp)
    return app.test_client()


def uid(n):
    return f'{n:032x}'


def good(n=1, **overrides):
    rec = {
        'upload_id': uid(n),
        'product_code': 'ZZ-H2500011',
        'test_time_ms': T_MS,
        'company': '徐州恒通',
        'line': 'L1',
        'station': 'FQC',
        'deployment_id': 'dep-1',
        'serial_code': None,
        'record_number': '26HK04426',
        'core_number': None,
        'overall': 'PASS',
        'items': {'Ls_1-2(μH)': 65.75, 'DCR_1-2(mΩ)': 12},
        'calibration_id': None,
    }
    rec.update(overrides)
    return rec


def post(client, records, raw=None, content_type='application/json'):
    body = raw if raw is not None else json.dumps(
        {'source': 'autotest', 'app_version': '1.7.5', 'records': records})
    return client.post('/api/erp/production/ingest', data=body, content_type=content_type)


# ── ping ───────────────────────────────────────────────────

def test_ping(client):
    r = client.get('/api/erp/production/ingest/ping')
    assert r.status_code == 200
    assert r.get_json() == {'ok': True, 'service': 'test-ingest', 'auth_required': False}


# ── 正常写入 ────────────────────────────────────────────────

def test_happy_path_maps_every_column(client, db):
    a = good(1, company='  徐州恒通 ', line=' L1', station='FQC ', deployment_id='   ',
             serial_code='', record_number='26HK04426', core_number=None,
             items={'Ls_1-2(μH)': 65.75, 'DCR_1-2(mΩ)': 12, 'NA项': 0.0, '负值': -1.5},
             calibration_id='cal-20260917')
    b = good(2, overall='FAIL', serial_code='SN-0001', record_number=None, core_number='C0001',
             company=None, deployment_id='dep-7', test_time_ms=T_MS + 60_000, items={})
    del b['line']                      # 缺字段按 null
    del b['calibration_id']

    r = post(client, [a, b])
    assert r.status_code == 200
    assert r.get_json() == {'ok': True, 'accepted': [uid(1), uid(2)], 'rejected': []}

    ups = db.upserts()
    assert len(ups) == 1               # 合格记录一次 upsert
    assert ups[0]['table'] == 'test_records'
    assert ups[0]['on_conflict'] == 'feishu_record_id'
    row_a, row_b = ups[0]['payload']
    assert row_a == {
        'feishu_record_id': 'up_' + uid(1),
        'feishu_table_id': '',
        'timestamp': T_ISO,
        'product_code': 'ZZ-H2500011',
        'serial_code': None,
        'record_number': '26HK04426',
        'core_number': None,
        'company': '徐州恒通',
        'line': 'L1',
        'station': 'FQC',
        'deployment_id': None,
        'overall': 'PASS',
        'items': {'Ls_1-2(μH)': 65.75, 'DCR_1-2(mΩ)': 12, 'NA项': 0.0, '负值': -1.5},
    }
    assert row_b == {
        'feishu_record_id': 'up_' + uid(2),
        'feishu_table_id': '',
        'timestamp': '2026-09-17T03:05:05+00:00',
        'product_code': 'ZZ-H2500011',
        'serial_code': 'SN-0001',
        'record_number': None,
        'core_number': 'C0001',
        'company': None,
        'line': None,
        'station': 'FQC',
        'deployment_id': 'dep-7',
        'overall': 'FAIL',
        'items': {},
    }
    for row in (row_a, row_b):
        assert set(row) == ROW_KEYS
        assert not (set(row) & FORBIDDEN_KEYS)
        ts = datetime.fromisoformat(row['timestamp'])
        assert ts.utcoffset().total_seconds() == 0 and ts.microsecond == 0
    assert isinstance(row_a['items']['DCR_1-2(mΩ)'], int)   # items 原样,不改类型
    assert len(db.tables['test_records']) == 2


def test_timestamp_truncates_to_second_utc(client, db):
    ms = int(datetime(2025, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp() * 1000) + 999
    r = post(client, [good(1, test_time_ms=ms)])
    assert r.status_code == 200
    assert db.upserts()[0]['payload'][0]['timestamp'] == '2025-12-31T23:59:59+00:00'


def test_idempotent_resend_same_upload_id(client, db):
    rec = good(7)
    first = post(client, [rec])
    second = post(client, [rec])
    assert first.status_code == second.status_code == 200
    assert first.get_json()['accepted'] == second.get_json()['accepted'] == [uid(7)]
    ups = db.upserts()
    assert len(ups) == 2
    assert all(c['on_conflict'] == 'feishu_record_id' for c in ups)
    assert ups[0]['payload'] == ups[1]['payload']
    assert ups[0]['payload'][0]['feishu_record_id'] == 'up_' + uid(7)
    assert len(db.tables['test_records']) == 1

    # 同一 upload_id 内容变了也还是同一行(upsert 覆盖)
    third = post(client, [good(7, overall='FAIL')])
    assert third.status_code == 200
    assert len(db.tables['test_records']) == 1
    assert db.tables['test_records'][0]['overall'] == 'FAIL'


def test_many_records_single_upsert(client, db):
    r = post(client, [good(n) for n in range(1, 201)])   # 恰好 200 条
    assert r.status_code == 200
    assert len(r.get_json()['accepted']) == 200
    assert len(db.upserts()) == 1
    assert len(db.upserts()[0]['payload']) == 200


def test_boundary_values_accepted(client, db):
    recs = [
        good(1, test_time_ms=MIN_MS),                        # 2020-01-01 整点
        good(2, test_time_ms=NOW_MS + DAY_MS),               # 现在 + 1 天
        good(3, product_code='P' * 200),
        good(4, items={'k' * 100: 1.0}),
        good(5, items={f'item{i}': i for i in range(300)}),
        good(6, record_number=None, core_number='C' * 200),  # 只有磁芯编号
        good(7, record_number=None, serial_code='SN-ONLY'),  # 只有序列码
        good(8, company='c' * 200, line='l' * 200, station='s' * 200,
             deployment_id='d' * 200, calibration_id='x' * 200),
        good(9, items={'big': 10 ** 15, 'small': 1e-12, 'neg': -3}),
    ]
    r = post(client, recs)
    assert r.status_code == 200
    body = r.get_json()
    assert body['rejected'] == []
    assert body['accepted'] == [uid(n) for n in range(1, 10)]


def test_content_type_not_json_still_parsed(client, db):
    body = json.dumps({'records': [good(1)]})
    r = post(client, None, raw=body, content_type='text/plain')
    assert r.status_code == 200
    assert r.get_json()['accepted'] == [uid(1)]


# ── 逐条校验 ────────────────────────────────────────────────

def _set(**kw):
    def f(rec):
        rec.update(kw)
    return f


def _del(*keys):
    def f(rec):
        for k in keys:
            rec.pop(k, None)
    return f


# (用例名, 改坏记录的函数)
FIELD_CASES = [
    # product_code
    ('product_code_missing', _del('product_code')),
    ('product_code_null', _set(product_code=None)),
    ('product_code_empty', _set(product_code='')),
    ('product_code_blank', _set(product_code='   ')),
    ('product_code_too_long', _set(product_code='P' * 201)),
    ('product_code_not_string', _set(product_code=123)),
    # test_time_ms
    ('time_missing', _del('test_time_ms')),
    ('time_null', _set(test_time_ms=None)),
    ('time_string', _set(test_time_ms=str(T_MS))),
    ('time_float', _set(test_time_ms=float(T_MS))),
    ('time_bool', _set(test_time_ms=True)),
    ('time_before_2020', _set(test_time_ms=MIN_MS - 1)),
    ('time_too_far_future', _set(test_time_ms=NOW_MS + DAY_MS + 1)),
    ('time_negative', _set(test_time_ms=-1)),
    # overall
    ('overall_missing', _del('overall')),
    ('overall_lowercase', _set(overall='pass')),
    ('overall_other', _set(overall='OK')),
    ('overall_empty', _set(overall='')),
    # items
    ('items_missing', _del('items')),
    ('items_null', _set(items=None)),
    ('items_list', _set(items=[1, 2])),
    ('items_string', _set(items='{}')),
    ('items_too_many', _set(items={f'item{i}': 1 for i in range(301)})),
    ('items_key_empty', _set(items={'': 1.0})),
    ('items_key_blank', _set(items={'  ': 1.0})),
    ('items_key_too_long', _set(items={'k' * 101: 1.0})),
    ('items_value_string', _set(items={'Ls': '65.75'})),
    ('items_value_true', _set(items={'Ls': True})),
    ('items_value_false', _set(items={'Ls': False})),
    ('items_value_null', _set(items={'Ls': None})),
    ('items_value_nan', _set(items={'Ls': float('nan')})),
    ('items_value_inf', _set(items={'Ls': float('inf')})),
    ('items_value_neg_inf', _set(items={'Ls': float('-inf')})),
    ('items_value_huge_int', _set(items={'Ls': 10 ** 400})),
    ('items_value_dict', _set(items={'Ls': {'v': 1}})),
    ('items_value_list', _set(items={'Ls': [1]})),
    ('items_one_bad_among_good', _set(items={'a': 1, 'b': 2.5, 'c': float('nan')})),
    # 识别号
    ('ids_all_missing', _del('serial_code', 'record_number', 'core_number')),
    ('ids_all_null', _set(serial_code=None, record_number=None, core_number=None)),
    ('ids_all_empty', _set(serial_code='', record_number='', core_number='')),
    ('ids_all_blank', _set(serial_code=' ', record_number='  ', core_number='\t')),
    ('serial_code_not_string', _set(serial_code=123)),
    ('record_number_too_long', _set(record_number='R' * 201)),
    ('core_number_list', _set(core_number=['C1'])),
    # 工位字段 / 扣偏ID
    ('company_not_string', _set(company=1)),
    ('line_too_long', _set(line='l' * 201)),
    ('station_bool', _set(station=True)),
    ('deployment_id_object', _set(deployment_id={})),
    ('calibration_id_number', _set(calibration_id=5)),
    ('calibration_id_too_long', _set(calibration_id='x' * 201)),
    # 过得了类型/长度却进不了库的字符:NUL、孤立代理项(假库遇到会整批失败)
    ('product_code_nul', _set(product_code='ZZ-H2500011\x00')),
    ('product_code_surrogate', _set(product_code='ZZ-H\ud800')),
    ('record_number_nul', _set(record_number='26HK04426\x00')),
    ('serial_code_surrogate', _set(serial_code='SN\udfff')),
    ('core_number_nul', _set(core_number='\x00C1')),
    ('company_surrogate', _set(company='徐州\udc00')),
    ('line_nul', _set(line='L\x001')),
    ('station_surrogate', _set(station='FQC\ud83d')),        # 半个 emoji
    ('deployment_id_nul', _set(deployment_id='dep\x00')),
    ('calibration_id_surrogate', _set(calibration_id='cal\ude00')),
    ('items_key_nul', _set(items={'Ls': 1.0, 'DCR\x00': 2.0})),
    ('items_key_surrogate', _set(items={'Ls\ud800': 1.0})),
]


@pytest.mark.parametrize('name,breaker', FIELD_CASES, ids=[c[0] for c in FIELD_CASES])
def test_invalid_field_rejected_others_accepted(client, db, name, breaker):
    bad = good(2)
    breaker(bad)
    r = post(client, [good(1), bad, good(3)])
    assert r.status_code == 200, name
    body = r.get_json()
    assert body['ok'] is True
    assert body['accepted'] == [uid(1), uid(3)]
    assert len(body['rejected']) == 1
    assert body['rejected'][0]['upload_id'] == uid(2)
    assert isinstance(body['rejected'][0]['error'], str) and body['rejected'][0]['error']
    ups = db.upserts()
    assert len(ups) == 1
    assert [row['feishu_record_id'] for row in ups[0]['payload']] == ['up_' + uid(1), 'up_' + uid(3)]


def test_unstorable_text_would_fail_whole_batch_without_validation(client, db, monkeypatch):
    """对照:不挡 NUL/孤立代理项,一条坏记录拖垮整批(假库与真实链路一样整批失败)"""
    monkeypatch.setattr(api, '_validate', lambda rec, now_ms: None)
    for bad in (good(2, record_number='26HK04426\x00'), good(2, items={'Ls\ud800': 1.0})):
        r = post(client, [good(1), bad])
        assert r.status_code == 500
    assert db.tables.get('test_records', []) == []


def test_non_bmp_and_control_text_still_accepted(client, db):
    # 成对的代理项转义(emoji)解码后是正常字符;NUL 以外的控制字符 Postgres 能存
    r = post(client, [good(1, station='FQC😀', items={'温升😀': 1.0}, company='恒通\t')])
    assert r.status_code == 200
    assert r.get_json()['accepted'] == [uid(1)]
    row = db.tables['test_records'][0]
    assert row['station'] == 'FQC😀' and row['items'] == {'温升😀': 1.0}


# (用例名, upload_id 值, 退回里回显的 upload_id)
UPLOAD_ID_CASES = [
    ('missing', '<missing>', None),
    ('null', None, None),
    ('int', 123, None),
    ('uppercase', 'A' * 32, 'A' * 32),
    ('too_short', 'a' * 31, 'a' * 31),
    ('too_long', 'a' * 33, 'a' * 33),
    ('non_hex', 'g' * 32, 'g' * 32),
    ('trailing_newline', 'a' * 32 + '\n', 'a' * 32 + '\n'),
    ('uuid_with_dashes', '12345678-1234-1234-1234-123456789abc', '12345678-1234-1234-1234-123456789abc'),
    ('empty', '', ''),
]


@pytest.mark.parametrize('name,value,echo', UPLOAD_ID_CASES, ids=[c[0] for c in UPLOAD_ID_CASES])
def test_invalid_upload_id_rejected(client, db, name, value, echo):
    bad = good(2)
    if value == '<missing>':
        del bad['upload_id']
    else:
        bad['upload_id'] = value
    r = post(client, [good(1), bad])
    assert r.status_code == 200
    body = r.get_json()
    assert body['accepted'] == [uid(1)]
    assert len(body['rejected']) == 1
    assert body['rejected'][0]['upload_id'] == echo
    assert body['rejected'][0]['error']
    assert len(db.upserts()[0]['payload']) == 1


@pytest.mark.parametrize('bad', ['abc', None, [1, 2], 5, True])
def test_non_object_record_rejected(client, db, bad):
    r = post(client, [bad, good(1)])
    assert r.status_code == 200
    body = r.get_json()
    assert body['accepted'] == [uid(1)]
    assert body['rejected'] == [{'upload_id': None, 'error': body['rejected'][0]['error']}]
    assert body['rejected'][0]['error']


def test_duplicate_upload_id_in_one_request(client, db):
    first = good(1, overall='PASS', items={'Ls': 1.0})
    dup = good(1, overall='FAIL', items={'Ls': 2.0})
    r = post(client, [first, dup, good(2)])
    assert r.status_code == 200
    body = r.get_json()
    assert body['accepted'] == [uid(1), uid(2)]
    assert len(body['rejected']) == 1
    assert body['rejected'][0]['upload_id'] == uid(1)
    assert '重复' in body['rejected'][0]['error']
    payload = db.upserts()[0]['payload']
    assert len(payload) == 2
    assert payload[0]['overall'] == 'PASS' and payload[0]['items'] == {'Ls': 1.0}   # 先到的算数


def test_duplicate_after_invalid_first_is_still_rejected(client):
    # 没有合格记录 → 不写库(默认 _sb 会断言失败)
    bad_first = good(1, overall='maybe')
    r = post(client, [bad_first, good(1)])
    assert r.status_code == 200
    body = r.get_json()
    assert body['accepted'] == []
    assert [x['upload_id'] for x in body['rejected']] == [uid(1), uid(1)]
    assert '重复' in body['rejected'][1]['error']


def test_all_rejected_does_not_touch_db(client):
    r = post(client, [good(1, overall='?'), good(2, items=None)])
    assert r.status_code == 200
    body = r.get_json()
    assert body['ok'] is True and body['accepted'] == [] and len(body['rejected']) == 2


# ── 信封 ────────────────────────────────────────────────────

ENVELOPE_CASES = [
    ('array', '[]'),
    ('string', '"records"'),
    ('number', '123'),
    ('null', 'null'),
    ('invalid_json', '{"records": [}'),
    ('empty_body', ''),
    ('records_missing', '{"source": "autotest"}'),
    ('records_null', '{"records": null}'),
    ('records_object', '{"records": {}}'),
    ('records_string', '{"records": "abc"}'),
    ('records_empty', '{"records": []}'),
    ('records_201', json.dumps({'records': [good(n) for n in range(1, 202)]})),
    # 嵌套过深:json 解码抛 RecursionError(不是 ValueError),get_json(silent=True) 兜不住
    ('deep_array', '{"records":' + '[' * 100000 + ']' * 100000 + '}'),
    ('deep_object', '{"a":' * 50000 + '1' + '}' * 50000),
    ('not_utf8', b'{"records": ["\xff\xfe"]}'),
]


@pytest.mark.parametrize('name,raw', ENVELOPE_CASES, ids=[c[0] for c in ENVELOPE_CASES])
def test_envelope_errors_400(client, name, raw):
    r = post(client, None, raw=raw)
    assert r.status_code == 400, name
    body = r.get_json()
    assert body['ok'] is False
    assert isinstance(body['error'], str) and body['error']
    assert set(body) == {'ok', 'error'}


# ── 请求体大小 ──────────────────────────────────────────────

INGEST = '/api/erp/production/ingest'


class _ExplodingStream(io.RawIOBase):
    def readable(self):
        return True

    def readinto(self, _b):
        raise AssertionError('超限的请求体不应被读取')


def _assert_413(r):
    assert r.status_code == 413
    body = r.get_json()
    assert body['ok'] is False and body['error'] and set(body) == {'ok', 'error'}


def test_body_limit_default_fits_largest_legit_batch():
    assert api.MAX_BODY_BYTES == 16 * 1024 * 1024
    biggest = json.dumps({'source': 'autotest', 'app_version': '1.7.5', 'records': [
        good(n, items={f'测试项_{i:03d}_Ls_1-2(μH)': 123456.789012 for i in range(300)})
        for n in range(1, 201)]}, ensure_ascii=False).encode('utf-8')
    assert len(biggest) < api.MAX_BODY_BYTES


def test_oversized_content_length_rejected_before_reading(client):
    r = client.post(INGEST, data=b'', environ_overrides={
        'wsgi.input': _ExplodingStream(), 'CONTENT_LENGTH': str(api.MAX_BODY_BYTES + 1)})
    _assert_413(r)


def test_body_over_limit_413_at_limit_ok(client, db, monkeypatch):
    raw = json.dumps({'records': [good(1)]}).encode('utf-8')
    monkeypatch.setattr(api, 'MAX_BODY_BYTES', len(raw) - 1)
    _assert_413(post(client, None, raw=raw))
    monkeypatch.setattr(api, 'MAX_BODY_BYTES', len(raw))
    r = post(client, None, raw=raw)
    assert r.status_code == 200 and r.get_json()['accepted'] == [uid(1)]


def test_chunked_body_without_length_is_capped(client, db, monkeypatch):
    raw = json.dumps({'records': [good(1)]}).encode('utf-8')
    chunked = {'headers': {'Transfer-Encoding': 'chunked'},
               'environ_overrides': {'wsgi.input_terminated': True}}
    monkeypatch.setattr(api, 'MAX_BODY_BYTES', len(raw))
    r = client.post(INGEST, data=raw, **chunked)
    assert r.status_code == 200 and r.get_json()['accepted'] == [uid(1)]
    monkeypatch.setattr(api, 'MAX_BODY_BYTES', len(raw) - 1)
    _assert_413(client.post(INGEST, data=raw, **chunked))


# ── 写库异常 ────────────────────────────────────────────────

def test_db_exception_returns_500(client, db):
    db.errors.append(RuntimeError('connection reset by peer'))
    r = post(client, [good(1), good(2)])
    assert r.status_code == 500
    body = r.get_json()
    assert body['ok'] is False
    assert 'connection reset by peer' in body['error']
    assert set(body) == {'ok', 'error'}
    assert db.tables.get('test_records', []) == []


def test_supabase_client_init_failure_returns_500(client, monkeypatch):
    def _boom():
        raise ValueError('请设置 SUPABASE_URL')
    monkeypatch.setattr(api, '_sb', _boom)
    r = post(client, [good(1)])
    assert r.status_code == 500
    assert r.get_json()['ok'] is False


def test_missing_deployment_id_column_retries_without_it(client, db):
    db.missing_columns = {'deployment_id'}
    r = post(client, [good(1), good(2)])
    assert r.status_code == 200
    assert r.get_json()['accepted'] == [uid(1), uid(2)]
    ups = db.upserts()
    assert len(ups) == 2
    assert 'deployment_id' in ups[0]['payload'][0]
    assert all('deployment_id' not in row for row in ups[1]['payload'])
    saved = db.tables['test_records']
    assert len(saved) == 2 and saved[0]['company'] == '徐州恒通'


def test_other_missing_column_is_500(client, db):
    db.missing_columns = {'company'}
    r = post(client, [good(1)])
    assert r.status_code == 500
    assert r.get_json()['ok'] is False
    assert len(db.upserts()) == 1


# ── §3.4 兼容:直推行不会触发飞书写入 ────────────────────────

TOK_UP = 'A' * 26 + '1'         # 27 位标签分享 token
TOK_REC = 'B' * 26 + '2'


@pytest.fixture
def production_sync(monkeypatch):
    import production_sync as ps

    def _no_feishu(*_a, **_k):
        raise AssertionError('不应访问飞书')

    monkeypatch.setattr(ps, '_feishu_api', _no_feishu)
    monkeypatch.setattr(ps, '_fetch_record_number', _no_feishu)
    monkeypatch.setattr(ps, '_list_records_in', _no_feishu)
    monkeypatch.setattr(ps, '_label_table_fields', _no_feishu)
    monkeypatch.setattr(ps, '_label_map', lambda *a, **k: {
        TOK_UP: {'number': '2602N0147', 'table': 'H2500011MFG', 'table_id': 'tblLabel', 'record_id': 'recL1'},
        TOK_REC: {'number': '2602N0148', 'table': 'H2500011MFG', 'table_id': 'tblLabel', 'record_id': 'recL2'},
    })
    return ps


def test_backfill_numbers_never_writes_feishu_for_pushed_rows(client, db, production_sync, monkeypatch):
    ps = production_sync
    # 经接收端写入:一条新码记录 + 一条只有序列码(缺序号)的直推记录
    r = post(client, [
        good(1, record_number='26HK04426'),
        good(2, record_number=None, serial_code=TOK_UP),
    ])
    assert r.get_json()['accepted'] == [uid(1), uid(2)]
    # 飞书同步来的旧记录:缺序号,应照旧回写飞书
    db.tables['test_records'].append({
        'id': 'legacy-1', 'feishu_record_id': 'recLegacy', 'feishu_table_id': 'tblTest',
        'serial_code': TOK_REC, 'record_number': None, 'timestamp': '2026-09-17T00:00:00+00:00',
    })

    writes = []
    monkeypatch.setattr(ps, '_feishu_write_number', lambda tid, rid, num: writes.append((tid, rid, num)) or True)
    monkeypatch.setattr(ps, 'SupabaseManager', lambda: SimpleNamespace(client=db))

    app = Flask(__name__)
    with app.test_request_context('/?limit=200'):
        resp = ps.backfill_numbers()
    body = resp.get_json()
    assert body['ok'] is True
    assert body['sb_filled'] == 2
    assert body['feishu_updated'] == 1
    assert body['failed'] == 0
    assert writes == [('tblTest', 'recLegacy', '2602N0148')]      # 只回写飞书同步来的那条
    rows = {row['feishu_record_id']: row for row in db.tables['test_records']}
    assert rows['up_' + uid(2)]['record_number'] == '2602N0147'
    assert rows['up_' + uid(1)]['record_number'] == '26HK04426'   # 新码记录不进补序号


def test_writeback_labels_ignores_new_code_rows(db, production_sync):
    ps = production_sync
    db.tables['label_page'] = [
        {'identifier': code, 'outcomes': [{'priority': i, 'record_number': code, 'serial_code': None,
                                           'items': {'Ls': value}}]}
        for i, code, value in [(1, '26HK04426', 1.0), (2, '26HK04433', 1.1), (3, '26HK04440', 9.9)]
    ]
    stats = ps._writeback_labels(SimpleNamespace(client=db))    # _feishu_api 被调用就会断言失败
    assert stats['matched'] == 0
    assert stats['updated'] == 0


# ── §3.4 兼容:新码行进分类统计 / 在途 / 飞书同步归一 ─────────────

CODE_A = '26HK04426'
CODE_B = '26HK04439'            # ww_order_api.make_code('26', 'HK', 443),校验位正确
LEGACY_TOKS = ['C' * 26 + str(n) for n in range(1, 5)]


def _legacy(n, **kw):
    """飞书同步来的旧记录"""
    row = {'id': f'legacy-{n}', 'feishu_record_id': f'recLegacy{n}', 'feishu_table_id': 'tblTest',
           'product_code': 'ZZ-H2500011', 'serial_code': None, 'record_number': None, 'core_number': None,
           'company': '徐州恒通', 'line': 'L1', 'station': '成品测试', 'overall': 'PASS',
           'timestamp': '2026-09-17T01:00:00+00:00', 'items': {}}
    row.update(kw)
    return row


def _call(ps, db, monkeypatch, view, query='', method='GET'):
    monkeypatch.setattr(ps, 'SupabaseManager', lambda: SimpleNamespace(client=db))
    with Flask(__name__).test_request_context('/?' + query, method=method):
        resp = view()
    return resp.get_json()


def test_classify_keeps_new_code_units_when_serial_column_wins(client, db, production_sync, monkeypatch):
    ps = production_sync
    r = post(client, [good(1, record_number=CODE_A), good(2, record_number=CODE_B, overall='FAIL')])
    assert r.get_json()['accepted'] == [uid(1), uid(2)]
    db.tables['test_records'] += [_legacy(n, serial_code=tok) for n, tok in enumerate(LEGACY_TOKS)]
    db.tables['test_records'] += [
        _legacy(10, record_number='2602N0186'),   # 旧口径:选中的列为空 → 无效数据,不抢救
        _legacy(11),                              # 没有任何识别号
    ]
    body = _call(ps, db, monkeypatch, ps.batch_summary, 'product=ZZ-H2500011')
    assert body['id_field'] == 'serial_code'      # 只有序列码的老数据(4) 多于 有序号的(3)
    assert body['raw'] == {'total': 8, 'pass': 7, 'fail': 1}
    assert body['no_id_records'] == 2
    assert body['units']['total'] == 6            # 4 个 token + 2 个新码
    assert body['units']['qualified'] == 5 and body['units']['never_pass'] == 1

    c = ps._classify_product(SimpleNamespace(client=db), 'ZZ-H2500011')
    assert {CODE_A, CODE_B} <= set(c['units'])
    assert c['units'][CODE_B]['category'] == 'unqualified'


def test_inflight_counts_new_code_units_when_serial_key_wins(client, db, production_sync, monkeypatch):
    ps = production_sync
    r = post(client, [
        good(1, record_number=CODE_A, station='成品测试'),
        good(2, record_number=CODE_B, station='成品测试'),
        good(3, record_number=CODE_A, station='FQC', company='苏州智子', test_time_ms=T_MS + 60_000),
    ])
    assert len(r.get_json()['accepted']) == 3
    db.tables['test_records'] += [_legacy(n, serial_code=tok) for n, tok in enumerate(LEGACY_TOKS[:3])]
    body = _call(ps, db, monkeypatch, ps.production_inflight, 'product=ZZ-H2500011&days=36500')
    fin = body['products']['ZZ-H2500011']['finished']
    assert fin['line_passed'] == 5                # 3 个 token + 2 个新码
    assert fin['fqc_seen'] == 1
    assert fin['pending'] == 4
    assert fin['serials'] == sorted(LEGACY_TOKS[:3] + [CODE_B])   # CODE_A 已过 FQC


def test_core_inflight_excludes_aug_sep_oct_shipments(db, production_sync, monkeypatch):
    ps = production_sync
    db.tables['test_records'] = [
        # 收货端代工厂(恒通)有成品记录，识别为 recv_co={'恒通'}
        {'product_code': 'ZZ-H2500011', 'company': '恒通', 'station': '成品测试',
         'record_number': CODE_A, 'overall': 'PASS', 'timestamp': '2026-11-10T02:00:00+00:00'},
        # 8、9、10 月北磁磁芯检 PASS（旧账，应被默认清掉不计）
        {'product_code': 'ZZ-H2500011-磁芯检', 'company': '北磁', 'station': '磁芯检',
         'core_number': '2101', 'overall': 'PASS', 'timestamp': '2026-08-20T02:00:00+00:00'},
        {'product_code': 'ZZ-H2500011-磁芯检', 'company': '北磁', 'station': '磁芯检',
         'core_number': '2501', 'overall': 'PASS', 'timestamp': '2026-09-15T02:00:00+00:00'},
        {'product_code': 'ZZ-H2500011-磁芯检', 'company': '北磁', 'station': '磁芯检',
         'core_number': '3301', 'overall': 'PASS', 'timestamp': '2026-10-25T02:00:00+00:00'},
        # 11–12 月北磁磁芯检 PASS：4101 已被恒通扫过，4501/4601 未扫 → 在途应为 2
        {'product_code': 'ZZ-H2500011-磁芯检', 'company': '北磁', 'station': '磁芯检',
         'core_number': '4101', 'overall': 'PASS', 'timestamp': '2026-11-18T02:00:00+00:00'},
        {'product_code': 'ZZ-H2500011-磁芯检', 'company': '北磁', 'station': '磁芯检',
         'core_number': '4501', 'overall': 'PASS', 'timestamp': '2026-11-28T02:00:00+00:00'},
        {'product_code': 'ZZ-H2500011-磁芯检', 'company': '北磁', 'station': '磁芯检',
         'core_number': '4601', 'overall': 'PASS', 'timestamp': '2026-12-02T02:00:00+00:00'},
        {'product_code': 'ZZ-H2500011-磁芯检', 'company': '恒通', 'station': '磁芯检',
         'core_number': '4101', 'overall': 'PASS', 'timestamp': '2026-11-22T02:00:00+00:00'},
    ]
    body = _call(ps, db, monkeypatch, ps.production_inflight, 'product=ZZ-H2500011&days=36500')
    core = body['products']['ZZ-H2500011']['core']
    assert core['core_from'] == '2026-11-01'
    assert core['ship_passed'] == 3
    assert core['pending'] == 2
    assert core['serials'] == ['4501', '4601']


def test_sync_normalizes_finished_code_scanned_by_old_station(client, db, production_sync, monkeypatch):
    ps = production_sync
    monkeypatch.setattr(ps, 'FEISHU_APP_ID', 'test-app')
    monkeypatch.setattr(ps, 'FEISHU_APP_SECRET', 'test-secret')
    monkeypatch.setattr(ps, '_list_product_tables', lambda: [{'table_id': 'tblTest', 'name': 'ZZ-H2500011'}])
    monkeypatch.setattr(ps, '_sync_legacy_results', lambda sb: {'total': 0})
    monkeypatch.setattr(ps, '_sync_product_specs', lambda sb: None)
    url = 'https://www.example.com/t/'

    def rec(rid, **fields):
        return {'record_id': rid, 'fields': {'测试时间': T_MS - 3600_000, '产品结果': 'FAIL', **fields}}

    monkeypatch.setattr(ps, '_list_records', lambda tid: [
        rec('recUrl', 序列码=url + CODE_A, 序号=''),                       # 1.7.4 扫新码:整段链接当序列码
        rec('recBare', 序列码=[{'text': ' 26hk04439 '}]),                  # 裸码、小写、富文本
        rec('recNum', 序号='26hk04447', 序列码=url + '26HK04447/'),         # 序号本身是新码
        rec('recTok', 序列码=TOK_REC, 序号='2602N0148'),                   # 旧码原样
        rec('recBoth', 序列码=url + '26HK04452', 序号='2602N0149'),        # 旧序号 + 新码链接:不猜,原样
        rec('recBadCheck', 序列码=url + '26HK04427'),                      # 校验位错:不是新码
    ])
    body = _call(ps, db, monkeypatch, ps.sync_production_data, method='POST')
    assert body['ok'] is True and body['total_upserted'] == 6
    ids = {r['feishu_record_id']: (r['serial_code'], r['record_number']) for r in db.tables['test_records']}
    assert ids == {
        'recUrl': (None, CODE_A),
        'recBare': (None, CODE_B),
        'recNum': (None, '26HK04447'),
        'recTok': (TOK_REC, '2602N0148'),
        'recBoth': (url + '26HK04452', '2602N0149'),
        'recBadCheck': (url + '26HK04427', None),
    }

    # 同一件后来在 1.7.5 工位直推 PASS:按一件算(先 FAIL 后 PASS),不是一件不合格 + 一件合格
    assert post(client, [good(1, record_number=CODE_A)]).get_json()['accepted'] == [uid(1)]
    summary = _call(ps, db, monkeypatch, ps.batch_summary, 'product=ZZ-H2500011')
    assert summary['id_field'] == 'record_number'
    assert summary['no_id_records'] == 1                                  # recBadCheck
    assert summary['units']['total'] == 5
    assert summary['units']['qualified'] == 1 and summary['units']['first_pass'] == 0

    # 归一后的新码行不再进补序号(以前每轮都会拿链接去查、永远查不到)
    writes = []
    monkeypatch.setattr(ps, '_feishu_write_number', lambda *a: writes.append(a) or True)
    backfill = _call(ps, db, monkeypatch, ps.backfill_numbers, 'limit=200')
    assert backfill['failed_serials'] == [url + '26HK04427']
    assert writes == []

    # 再同步一次结果不变(幂等,按 feishu_record_id 覆盖)
    _call(ps, db, monkeypatch, ps.sync_production_data, method='POST')
    assert len([r for r in db.tables['test_records'] if r['feishu_record_id'].startswith('rec')]) == 6


@pytest.mark.parametrize('text,expected', [
    (CODE_A, CODE_A),
    ('26hk04426', CODE_A),
    (' https://www.example.com/t/26hk04426/ ', CODE_A),
    ('HTTP://EXAMPLE.COM/t/26HK04426', CODE_A),
    ('\ufeff26HK04439\u3000', CODE_B),
    ('26HK04427', None),                                     # 校验位错
    ('260YN0062', None),
    ('2602N0186', None),
    (TOK_REC, None),
    ('https://example.feishu.cn/record/' + TOK_REC, None),
    ('https://www.example.com/t/26HK04426/x', None),
    ('https://evil.example.com/t/26HK04426', None),
    ('２６HK04426', None),                                    # 全角数字
    ('', None),
    (None, None),
    (26, None),
])
def test_parse_finished_code_matches_autotest_rule(text, expected):
    from ww_order_api import parse_finished_code
    assert parse_finished_code(text) == expected
