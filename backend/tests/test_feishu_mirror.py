"""Feishu mirror: Feishu stays authoritative; the mirror copies every in-use table without losing or inventing data."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import feishu_mirror as fm  # noqa: E402


# ---------------- in-memory stand-in for the three mirror tables ----------------

class _Q:
    def __init__(self, db, table):
        self.db, self.table, self.op, self.payload, self.filters, self.window = db, table, 'select', None, [], None

    def select(self, _cols):
        self.op = 'select'
        return self

    def eq(self, k, v):
        self.filters.append(lambda r: r.get(k) == v)
        return self

    def in_(self, k, vs):
        self.filters.append(lambda r: r.get(k) in vs)
        return self

    def order(self, *_a, **_k):
        return self

    def limit(self, n):
        self.window = (0, n - 1)
        return self

    def range(self, a, b):
        self.window = (a, b)
        return self

    def upsert(self, rows, on_conflict=''):
        self.op, self.payload, self.keys = 'upsert', rows if isinstance(rows, list) else [rows], on_conflict.split(',')
        return self

    def update(self, d):
        self.op, self.payload = 'update', d
        return self

    def insert(self, d):
        self.op, self.payload = 'insert', d
        return self

    def execute(self):
        if self.db.get('_fail'):
            raise RuntimeError('relation "feishu_mirror_run" does not exist')
        rows = self.db.setdefault(self.table, [])
        self.db.setdefault('_writes', [])
        if self.op == 'select':
            hit = [dict(r) for r in rows if all(f(r) for f in self.filters)]
            if self.window:
                hit = hit[self.window[0]:self.window[1] + 1]
            return SimpleNamespace(data=hit)
        self.db['_writes'].append((self.table, self.op))
        if self.op == 'upsert':
            for p in self.payload:
                old = next((r for r in rows if all(r.get(k) == p.get(k) for k in self.keys)), None)
                if old:
                    old.update(p)
                else:
                    rows.append({'first_seen_at': 'now', **p})
            return SimpleNamespace(data=self.payload)
        if self.op == 'update':
            for r in rows:
                if all(f(r) for f in self.filters):
                    r.update(self.payload)
            return SimpleNamespace(data=[])
        row = {'id': len(rows) + 1, **self.payload}
        rows.append(row)
        return SimpleNamespace(data=[row])


class _Bucket:
    def __init__(self, store):
        self.store = store

    def upload(self, path, data, _opts):
        if path in self.store:
            raise RuntimeError('The resource already exists (409 Duplicate)')
        self.store[path] = data


class FakeSB:
    def __init__(self):
        self.db, self.files = {}, {}
        self.storage = SimpleNamespace(from_=lambda _b: _Bucket(self.files))

    def table(self, name):
        return _Q(self.db, name)

    def rows(self, table):
        return self.db.get(table, [])

    def writes(self):
        return self.db.get('_writes', [])


# ---------------- pure functions ----------------

def test_flat_turns_feishu_values_into_readable_text():
    assert fm.flat([{'text': '绝缘', 'type': 'text'}, {'text': '纸', 'type': 'text'}]) == '绝缘纸'
    assert fm.flat([{'record_ids': ['r1', 'r2'], 'text': '乐马,华远', 'text_arr': ['乐马', '华远'], 'type': 'text'}]) == '乐马,华远'
    assert fm.flat(['原边电容', '副边电容']) == '原边电容,副边电容'
    assert fm.flat([{'file_token': 'f1', 'name': 'a.pdf', 'size': 3}, {'file_token': 'f2', 'name': 'b.pdf'}]) == 'a.pdf,b.pdf'
    assert fm.flat([{'id': 'ou_1', 'name': '张三'}, {'id': 'ou_2', 'name': '李四'}]) == '张三,李四'
    assert fm.flat({'type': 1, 'value': [{'text': 'ZB-000001', 'type': 'text'}]}) == 'ZB-000001'
    assert fm.flat([{'record_ids': None, 'text': None, 'text_arr': [], 'type': 'text'}]) == ''
    assert fm.flat(1743955200000, 5) == '2025-04-07T00:00:00+08:00'
    assert fm.flat(1743955200000) == 1743955200000          # 不是日期字段的数字原样保留
    assert fm.flat('2.58') == '2.58' and fm.flat(True) is True and fm.flat(None) is None


def test_links_keep_record_ids():
    fields = {'客户': [{'record_ids': ['rc1'], 'text': '乐马', 'text_arr': ['乐马'], 'type': 'text'}],
              '子件列表': [{'record_ids': None, 'text': None, 'text_arr': [], 'type': 'text'}],
              '名称': '订单A'}
    assert fm.links_of(fields, {'子件列表': 21}) == {'客户': ['rc1'], '子件列表': []}


def test_hash_ignores_attachment_urls_but_not_content():
    a = {'附件': [{'file_token': 'f1', 'name': 'a.pdf', 'url': 'u1', 'tmp_url': 't1'}], '数量': 1}
    b = {'附件': [{'file_token': 'f1', 'name': 'a.pdf', 'url': 'u2', 'tmp_url': 't2'}], '数量': 1}
    assert fm.content_hash(a) == fm.content_hash(b)
    assert fm.content_hash(a) != fm.content_hash({**a, '数量': 2})


def test_storage_path_is_ascii_only():
    assert fm.storage_path('tblA', 'tok', '出库单_OUT-1.PDF') == 'tblA/tok.pdf'
    assert fm.storage_path('tblA', 'tok', '没有扩展名') == 'tblA/tok'
    assert fm.storage_path('tblA', 'tok', 'x.中文') == 'tblA/tok'


def _rec(rid, **fields):
    return {'record_id': rid, 'fields': fields, 'created_time': 1761100000000, 'last_modified_time': 1761100000000,
            'created_by': {'name': 'soai'}, 'last_modified_by': {'name': '陈立言'}}


def test_plan_classifies_new_changed_unchanged_restored_deleted():
    recs = [_rec('r1', 名称='A'), _rec('r2', 名称='B2'), _rec('r3', 名称='C'), _rec('r4', 名称='D')]
    existing = {'r2': {'content_hash': fm.content_hash({'名称': 'B'}), 'deleted_at': None},
                'r3': {'content_hash': fm.content_hash({'名称': 'C'}), 'deleted_at': None},
                'r4': {'content_hash': fm.content_hash({'名称': 'D'}), 'deleted_at': '2026-10-01'},
                'r5': {'content_hash': 'x', 'deleted_at': None}}
    ups, gone, n, guard = fm.plan_table('tblA', '订单', recs, {}, existing, 'now')
    assert [u['record_id'] for u in ups] == ['r1', 'r2', 'r4']
    assert gone == ['r5'] and guard is None
    assert n == {'feishu': 4, 'new': 1, 'changed': 1, 'restored': 1, 'unchanged': 1, 'deleted': 1}
    assert ups[2]['deleted_at'] is None                      # 飞书里又出现了:清掉删除标记
    assert ups[0]['last_modified_by'] == '陈立言' and ups[0]['created_time'].endswith('+08:00')


def test_delete_guard_blocks_mass_deletion_and_empty_reads():
    existing = {f'r{i}': {'content_hash': 'h', 'deleted_at': None} for i in range(40)}
    _, gone, n, guard = fm.plan_table('tblA', '订单', [_rec(f'r{i}') for i in range(30)], {}, existing, 'now')
    assert gone == [] and n['deleted'] == 0 and '保护阈值' in guard     # 一次少 10 条(25%)
    _, gone, _, guard = fm.plan_table('tblA', '订单', [], {}, existing, 'now')
    assert gone == [] and guard                                       # 飞书一条都没读到
    _, gone, _, guard = fm.plan_table('tblA', '订单', [_rec(f'r{i}') for i in range(36)], {}, existing, 'now')
    assert len(gone) == 4 and guard is None                           # 少 4 条(10%)正常标删除


# ---------------- whole runs against the fake ----------------

@pytest.fixture
def feishu(monkeypatch):
    state = {'records': {'tblA': [_rec('r1', 名称='A', 附件=[{'file_token': 'f1', 'name': 'a.pdf', 'size': 3, 'type': 'application/pdf'}]),
                                  _rec('r2', 名称='B')]},
             'fail_download': set(), 'downloads': 0}
    monkeypatch.setattr(fm, 'list_field_types', lambda tid, tok: {'名称': 1, '附件': 17})
    monkeypatch.setattr(fm, 'list_records', lambda tid, tok: state['records'][tid])

    def download(tok, tid, file_token):
        state['downloads'] += 1
        if file_token in state['fail_download']:
            raise fm.FeishuError('HTTP 500')
        return b'pdf'
    monkeypatch.setattr(fm, 'download_file', download)
    return state


def test_first_run_copies_everything_and_second_run_writes_nothing(feishu):
    sb = FakeSB()
    res = fm.run('test', tables={'tblA': '订单'}, sb=sb, token='t')
    assert res['ok'], res
    assert {r['record_id'] for r in sb.rows('feishu_mirror')} == {'r1', 'r2'}
    assert sb.rows('feishu_mirror')[0]['fields_text']['附件'] == 'a.pdf'
    assert sb.files == {'tblA/f1.pdf': b'pdf'} and sb.rows('feishu_mirror_file')[0]['storage_path'] == 'tblA/f1.pdf'
    run_row = sb.rows('feishu_mirror_run')[0]
    assert run_row['ok'] is True and run_row['summary']['订单']['new'] == 2

    before = len(sb.writes())
    res = fm.run('test', tables={'tblA': '订单'}, sb=sb, token='t')
    data_writes = [w for w in sb.writes()[before:] if w[0] != 'feishu_mirror_run']
    assert res['ok'] and data_writes == [] and feishu['downloads'] == 1   # 没变就不写、不重下


def test_removed_record_is_marked_not_deleted(feishu):
    sb = FakeSB()
    fm.run('test', tables={'tblA': '订单'}, sb=sb, token='t')
    feishu['records']['tblA'] = feishu['records']['tblA'][:1]
    fm.run('test', tables={'tblA': '订单'}, sb=sb, token='t')
    r2 = next(r for r in sb.rows('feishu_mirror') if r['record_id'] == 'r2')
    assert r2['deleted_at'] and len(sb.rows('feishu_mirror')) == 2


def test_failed_attachment_is_recorded_and_retried(feishu):
    sb = FakeSB()
    feishu['fail_download'] = {'f1'}
    res = fm.run('test', tables={'tblA': '订单'}, sb=sb, token='t')
    assert not res['ok'] and sb.rows('feishu_mirror_file')[0]['storage_path'] is None
    assert '附件转存失败' in sb.rows('feishu_mirror_run')[0]['error']
    feishu['fail_download'] = set()
    res = fm.run('test', tables={'tblA': '订单'}, sb=sb, token='t')
    assert res['ok'] and sb.rows('feishu_mirror_file')[0]['storage_path'] == 'tblA/f1.pdf'


def test_one_table_failing_does_not_stop_the_others(feishu, monkeypatch):
    sb = FakeSB()
    feishu['records']['tblB'] = [_rec('b1', 名称='X')]

    def records(tid, tok):
        if tid == 'tblA':
            raise fm.FeishuError('code=1254290 msg=TooManyRequest')
        return feishu['records'][tid]
    monkeypatch.setattr(fm, 'list_records', records)
    res = fm.run('test', tables={'tblA': '订单', 'tblB': '仓库'}, sb=sb, token='t')
    assert not res['ok'] and 'TooManyRequest' in res['summary']['订单']['error']
    assert [r['record_id'] for r in sb.rows('feishu_mirror')] == ['b1']


def test_dry_run_writes_nothing(feishu):
    sb = FakeSB()
    res = fm.run('test', tables={'tblA': '订单'}, sb=sb, token='t', dry_run=True)
    assert res['ok'] and res['summary']['订单']['new'] == 2 and sb.writes() == [] and sb.files == {}


def test_kick_never_raises_when_tables_are_missing(monkeypatch):
    sb = FakeSB()
    sb.db['_fail'] = True
    monkeypatch.setattr(fm, '_sb', lambda: sb)
    monkeypatch.setitem(fm._state, 'checked_at', 0.0)
    monkeypatch.setitem(fm._state, 'off_until', 0.0)
    assert fm.kick() is False and fm._state['off_until'] > 0
    assert fm.kick() is False                                       # 一小时内不再查


def test_daily_check_still_answers_when_mirror_blows_up(monkeypatch):
    """镜像只是顺带触发:kick 出任何问题,库存对账接口照常返回"""
    from datetime import datetime
    from flask import Flask
    import inv_ledger_api as ledger
    sb = FakeSB()
    sb.db['inv_sync_log'] = [{'ran_at': datetime.now(ledger._CN).isoformat(), 'mismatches': 2}]
    monkeypatch.setattr(ledger, '_sb', lambda: sb)

    def boom(*_a, **_k):
        raise RuntimeError('mirror exploded')
    monkeypatch.setattr(fm, 'kick', boom)
    app = Flask(__name__)
    app.register_blueprint(ledger.inv_bp)
    r = app.test_client().get('/api/erp/inv/daily-check')
    assert r.status_code == 200 and r.get_json()['success'] is True and r.get_json()['triggered'] is False


def test_positions_follow_feishu_order_and_a_move_alone_is_written():
    recs = [_rec('r2', 名称='B'), _rec('r1', 名称='A'), _rec('r3', 名称='C')]
    ups, _, n, _ = fm.plan_table('tblA', '订单', recs, {}, {}, 'now', with_pos=True)
    assert [(u['record_id'], u['feishu_pos']) for u in ups] == [('r2', 0), ('r1', 1), ('r3', 2)]
    existing = {u['record_id']: {'content_hash': u['content_hash'], 'deleted_at': None, 'feishu_pos': u['feishu_pos']} for u in ups}
    ups, _, n, _ = fm.plan_table('tblA', '订单', recs, {}, existing, 'now', with_pos=True)
    assert ups == [] and n['moved'] == 0 and n['unchanged'] == 3
    reordered = [recs[1], recs[0], recs[2]]                    # someone dragged r1 above r2 in Feishu
    ups, _, n, _ = fm.plan_table('tblA', '订单', reordered, {}, existing, 'now', with_pos=True)
    assert sorted((u['record_id'], u['feishu_pos']) for u in ups) == [('r1', 0), ('r2', 1)] and n['moved'] == 2
    ups, _, n, _ = fm.plan_table('tblA', '订单', recs, {}, {}, 'now')         # column not there yet
    assert all('feishu_pos' not in u for u in ups) and 'moved' not in n


def test_has_pos_detects_missing_column_and_caches_it(monkeypatch):
    class Boom:
        def table(self, _):
            raise RuntimeError("{'message': 'column feishu_mirror.feishu_pos does not exist', 'code': '42703'}")
    monkeypatch.setattr(fm, '_pos', {'ok': None, 'at': 0.0})
    assert fm.has_pos(Boom()) is False and fm._pos['ok'] is False
    assert fm.has_pos(FakeSB()) is False                       # cached for an hour
    monkeypatch.setattr(fm, '_pos', {'ok': None, 'at': 0.0})
    assert fm.has_pos(FakeSB()) is True


def test_run_records_positions_when_the_column_exists(feishu, monkeypatch):
    monkeypatch.setattr(fm, '_pos', {'ok': True, 'at': 0.0})
    sb = FakeSB()
    fm.run('test', tables={'tblA': '订单'}, sb=sb, token='t')
    assert {r['record_id']: r['feishu_pos'] for r in sb.rows('feishu_mirror')} == {'r1': 0, 'r2': 1}
    assert 'moved' in sb.rows('feishu_mirror_run')[0]['summary']['订单']


# ---------------- 线上是 Python 3.9:fromisoformat 只认 3/6 位小数秒、不认 'Z' ----------------
import re as _re
from datetime import datetime as _dt, timezone as _tz


class _Py39Datetime(_dt):
    """按 Python 3.9 的规矩解析,本机 3.11 上也能复现线上的报错"""
    @classmethod
    def fromisoformat(cls, s):
        m = _re.search(r'\.(\d+)', s)
        if s.endswith('Z') or (m and len(m.group(1)) not in (3, 6)):
            raise ValueError(f'Invalid isoformat string: {s!r}')
        return _dt.fromisoformat(s)


@pytest.fixture
def py39(monkeypatch):
    monkeypatch.setattr(fm, 'datetime', _Py39Datetime)


def test_parse_ts_survives_python39(py39):
    with pytest.raises(ValueError):
        _Py39Datetime.fromisoformat('2026-10-23T09:32:18.29644+00:00')       # 线上真实出现过的时间
    assert fm.parse_ts('2026-10-23T09:32:18.29644+00:00') == _dt(2026, 10, 23, 9, 32, 18, 296440, _tz.utc)
    assert fm.parse_ts('2026-10-23T09:32:18Z') == _dt(2026, 10, 23, 9, 32, 18, tzinfo=_tz.utc)
    assert fm.parse_ts('2026-10-23T09:32:18.123456789+08:00').microsecond == 123456
    assert fm.parse_ts('2026-10-23 09:32:18.5').tzinfo is not None


def test_due_with_the_real_production_timeline(py39):
    """线上第 5 条运行记录是 5 位小数秒:以前整轮不到期时一解析就报错,主数据 10 分钟同步再也没跑"""
    runs = [{'started_at': '2026-10-24T11:17:36.933251+00:00', 'trigger': 'daily-check'},
            {'started_at': '2026-10-24T09:56:15.650596+00:00', 'trigger': 'daily-check'},
            {'started_at': '2026-10-23T09:32:18.29644+00:00', 'trigger': 'daily-check:master'}]
    assert fm.due(runs, _dt(2026, 10, 24, 11, 58, tzinfo=_tz.utc)) == 'master'
    assert fm.due(runs, _dt(2026, 10, 24, 11, 20, tzinfo=_tz.utc)) is None
    assert fm.due(runs, _dt(2026, 10, 24, 12, 20, tzinfo=_tz.utc)) == 'all'


def test_kick_does_not_go_quiet_for_an_hour_on_unexpected_errors(monkeypatch, capsys):
    class Boom:
        def __init__(self, msg):
            self.msg = msg

        def table(self, _):
            raise ValueError(self.msg)
    monkeypatch.setitem(fm._state, 'checked_at', 0.0)
    monkeypatch.setitem(fm._state, 'off_until', 0.0)
    monkeypatch.setattr(fm, '_sb', lambda: Boom('Invalid isoformat string'))
    assert fm.kick() is False and fm._state['off_until'] == 0.0          # 只是 5 分钟后再试
    assert 'Invalid isoformat string' in capsys.readouterr().err           # 而且打进了日志
    monkeypatch.setitem(fm._state, 'checked_at', 0.0)
    monkeypatch.setattr(fm, '_sb', lambda: Boom("Could not find the table 'public.feishu_mirror_run' (PGRST205)"))
    assert fm.kick() is False and fm._state['off_until'] > 0              # 表没建:一小时内不再查


def test_inventory_daily_check_date_survives_python39(py39, monkeypatch):
    import inv_ledger_api as ledger
    monkeypatch.setattr(ledger, 'datetime', _Py39Datetime)
    assert ledger._cn_date('2026-10-23T16:30:18.29644+00:00') == '2026-10-24'   # 北京时间已是 24 日
