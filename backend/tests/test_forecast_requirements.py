# -*- coding: utf-8 -*-
"""Forecast → 物料需求:算法(纯函数)+ 接口(模拟飞书 / Supabase / 登录)。"""
import sys
import unittest
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parent))
import site_config  # noqa: E402  (tests/conftest.py 让它读假配置)
import planning_fixture as fx  # noqa: E402
import forecast_api as fa  # noqa: E402

MONTHS = ['2026-10', '2026-11', '2026-12', '2027-01']


def ms(ym, day=15):
    return fx.ms(int(ym[:4]), int(ym[5:7]), day)


def pos(pid, product, code='P', category='磁芯', unit=1, loss=0, sp=True):
    return {'id': pid, 'product_name': product, 'position_name': pid, 'position_code': code,
            'category': category, 'unit_qty': unit, 'loss_rate': loss, 'self_procured': sp}


def sub(code, approved=True, name=None):
    return {'subitem_code': code, 'subitem_name': name or code, 'is_active': True,
            'approval_status': '已承认' if approved else '待承认'}


def ctx(positions, subs, demand=None, stock=None, factory=None, intransit=None, finished=None,
        purchases=None, conc_arrived=None):
    """拼一份 _planning_inputs() 形状的输入。demand = {产品: [(数量, 交期ms), ...]}"""
    pbp, sbp = defaultdict(list), defaultdict(list)
    for p in positions:
        pbp[p['product_name']].append(p)
    for pid, rows in subs.items():
        sbp[pid].extend(rows)
    dbp = defaultdict(list)
    for prod, rows in (demand or {}).items():
        for i, (q, due) in enumerate(rows):
            dbp[prod].append({'order_no': f'{prod}-{i}', 'line_no': '1', 'batch_no': None,
                              'remain': q, 'qty': q, 'due': due})
    ip = defaultdict(list)
    for z, rows in (intransit or {}).items():
        for i, row in enumerate(rows):
            q, due = row[0], row[1]
            ip[z].append({'po_no': f'PO-{z}-{i}', 'remain': q, 'due': due, 'supplier': 'S',
                          'concession': len(row) > 2 and row[2]})
    return {'pos_by_product': pbp, 'subs_by_pos': sbp, 'demand_by_product': dbp,
            'orders_by_product': {}, 'covered_orders': {}, 'finished': finished or {},
            'partno_by_product': {}, 'stock': stock or {}, 'factory': factory or {},
            'factory_missing': {}, 'stock_rnd': {}, 'intransit_pos': ip,
            'conc_arrived': conc_arrived or {}, 'purchases': purchases or [], 'rid2zb': {}}


def fc(product, month, qty, status='预测', **kw):
    return {'id': f'{product}-{month}', 'product_name': product, 'month': month, 'qty': qty, 'status': status, **kw}


def row(out, key):
    return next(m for m in out['materials'] if m['key'] == key)


def prod(out, name):
    return next(p for p in out['products'] if p['product'] == name)


class ForecastConsumptionTests(unittest.TestCase):
    def test_orders_in_same_month_consume_forecast(self):
        c = ctx([pos('a', 'A', unit=2)], {'a': [sub('ZB-1')]},
                demand={'A': [(300, ms('2026-11'))]})
        out = fa.build_requirements(c, [fc('A', '2026-11', 500), fc('A', '2026-12', 400)], MONTHS)
        p = prod(out, 'A')
        nov, dec = p['months'][1], p['months'][2]
        self.assertEqual((nov['order'], nov['forecast'], nov['consumed'], nov['forecast_open']), (300, 500, 300, 200))
        self.assertEqual((dec['order'], dec['forecast_open']), (0, 400))
        m = row(out, 'ZB-1')
        self.assertEqual(m['months'][1]['order'], 600)          # 300 × 单耗2
        self.assertEqual(m['months'][1]['forecast'], 400)       # 只算超出订单的 200 × 2
        self.assertEqual(m['gross_total'], 600 + 400 + 800)

    def test_order_larger_than_forecast_keeps_full_order(self):
        c = ctx([pos('a', 'A')], {'a': [sub('ZB-1')]}, demand={'A': [(700, ms('2026-11'))]})
        out = fa.build_requirements(c, [fc('A', '2026-11', 500)], MONTHS)
        nov = prod(out, 'A')['months'][1]
        self.assertEqual((nov['net_order'], nov['net_forecast']), (700, 0))

    def test_overdue_order_does_not_consume_this_months_forecast(self):
        c = ctx([pos('a', 'A')], {'a': [sub('ZB-1')]}, demand={'A': [(100, fx.ms(2026, 9, 1)), (50, None)]})
        out = fa.build_requirements(c, [fc('A', '2026-10', 80)], MONTHS)
        p = prod(out, 'A')
        oct_ = p['months'][0]
        self.assertEqual((oct_['order'], oct_['consumed'], oct_['forecast_open']), (150, 0, 80))
        self.assertEqual((p['overdue_qty'], p['no_due_qty']), (100, 50))

    def test_only_active_forecasts_in_horizon_count(self):
        c = ctx([pos('a', 'A')], {'a': [sub('ZB-1')]})
        rows = [fc('A', '2026-11', 10), fc('A', '2026-12', 20, status='已转正式'),
                fc('A', '2027-01', 30, status='取消'), fc('A', '2026-08', 40), fc('A', '2028-01', 50),
                {'id': 'x', 'product_name': '', 'part_no': 'NOPE', 'month': '2026-11', 'qty': 5, 'status': '预测'}]
        out = fa.build_requirements(c, rows, MONTHS)
        self.assertEqual(prod(out, 'A')['forecast_total'], 10)
        st = out['forecasts']
        self.assertEqual((st['counted'], st['inactive'], len(st['stale']), len(st['beyond']), len(st['unresolved'])),
                         (1, 2, 1, 1, 1))

    def test_forecast_found_by_part_no(self):
        c = ctx([pos('a', 'A')], {'a': [sub('ZB-1')]})
        c['partno_by_product'] = {'A': 'SP-A'}
        out = fa.build_requirements(c, [{'id': 'f', 'part_no': 'SP-A', 'month': '2026-12', 'qty': 9, 'status': '预测'}], MONTHS)
        self.assertEqual(row(out, 'ZB-1')['forecast_total'], 9)


class SupplyTests(unittest.TestCase):
    def test_shared_zb_supply_is_counted_once_across_products(self):
        c = ctx([pos('a', 'A'), pos('b', 'B', unit=2)], {'a': [sub('ZB-X')], 'b': [sub('ZB-X')]},
                demand={'A': [(80, ms('2026-10'))], 'B': [(40, ms('2026-11'))]}, stock={'ZB-X': 100})
        out = fa.build_requirements(c, [], MONTHS)
        rows = [m for m in out['materials'] if 'ZB-X' in m['codes']]
        self.assertEqual(len(rows), 1)                            # 跨产品汇成一行
        m = rows[0]
        self.assertEqual(m['gross_total'], 160)
        self.assertEqual(m['allocated'], 100)
        self.assertEqual(m['suggest_qty'], 60)                    # 不是各自 100 都够
        self.assertEqual({u['product'] for u in m['used_in']}, {'A', 'B'})

    def test_intransit_lands_in_its_eta_month(self):
        c = ctx([pos('a', 'A')], {'a': [sub('ZB-1')]},
                demand={'A': [(100, ms('2026-10')), (100, ms('2027-01'))]},
                intransit={'ZB-1': [(100, ms('2026-12', 5))]})
        out = fa.build_requirements(c, [], MONTHS)
        m = row(out, 'ZB-1')
        by = {r['month']: r for r in m['months']}
        self.assertEqual(by['2026-10']['short'], 100)             # 10 月要用,12 月才到
        self.assertEqual(by['2026-10']['expedite'], 100)          # 是到货晚,不是要新买
        self.assertEqual(by['2026-10']['need_buy'], 0)
        self.assertEqual(by['2026-12']['used'], 100)              # 12 月到货补上 10 月的欠量
        self.assertEqual(by['2027-01']['need_buy'], 100)          # 1 月那 100 才是真缺口
        self.assertEqual(m['suggest_qty'], 100)
        self.assertEqual(m['subitems'][0]['pos'][0]['month'], '2026-12')

    def test_intransit_without_eta_overdue_and_after_horizon(self):
        c = ctx([pos('a', 'A')], {'a': [sub('ZB-1')]}, demand={'A': [(500, ms('2026-10'))]},
                intransit={'ZB-1': [(100, None), (100, fx.ms(2026, 9, 1)), (100, ms('2027-06'))]})
        out = fa.build_requirements(c, [], MONTHS)
        m = row(out, 'ZB-1')
        s = m['subitems'][0]
        self.assertEqual((s['no_eta'], s['overdue_po'], s['intransit_after'], s['intransit']), (100, 100, 100, 200))
        self.assertEqual(m['months'][0]['used'], 200)            # 没交期 / 已逾期 → 第一个月
        self.assertEqual(m['suggest_qty'], 300)                   # 规划期外的那张不算
        for word in ('没填交期', '交期已过', '晚于规划期'):
            self.assertTrue(any(word in f for f in m['flags']), word)

    def test_factory_balance_counts_as_supply(self):
        c = ctx([pos('a', 'A')], {'a': [sub('ZB-1')]}, demand={'A': [(100, ms('2026-11'))]},
                stock={'ZB-1': 30}, factory={'ZB-1': 50})
        out = fa.build_requirements(c, [], MONTHS)
        self.assertEqual(row(out, 'ZB-1')['suggest_qty'], 20)


class PositionTests(unittest.TestCase):
    def test_factory_supplied_and_service_positions_are_not_purchased(self):
        c = ctx([pos('a', 'A', code='T1'), pos('w', 'A', code='W1', unit=3, sp=False),
                 pos('s', 'A', code='SVC', category='组合加工')],
                {'a': [sub('ZB-1')], 'w': [sub('ZB-W')], 's': [sub('ZB-S')]},
                demand={'A': [(10, ms('2026-11'))]})
        out = fa.build_requirements(c, [fc('A', '2026-12', 5)], MONTHS)
        keys = {m['key'] for m in out['materials']}
        self.assertEqual(keys, {'ZB-1'})
        ex = {e['position_code']: e for e in out['excluded']}
        self.assertEqual(ex['W1']['reason'], '厂供')
        self.assertEqual((ex['W1']['order_qty'], ex['W1']['forecast_qty']), (30, 15))
        self.assertEqual(ex['SVC']['reason'], '服务位')
        sup_codes = {it['code'] for s in out['suppliers'] for it in s['items']}
        self.assertNotIn('ZB-W', sup_codes)

    def test_alternate_position_lists_each_subitem_and_singles_draw_first(self):
        # A 的位置只能用 ZB-1;B 的替代位 ZB-1 / ZB-2 都行。ZB-1 应先留给 A。
        c = ctx([pos('a', 'A'), pos('b', 'B')], {'a': [sub('ZB-1')], 'b': [sub('ZB-1'), sub('ZB-2'), sub('ZB-9', approved=False)]},
                demand={'A': [(100, ms('2026-11'))], 'B': [(150, ms('2026-11'))]},
                stock={'ZB-1': 120, 'ZB-2': 100})
        out = fa.build_requirements(c, [], MONTHS)
        a, b = row(out, 'ZB-1'), row(out, 'ZB-1|ZB-2')
        self.assertEqual(a['suggest_qty'], 0)
        self.assertEqual(b['kind'], 'alternate')
        self.assertEqual(b['allocated'], 120)                     # ZB-1 剩 20 + ZB-2 100
        self.assertEqual(b['suggest_qty'], 30)
        self.assertEqual([s['code'] for s in b['subitems']], ['ZB-1', 'ZB-2'])   # 未承认的不算供给也不列
        self.assertEqual({s['code']: s['allocated'] for s in b['subitems']}, {'ZB-1': 20, 'ZB-2': 100})

    def test_unapproved_only_uses_concession_and_is_not_sent_to_supplier(self):
        c = ctx([pos('a', 'A', unit=2)], {'a': [sub('ZB-U', approved=False)]},
                demand={'A': [(100, ms('2026-11'))]}, stock={'ZB-U': 500}, conc_arrived={'ZB-U': 60},
                intransit={'ZB-U': [(40, ms('2026-11'), True), (999, ms('2026-11'))]})
        out = fa.build_requirements(c, [], MONTHS)
        m = row(out, '特采:ZB-U')
        self.assertEqual(m['kind'], 'unapproved')
        self.assertEqual(m['allocated'], 100)                     # 特采额度 60 已到 + 40 在途
        self.assertEqual(m['suggest_qty'], 100)
        self.assertEqual(out['suppliers'], [])

    def test_position_without_any_subitem_is_reported(self):
        c = ctx([pos('a', 'A')], {}, demand={'A': [(10, ms('2026-11'))]})
        out = fa.build_requirements(c, [], MONTHS)
        self.assertEqual(out['materials'], [])
        self.assertEqual(out['no_source'][0]['order_qty'], 10)


class FinishedGoodsTests(unittest.TestCase):
    def test_finished_stock_offsets_earliest_demand_first(self):
        c = ctx([pos('a', 'A', unit=2)], {'a': [sub('ZB-1')]},
                demand={'A': [(150, ms('2026-10'))]}, finished={'A': 100})
        out = fa.build_requirements(c, [fc('A', '2026-11', 100)], MONTHS)
        p = prod(out, 'A')
        self.assertEqual((p['months'][0]['net_order'], p['months'][1]['net_forecast']), (50, 100))
        self.assertEqual(p['finished_used'], 100)
        self.assertEqual(row(out, 'ZB-1')['gross_total'], (50 + 100) * 2)

    def test_products_without_bom_are_listed(self):
        c = ctx([pos('a', 'A')], {'a': [sub('ZB-1')]}, demand={'Z': [(5, ms('2026-11'))]})
        out = fa.build_requirements(c, [fc('Q', '2026-11', 3)], MONTHS)
        self.assertEqual(out['unbound_products'], ['Q', 'Z'])


class SupplierTests(unittest.TestCase):
    def test_default_supplier_is_latest_non_cancelled_mass_production_po(self):
        rid2zb = {'r1': 'ZB-1'}
        L = fx.link
        pur = [
            fx.rec('p1', 订单号='1', 采购标的=L('r1'), 数量=1, 供应商=L('x', text='旧厂'), 采购时间=fx.ms(2026, 1, 1)),
            fx.rec('p2', 订单号='2', 采购标的=L('r1'), 数量=1, 供应商=L('x', text='新厂'), 采购时间=fx.ms(2026, 6, 1)),
            fx.rec('p3', 订单号='3', 采购标的=L('r1'), 数量=1, 供应商=L('x', text='取消厂'), 采购时间=fx.ms(2026, 9, 1), 备注='[已取消]'),
            fx.rec('p4', 订单号='4', 采购标的=L('r1'), 数量=1, 供应商=L('x', text='样品厂'), 采购时间=fx.ms(2026, 10, 1), 采购目的='研发样品'),
            {'record_id': 'erp:5', 'fields': {'订单号': '5', '供应商': 'ERP厂', '采购时间': fx.ms(2026, 3, 1),
                                              '_erp_po': True, '_zb_codes': ['ZB-2'], '_qtys': [1.0]}},
        ]
        s = fa.last_suppliers(pur, rid2zb)
        self.assertEqual(s['ZB-1']['supplier'], '新厂')
        self.assertEqual(s['ZB-2']['supplier'], 'ERP厂')
        only_rnd = fa.last_suppliers(pur[3:4], rid2zb)
        self.assertEqual(only_rnd['ZB-1']['supplier'], '样品厂')

    def test_supplier_summary_groups_purchasable_rows(self):
        c = ctx([pos('a', 'A'), pos('b', 'A', code='Q')], {'a': [sub('ZB-1')], 'b': [sub('ZB-2')]},
                demand={'A': [(10, ms('2026-11'))]}, stock={'ZB-2': 100},
                purchases=[{'record_id': 'erp:1', 'fields': {'订单号': '1', '供应商': '甲', '_erp_po': True,
                                                             '_zb_codes': ['ZB-1', 'ZB-2'], '_qtys': [1, 1]}}])
        out = fa.build_requirements(c, [], MONTHS)
        self.assertEqual(len(out['suppliers']), 1)
        s = out['suppliers'][0]
        self.assertEqual((s['supplier'], s['suggest_total'], s['gross_total']), ('甲', 10, 20))
        self.assertEqual(s['items'][0]['code'], 'ZB-1')
        self.assertEqual(s['items'][0]['need_by'], [0, 10, 0, 0])


class ParseTests(unittest.TestCase):
    def test_month_formats(self):
        now = fx.NOW
        for raw, want in [('2026-11', '2026-11'), ('2026/1', '2026-01'), ('2026.12', '2026-12'),
                          ('2026-11-01', '2026-11'), ('2026年11月', '2026-11'), ('202611', '2026-11'),
                          ('11月', '2026-11'), ('9月', '2027-09'), ('Nov-26', '2026-11'), ("Jan'27", '2027-01'),
                          ('November 2026', '2026-11'), ('Mar', '2027-03'), ('2026-13', None), ('abc', None), ('', None)]:
            self.assertEqual(fa.parse_month(raw, now), want, raw)

    def test_matrix_paste(self):
        text = '料号\t品名\t2026-11\t2026-12\tTotal\nSP-P1\t变压器\t1,000\t\t1000\nCUST-P2\t电感\t0\t300\t300\n'
        rows, errs = fa.parse_forecast_text(text, fx.NOW)
        self.assertEqual(errs, [])
        self.assertEqual([(r['product'], r['month'], r['qty']) for r in rows],
                         [('SP-P1', '2026-11', 1000), ('CUST-P2', '2026-11', 0), ('CUST-P2', '2026-12', 300)])

    def test_long_paste_with_header_and_bad_line(self):
        text = '料号\t月份\t数量\t客户\nSP-P1\t2026-11\t500\tC1\nSP-P2\t下个月\t5\n'
        rows, errs = fa.parse_forecast_text(text, fx.NOW)
        self.assertEqual([(r['product'], r['month'], r['qty'], r['customer']) for r in rows],
                         [('SP-P1', '2026-11', 500, 'C1')])
        self.assertEqual(errs[0]['line'], 3)

    def test_long_paste_without_header(self):
        rows, errs = fa.parse_forecast_text('SP-P1\t2026-11\t500\nSP-P1\t2026-12\t600', fx.NOW)
        self.assertEqual(len(rows), 2)
        self.assertEqual(errs, [])


# ==================== 接口 ====================

USER = {'id': 'u1', 'email': 'tester@example.com', 'display_name': '测试员'}
AUTH = {'Authorization': 'Bearer fixture'}
PRODUCT_T = site_config.get('PRODUCT_TABLE_ID')


class Api:
    def __init__(self, sb_store=None):
        self.sb_store = sb_store or {}

    def __enter__(self):
        tables = fx.feishu_tables()
        tables[PRODUCT_T] = [fx.rec('pm1', 产品名称='P1', 产品料号='SP-P1', 客户='C1'),
                             fx.rec('pm2', 产品名称='P2', 产品料号='SP-P2', 客户='C2')]
        self.stack = ExitStack()
        fa._CATALOG_CACHE.update(at=0.0, val=None)               # 产品目录有进程内缓存,每个用例重来
        self.env = self.stack.enter_context(fx.mocked(sb_store=self.sb_store, tables=tables))
        auth = self.stack.enter_context(patch('middleware.auth_middleware.AuthService'))
        auth.return_value.get_user_from_token.side_effect = lambda t: USER if t == 'fixture' else None
        self.stack.enter_context(patch.object(fa, '_sb', return_value=self.env.client))
        self.stack.enter_context(patch.object(fa, '_now_cn', return_value=fx.NOW))
        self.stack.enter_context(patch('builtins.print'))       # require_auth 的调试输出
        app = Flask(__name__)
        app.register_blueprint(fa.forecast_bp)
        app.register_blueprint(fx.dp.delivery_bp)
        self.client = app.test_client()
        return self

    def __exit__(self, *a):
        self.stack.close()

    @property
    def rows(self):
        return self.env.store.get('forecast_order', [])


class EndpointTests(unittest.TestCase):
    def test_every_forecast_endpoint_requires_login(self):
        with Api() as api:
            fid = '00000000-0000-4000-8000-000000000001'
            for method, path in [('get', '/api/erp/forecast-orders'), ('post', '/api/erp/forecast-orders'),
                                 ('put', f'/api/erp/forecast-orders/{fid}'), ('delete', f'/api/erp/forecast-orders/{fid}'),
                                 ('post', '/api/erp/forecast-orders/import'), ('get', '/api/erp/forecast-orders/catalog'),
                                 ('get', '/api/erp/delivery/material-requirements')]:
                r = getattr(api.client, method)(path, json={})
                self.assertEqual(r.status_code, 401, path)
                r = getattr(api.client, method)(path, json={}, headers={'Authorization': 'Bearer wrong'})
                self.assertEqual(r.status_code, 401, path)

    def test_create_resolves_part_no_records_user_and_blocks_duplicates(self):
        with Api({'forecast_order': []}) as api:
            r = api.client.post('/api/erp/forecast-orders', headers=AUTH,
                                json={'part_no': 'SP-P1', 'month': '2026-12', 'qty': '1,200', 'customer': 'C1'})
            self.assertEqual(r.status_code, 200, r.get_json())
            it = api.rows[0]
            self.assertEqual((it['product_name'], it['qty'], it['status'], it['created_by']), ('P1', 1200, '预测', '测试员'))
            r = api.client.post('/api/erp/forecast-orders', headers=AUTH,
                                json={'product_name': 'P1', 'month': '2026-12', 'qty': 5, 'customer': 'C1'})
            self.assertEqual(r.status_code, 409)
            self.assertEqual(len(api.rows), 1)
            r = api.client.post('/api/erp/forecast-orders', headers=AUTH,
                                json={'part_no': 'NOPE', 'month': '2026-12', 'qty': 5})
            self.assertEqual(r.status_code, 400)

    def test_update_and_delete_check_uuid_first(self):
        with Api({'forecast_order': []}) as api:
            for m in ('put', 'delete'):
                r = getattr(api.client, m)('/api/erp/forecast-orders/not-a-uuid', headers=AUTH, json={'qty': 1})
                self.assertEqual(r.status_code, 400)
            api.client.post('/api/erp/forecast-orders', headers=AUTH, json={'product_name': 'P2', 'month': '2027-01', 'qty': 5})
            fid = api.rows[0]['id']
            r = api.client.put(f'/api/erp/forecast-orders/{fid}', headers=AUTH, json={'qty': 7, 'status': '已转正式'})
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertEqual((api.rows[0]['qty'], api.rows[0]['status']), (7, '已转正式'))
            r = api.client.put(f'/api/erp/forecast-orders/{fid}', headers=AUTH, json={'status': '乱写'})
            self.assertEqual(r.status_code, 400)
            r = api.client.delete(f'/api/erp/forecast-orders/{fid}', headers=AUTH)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(api.rows, [])

    def test_import_preview_then_upsert(self):
        text = '料号\t2026-11\t2026-12\nSP-P1\t100\t200\nCUST-P2\t\t50\nUNKNOWN\t1\t1\n'
        with Api({'forecast_order': []}) as api:
            r = api.client.post('/api/erp/forecast-orders/import', headers=AUTH, json={'text': text, 'dry_run': True})
            d = r.get_json()
            self.assertEqual(d['summary'], {'create': 3, 'update': 0, 'same': 0})
            self.assertEqual(len(d['errors']), 1)                      # UNKNOWN 一行只报一次
            self.assertEqual(api.rows, [])                              # 预览不写
            r = api.client.post('/api/erp/forecast-orders/import', headers=AUTH, json={'text': text, 'customer': 'C1'})
            self.assertEqual(r.get_json()['written'], 3)
            self.assertEqual({(x['product_name'], x['month']): x['qty'] for x in api.rows},
                             {('P1', '2026-11'): 100, ('P1', '2026-12'): 200, ('P2', '2026-12'): 50})
            # 客户新一版:同客户同产品同月份覆盖,不新增
            text2 = '料号\t2026-11\t2026-12\nSP-P1\t100\t260\n'
            r = api.client.post('/api/erp/forecast-orders/import', headers=AUTH, json={'text': text2, 'customer': 'C1'})
            self.assertEqual(r.get_json()['summary'], {'create': 0, 'update': 1, 'same': 1})
            self.assertEqual(len(api.rows), 3)
            self.assertEqual(next(x for x in api.rows if x['month'] == '2026-12' and x['product_name'] == 'P1')['qty'], 260)

    def test_import_without_customer_uses_products_customer_so_it_overwrites(self):
        """没写客户时如果按空客户算键,会在已有的「C1」记录旁边再插一条,同月 Forecast 被算两遍"""
        with Api({'forecast_order': []}) as api:
            api.client.post('/api/erp/forecast-orders', headers=AUTH,
                            json={'product_name': 'P1', 'customer': 'C1', 'month': '2026-11', 'qty': 800})
            r = api.client.post('/api/erp/forecast-orders/import', headers=AUTH,
                                json={'text': '料号\tNov-26\nSP-P1\t900\n'})
            self.assertEqual(r.get_json()['summary'], {'create': 0, 'update': 1, 'same': 0})
            self.assertEqual([(x['customer'], x['qty']) for x in api.rows], [('C1', 900)])
            # 单条新增不写客户也一样落到产品的客户上,撞键就 409
            r = api.client.post('/api/erp/forecast-orders', headers=AUTH,
                                json={'product_name': 'P1', 'month': '2026-11', 'qty': 1})
            self.assertEqual(r.status_code, 409)

    def test_missing_table_gives_clear_message(self):
        with Api({'_missing': {'forecast_order'}}) as api:
            r = api.client.get('/api/erp/forecast-orders', headers=AUTH)
            self.assertEqual(r.status_code, 503)
            self.assertIn('forecast_order.sql', r.get_json()['error'])
            r = api.client.post('/api/erp/forecast-orders', headers=AUTH, json={'product_name': 'P1', 'month': '2026-12', 'qty': 1})
            self.assertEqual(r.status_code, 503)
            r = api.client.get('/api/erp/delivery/material-requirements', headers=AUTH)
            d = r.get_json()
            self.assertEqual(r.status_code, 200)
            self.assertTrue(d['forecast_table_missing'])
            self.assertIn('forecast_order.sql', d['warning'])
            self.assertTrue(d['materials'])                            # 真实订单照算

    def test_material_requirements_end_to_end_on_fixture(self):
        store = {'forecast_order': [{'id': 'f1', 'product_name': 'P1', 'month': '2026-11', 'qty': 800, 'status': '预测'}]}
        with Api(store) as api:
            r = api.client.get('/api/erp/delivery/material-requirements?months=4', headers=AUTH)
            d = r.get_json()
            self.assertEqual(r.status_code, 200, d)
            self.assertEqual(d['months'], MONTHS)
            pcb = row(d, 'ZB-000020')
            # P1、P2 共用这颗 PCB:在库 500 + 已发工厂 60 + ERP 单在途 700 只算一次
            self.assertEqual(pcb['allocated'], 1260)
            self.assertEqual({u['product'] for u in pcb['used_in']}, {'P1', 'P2'})
            self.assertEqual(pcb['supplier']['supplier'], 'ERP供应商')
            self.assertEqual(pcb['months'][1]['expedite'], 390)
            self.assertEqual(d['unbound_products'], ['P3'])
            # 而 planning 仍是每个产品各拿整池(没被改)
            pl = api.client.get('/api/erp/delivery/planning').get_json()
            pcb_pl = [x for p in pl['products'] for x in p['positions'] if x['position_code'] == 'PCB1']
            self.assertEqual([x['intransit'] for x in pcb_pl], [700, 700])


if __name__ == '__main__':
    unittest.main()
