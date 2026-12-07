"""Master-data read layer: same Feishu-shaped records, from Feishu or the mirror, never worse than Feishu."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import feishu_mirror as fm  # noqa: E402
import master_data as md  # noqa: E402

SUP = md.SUPPLIER
UTC = timezone.utc


class _Q:
    def __init__(self, db, table):
        self.db, self.table, self.op, self.payload, self.f, self.win = db, table, 'select', None, [], None

    def select(self, _c):
        return self

    def eq(self, k, v):
        self.f.append(lambda r: r.get(k) == v)
        return self

    def is_(self, k, v):
        self.f.append(lambda r: r.get(k) is None if v == 'null' else True)
        return self

    def in_(self, k, vs):
        self.f.append(lambda r: r.get(k) in vs)
        return self

    def order(self, col, *_a, desc=False, **_k):
        self.orders = getattr(self, 'orders', []) + [(col, desc)]
        return self

    def limit(self, n):
        self.win = (0, n - 1)
        return self

    def range(self, a, b):
        self.win = (a, b)
        return self

    def upsert(self, row, on_conflict=''):
        self.op, self.payload, self.keys = 'upsert', row, on_conflict.split(',')
        return self

    def update(self, d):
        self.op, self.payload = 'update', d
        return self

    def execute(self):
        if self.db.get('_boom'):
            raise RuntimeError('supabase down')
        rows = self.db.setdefault(self.table, [])
        self.db['_touched'] = True
        if self.op == 'select':
            hit = [dict(r) for r in rows if all(f(r) for f in self.f)]
            for col, desc in reversed(getattr(self, 'orders', [])):   # stable sorts, last key first
                hit.sort(key=lambda r: (r.get(col) is None, r.get(col) if r.get(col) is not None else 0), reverse=desc)
            return SimpleNamespace(data=hit[self.win[0]:self.win[1] + 1] if self.win else hit)
        if self.op == 'upsert':
            old = next((r for r in rows if all(r.get(k) == self.payload.get(k) for k in self.keys)), None)
            (old.update(self.payload) if old else rows.append(dict(self.payload)))
            return SimpleNamespace(data=[])
        for r in rows:
            if all(f(r) for f in self.f):
                r.update(self.payload)
        return SimpleNamespace(data=[])


class FakeSB:
    def __init__(self):
        self.db = {}

    def table(self, name):
        return _Q(self.db, name)


def _run(minutes_ago, tables=('供应商建档',), error=None, trigger='daily-check', pos=True):
    t = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return {'started_at': (t - timedelta(minutes=1)).isoformat(), 'finished_at': t.isoformat(), 'trigger': trigger,
            'summary': {n: ({'error': error} if error else {'feishu': 1, **({'moved': 0} if pos else {})}) for n in tables}}


def _mrow(rid, fields, deleted=None, pos=None):
    return {'table_id': SUP, 'record_id': rid, 'fields': fields, 'content_hash': fm.content_hash(fields), 'feishu_pos': pos,
            'deleted_at': deleted, 'created_time': '2025-01-01T00:00:00+08:00', 'created_by': '赵明远'}


@pytest.fixture
def sb(monkeypatch):
    s = FakeSB()
    monkeypatch.setattr(md, '_client', {'sb': s})
    monkeypatch.setattr(md, '_cache', {'runs': None, 'runs_at': 0.0, 'ftypes': {}, 'ctx': None, 'ctx_at': 0.0})
    monkeypatch.setattr(md, '_stats', {n: md.Counter() for n in md.TABLES.values()})
    monkeypatch.setattr(md, '_last_diff', {})
    monkeypatch.setattr(md, '_last_rebuilt', {})
    kicks = []
    monkeypatch.setattr(fm, 'kick', lambda trigger='x': kicks.append(trigger) or True)
    s.kicks = kicks
    s.db['feishu_mirror_run'] = [_run(5)]
    s.db['feishu_mirror'] = [_mrow('r1', {'供应商厂家': '恒通'}, pos=1), _mrow('r2', {'供应商厂家': '华远'}, pos=0),
                             _mrow('r3', {'供应商厂家': '已删'}, deleted='2026-10-01', pos=2)]
    return s


FEISHU = [{'id': 'r2', 'record_id': 'r2', 'fields': {'供应商厂家': '华远'}},     # 飞书顺序:r2 在前
          {'id': 'r1', 'record_id': 'r1', 'fields': {'供应商厂家': '恒通'}}]


def _feishu_list(calls):
    def f():
        calls.append(1)
        return [dict(x) for x in FEISHU]
    return f


def test_feishu_mode_is_untouched(sb, monkeypatch):
    monkeypatch.delenv('MASTER_READ', raising=False)
    sb.db['_boom'] = True                                  # the mirror must not even be looked at
    calls = []
    assert md.list_records(SUP, _feishu_list(calls)) == FEISHU and calls == [1]
    assert md.get_record(SUP, 'r1', lambda: FEISHU[0]) == FEISHU[0]
    monkeypatch.setenv('MASTER_READ', 'nonsense')
    assert md.mode() == 'feishu'


def test_supabase_mode_reads_the_mirror_in_feishu_shape(sb, monkeypatch):
    monkeypatch.setenv('MASTER_READ', 'supabase')
    calls = []
    got = md.list_records(SUP, _feishu_list(calls))
    assert got == FEISHU and calls == []                   # Feishu order, same shape, deleted r3 left out
    assert md.get_record(SUP, 'r2', lambda: pytest.fail('should not hit Feishu')) == FEISHU[0]


@pytest.mark.parametrize('runs,why', [
    ([_run(45)], 'fallback_stale'),                         # last good sync too old
    ([_run(2, error='TooManyRequest')], 'fallback_stale'),  # last run failed for this table
    ([], 'fallback_stale'),                                 # never synced
])
def test_supabase_mode_falls_back_when_mirror_is_stale(sb, monkeypatch, runs, why):
    monkeypatch.setenv('MASTER_READ', 'supabase')
    sb.db['feishu_mirror_run'] = runs
    calls = []
    assert md.list_records(SUP, _feishu_list(calls)) == FEISHU and calls == [1]
    assert md._stats['供应商建档'][why] == 1 and sb.kicks == ['read']


def test_supabase_mode_falls_back_on_empty_mirror_or_error(sb, monkeypatch):
    monkeypatch.setenv('MASTER_READ', 'supabase')
    sb.db['feishu_mirror'] = []
    calls = []
    assert md.list_records(SUP, _feishu_list(calls)) == FEISHU and calls == [1]
    md._cache['runs'] = None
    sb.db['_boom'] = True
    assert md.list_records(SUP, _feishu_list(calls)) == FEISHU and calls == [1, 1]
    assert md._stats['供应商建档']['fallback_empty'] == 1 and md._stats['供应商建档']['fallback_error'] == 1


def test_get_miss_goes_to_feishu_and_fills_the_mirror(sb, monkeypatch):
    monkeypatch.setenv('MASTER_READ', 'supabase')
    filled = []
    monkeypatch.setattr(md, 'refresh_async', lambda tid, rid, rec=None: filled.append((tid, rid, rec)))
    new = {'record_id': 'r9', 'fields': {'供应商厂家': '新厂'}}
    assert md.get_record(SUP, 'r9', lambda: new) == new
    assert md.get_record(SUP, 'r3', lambda: None) is None          # deleted in mirror, gone in Feishu
    assert filled == [(SUP, 'r9', new)]


def test_shadow_returns_feishu_and_reports_differences(sb, monkeypatch):
    monkeypatch.setenv('MASTER_READ', 'shadow')
    calls = []
    assert md.list_records(SUP, _feishu_list(calls)) == FEISHU
    assert md._stats['供应商建档']['shadow_checks'] == 1 and md._stats['供应商建档']['shadow_mismatch'] == 0

    feishu_now = [{'record_id': 'r1', 'fields': {'供应商厂家': '恒通电子'}},     # changed
                  {'record_id': 'r4', 'fields': {'供应商厂家': '刚建'}}]         # not in mirror yet; r2 gone
    assert md.list_records(SUP, lambda: feishu_now) == feishu_now
    diff = md._last_diff['供应商建档']
    assert diff['missing'] == ['r4'] and diff['extra'] == ['r2'] and diff['changed'] == ['r1']
    assert diff['fields'] == {'r1': ['供应商厂家']}
    sb.db['_boom'] = True
    assert md.list_records(SUP, lambda: feishu_now) == feishu_now     # mirror trouble never breaks the read
    assert md._stats['供应商建档']['shadow_error'] == 1


def test_refresh_upserts_and_marks_deleted_without_wiping_metadata(sb, monkeypatch):
    monkeypatch.setattr(fm, '_token', lambda: 't')
    monkeypatch.setattr(md, '_field_types', lambda tid, tok: {'供应商厂家': 1})
    assert md.refresh(SUP, 'r1', rec={'record_id': 'r1', 'fields': {'供应商厂家': '恒通电子'}}) == 'ok'
    r1 = next(r for r in sb.db['feishu_mirror'] if r['record_id'] == 'r1')
    assert r1['fields_text'] == {'供应商厂家': '恒通电子'} and r1['created_by'] == '赵明远'   # metadata kept
    monkeypatch.setattr(md, '_feishu_get_one', lambda tid, rid, tok: None)
    assert md.refresh(SUP, 'r2') == 'deleted'
    assert next(r for r in sb.db['feishu_mirror'] if r['record_id'] == 'r2')['deleted_at']
    assert md.refresh('tblNotMaster', 'x') == 'skip'


def test_mirror_schedule_master_every_10_min_full_every_hour():
    now = datetime.now(UTC)

    def run(mins, trig):
        return {'started_at': (now - timedelta(minutes=mins)).isoformat(), 'trigger': trig}
    assert fm.due([], now) == 'all'
    assert fm.due([run(61, 'daily-check')], now) == 'all'
    assert fm.due([run(30, 'daily-check')], now) == 'master'
    assert fm.due([run(30, 'daily-check'), run(3, 'daily-check:master')], now) is None
    assert fm.due([run(30, 'manual'), run(12, 'read:master')], now) == 'master'
    assert fm.due([run(30, 'daily-check'), run(2, 'manual:subset')], now) == 'master'   # 挑表手跑不算
    assert fm.due([run(70, 'daily-check'), run(2, 'daily-check:master')], now) == 'all'


def test_status_endpoint(sb, monkeypatch):
    from flask import Flask
    monkeypatch.setenv('MASTER_READ', 'shadow')
    app = Flask(__name__)
    app.register_blueprint(md.master_bp)
    j = app.test_client().get('/api/erp/master-data/status').get_json()
    assert j['success'] and j['mode'] == 'shadow'
    assert j['tables']['供应商建档']['fresh'] is True and j['tables']['产品型号']['age_min'] is None


def test_supabase_mode_waits_until_the_mirror_knows_feishu_order(sb, monkeypatch):
    """加列 SQL 没执行、或执行后还没同步过一轮:按位置排是错的,照旧读飞书"""
    monkeypatch.setenv('MASTER_READ', 'supabase')
    sb.db['feishu_mirror_run'] = [_run(3, pos=False)]
    calls = []
    assert md.list_records(SUP, _feishu_list(calls)) == FEISHU and calls == [1]
    assert md._stats['供应商建档']['fallback_no_order'] == 1
    md._cache['runs'] = None
    sb.db['feishu_mirror_run'] = [_run(3, pos=True), _run(13, pos=False)]
    assert md.list_records(SUP, _feishu_list(calls)) == FEISHU and calls == [1]   # now from the mirror
    assert md.order_ready(SUP) is True


# ---------------- MASTER_SOURCE=md:从正式表读,还原成飞书的样子 ----------------
import md_model as mm  # noqa: E402


def _sup_mirror(rid, name, pos, **extra):
    fields = {'供应商厂家': name + ' ', '供应商厂家名称': None, '供应商代码': None, '供应商类别': None, '类别代码': None,
              '主营业务范围': None, '付款方式': '款到发货', '联系人': '', '电话': None, '邮箱': None, '关联': None,
              '子件建档': [{'text': None, 'type': 'text', 'table_id': 'x', 'text_arr': [], 'record_ids': None}], **extra}
    text = {k: (v.strip() if isinstance(v, str) else v) for k, v in fields.items()}
    return {'table_id': SUP, 'record_id': rid, 'fields': fields, 'fields_text': text, 'links': {},
            'content_hash': fm.content_hash(fields), 'deleted_at': None, 'feishu_pos': pos}


@pytest.fixture
def md_sb(sb, monkeypatch):
    monkeypatch.setenv('MASTER_READ', 'supabase')
    monkeypatch.setenv('MASTER_SOURCE', 'md')
    monkeypatch.delenv('MASTER_AUTHORITY', raising=False)
    mirror = [_sup_mirror('r2', '华远', 0), _sup_mirror('r1', '恒通', 1)]
    sb.db['feishu_mirror'] = mirror
    sb.db['md_supplier'] = [{**mm.to_md('供应商建档', m), 'active': True} for m in mirror]
    for t in ('md_customer', 'md_product', 'md_subitem'):
        sb.db[t] = []
    return sb


def test_md_source_is_byte_identical_to_the_mirror_while_in_sync(md_sb):
    got = md.list_records(SUP, lambda: pytest.fail('must not fall back to Feishu'))
    assert [g['record_id'] for g in got] == ['r2', 'r1']                        # 飞书顺序
    assert [g['fields'] for g in got] == [m['fields'] for m in md_sb.db['feishu_mirror']]   # 尾空格、空串都在
    st = md._stats['供应商建档']
    assert st['list_from_md'] == 1 and st.get('md_rebuilt_fields', 0) == 0


def test_md_source_follows_md_when_it_differs(md_sb):
    md_sb.db['md_supplier'][1]['name'] = '徐州恒通'                              # 以后 ERP 先写正式表的情形
    md_sb.db['md_supplier'].append({**mm.to_md('供应商建档', _sup_mirror('r9', '新厂', 9)), 'active': True})  # 只在正式表
    md_sb.db['md_supplier'][0]['active'] = False                                 # 停用
    got = md.list_records(SUP, lambda: pytest.fail('no fallback'))
    assert [g['record_id'] for g in got] == ['r1', 'r9']                         # 停用的不出,正式表独有的排最后
    assert got[0]['fields']['供应商厂家'] == '徐州恒通' and got[0]['fields']['联系人'] == ''
    assert got[1]['fields']['供应商厂家'] == '新厂' and got[1]['fields']['付款方式'] == '款到发货'
    assert md._stats['供应商建档']['md_rebuilt_fields'] >= 2
    assert md._last_rebuilt['供应商建档']['no_mirror_row'] is True


def test_md_source_get_record(md_sb):
    md_sb.db['md_supplier'][1]['name'] = '徐州恒通'
    got = md.get_record(SUP, 'r1', lambda: pytest.fail('no fallback'))
    assert got['record_id'] == 'r1' and got['fields']['供应商厂家'] == '徐州恒通'
    assert md._stats['供应商建档']['get_from_md'] == 1


def test_md_authority_does_not_need_a_fresh_mirror(md_sb, monkeypatch):
    md_sb.db['feishu_mirror_run'] = [_run(500)]                                  # 镜像 8 小时没同步
    calls = []
    assert len(md.list_records(SUP, _feishu_list(calls))) == 2 and calls == [1]  # 飞书为准:太旧就回落
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    md._cache['runs'] = None
    assert len(md.list_records(SUP, _feishu_list(calls))) == 2 and calls == [1]  # 正式表为准:照读正式表
