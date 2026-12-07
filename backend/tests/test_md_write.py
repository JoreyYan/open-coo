"""md_write: ERP 主数据写入。假飞书(会发自动编号、按公式算料号)+ 假库,把飞书为准 / 正式表为准两种顺序都跑通。"""
import copy
from pathlib import Path
import sys
import threading
import uuid
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
import feishu_mirror as fm  # noqa: E402
import master_data as md  # noqa: E402
import md_model as mm  # noqa: E402
import md_sync  # noqa: E402
import md_write as mw  # noqa: E402

TID = mm.TABLE_ID
KIND_TYPE = {'text': 1, 'number': 2, 'single': 3, 'payment': 3, 'multi': 4, 'date': 5, 'check': 7,
             'link': 18, 'link1': 18, 'formula': 20, 'auto': 1005, 'serial4': 1005}
FTYPES = {TID[n]: {e[0]: KIND_TYPE[e[1]] for e in mm.RECON[n]} for n in mm.ORDER}
CATS = {'磁芯': '0003', 'PCB': '0002'}
PRIMARY = {'客户列表': '简称', '产品型号': '产品名称', '供应商建档': '供应商厂家', '子件建档': '产品名称'}
MD_DEFAULTS = {'disabled': False, 'disabled_at': None, 'disabled_by': None}


# ---------------- 假库 ----------------

class Q:
    def __init__(self, sb, table):
        self.sb, self.table, self.op, self.payload = sb, table, 'select', None
        self.filters, self.win, self.orders, self.conflict = [], None, [], None

    def select(self, _cols='*'):
        return self

    def eq(self, k, v):
        self.filters.append(lambda r: r.get(k) == v)
        return self

    def in_(self, k, vs):
        vs = list(vs)
        self.filters.append(lambda r: r.get(k) in vs)
        return self

    def is_(self, k, _v):
        self.filters.append(lambda r: r.get(k) is None)
        return self

    def lt(self, k, v):
        self.filters.append(lambda r: (r.get(k) or 0) < v)
        return self

    def order(self, col, desc=False, **_k):
        self.orders.append((col, desc))
        return self

    def limit(self, n):
        self.win = (0, n - 1)
        return self

    def range(self, a, b):
        self.win = (a, b)
        return self

    def insert(self, row):
        self.op, self.payload = 'insert', row
        return self

    def update(self, d):
        self.op, self.payload = 'update', d
        return self

    def upsert(self, rows, on_conflict='id'):
        self.op, self.payload, self.conflict = 'upsert', rows, on_conflict.split(',')
        return self

    def delete(self):
        self.op = 'delete'
        return self

    def _new(self, r):
        r = copy.deepcopy(r)
        if self.table in mm.TARGET.values() and self.sb.with_sql:
            r = {**MD_DEFAULTS, **r}
        return r

    def execute(self):
        with self.sb.lock:
            return self._execute()

    def _execute(self):
        if self.table in self.sb.missing:
            raise RuntimeError(f'PGRST205 relation {self.table} does not exist')
        if (self.table, self.op) in self.sb.fail:
            raise RuntimeError(self.sb.fail[(self.table, self.op)])
        rows = self.sb.db.setdefault(self.table, [])
        if self.op == 'select':
            hit = [copy.deepcopy(r) for r in rows if all(f(r) for f in self.filters)]
            for col, desc in reversed(self.orders):
                hit.sort(key=lambda r: (r.get(col) is None, r.get(col) if isinstance(r.get(col), (int, float))
                                        else str(r.get(col) or '')), reverse=desc)
            return SimpleNamespace(data=hit[self.win[0]:self.win[1] + 1] if self.win else hit)
        new = self.payload if isinstance(self.payload, list) else [self.payload]
        if self.op == 'insert':
            out = []
            for r in new:
                if self.table in mm.TARGET.values() and any(x.get('id') == r.get('id') for x in rows):
                    raise RuntimeError('23505 duplicate key')
                r = self._new(r)
                if 'id' not in r:                      # bigserial
                    self.sb.serial += 1
                    r['id'] = self.sb.serial
                rows.append(r)
                out.append(copy.deepcopy(r))
            return SimpleNamespace(data=out)
        if self.op == 'upsert':
            for r in new:
                old = next((x for x in rows if all(x.get(k) == r.get(k) for k in self.conflict)), None)
                old.update(copy.deepcopy(r)) if old else rows.append(self._new(r))
            return SimpleNamespace(data=[])
        if self.op == 'update':
            for r in rows:
                if all(f(r) for f in self.filters):
                    r.update(copy.deepcopy(self.payload))
            return SimpleNamespace(data=[])
        self.sb.db[self.table] = [r for r in rows if not all(f(r) for f in self.filters)]
        return SimpleNamespace(data=[])


class FakeSB:
    def __init__(self):
        self.db, self.missing, self.fail, self.with_sql, self.serial = {}, set(), {}, True, 0
        self.lock = threading.RLock()

    def table(self, name):
        return Q(self, name)

    def rpc(self, name, params):
        if name == mw.NATIVE_RPC:
            return SimpleNamespace(execute=lambda: self._md_execute(params))
        assert name == 'erp_next_seq'

        def execute():
            with self.lock:
                rows = self.db.setdefault('erp_seq', [])
                row = next((r for r in rows if r['table_id'] == params['p_table']
                            and r['field_name'] == params['p_field']), None)
                if row is None:
                    row = {'table_id': params['p_table'], 'field_name': params['p_field'], 'last_value': 0}
                    rows.append(row)
                row['last_value'] += 1
                return SimpleNamespace(data=row['last_value'])
        return SimpleNamespace(execute=execute)

    def _md_execute(self, params):
        """Transactional RPC double; PostgreSQL semantics are rehearsed separately."""
        with self.lock:
            if 'md_change_log' in self.missing:
                raise RuntimeError('PGRST205 md_change_log missing')
            if params['p_action'] == 'probe':
                return SimpleNamespace(data={'ready': True})
            hook = getattr(self, 'before_md_commit', None)
            if hook:
                self.before_md_commit = None
                hook()
            snapshot, serial = copy.deepcopy(self.db), self.serial
            try:
                name, rid, action = params['p_name'], params['p_record'], params['p_action']
                requested = mw._native_request(name, rid, action, params['p_request'], params['p_actor'],
                                               params['p_via'], params['p_note'])
                logs = self.db.setdefault('md_change_log', [])
                prior = next((r for r in logs if r.get('operation_id') == params['p_operation_id']), None)
                if prior:
                    if prior['request'] != requested:
                        raise DbConflict('22023', '同一主数据操作 ID 不能用于不同请求')
                    return SimpleNamespace(data={**copy.deepcopy(prior['result']), 'reused': True})
                table = mm.TARGET[name]
                cur = next((r for r in self.db.get(table, []) if r['id'] == rid), None)
                if action == 'create':
                    if cur:
                        raise DbConflict('23505', '主数据 ID 已存在')
                    new = {**params['p_values'], 'id': rid, 'feishu_record_id': None, 'active': True,
                           'source': 'erp', 'created_at': mw._now(), 'created_by': params['p_actor'] or None,
                           'updated_at': mw._now(), 'updated_by': params['p_actor'] or None, **MD_DEFAULTS}
                    mw._check(self, name, new, None, set(new))
                    self.table(table).insert(new).execute()
                else:
                    if not cur or not cur.get('active'):
                        raise DbConflict('P0002', '主数据记录不存在或已删除')
                    if params['p_expected'] != cur['updated_at']:
                        raise DbConflict('40001', '主数据已被其他操作修改，请刷新后重试')
                    new = {**cur, **params['p_values'], 'updated_at': mw._now(), 'updated_by': params['p_actor'] or None}
                    if action in ('disable', 'enable'):
                        new.update(disabled_at=mw._now() if action == 'disable' else None,
                                   disabled_by=params['p_actor'] if action == 'disable' else None)
                    else:
                        mw._check(self, name, new, cur, set(params['p_values']))
                    self.table(table).update(new).eq('id', rid).execute()
                if name == '供应商建档' and action in ('create', 'update'):
                    profile = {k: new.get(k) for k in ('name', 'code', 'category', 'payment_method',
                                                       'monthly_days', 'contact', 'phone', 'email')}
                    self.table('supplier_profile').upsert({'feishu_record_id': rid, **profile},
                                                          on_conflict='feishu_record_id').execute()
                    if action == 'create' and new.get('contact'):
                        self.table('supplier_contact').insert({'supplier_record_id': rid, 'name': new['contact'],
                            'phone': new.get('phone'), 'email': new.get('email'), 'is_default': True}).execute()
                changed = {k: [(cur or {}).get(k), new[k]] for k in params['p_values']
                           if (cur or {}).get(k) != new[k]}
                result = {'id': rid, 'row': copy.deepcopy(new), 'changed': changed,
                          'operation_id': params['p_operation_id'], 'reused': False}
                self.table('md_change_log').insert({'table_name': name, 'record_id': rid, 'action': action,
                    'actor': params['p_actor'] or None, 'via': params['p_via'] or None, 'authority': 'md',
                    'changes': changed, 'note': params['p_note'], 'operation_id': params['p_operation_id'],
                    'request': requested, 'result': result}).execute()
                return SimpleNamespace(data=result)
            except Exception:
                self.db, self.serial = snapshot, serial
                raise


class DbConflict(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


# ---------------- 假飞书:存"读出来的格式",写入时按字段类型转换,自动编号、公式自己算 ----------------

class FakeFeishu:
    AUTO = {'客户列表': ('客户代码', lambda n: f'CUS-{n:03d}'), '产品型号': ('流水号', lambda n: f'{n:04d}'),
            '子件建档': ('物料编号', lambda n: f'ZB-{n:06d}')}

    def __init__(self):
        self.recs = {t: {} for t in FTYPES}
        self.seq = {'客户列表': 11, '产品型号': 48, '子件建档': 326}
        self.calls, self.fail, self.n = [], None, 0

    def _read(self, entry, v):
        kind = entry[1]
        if kind in ('link', 'link1'):
            ids = list(v or [])
            tgt = entry[3]
            texts = [(self.recs[TID[tgt]].get(i) or {}).get(PRIMARY[tgt]) or '' for i in ids]
            return [{'text': ','.join(texts) if ids else None, 'type': 'text', 'table_id': TID[tgt],
                     'text_arr': texts, 'record_ids': ids or None}]
        if v is None:
            return None
        if kind == 'number':
            return mm._num_str(v)
        if kind == 'multi':
            return list(v) or None
        if kind == 'check':
            return bool(v)                 # 实测:取消勾选后飞书存 false(从没勾过的是 null)
        return v

    def as_md(self, name, rid):
        row = fm.build_row(TID[name], name, self.get(TID[name], rid), FTYPES[TID[name]], 'now')
        return mm.to_md(name, row)

    def _formulas(self, name, rid):
        f = self.recs[TID[name]][rid]
        if name == '产品型号':
            p = mm.product_part_numbers(self.as_md(name, rid))
            for col, fld in (('part_no', '产品料号'), ('auto_part_no', '自动料号'), ('major_version', '重大版本号')):
                f[fld] = [{'text': p[col], 'type': 'text'}]
        if name == '供应商建档':
            code = CATS.get(f.get('供应商类别'))
            f['类别代码'] = [{'text': code, 'type': 'text'}] if code else None

    def seed(self, name, rid, fields, auto=None):
        ents = {e[0]: e for e in mm.RECON[name]}
        self.recs[TID[name]][rid] = {e[0]: None for e in mm.RECON[name]}
        if name in self.AUTO:
            self.recs[TID[name]][rid][self.AUTO[name][0]] = auto
        for k, v in fields.items():
            self.recs[TID[name]][rid][k] = self._read(ents[k], v)
        self._formulas(name, rid)

    def write(self, method, tid, rid, fields):
        if self.fail:
            raise mw.MdWriteError(f'飞书写入失败:{self.fail}', 502)
        name = mm.BY_TABLE_ID[tid]
        self.calls.append((method, name, rid, copy.deepcopy(fields)))
        if method == 'DELETE':
            self.recs[tid].pop(rid)
            return {}
        if method == 'POST':
            self.n += 1
            rid = f'recNEW{self.n}'
            auto = None
            if name in self.AUTO:
                self.seq[name] += 1
                auto = self.AUTO[name][1](self.seq[name])
            self.seed(name, rid, {}, auto)
        ents = {e[0]: e for e in mm.RECON[name]}
        for k, v in fields.items():
            assert ents[k][1] in mm.WRITABLE_KINDS, k
            self.recs[tid][rid][k] = self._read(ents[k], v)
        self._formulas(name, rid)
        return {'record': {'record_id': rid, 'fields': copy.deepcopy(self.recs[tid][rid])}}

    def get(self, tid, rid):
        f = self.recs[tid].get(rid)
        if f is None:
            return None
        return {'record_id': rid, 'fields': copy.deepcopy(f), 'created_time': 1761000000000,
                'last_modified_time': 1761000000000, 'created_by': {'name': 'soai'}, 'last_modified_by': {'name': 'soai'}}


def mirror_all(sb, fs):
    for tid, recs in fs.recs.items():
        for rid in recs:
            row = fm.build_row(tid, mm.BY_TABLE_ID[tid], fs.get(tid, rid), FTYPES[tid], 'now')
            Q(sb, 'feishu_mirror').upsert(row, on_conflict='table_id,record_id').execute()


@pytest.fixture
def env(monkeypatch):
    sb, fs = FakeSB(), FakeFeishu()
    monkeypatch.setattr(md, '_client', {'sb': sb})
    monkeypatch.setattr(md, '_cache', {'runs': None, 'runs_at': 0.0, 'ftypes': {}, 'ctx': None, 'ctx_at': 0.0})
    monkeypatch.setattr(fm, '_token', lambda: 'tok')
    monkeypatch.setattr(md, '_feishu_get_one', lambda tid, rid, token: fs.get(tid, rid))
    monkeypatch.setattr(md, '_field_types', lambda tid, token: FTYPES[tid])

    def fake_fs(method, path, body=None, params=None):
        parts = path.split('/')
        return fs.write(method, parts[0], parts[2] if len(parts) > 2 else None, (body or {}).get('fields') or {})
    monkeypatch.setattr(mw, '_fs', fake_fs)
    monkeypatch.setattr(mw, '_cat_cache', {'at': 0.0, 'map': None})
    monkeypatch.setattr(mw, '_ready', {'ok': False})
    monkeypatch.delenv('MASTER_AUTHORITY', raising=False)
    sb.db['md_supplier_category'] = [{'name': k, 'code': v} for k, v in CATS.items()]
    fs.seed('客户列表', 'c1', {'简称': '乐马', '全称': '乐马科技'}, 'CUS-001')
    fs.seed('客户列表', 'c2', {'简称': '乐马'}, 'CUS-002')
    fs.seed('客户收货地址', 'a1', {'客户': ['c1'], '收货人': '张三', '是否默认': True})
    fs.seed('出货主体', 'e1', {'主体简称': '思玛特'})
    fs.seed('供应商建档', 'p1', {'供应商厂家': '徐州恒通电子有限公司', '供应商类别': '磁芯', '付款方式': '月结60天'})
    fs.seed('供应商建档', 'p2', {'供应商厂家': '北磁', '供应商类别': 'PCB', '付款方式': '款到发货'})
    fs.seed('产品型号', 'pr1', {'产品名称': '谐振电源', '产品形态': '电源半成品', '绕线方式': 'PCB磁件',
                            '创建时间': 1743955200000, '客户': ['c1'], '单件净重_KG': 2.58}, '0001')
    fs.seed('子件建档', 'z1', {'产品名称': 'PCB', '生产厂商list': ['p1'], '关联产品': ['pr1']}, 'ZB-000001')
    fs.seed('子件建档', 'z2', {'产品名称': 'PCB'}, 'ZB-000002')
    mirror_all(sb, fs)
    md_sync.sync(sb)
    return SimpleNamespace(sb=sb, fs=fs)


def md_row(env, name, rid):
    return next(r for r in env.sb.db[mm.TARGET[name]] if r['id'] == rid)


def log_rows(env):
    return env.sb.db.get('md_change_log', [])


# ---------------- 规则 ----------------

def test_spec_covers_every_column_except_system_ones():
    for name in mm.ORDER:
        writable = set(mw.SPEC[name]) | set(mw.COMPUTED.get(name, ())) | ({mw.AUTO_COL[name]} if name in mw.AUTO_COL else set())
        assert writable == set(mm.data_cols(name)) | set(mw.MD_ONLY.get(name, ())), name


def test_normalize_rejects_bad_input():
    with pytest.raises(mw.MdWriteError, match='由系统生成'):
        mw.normalize('产品型号', {'part_no': 'X'})
    with pytest.raises(mw.MdWriteError, match='不能写的字段'):
        mw.normalize('客户列表', {'nope': 1})
    with pytest.raises(mw.MdWriteError, match='产品形态只能是'):
        mw.normalize('产品型号', {'form': '电容'})
    with pytest.raises(mw.MdWriteError, match='要填数字'):
        mw.normalize('产品型号', {'net_kg': 'abc'})
    with pytest.raises(mw.MdWriteError, match='要填日期'):
        mw.normalize('产品型号', {'register_date': '24/10/2026'})
    got = mw.normalize('供应商建档', {'name': '  北磁 ', 'supply_tags': [' 磁芯', ''], 'monthly_days': '30'})
    assert got == {'name': '北磁', 'supply_tags': ['磁芯'], 'monthly_days': 30}
    got = mw.normalize('产品型号', {'component_tags': ['a', 'a'], 'customer_ids': ['c1', 'c1']})
    assert got == {'component_tags': ['a', 'a'], 'customer_ids': ['c1']}     # 标签照原样,关联 id 去重


# ---------------- 飞书为准(现在) ----------------

def test_feishu_first_update_writes_feishu_then_md_and_logs(env):
    res = mw.update('supplier', 'p1', {'name': '徐州恒通', 'category': 'PCB', 'payment_method': '月结', 'monthly_days': 30},
                    actor='a@x.com', via='supplier-page')
    assert env.fs.calls[-1] == ('PUT', '供应商建档', 'p1', {'供应商厂家': '徐州恒通', '供应商类别': 'PCB', '付款方式': '月结30天'})
    r = md_row(env, '供应商建档', 'p1')
    assert (r['name'], r['category'], r['category_code'], r['monthly_days'], r['updated_by']) == \
        ('徐州恒通', 'PCB', '0002', 30, 'a@x.com')
    assert res['changed']['category_code'] == ['0003', '0002'] and res['feishu']['synced']
    log = log_rows(env)[-1]
    assert (log['action'], log['actor'], log['via'], log['authority']) == ('update', 'a@x.com', 'supplier-page', 'feishu')
    assert log['changes']['name'] == ['徐州恒通电子有限公司', '徐州恒通']
    n = len(env.fs.calls)
    assert mw.update('supplier', 'p1', {'name': ' 徐州恒通 '})['changed'] == {} and len(env.fs.calls) == n   # 没变:不写


def test_feishu_first_create_takes_number_from_feishu(env):
    res = mw.create('customer', {'short_name': '华远', 'remark': '只在正式表'}, actor='a@x.com')
    rid = res['id']
    assert env.fs.calls[-1][0] == 'POST' and env.fs.calls[-1][3] == {'简称': '华远'}   # 备注飞书没有这一列
    r = md_row(env, '客户列表', rid)
    assert (r['code'], r['source'], r['created_by'], r['remark']) == ('CUS-012', 'erp', 'a@x.com', '只在正式表')
    p = mw.create('product', {'name': '新电感', 'form': '电感', 'winding': '利兹线磁件', 'customer_ids': ['c2'],
                              'register_date': '2026-10-24'}, actor='a@x.com')['row']
    assert (p['serial_no'], p['auto_part_no'], p['part_no'], p['major_version']) == (49, 'ZL-L260049A', 'ZL-L260049A', 'A')
    assert env.fs.calls[-1][3]['客户'] == ['c2'] and env.fs.calls[-1][3]['创建时间'] == 1792771200000


def test_feishu_failure_leaves_everything_untouched(env):
    before = copy.deepcopy(env.sb.db)
    env.fs.fail = 'boom'
    with pytest.raises(mw.MdWriteError) as e:
        mw.update('customer', 'c1', {'full_name': '新全称'})
    assert e.value.status == 502 and env.sb.db == before


def test_duplicates_refs_and_required(env):
    with pytest.raises(mw.MdWriteError, match='已经有供应商名称'):
        mw.create('supplier', {'name': ' 北磁 '})
    with pytest.raises(mw.MdWriteError, match='已经有供应商名称'):
        mw.update('supplier', 'p1', {'name': '北磁'})
    with pytest.raises(mw.MdWriteError, match='简称不能为空'):
        mw.update('customer', 'c1', {'short_name': ''})
    with pytest.raises(mw.MdWriteError, match='月结要填天数'):
        mw.update('supplier', 'p2', {'payment_method': '月结'})
    with pytest.raises(mw.MdWriteError, match='新建子件请走子件申请审批'):
        mw.create('subitem', {'name': 'PCB'})
    z = mw.create('subitem', {'name': 'PCB'}, allow_subitem=True)['row']              # 子件新建不拦重名(本来就有)
    assert z['zb_code'] == 'ZB-000327'
    with pytest.raises(mw.MdWriteError, match='已经有子件名称'):                         # 改名照旧拦
        mw.update('subitem', 'z1', {'name': 'pcb'})
    mw.set_disabled('customer', 'c2', True, actor='a@x.com')
    with pytest.raises(mw.MdWriteError, match='找不到或已停用'):
        mw.create('address', {'customer_id': 'c2'})
    with pytest.raises(mw.MdWriteError, match='找不到或已停用'):
        mw.update('product', 'pr1', {'customer_ids': ['c1', 'nope']})
    mw.update('product', 'pr1', {'net_kg': 3})            # 已链着的客户不重查


def test_link_to_customer_just_created_in_feishu_is_refreshed_first(env):
    env.fs.seed('客户列表', 'c9', {'简称': '新客户'}, 'CUS-009')       # 飞书里刚建,正式表还没同步
    rid = mw.create('address', {'customer_id': 'c9', 'consignee': '李四'})['id']
    assert md_row(env, '客户收货地址', rid)['customer_id'] == 'c9' and md_row(env, '客户列表', 'c9')['short_name'] == '新客户'


def test_disable_is_md_only_survives_sync_and_still_reads(env, monkeypatch):
    n = len(env.fs.calls)
    mw.set_disabled('supplier', 'p2', True, actor='a@x.com', reason='不再合作')
    assert len(env.fs.calls) == n
    md_sync.sync(env.sb)
    r = md_row(env, '供应商建档', 'p2')
    assert r['disabled'] is True and r['disabled_by'] == 'a@x.com' and log_rows(env)[-1]['note'] == '不再合作'
    monkeypatch.setenv('MASTER_SOURCE', 'md')
    assert 'p2' in [i['id'] for i in md._md_items(TID['供应商建档'])]          # 历史单据照样能显示
    mw.set_disabled('supplier', 'p2', False)
    assert md_row(env, '供应商建档', 'p2')['disabled'] is False


def test_disable_needs_sql(env):
    env.sb.db['md_customer'] = [{k: v for k, v in r.items() if k not in MD_DEFAULTS} for r in env.sb.db['md_customer']]
    with pytest.raises(mw.MdWriteError) as e:
        mw.set_disabled('customer', 'c1', True)
    assert e.value.status == 503


def test_change_log_missing_does_not_block_feishu_first(env):
    env.sb.missing.add('md_change_log')
    mw.update('customer', 'c1', {'full_name': '新全称'})
    assert md_row(env, '客户列表', 'c1')['full_name'] == '新全称'


# ---------------- 正式表为准 ----------------

@pytest.fixture
def md_mode(env, monkeypatch):
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    return env


def test_native_update_keeps_original_id_without_feishu_replication(md_mode):
    env = md_mode
    res = mw.update('product', 'pr1', {'net_kg': 3.1, 'customer_ids': ['c1', 'c2']}, actor='a@x.com')
    assert md_row(env, '产品型号', 'pr1')['net_kg'] == 3.1
    assert res['feishu'] == {'synced': False, 'pending': False, 'required': False, 'note': None}
    assert not env.fs.calls and not env.sb.db.get('md_outbox')
    assert env.fs.recs[TID['产品型号']]['pr1']['客户'][0]['text_arr'] == ['乐马']
    projected = md.native_records(TID['产品型号'], 'pr1')[0]['fields']
    assert projected['客户'][0]['record_ids'] == ['c1', 'c2']
    assert projected['客户'][0]['text_arr'] == ['乐马', '乐马']
    assert log_rows(env)[-1]['authority'] == 'md'


def test_native_update_and_historical_queue_never_require_feishu(md_mode):
    env = md_mode
    env.fs.fail = 'timeout'
    env.sb.db['md_outbox'] = [{'table_name': '客户列表', 'record_id': 'c1',
                              'done_at': None, 'attempts': 0}]
    res = mw.update('customer', 'c1', {'full_name': '乐马(苏州)'})
    assert md_row(env, '客户列表', 'c1')['full_name'] == '乐马(苏州)'           # 正式表已经是新值
    assert res['feishu']['pending'] is False and env.sb.db['md_outbox'][0]['done_at'] is None
    assert 'skipped' in mw.flush_outbox(env.sb)
    assert mw.push(env.sb, '客户列表', 'c1')['required'] is False
    assert env.fs.recs[TID['客户列表']]['c1']['全称'] == '乐马科技'
    assert not env.fs.calls


def test_native_create_allocates_its_own_id_and_failed_insert_has_no_feishu_side_effect(md_mode):
    env = md_mode
    p = mw.create('product', {'name': '变压器X', 'form': '变压器', 'winding': '扁铜线磁件', 'register_date': '2026-01-05'},
                  actor='a@x.com')
    r = md_row(env, '产品型号', p['id'])
    assert (r['serial_no'], r['part_no'], r['source'], r['feishu_record_id']) == (2, 'ZF-T260002A', 'erp', None)
    assert p['id'].startswith('recM') and not env.fs.calls
    assert p['feishu']['note'] is None                                       # 正式表算的和飞书公式一致
    env.sb.fail[('md_customer', 'insert')] = 'insert failed'
    n = len(env.fs.recs[TID['客户列表']])
    with pytest.raises(mw.MdWriteError, match='主数据保存失败'):
        mw.create('customer', {'short_name': '回滚测试'})
    assert len(env.fs.recs[TID['客户列表']]) == n and not env.fs.calls


def test_md_mode_needs_sql_and_stops_mirror_sync(md_mode):
    env = md_mode
    env.sb.missing.add('md_change_log')
    with pytest.raises(mw.MdWriteError) as e:
        mw.update('customer', 'c1', {'full_name': 'x'})
    assert e.value.status == 503
    assert 'skipped' in md_sync.sync(env.sb)


def test_drift_reports_feishu_side_changes(md_mode):
    env = md_mode
    env.fs.seed('客户列表', 'c1', {'简称': '乐马', '全称': '有人在飞书改了'}, 'CUS-001')
    env.fs.seed('客户列表', 'c8', {'简称': '飞书直接建'}, 'CUS-008')
    mirror_all(env.sb, env.fs)
    d = md_sync.drift(env.sb, ['客户列表'])['客户列表']
    assert (d['feishu_only'], d['different'], d['pending']) == (1, 1, 0)
    assert d['samples']['feishu_only'] == ['c8'] and d['samples']['different'] == ['c1']
    assert md_row(env, '客户列表', 'c1')['full_name'] == '乐马科技'           # 只报告,不改


# ---------------- 接口:登录 + 角色 ----------------

@pytest.fixture
def api(env, monkeypatch):
    import md_write_api
    import role_api
    app = Flask(__name__)
    app.register_blueprint(md_write_api.md_write_bp)
    who = {'email': 'editor@x.com'}
    monkeypatch.setattr(md_write_api, 'actor', lambda: who['email'])
    monkeypatch.setattr(role_api, 'is_admin', lambda e: e == 'boss@x.com')
    monkeypatch.setattr(role_api, 'get_role', lambda r: ['editor@x.com'] if r == 'master_data' else [])
    return SimpleNamespace(c=app.test_client(), who=who, env=env)


def test_api_requires_login_and_role(env):
    import md_write_api
    app = Flask(__name__)
    app.register_blueprint(md_write_api.md_write_bp)
    r = app.test_client().get('/api/erp/master/customer')
    assert r.status_code == 401


def test_api_write_paths(api):
    c = api.c
    r = c.post('/api/erp/master/customer', json={'values': {'short_name': '华远'}})
    assert r.status_code == 200 and r.json['row']['code'] == 'CUS-012'
    assert c.post('/api/erp/master/subitem', json={'values': {'name': 'x'}}).status_code == 403
    cur = c.get('/api/erp/master/customer/c1').json['item']
    assert c.post('/api/erp/master/customer/c1', json={'values': {'full_name': 'A'},
                                                      'base_updated_at': 'stale'}).status_code == 409
    r = c.post('/api/erp/master/customer/c1', json={'values': {'full_name': 'A'}, 'base_updated_at': cur['updated_at']})
    assert r.status_code == 200 and r.json['changed'] == {'full_name': ['乐马科技', 'A']}
    assert c.get('/api/erp/master/customer/c1').json['log'][0]['action'] == 'update'
    assert c.post('/api/erp/master/customer/c2/disable', json={'reason': '合并'}).json['row']['disabled'] is True
    codes = [x['code'] for x in c.get('/api/erp/master/customer').json['items']]
    assert codes == ['CUS-001', 'CUS-002', 'CUS-012']
    api.who['email'] = 'nobody@x.com'
    assert c.post('/api/erp/master/customer/c1', json={'values': {'full_name': 'B'}}).status_code == 403
    assert c.get('/api/erp/master/meta').json['can_edit'] is False
    api.who['email'] = 'boss@x.com'
    assert c.get('/api/erp/master/meta').json['can_edit'] is True


def test_api_native_receipts_replay_without_trusting_the_callers_actor(api, monkeypatch):
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    api.env.fs.fail = 'unavailable'
    operation = str(uuid.uuid4())
    body = {'values': {'short_name': 'HTTP replay'}, 'operation_id': operation, 'actor': 'forged@example.com'}
    first = api.c.post('/api/erp/master/customer', json=body)
    replay = api.c.post('/api/erp/master/customer', json=body)
    assert first.status_code == replay.status_code == 200
    assert first.json['id'] == replay.json['id'] and replay.json['reused'] is True
    assert first.json['operation_id'] == operation
    log = log_rows(api.env)
    assert len(log) == 1 and log[0]['actor'] == 'editor@x.com'
    assert api.c.post('/api/erp/master/customer', json={**body, 'values': {'short_name': 'Other'}}).status_code == 409
    assert api.c.post('/api/erp/master/customer', json={**body, 'operation_id': 'invalid'}).status_code == 400
    assert not api.env.fs.calls


# ---------------- 旧入口改走 md_write ----------------

def test_supplier_page_routes_through_md_write(env, monkeypatch):
    import supplier_master_api as sma
    monkeypatch.setattr(sma, '_sb', lambda: env.sb)
    env.sb.db['supplier_profile'] = [{'feishu_record_id': 'p1', 'name': '徐州恒通电子有限公司', 'payment_method': '月结'}]
    app = Flask(__name__)
    app.register_blueprint(sma.supmaster_bp)
    c = app.test_client()
    r = c.post('/api/erp/suppliers/p1/update', json={'name': '恒通', 'payment_method': '预付款', 'by': 'a@x.com'})
    assert r.status_code == 200 and r.json['feishu_synced'] is True
    assert env.fs.calls[-1][3] == {'供应商厂家': '恒通', '付款方式': '预付款'}
    assert md_row(env, '供应商建档', 'p1')['payment_method'] == '预付款'
    assert env.sb.db['supplier_profile'][0]['name'] == '恒通'
    env.fs.fail = 'down'
    r = c.post('/api/erp/suppliers/p1/update', json={'name': '恒通2', 'payment_method': '款到发货'})
    assert r.status_code == 502 and env.sb.db['supplier_profile'][0]['name'] == '恒通'
    env.fs.fail = None
    assert c.post('/api/erp/suppliers/create', json={'name': '北磁'}).status_code == 400
    r = c.post('/api/erp/suppliers/create', json={'name': '新供应商', 'contact_name': '王五', 'contact_phone': '138'})
    rid = r.json['feishu_record_id']
    assert md_row(env, '供应商建档', rid)['contact'] == '王五'
    assert env.sb.db['supplier_contact'][0]['supplier_record_id'] == rid


def test_invoice_address_routes_through_md_write(env):
    import invoice_api
    app = Flask(__name__)
    app.register_blueprint(invoice_api.invoice_bp)
    r = app.test_client().post('/api/erp/invoice/address', json={'customer_record_id': 'c1', 'receiver': '王五',
                                                                 'address_cn': '苏州', 'is_default': True})
    rid = r.json['record_id']
    a = md_row(env, '客户收货地址', rid)
    assert (a['customer_id'], a['consignee'], a['address_cn'], a['is_default']) == ('c1', '王五', '苏州', True)
    assert env.fs.calls[-1][3] == {'客户': ['c1'], '收货人': '王五', '收货地址_中文': '苏州', '是否默认': True}


def _techdocs(env, monkeypatch):
    import role_api
    import tech_docs_api as td
    monkeypatch.setattr(td, '_sb', lambda: env.sb)
    monkeypatch.setattr(role_api, 'get_role', lambda r: ['q@x.com'])
    monkeypatch.setattr(td, '_can_manage_subitem', lambda by: True)
    app = Flask(__name__)
    app.register_blueprint(td.techdocs_bp)
    return td, app.test_client()


def test_subitem_review_creates_via_md_write_and_takes_zb_from_feishu(env, monkeypatch):
    td, c = _techdocs(env, monkeypatch)
    env.sb.db['subitem_application'] = [{'id': 'ap1', 'name': '新磁芯', 'status': '待审', 'apply_type': '量产',
                                         'category': '磁芯', 'files': []}]
    r = c.post('/api/erp/subitem-apply/ap1/review', json={'action': 'approve', 'reviewer': 'q@x.com'})
    assert r.status_code == 200 and r.json['zb_code'] == 'ZB-000327'
    assert env.fs.calls[-1][:2] == ('POST', '子件建档') and env.fs.calls[-1][3] == {'产品名称': '新磁芯'}
    z = next(x for x in env.sb.db['md_subitem'] if x['zb_code'] == 'ZB-000327')
    assert z['name'] == '新磁芯' and z['source'] == 'erp' and z['created_by'] == 'q@x.com'
    assert env.sb.db['subitem_application'][0]['zb_code'] == 'ZB-000327'
    assert log_rows(env)[-1]['via'] == 'subitem-review'


def test_subitem_rename_writes_via_md_write(env, monkeypatch):
    td, c = _techdocs(env, monkeypatch)
    env.sb.db['subitem_application'] = [{'id': 'ap2', 'name': 'PCB', 'status': '已批准', 'zb_code': 'ZB-000002'}]
    monkeypatch.setattr(td, '_feishu_token', lambda: 'tok')
    items = [env.fs.get(TID['子件建档'], rid) for rid in env.fs.recs[TID['子件建档']]]

    class R:
        def json(self):
            return {'code': 0, 'data': {'items': items, 'has_more': False}}
    monkeypatch.setattr(td._rq, 'get', lambda *a, **k: R())
    r = c.post('/api/erp/subitem-apply/ap2/rename', json={'by': 'm@x.com', 'new_name': 'PCB 绕组板', 'reason': '区分'})
    assert r.status_code == 200, r.json
    assert env.fs.calls[-1] == ('PUT', '子件建档', 'z2', {'产品名称': 'PCB 绕组板'})
    assert md_row(env, '子件建档', 'z2')['name'] == 'PCB 绕组板' and env.sb.db['subitem_rename_log'][0]['new_name'] == 'PCB 绕组板'
    env.fs.fail = 'down'
    r = c.post('/api/erp/subitem-apply/ap2/rename', json={'by': 'm@x.com', 'new_name': 'PCB-2', 'reason': 'x'})
    assert r.status_code == 502 and len(env.sb.db['subitem_rename_log']) == 1      # 失败把刚写的变更记录撤掉
