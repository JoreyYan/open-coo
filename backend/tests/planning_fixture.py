# -*- coding: utf-8 -*-
"""物料规划用的一套模拟飞书 + Supabase 数据(测试专用,不连任何外部服务)。

覆盖 planning() 的主要分支:成品识别、研发/未验证在库、一行多物料采购单、
特采、已取消/已驳回/全部到货、ERP 自建单与自有批次、代工厂负结存、执行表交期兜底、
交付计划批次 + 发票补记、订单表兜底、未绑 BOM 的产品。
"""
import sys
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import site_config  # noqa: E402  (tests/conftest.py 让它读假配置)

import delivery_plan_api as dp  # noqa: E402

CN = timezone(timedelta(hours=8))
NOW = datetime(2026, 10, 23, 12, 0, tzinfo=CN)


def ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=CN).timestamp() * 1000)


def link(*rids, text=''):
    return [{'record_ids': list(rids), 'text': text}]


def rec(rid, **fields):
    return {'record_id': rid, 'fields': fields}


SUPPLIER_T = site_config.get('SUPPLIER_TABLE_ID')
EXEC_T = site_config.get('PROCUREMENT_EXEC_TABLE_ID')

SUBITEMS = [
    rec('s_core', 物料编号='ZB-000010', 产品名称='磁芯A'),
    rec('s_core2', 物料编号='ZB-000011', 产品名称='磁芯B'),
    rec('s_pcb', 物料编号='ZB-000020', 产品名称='PCB板'),
    rec('s_wire', 物料编号='ZB-000030', 产品名称='铜线'),
    rec('s_cap', 物料编号='ZB-000040', 产品名称='电容'),
    rec('s_fin', 物料编号='ZB-000069', 产品名称='P1组合加工', 关联产品='P1'),
    rec('s_m1', 物料编号='ZB-000050', 产品名称='原边电容'),
    rec('s_m2', 物料编号='ZB-000051', 产品名称='副边电容'),
]

SUPPLIERS = [
    rec('sup_proc', 供应商类别='变压器加工'),
    rec('sup_mat', 供应商类别='磁性材料'),
]

PURCHASES = [
    rec('po1', 订单号='00000001-PO', 采购标的=link('s_core'), 数量=1000, 交货日期=ms(2026, 11, 10),
        供应商=link('sup_mat', text='料商甲'), 是否到货='部分到货', 采购目的='量产', 采购时间=ms(2026, 9, 1)),
    rec('po2', 订单号='00000002-PO', 采购标的=link('s_m1', 's_m2'), 数量='135000,90000',
        供应商=link('sup_mat', text='料商乙'), 是否到货='部分到货', 采购时间=ms(2026, 9, 5)),
    rec('po3', 订单号='00000003-PO', 采购标的=link('s_cap'), 数量=500, 备注='特采 首批',
        交货日期=ms(2026, 12, 2), 供应商=link('sup_mat', text='料商丙'), 采购时间=ms(2026, 8, 1)),
    rec('po4', 订单号='00000004-PO', 采购标的=link('s_pcb'), 数量=999, 备注='[已取消] 重复',
        供应商=link('sup_mat', text='料商丁'), 采购时间=ms(2026, 10, 1)),
    rec('po5', 订单号='00000005-PO', 采购标的=link('s_pcb'), 数量=300, 是否到货='全部到货',
        供应商=link('sup_mat', text='料商丁'), 采购时间=ms(2026, 7, 1)),
    rec('po6', 订单号='00000006-PO', 采购标的=link('s_fin'), 数量=400, 交货日期=ms(2026, 11, 20),
        供应商=link('sup_proc', text='恒通'), 采购时间=ms(2026, 9, 20)),
    rec('po7', 订单号='00000007-PO', 采购标的=link('s_pcb'), 数量=777, 草单状态='已驳回',
        供应商=link('sup_mat', text='料商戊'), 采购时间=ms(2026, 10, 2)),
    rec('po8', 订单号='00000008-PO', 采购标的=link('s_pcb'), 数量=40, 是否到货='全部到货',
        采购目的='研发样品', 供应商=link('sup_mat', text='料商戊'), 采购时间=ms(2026, 6, 1)),
]

ERP_POS = [
    {'record_id': 'erp:00000009-PO', 'fields': {
        '订单号': '00000009-PO', '采购标的': 'PCB板', '数量': '800', '供应商': 'ERP供应商',
        '是否到货': '部分到货', '备注': '', '草单状态': '已审批', '交货日期': ms(2026, 12, 5),
        '采购时间': ms(2026, 10, 10), '采购目的': '量产', '实际到货数量': 100,
        '_erp_po': True, '_zb_codes': ['ZB-000020'], '_qtys': [800.0]}},
]

WAREHOUSE = [
    rec('b1', 物料=link('s_core'), 在库数量=300, 入库数量=300, 关联采购订单=link('po1')),
    rec('b2', 物料=link('s_pcb'), 在库数量=500, 入库数量=500),
    rec('b3', 物料=link('s_pcb'), 在库数量=50, 入库数量=50, 批次备注='未验证 新阳板'),
    rec('b4', 物料=link('s_cap'), 在库数量=200, 入库数量=200, 关联采购订单=link('po3')),
    rec('b5', 物料=link('s_fin'), 在库数量=100, 入库数量=100, 关联采购订单=link('po6')),
    rec('b6', 物料=link('s_pcb'), 在库数量=40, 入库数量=40, 关联采购订单=link('po8')),
    rec('b7', 物料=link('s_core'), 在库数量=999, 入库数量=999, 批次备注='[已撤销] 录错'),
    rec('b8', 物料=link('s_m1'), 在库数量=35000, 入库数量=35000, 关联采购订单=link('po2')),
    rec('b9', 物料=link('s_core2'), 在库数量=0, 入库数量=10),
]

ERP_BATCHES = [
    {'record_id': 'erp:RW-1', 'fields': {'物料': link('s_core2'), '在库数量': 120, '批次备注': ''}},
]

SUBCONTRACT = [
    {'supplier': '恒通', 'opening_date': '2026-01-01', 'materials': [
        {'subitem_code': 'ZB-000020', 'balance': 60},
        {'subitem_code': 'ZB-000010', 'balance': -15},
    ]},
]

EXEC = [rec('x1', 订单号='00000002-PO', 交期=ms(2026, 12, 1))]

ORDERS = [
    rec('o1', 订单号码='0100170466', 产品='P1', 智子料号='SP-P1', **{'下单数量（QTY）': 1000}, 已出数量='100', 客户='C1'),
    rec('o2', 订单号码='0100170500', 产品='P1', 智子料号='SP-P1', **{'下单数量（QTY）': 500},
        PromiseDate=ms(2026, 12, 20), 客户='C1'),
    rec('o3', 订单号码='0100170600', 产品='P2', 智子料号='SP-P2', **{'下单数量（QTY）': 300}, 客户='C2'),
    rec('o4', 订单号码='0100170700', 产品='P3', 智子料号='SP-P3', **{'下单数量（QTY）': 50}, 客户='C3'),
    rec('o5', 订单号码='0100170800', 产品='P1', 智子料号='SP-P1', **{'下单数量（QTY）': 70}, 是否完结='订单完结'),
    rec('o6', 订单号码='0100170900', 产品='P2', 智子料号='SP-P2', **{'下单数量（QTY）': 10}, 已出数量='10'),
]

DELIV = [
    rec('l1', 客户订单号='0100170466', 项次='1', 智子料号='SP-P1', 订单数量=1000,
        客户需求日=ms(2026, 11, 30), 厂商回复日=ms(2026, 11, 25)),
    rec('bt1', 客户订单号='0100170466', 项次='1', 智子料号='SP-P1', 批次序号=1, 计划交付数量=400,
        计划交付日期=ms(2026, 10, 15), 实际交付数量=100),
    rec('bt2', 客户订单号='0100170466', 项次='1', 智子料号='SP-P1', 批次序号=2, 计划交付数量=600,
        计划交付日期=ms(2026, 12, 15)),
    rec('l2', 客户订单号='0100170600', 项次='1', 智子料号='SP-P2', 客户料号='CUST-P2', 订单数量=300,
        厂商回复日=ms(2027, 1, 10)),
]

INV_MASTER = [rec('m1', 出货日期=ms(2026, 10, 16)), rec('m2', 出货日期=ms(2026, 10, 17), 备注='[已撤销]')]
INV_DETAIL = [
    rec('d1', 关联出货单=link('m1'), 客户订单号='0100170466', 智子料号='SP-P1', 数量='150'),
    rec('d2', 关联出货单=link('m2'), 客户订单号='0100170466', 智子料号='SP-P1', 数量='999'),
]

SB_TABLES = {
    'product_approval': [{'product_name': 'P1', 'rev': 'A', 'status': '有效', 'doc_url': 'u',
                          'created_at': '2026-09-01T00:00:00+08:00'}],
    'bom_position': [
        {'id': 'pp1core', 'product_name': 'P1', 'position_name': '磁芯', 'position_code': 'T1',
         'category': '磁芯', 'unit_qty': 2, 'loss_rate': 0.05, 'self_procured': True},
        {'id': 'pp1pcb', 'product_name': 'P1', 'position_name': 'PCB', 'position_code': 'PCB1',
         'category': 'PCB', 'unit_qty': 1, 'loss_rate': 0, 'self_procured': None},
        {'id': 'pp1wire', 'product_name': 'P1', 'position_name': '铜线', 'position_code': 'W1',
         'category': '线材', 'unit_qty': 3, 'loss_rate': 0, 'self_procured': False},
        {'id': 'pp1svc', 'product_name': 'P1', 'position_name': '组合加工', 'position_code': 'SVC',
         'category': '组合加工', 'unit_qty': 1, 'loss_rate': 0, 'self_procured': True},
        {'id': 'pp2pcb', 'product_name': 'P2', 'position_name': 'PCB', 'position_code': 'PCB1',
         'category': 'PCB', 'unit_qty': 1, 'loss_rate': 0, 'self_procured': True},
        {'id': 'pp2cap', 'product_name': 'P2', 'position_name': '电容', 'position_code': 'C1',
         'category': '电容', 'unit_qty': 4, 'loss_rate': 0, 'self_procured': True},
        {'id': 'pp2m1', 'product_name': 'P2', 'position_name': '原边电容', 'position_code': 'C2',
         'category': '电容', 'unit_qty': 1, 'loss_rate': 0, 'self_procured': True},
    ],
    'bom_position_subitem': [
        {'position_id': 'pp1core', 'subitem_code': 'ZB-000010', 'subitem_name': '磁芯A', 'is_active': True, 'approval_status': '已承认'},
        {'position_id': 'pp1core', 'subitem_code': 'ZB-000011', 'subitem_name': '磁芯B', 'is_active': True, 'approval_status': '已承认'},
        {'position_id': 'pp1pcb', 'subitem_code': 'ZB-000020', 'subitem_name': 'PCB板', 'is_active': True, 'approval_status': '已承认'},
        {'position_id': 'pp1wire', 'subitem_code': 'ZB-000030', 'subitem_name': '铜线', 'is_active': True, 'approval_status': '已承认'},
        {'position_id': 'pp1svc', 'subitem_code': 'ZB-000069', 'subitem_name': 'P1组合加工', 'is_active': True, 'approval_status': '已承认'},
        {'position_id': 'pp2pcb', 'subitem_code': 'ZB-000020', 'subitem_name': 'PCB板', 'is_active': True, 'approval_status': '已承认'},
        {'position_id': 'pp2cap', 'subitem_code': 'ZB-000040', 'subitem_name': '电容', 'is_active': True, 'approval_status': '待承认'},
        {'position_id': 'pp2m1', 'subitem_code': 'ZB-000050', 'subitem_name': '原边电容', 'is_active': True, 'approval_status': '已承认'},
    ],
}


class FakeQuery:
    """够用的 Supabase 链式查询替身:select/eq/in_/order/limit 都记下来,execute 时过滤。"""

    def __init__(self, store, name):
        self.store, self.name = store, name
        self.filters, self.op, self.payload, self._order = [], 'select', None, None

    def select(self, *a, **k):
        return self

    def eq(self, col, val):
        self.filters.append(lambda r, c=col, v=val: r.get(c) == v)
        return self

    def in_(self, col, vals):
        vals = list(vals)
        self.filters.append(lambda r, c=col, v=vals: r.get(c) in v)
        return self

    def order(self, col, desc=False):
        self._order = (col, desc)
        return self

    def limit(self, n):
        return self

    def insert(self, row):
        self.op, self.payload = 'insert', row
        return self

    def update(self, row):
        self.op, self.payload = 'update', row
        return self

    def delete(self):
        self.op = 'delete'
        return self

    def execute(self):
        if self.name in self.store.get('_missing', set()):
            raise Exception("{'code': 'PGRST205', 'message': \"Could not find the table "
                            f"'public.{self.name}' in the schema cache\"}}")
        rows = self.store.setdefault(self.name, [])
        hit = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == 'insert':
            new = [dict(x) for x in (self.payload if isinstance(self.payload, list) else [self.payload])]
            for i, r in enumerate(new):
                r.setdefault('id', f'00000000-0000-4000-8000-{len(rows) + i + 1:012d}')
            rows.extend(new)
            return SimpleNamespace(data=new)
        if self.op == 'update':
            for r in hit:
                r.update(self.payload)
            return SimpleNamespace(data=[dict(r) for r in hit])
        if self.op == 'delete':
            self.store[self.name] = [r for r in rows if r not in hit]
            return SimpleNamespace(data=hit)
        if self._order:
            col, desc = self._order
            hit = sorted(hit, key=lambda r: str(r.get(col) or ''), reverse=desc)
        return SimpleNamespace(data=[dict(r) for r in hit])


class FakeSupabase:
    def __init__(self, store):
        self.store = store

    def table(self, name):
        return FakeQuery(self.store, name)


def feishu_tables():
    return {
        dp._SUBITEM_T: SUBITEMS, SUPPLIER_T: SUPPLIERS, dp._PURCHASE: PURCHASES,
        dp._WAREHOUSE: WAREHOUSE, EXEC_T: EXEC, dp._ORDER: ORDERS, dp._DELIV: DELIV,
        dp._INV_MASTER: INV_MASTER, dp._INV_DETAIL: INV_DETAIL,
    }


@contextmanager
def mocked(sb_store=None, tables=None, subcontract=None, erp_pos=None, erp_batches=None):
    """把 delivery_plan_api 依赖的飞书 / Supabase / 委外对账全部换成上面的数据。"""
    import copy
    tables = copy.deepcopy(tables if tables is not None else feishu_tables())
    store = copy.deepcopy(SB_TABLES)
    if sb_store:
        store.update(sb_store)
    client = FakeSupabase(store)
    with ExitStack() as st:
        st.enter_context(patch.object(dp, '_token', return_value='fixture-token'))
        st.enter_context(patch.object(dp, '_list_records', side_effect=lambda tid, tok: copy.deepcopy(tables.get(tid, []))))
        st.enter_context(patch.object(dp, '_erp_pos', return_value=copy.deepcopy(ERP_POS if erp_pos is None else erp_pos)))
        st.enter_context(patch.object(dp, '_erp_batches', return_value=copy.deepcopy(ERP_BATCHES if erp_batches is None else erp_batches)))
        st.enter_context(patch.object(dp, 'time', SimpleNamespace(time=lambda: NOW.timestamp())))
        st.enter_context(patch('subcontract_api._compute', return_value=copy.deepcopy(SUBCONTRACT if subcontract is None else subcontract)))
        st.enter_context(patch('infrastructure.supabase_client.SupabaseManager', return_value=SimpleNamespace(client=client)))
        yield SimpleNamespace(store=store, client=client, tables=tables)
