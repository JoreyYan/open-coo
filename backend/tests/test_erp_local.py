"""W2-2 erp_local:出货链 8 张表存 Supabase。假库 + 假飞书(在 requests 发送口),表结构照真表的字段类型、
公式、查找引用写法造的(不带业务数据)。真实数据的逐字段核对见 PR 里的回放结果。"""
import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
import requests
from requests.adapters import HTTPAdapter
from requests.models import Response

sys.path.insert(0, str(Path(__file__).parents[1]))
import site_config  # noqa: E402  (tests/conftest.py 让它读假配置)
import erp_local as L  # noqa: E402
import erp_local_model as M  # noqa: E402
import master_data as md  # noqa: E402

APP = L.APP
T_ORDER, T_DELIV, T_INVD, T_WH = site_config.get('ORDER_TABLE_ID'), site_config.get('DELIVERY_TABLE_ID'), site_config.get('INVOICE_DETAIL_ID'), site_config.get('WAREHOUSE_TABLE_ID')
T_OUTD, T_QUOTE = site_config.get('OUTBOUND_DETAIL_ID'), site_config.get('QUOTE_TABLE_ID')
T_PROD, T_SUB, T_CUST, T_PUR = site_config.get('PRODUCT_TABLE_ID'), site_config.get('SUBITEM_TABLE_ID'), site_config.get('CUSTOMER_TABLE_ID'), site_config.get('PURCHASE_TABLE_ID')
BASE = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{APP}/tables'
NOW = 1793030400000          # 2026-10-27 00:00 北京时间


def F(fid, name, t, primary=False, **prop):
    f = {'field_id': fid, 'field_name': name, 'type': t, 'property': prop or None}
    if primary:
        f['is_primary'] = True
    return f


def ref(tid, fid):
    return f'bitable::$table[{tid}].$field[{fid}]'


SCHEMA = {
    T_ORDER: ('订单', [
        F('fo1', '下单日期', 1, True), F('fo2', '产品', 18, table_id=T_PROD, multiple=False),
        F('fo3', '客户', 18, table_id=T_CUST, multiple=True), F('fo4', '订单状态', 3, options=[{'name': '已下单'}]),
        F('fo5', '下单数量（QTY）', 2), F('fo6', '已出数量', 1),
        F('fo7', '差额数量', 20, formula_expression=f"{ref(T_ORDER, 'fo5')}-{ref(T_ORDER, 'fo6')}"),
        F('fo8', '智子料号', 19, formula=f"bitable::$table[{T_PROD}].FILTER(CurrentValue.$column[fp1]="
                                     f"{ref(T_ORDER, 'fo2')}).$column[fp2].LISTCOMBINE()"),
        F('fo9', '订单附件', 17), F('fo10', 'PromiseDate', 5)]),
    T_DELIV: ('交付计划批次', [
        F('fd1', '项次', 1, True), F('fd2', '关联订单', 18, table_id=T_ORDER, multiple=True),
        F('fd3', '出货明细', 21, table_id=T_INVD, back_field_name='关联交付批次', multiple=True),
        F('fd4', '实际交付数量', 2), F('fd5', '交付状态', 3, options=[{'name': '部分交付'}])]),
    T_INVD: ('INV出货明细', [
        F('fi1', '明细编号', 1005, True, auto_serial={'type': 'auto_increment_number'}),
        F('fi2', '数量', 2), F('fi3', '单价_RMB', 2),
        F('fi4', '金额_RMB', 20, formula_expression=f"ROUND(VALUE({ref(T_INVD, 'fi2')})*{ref(T_INVD, 'fi3')},2)"),
        F('fi5', '关联交付批次', 21, table_id=T_DELIV, back_field_name='出货明细', multiple=True)]),
    T_WH: ('仓库', [
        F('fw1', '库存编码', 1005, True, auto_serial={'type': 'custom', 'options': [
            {'type': 'created_time', 'value': 'yyyyMMdd'}, {'type': 'fixed_text', 'value': '-'},
            {'type': 'system_number', 'value': '3'}]}),
        F('fw2', '物料', 18, table_id=T_SUB, multiple=False), F('fw3', '关联采购订单', 18, table_id=T_PUR),
        F('fw4', '采购订单', 19, formula=f"bitable::$table[{T_PUR}].FILTER(CurrentValue.$column[fu2].CONTAIN("
                                     f"{ref(T_WH, 'fw2')})).$column[fu1].LISTCOMBINE()"),
        F('fw5', '入库单价', 19, formula=f"bitable::$table[{T_PUR}].FILTER(CurrentValue.$column[fu1]="
                                     f"{ref(T_WH, 'fw3')}).$column[fu3].LISTCOMBINE()"),
        F('fw6', '在库数量', 2), F('fw7', '入库单PDF', 17)]),
    T_OUTD: ('出库记录', [F('fx1', '出库编号', 1, True), F('fx2', '用途分类', 3, options=[{'name': '生产'}])]),
    T_QUOTE: ('报价记录表', [F('fq1', '文本', 1, True),
                         F('fq2', '报价单号', 1005, auto_serial={'type': 'auto_increment_number'})]),
    T_PROD: ('产品型号', [F('fp1', '产品名称', 1, True), F('fp2', '产品料号', 20, formula_expression='x')]),
    T_SUB: ('子件建档', [F('fs1', '产品名称', 1, True)]),
    T_CUST: ('客户列表', [F('fc1', '简称', 1, True)]),
    T_PUR: ('采购表', [F('fu1', '订单号', 1, True), F('fu2', '采购标的', 18, table_id=T_SUB), F('fu3', '单价', 1)]),
}
MIRROR = {   # 主数据副本(飞书读出格式)
    T_PROD: [('prA', {'产品名称': 'CMCDMC', '产品料号': [{'text': 'ZZ-H2500031', 'type': 'text'}]}),
             ('prB', {'产品名称': None, '产品料号': [{'text': 'ZF-L250003A', 'type': 'text'}]}),
             ('prC', {'产品名称': None, '产品料号': [{'text': '-260019A', 'type': 'text'}]})],
    T_SUB: [('sub1', {'产品名称': '62.5kw磁芯'}), ('sub2', {'产品名称': 'PCB'})],
    T_CUST: [('cu1', {'简称': '乐马'})],
}


def link(tid, ids, texts):
    return [{'record_ids': ids, 'table_id': tid, 'text': ','.join(texts) if texts else None, 'text_arr': texts,
             'type': 'text'}]


PURCHASE = [
    {'record_id': 'rec27b', 'fields': {'订单号': '00000232-PO', '采购标的': link(T_SUB, ['sub1'], ['62.5kw磁芯']),
                                       '单价': '130'}},
    {'record_id': 'rec1a', 'fields': {'订单号': '00000192-RO', '采购标的': link(T_SUB, ['sub1'], ['62.5kw磁芯']),
                                      '单价': '156.0078'}},
    {'record_id': 'rec2z', 'fields': {'订单号': '00000300-PO', '采购标的': link(T_SUB, ['sub2'], ['PCB']),
                                      '单价': '2'}},
]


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

    def order(self, col, desc=False, **_k):
        self.orders.append((col, desc))
        return self

    def limit(self, n):
        self.win = (0, n - 1)
        return self

    def range(self, a, b):
        self.win = (a, b)
        return self

    def update(self, d):
        self.op, self.payload = 'update', d
        return self

    def upsert(self, rows, on_conflict='id'):
        self.op, self.payload, self.conflict = 'upsert', rows, on_conflict.split(',')
        return self

    def execute(self):
        if self.table in self.sb.missing:
            raise RuntimeError(f'PGRST205 relation {self.table} does not exist')
        rows = self.sb.db.setdefault(self.table, [])
        if self.op == 'select':
            hit = [copy.deepcopy(r) for r in rows if all(f(r) for f in self.filters)]
            for col, desc in reversed(self.orders):
                hit.sort(key=lambda r: (r.get(col) is None, r.get(col) if isinstance(r.get(col), (int, float))
                                        else str(r.get(col) or '')), reverse=desc)
            return SimpleNamespace(data=hit[self.win[0]:self.win[1] + 1] if self.win else hit)
        if self.op == 'upsert':
            for r in (self.payload if isinstance(self.payload, list) else [self.payload]):
                old = next((x for x in rows if all(x.get(k) == r.get(k) for k in self.conflict)), None)
                old.update(copy.deepcopy(r)) if old else rows.append(copy.deepcopy(r))
            return SimpleNamespace(data=[])
        changed = []
        for r in rows:
            if all(f(r) for f in self.filters):
                r.update(copy.deepcopy(self.payload))
                changed.append(copy.deepcopy(r))
        return SimpleNamespace(data=changed)


class Bucket:
    def __init__(self, sb, name):
        self.sb, self.name = sb, name

    def upload(self, path, data, _opts=None):
        self.sb.files[(self.name, path)] = data

    def download(self, path):
        return self.sb.files[(self.name, path)]

    def create_signed_url(self, path, _sec):
        return {'signedURL': f'https://store.example/{self.name}/{path}?sig=1'}


class FakeSB:
    def __init__(self):
        self.db, self.files, self.missing = {}, {}, set()
        self.storage = SimpleNamespace(from_=lambda b: Bucket(self, b),
                                       get_bucket=lambda b: {'id': b, 'public': False})

    def table(self, name):
        return Q(self, name)

    def rpc(self, fn, args):
        if fn == 'erp_apply_record_batch':
            return SimpleNamespace(execute=lambda: self._atomic(args))
        assert fn == 'erp_next_seq'
        rows = self.db.setdefault('erp_seq', [])
        r = next((x for x in rows if x['table_id'] == args['p_table'] and x['field_name'] == args['p_field']), None)
        if not r:
            r = {'table_id': args['p_table'], 'field_name': args['p_field'], 'last_value': 0}
            rows.append(r)
        r['last_value'] += 1
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=r['last_value']))

    def _atomic(self, args):
        if getattr(self, 'atomic_missing', False):
            raise RuntimeError('PGRST202 erp_apply_record_batch not in schema cache')
        changes = args['p_changes']
        if not changes:
            return SimpleNamespace(data={'applied': 0, 'records': []})
        operation = args['p_operation_id']
        ledger = getattr(self, 'operations', {})
        digest = json.dumps(changes, sort_keys=True)
        if operation in ledger:
            assert ledger[operation][0] == digest
            return SimpleNamespace(data=copy.deepcopy(ledger[operation][1]))
        database = copy.deepcopy(self.db)
        rows = database.setdefault('erp_record', [])
        for change in changes:
            old = next((r for r in rows if r['table_id'] == change['table_id']
                        and r['record_id'] == change['record_id']), None)
            expected = change['expected_version']
            if ((expected is None and old) or (expected is not None and
                    (old is None or old.get('deleted_at') or old['last_modified_time'] != expected))):
                raise RuntimeError('40001 ERP record version conflict')
            if old and change['row']['last_modified_time'] <= expected:
                raise ValueError('version must increase')
        result = []
        for change in changes:
            old = next((r for r in rows if r['table_id'] == change['table_id']
                        and r['record_id'] == change['record_id']), None)
            if old is None:
                old = copy.deepcopy(change['row'])
                rows.append(old)
            else:
                old.update(copy.deepcopy(change['row']))
            result.append(copy.deepcopy(old))
        self.db = database
        response = {'applied': len(changes), 'records': result}
        ledger[operation] = (digest, copy.deepcopy(response))
        self.operations = ledger
        return SimpleNamespace(data=response)


# ---------------- 假飞书(requests 发送口) ----------------

class FakeFeishu:
    """被 erp_local 放过去的请求落到这里。records 按表存飞书读出格式;写入只做最简单的转换(测 shadow 用)"""

    def __init__(self):
        self.calls, self.records, self.next = [], {}, 0
        self.token_ok = True

    def __call__(self, adapter, req, *a, **kw):
        self.calls.append((req.method, req.url))
        u = req.url
        if 'tenant_access_token' in u:
            if not self.token_ok:
                raise requests.ConnectionError('feishu down')
            return self.reply(req, {'code': 0, 'tenant_access_token': 't-real', 'expire': 7200})
        if 'medias/upload_all' in u:
            return self.reply(req, {'code': 0, 'data': {'file_token': 'boxNEW'}})
        if 'batch_get_tmp_download_url' in u:
            return self.reply(req, {'code': 0, 'data': {'tmp_download_urls': [
                {'file_token': 'x', 'tmp_download_url': 'https://feishu.example/tmp'}]}})
        m = L._TABLE_PATH.match(requests.utils.urlparse(u).path)
        if m:
            tid, rest = m.group(2), (m.group(3) or '')
            body = json.loads(req.body) if req.body else {}
            if req.method == 'POST' and rest == '/records':
                self.next += 1
                rid = f'recF{self.next:010d}'
                self.records.setdefault(tid, {})[rid] = dict(body.get('fields') or {})
                return self.reply(req, {'code': 0, 'data': {'record': {'record_id': rid, 'id': rid, 'fields': {
                    **body.get('fields'), **({'明细编号': str(100 + self.next)} if tid == T_INVD else {})}}}})
            if req.method == 'PUT' and rest.startswith('/records/'):
                rid = rest.split('/')[-1]
                self.records.setdefault(tid, {}).setdefault(rid, {}).update(body.get('fields') or {})
                return self.reply(req, {'code': 0, 'data': {'record': {'record_id': rid, 'fields': body['fields']}}})
            if req.method == 'GET' and rest == '/records':
                return self.reply(req, {'code': 0, 'data': {'items': [], 'has_more': False, 'total': 0}})
        return self.reply(req, {'code': 0, 'data': {'passthrough': True}})

    @staticmethod
    def reply(req, body, status=200):
        r = Response()
        r.status_code, r._content, r.url, r.request = status, json.dumps(body).encode(), req.url, req
        r.headers['Content-Type'] = 'application/json'
        return r


@pytest.fixture
def env(monkeypatch):
    sb = FakeSB()
    for tid, (name, fields) in SCHEMA.items():
        sb.db.setdefault('erp_table', []).append({'table_id': tid, 'name': name, 'fields': fields,
                                                  'local': tid in L.LOCAL})
    for tid, rows in MIRROR.items():
        for rid, fields in rows:
            sb.db.setdefault('feishu_mirror', []).append({'table_id': tid, 'record_id': rid, 'fields': fields,
                                                          'deleted_at': None})
    clock = {'t': NOW}
    store = L.Store(sb)
    sb.db['purchase_order'] = [{'feishu_record_id': r['record_id'], 'raw': copy.deepcopy(r['fields'])}
                               for r in PURCHASE]
    sb.db.setdefault('erp_record', []).extend({'table_id': T_PUR, 'record_id': r['record_id'],
        'fields': {}, 'deleted_at': None, 'created_time': NOW, 'last_modified_time': NOW, 'pos': i}
        for i, r in enumerate(PURCHASE))
    monkeypatch.setattr(md, 'native_records', lambda tid, record_id=None: [
        {'record_id': rid, 'id': rid, 'fields': copy.deepcopy(fields)}
        for rid, fields in MIRROR.get(tid, []) if record_id is None or rid == record_id])
    eng = L.Engine(store, L.External(store, purchase_fetch=lambda: copy.deepcopy(PURCHASE)),
                   now=lambda: clock['t'])
    fs = FakeFeishu()

    def transport(adapter, req, *a, **kw):
        return fs(adapter, req, *a, **kw)
    monkeypatch.setattr(HTTPAdapter, 'send', transport)
    monkeypatch.setattr(L, '_engine', eng)
    monkeypatch.setattr(L, 'stats', L.Counter())
    L.uninstall()
    yield SimpleNamespace(sb=sb, eng=eng, fs=fs, clock=clock, store=store, transport=transport)
    L.uninstall()


def turn_on(monkeypatch, m):
    monkeypatch.setenv('ERP_TABLES_WRITE', m)
    assert L.install() is True


def rows(env, tid):
    return {r['record_id']: r for r in env.sb.db.get('erp_record', []) if r['table_id'] == tid}


def call(method, path, body=None, params=None):
    return getattr(requests, method)(f'{BASE}/{path}', json=body, params=params,
                                     headers={'Authorization': 'Bearer t'}, timeout=5).json()


# ---------------- 默认关:什么都不装 ----------------

def test_off_by_default_installs_nothing(env, monkeypatch):
    monkeypatch.delenv('ERP_TABLES_WRITE', raising=False)
    assert L.mode() == 'off' and L.install() is False
    assert HTTPAdapter.send is env.transport
    r = call('get', f'{T_ORDER}/records')
    assert r['code'] == 0 and env.fs.calls[-1][1].startswith(f'{BASE}/{T_ORDER}/records')   # 照旧发飞书
    assert not any(r['table_id'] in L.LOCAL for r in env.sb.db.get('erp_record', []))
    monkeypatch.setenv('ERP_TABLES_WRITE', 'yes-please')        # 认不得的值也当没开
    assert L.mode() == 'off' and L.install() is False


def test_route_only_takes_the_8_tables_of_the_erp_app():
    assert L.route_of('GET', f'{BASE}/{T_ORDER}/records?page_size=500').kind == 'list'
    assert L.route_of('PUT', f'{BASE}/{T_WH}/records/recAbc').kind == 'update'
    assert L.route_of('POST', f'{BASE}/{T_INVD}/records/batch_create').kind == 'batch_create'
    assert L.route_of('PUT', f'{BASE}/{T_OUTD}/fields/fldX1').kind == 'field_update'
    assert L.route_of('GET', f'{BASE}/{T_PUR}/records') is None                     # 采购表 W3 再搬
    assert L.route_of('GET', f'{BASE}/{T_PROD}/records') is None                    # 主数据走 W1
    other = BASE.replace(APP, 'OtherApp')
    assert L.route_of('GET', f'{other}/{T_ORDER}/records') is None
    assert L.route_of('POST', f'{BASE}/{T_ORDER}/views').kind == 'unsupported'
    assert set(L.LOCAL.values()) == set(M.LOCAL_NAMES)


# ---------------- local:读写都由 Supabase 回答 ----------------

def test_local_create_get_list_and_computed_fields(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    r = call('post', f'{T_ORDER}/records', {'fields': {
        '下单日期': '2026年10月27日', '产品': ['prA'], '客户': ['cu1'], '订单状态': '已下单', '下单数量（QTY）': 100,
        '已出数量': '40', 'PromiseDate': NOW}})
    assert r['code'] == 0
    rec = r['data']['record']
    f = rec['fields']
    assert f['下单数量（QTY）'] == '100' and f['差额数量'] == 60                     # 数字读出是字符串;公式是数字
    assert f['产品'] == link(T_PROD, ['prA'], ['CMCDMC'])
    assert f['智子料号'] == [{'text': 'ZZ-H2500031', 'type': 'text'}]
    assert f['订单附件'] is None and f['备注' if '备注' in f else '订单附件'] is None
    assert set(f) == {x['field_name'] for x in SCHEMA[T_ORDER][1]}                # 每个字段都返回
    assert not any('open.feishu.cn' in u and '/tables/' in u for _, u in env.fs.calls)   # 没发到飞书
    # 没填产品:飞书按"空 = 空"匹配产品名为空的,公式列按文字排序
    r2 = call('post', f'{T_ORDER}/records', {'fields': {'下单日期': 'x'}})['data']['record']
    assert r2['fields']['智子料号'] == [{'text': '-260019A,ZF-L250003A', 'type': 'text'}]
    assert r2['fields']['差额数量'] == 0 and r2['fields']['产品'][0]['record_ids'] is None
    got = call('get', f'{T_ORDER}/records/{rec["record_id"]}', params={'automatic_fields': 'true'})
    assert got['data']['record']['fields'] == f and got['data']['record']['created_time'] == NOW
    page1 = call('get', f'{T_ORDER}/records', params={'page_size': 1})['data']
    page2 = call('get', f'{T_ORDER}/records', params={'page_size': 1, 'page_token': page1['page_token']})['data']
    assert (page1['total'], page1['has_more'], page2['has_more']) == (2, True, False)
    assert [i['record_id'] for i in page1['items'] + page2['items']] == [rec['record_id'], r2['record_id']]


def test_local_update_clear_no_change_and_errors(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    rid = call('post', f'{T_ORDER}/records', {'fields': {'下单日期': 'd', '客户': ['cu1'], '已出数量': '1'}})[
        'data']['record']['record_id']
    env.clock['t'] = NOW + 5000
    call('put', f'{T_ORDER}/records/{rid}', {'fields': {'已出数量': '1'}})               # 原值写回
    assert rows(env, T_ORDER)[rid]['last_modified_time'] == NOW                        # 修改时间不动
    r = call('put', f'{T_ORDER}/records/{rid}', {'fields': {'客户': [], '已出数量': None}})['data']['record']
    assert r['fields']['客户'][0]['record_ids'] == [] and r['fields']['已出数量'] is None   # 清空过 = []
    assert rows(env, T_ORDER)[rid]['last_modified_time'] == NOW + 5000
    bad = call('put', f'{T_ORDER}/records/{rid}', {'fields': {'没有这列': 1}})
    assert bad['code'] == M.E_FIELD_NOT_FOUND
    assert call('put', f'{T_ORDER}/records/{rid}', {'fields': {'差额数量': 1}})['code'] == M.E_COMPUTED
    assert call('put', f'{T_ORDER}/records/{rid}', {'fields': {'下单数量（QTY）': 'abc'}})['code'] == M.E_NUMBER
    assert call('get', f'{T_ORDER}/records/recNope')['code'] == M.E_RECORD_NOT_FOUND
    q = call('get', f'{T_ORDER}/records', params={'filter': 'CurrentValue.[订单号]="1"'})
    assert q['code'] == M.E_UNSUPPORTED                                                 # 不悄悄给错数据


def test_local_autonumbers_formula_and_batch(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    env.sb.db['erp_seq'] = [{'table_id': T_INVD, 'field_name': '明细编号', 'last_value': 229},
                            {'table_id': T_WH, 'field_name': '库存编码', 'last_value': 230}]
    r = call('post', f'{T_INVD}/records/batch_create', {'records': [
        {'fields': {'数量': 11, '单价_RMB': 160}}, {'fields': {'数量': '3', '单价_RMB': 0.335}}]})
    a, b = r['data']['records']
    assert (a['fields']['明细编号'], a['fields']['金额_RMB']) == ('230', 1760)
    assert (b['fields']['明细编号'], b['fields']['金额_RMB']) == ('231', 1.01)          # 1.005 四舍五入到 1.01
    w = call('post', f'{T_WH}/records', {'fields': {'物料': ['sub1'], '在库数量': 17}})['data']['record']
    assert w['fields']['库存编码'] == '20261027-231'                                   # 北京时间建档日 + 3 位流水
    upd = call('post', f'{T_INVD}/records/batch_update', {'records': [
        {'record_id': a['record_id'], 'fields': {'数量': 2}}, {'record_id': b['record_id'], 'fields': {'数量': 4}}]})
    assert [x['fields']['金额_RMB'] for x in upd['data']['records']] == [320, 1.34]
    bad = call('post', f'{T_INVD}/records/batch_create', {'records': [{'fields': {'数量': 1}},
                                                                       {'fields': {'乱写': 1}}]})
    assert bad['code'] == M.E_FIELD_NOT_FOUND and len(rows(env, T_INVD)) == 2          # 有一条错就一条不写
    d = call('post', f'{T_INVD}/records/batch_delete', {'records': [a['record_id']]})
    assert d['data']['records'] == [{'deleted': True, 'record_id': a['record_id']}]
    assert [i['record_id'] for i in call('get', f'{T_INVD}/records')['data']['items']] == [b['record_id']]


def test_local_lookups_into_purchase_table(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    w = call('post', f'{T_WH}/records', {'fields': {'物料': ['sub1'], '关联采购订单': ['rec27b']}})['data']['record']
    f = w['fields']
    # CONTAIN:采购标的含这个物料的采购单,按采购单 record_id 字节序;文本列逐个片段夹逗号
    assert f['采购订单'] == [{'text': '00000192-RO', 'type': 'text'}, {'text': ',', 'type': 'text'},
                         {'text': '00000232-PO', 'type': 'text'}]
    assert f['入库单价'] == [{'text': '130', 'type': 'text'}]
    assert f['关联采购订单'] == link(T_PUR, ['rec27b'], ['00000232-PO'])
    gone = call('put', f'{T_WH}/records/{w["record_id"]}', {'fields': {'关联采购订单': ['recDeleted']}})
    assert gone['data']['record']['fields']['关联采购订单'] == [   # 关联到已删记录:飞书留 id,不给显示文字
        {'record_ids': ['recDeleted'], 'table_id': T_PUR, 'text': None, 'text_arr': [], 'type': 'text'}]


def test_local_duplex_links_follow_both_sides(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    d1 = call('post', f'{T_DELIV}/records', {'fields': {'项次': '10'}})['data']['record']['record_id']
    d2 = call('post', f'{T_DELIV}/records', {'fields': {'项次': '20'}})['data']['record']['record_id']
    i1 = call('post', f'{T_INVD}/records', {'fields': {'数量': 1, '关联交付批次': [d1]}})['data']['record']
    i2 = call('post', f'{T_INVD}/records', {'fields': {'数量': 1, '关联交付批次': [d1, d2]}})['data']['record']
    back = call('get', f'{T_DELIV}/records/{d1}')['data']['record']['fields']['出货明细']
    assert back == link(T_INVD, [i1['record_id'], i2['record_id']], ['1', '2'])          # 新加的排后面
    call('put', f'{T_DELIV}/records/{d2}', {'fields': {'出货明细': []}})                # 从另一边解开
    assert rows(env, T_INVD)[i2['record_id']]['fields']['关联交付批次'] == [d1]
    call('delete', f'{T_INVD}/records/{i1["record_id"]}')                              # 删除:对面也去掉
    assert rows(env, T_DELIV)[d1]['fields']['出货明细'] == [i2['record_id']]
    bad = call('post', f'{T_INVD}/records', {'fields': {'关联交付批次': ['recNoSuch']}})
    assert bad['code'] == M.E_LINK


def test_local_fields_and_select_options(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    items = call('get', f'{T_OUTD}/fields')['data']['items']
    assert [o['name'] for o in next(i for i in items if i['field_name'] == '用途分类')['property']['options']] == ['生产']
    call('post', f'{T_OUTD}/records', {'fields': {'出库编号': 'OUT-1', '用途分类': '返工'}})   # 新值自动加选项
    r = call('put', f'{T_OUTD}/fields/fx2', {'field_name': '用途分类', 'type': 3,
                                             'property': {'options': [{'name': '生产'}, {'name': '返工'},
                                                                      {'name': '研发'}]}})
    assert r['code'] == 0
    items = call('get', f'{T_OUTD}/fields')['data']['items']
    assert [o['name'] for o in next(i for i in items if i['field_name'] == '用途分类')['property']['options']] == \
        ['生产', '返工', '研发']


def test_local_attachments_upload_privately_without_feishu_and_download_from_our_copy(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    up = requests.post('https://open.feishu.cn/open-apis/drive/v1/medias/upload_all',
                       headers={'Authorization': 'Bearer t'},
                       files={'file': ('入库单.pdf', b'%PDF-1', 'application/pdf')},
                       data={'file_name': '入库单.pdf', 'parent_type': 'bitable_file', 'parent_node': APP,
                             'size': '6'}).json()
    token = up['data']['file_token']
    assert token.startswith('erpfile_')
    assert not env.fs.calls
    meta = env.sb.db['erp_file'][0]
    assert (meta['name'], meta['size'], meta['mime']) == ('入库单.pdf', 6, 'application/pdf')
    w = call('post', f'{T_WH}/records', {'fields': {'入库单PDF': [{'file_token': token}]}})['data']['record']
    att = w['fields']['入库单PDF'][0]
    assert (att['name'], att['size'], att['type']) == ('入库单.pdf', 6, 'application/pdf') and att['url']
    tmp = requests.get('https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
                       params={'file_tokens': token, 'extra': '{}'}).json()
    assert tmp['data']['tmp_download_urls'][0]['tmp_download_url'].startswith('https://store.example/erp-files/')
    raw = requests.get(f'https://open.feishu.cn/open-apis/drive/v1/medias/{token}/download')
    assert raw.content == b'%PDF-1'
    n = len(env.fs.calls)
    requests.get('https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
                 params={'file_tokens': 'boxOLD'})                                       # 不认得的照旧问飞书
    assert len(env.fs.calls) == n + 1


def test_local_survives_feishu_token_outage(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    env.fs.token_ok = False
    tok = requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                        json={'app_id': 'a', 'app_secret': 'b'}).json()
    assert tok['tenant_access_token'] == L.OFFLINE_TOKEN and L.stats['auth:offline_token'] == 1
    assert call('post', f'{T_ORDER}/records', {'fields': {'下单日期': 'd'}})['code'] == 0


def test_local_mode_reads_skip_the_10_minute_copy(env, monkeypatch):
    monkeypatch.setenv('FEISHU_TABLES_READ', 'mirror')
    monkeypatch.setattr(md, '_view_request', lambda: True)
    assert md._use_copy(T_ORDER) is True
    monkeypatch.setenv('ERP_TABLES_WRITE', 'local')
    assert md._use_copy(T_ORDER) is False and md._use_copy(T_PUR) is False              # 采购也走活跃ID桥接


# ---------------- shadow:飞书为准,同一笔也写进 Supabase ----------------

def test_shadow_writes_feishu_first_then_copies_with_feishu_ids(env, monkeypatch):
    turn_on(monkeypatch, 'shadow')
    d = call('post', f'{T_DELIV}/records', {'fields': {'项次': '10', '实际交付数量': 5}})
    rid = d['data']['record']['record_id']
    assert rid.startswith('recF') and rid in rows(env, T_DELIV)                         # 用飞书发的 id
    i = call('post', f'{T_INVD}/records', {'fields': {'数量': 2, '单价_RMB': 3, '关联交付批次': [rid]}})
    irid = i['data']['record']['record_id']
    assert rows(env, T_INVD)[irid]['fields']['明细编号'] == '102'                        # 用飞书发的编号
    assert rows(env, T_DELIV)[rid]['fields']['出货明细'] == [irid]
    call('put', f'{T_DELIV}/records/{rid}', {'fields': {'交付状态': '部分交付'}})
    assert rows(env, T_DELIV)[rid]['fields']['交付状态'] == '部分交付'
    assert sum(1 for m, u in env.fs.calls if '/tables/' in u) == 3                     # 三笔都发了飞书
    assert L.stats[f'shadow:INV出货明细:create'] == 1
    call('put', f'{T_DELIV}/records/recNotSeeded', {'fields': {'项次': '1'}})           # 没种子的记录:只计数
    assert L.stats['shadow:交付计划批次:fail'] == 1


def test_shadow_fetches_autonumber_when_create_reply_lacks_it(env):
    rt = L.route_of('POST', f'{BASE}/{T_QUOTE}/records')
    L.shadow_apply(rt, {'fields': {'文本': 'q'}}, {'code': 0, 'data': {'record': {'record_id': 'recQ1', 'fields': {}}}},
                   fetch=lambda rid: {'fields': {'报价单号': '14'}})
    assert rows(env, T_QUOTE)['recQ1']['fields']['报价单号'] == '14'
    L.shadow_apply(rt, {'fields': {'文本': 'q'}}, {'code': 1254045, 'msg': 'x'})          # 飞书失败:不写
    assert len(rows(env, T_QUOTE)) == 1


def test_compare_reports_differences(env):
    env.sb.db['erp_record'] = [{'table_id': T_DELIV, 'record_id': 'recD1', 'fields': {'项次': '10', '出货明细': None},
                                'created_time': NOW, 'last_modified_time': NOW, 'pos': 1, 'deleted_at': None}]
    full = {'项次': '10', '关联订单': link(T_ORDER, None, []), '出货明细': link(T_INVD, None, []),
            '实际交付数量': None, '交付状态': None}
    env.sb.db['feishu_mirror'] += [{'table_id': T_DELIV, 'record_id': 'recD1', 'fields': full, 'deleted_at': None},
                                   {'table_id': T_DELIV, 'record_id': 'recD2', 'fields': full, 'deleted_at': None}]
    res = L.compare()
    t = res['tables']['交付计划批次']
    assert (t['feishu'], t['local'], t['missing_local'], t['field_diffs']) == (2, 1, 1, {})
    env.sb.db['feishu_mirror'][-2]['fields'] = {**full, '交付状态': '部分交付'}
    t = L.compare()['tables']['交付计划批次']
    assert t['field_diffs'] == {'交付状态': 1} and t['examples'][0]['record_id'] == 'recD1'


# ---------------- 种子 ----------------

def test_seed_copies_feishu_and_continues_numbering(env, monkeypatch):
    monkeypatch.setenv('ERP_TABLES_WRITE', 'shadow')
    env.sb.db['erp_table'] = []
    feishu = {T_INVD: [{'record_id': 'recI1', 'created_time': NOW - 1000, 'last_modified_time': NOW,
                        'created_by': {'name': 'soai'},
                        'fields': {'明细编号': '7', '数量': '2', '单价_RMB': '3', '金额_RMB': 6,
                                   '关联交付批次': link(T_DELIV, None, [])}}],
              T_DELIV: [{'record_id': 'recD1', 'created_time': NOW, 'last_modified_time': NOW,
                         'fields': {'项次': '10', '出货明细': link(T_INVD, [], [])}}]}
    env.sb.db['feishu_mirror'].append({'table_id': T_INVD, 'record_id': 'recGone', 'fields': {'明细编号': '9'},
                                       'deleted_at': '2026-10-01'})
    env.sb.db['erp_record'] = [{'table_id': T_INVD, 'record_id': 'recOld', 'fields': {}, 'created_time': 0,
                                'last_modified_time': 0, 'pos': 9, 'deleted_at': None}]
    names = {tid: n for tid, (n, _) in SCHEMA.items()}
    res = L.seed(store=env.store, log=lambda *_: None,
                 fetch_fields=lambda tid: SCHEMA[tid][1] if tid in SCHEMA else [F('f0', 'x', 1, True)],
                 fetch_records=lambda tid: copy.deepcopy(feishu.get(tid, [])))
    assert res['tables']['INV出货明细'] == {'records': 1, 'marked_deleted': 1, 'files': 0, 'files_in_storage': 0}
    assert rows(env, T_INVD)['recOld']['deleted_at']
    seq = {(r['table_id'], r['field_name']): r['last_value'] for r in env.sb.db['erp_seq']}
    assert seq[(T_INVD, '明细编号')] == 9                                                 # 已删记录的号也不再用
    got = env.eng.get(T_INVD, 'recI1', auto=True)
    assert M.same_fields(got['fields'], feishu[T_INVD][0]['fields']) and got['created_time'] == NOW - 1000
    assert env.eng.get(T_DELIV, 'recD1')['fields']['出货明细'][0]['record_ids'] == []
    assert names


def test_seed_refuses_in_local_mode(env, monkeypatch):
    monkeypatch.setenv('ERP_TABLES_WRITE', 'local')
    with pytest.raises(RuntimeError):
        L.seed(store=env.store)


def test_status_endpoint_has_no_business_data(env, monkeypatch):
    from flask import Flask
    app = Flask(__name__)
    app.register_blueprint(L.erp_local_bp)
    j = app.test_client().get('/api/erp/local/status').get_json()
    assert j['mode'] == 'off' and j['installed'] is False and len(j['tables']) == len(L.LOCAL)
    assert app.test_client().get('/api/erp/local/compare').status_code in (401, 503)      # 要管理员
    assert app.test_client().post('/api/erp/local/seed').status_code in (401, 503)
