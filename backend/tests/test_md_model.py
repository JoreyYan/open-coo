"""md_model / md_sync: one set of rules between the Feishu mirror and md_* tables, lossless while Feishu is authoritative."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import md_model as mm  # noqa: E402
import md_sync  # noqa: E402

SUP_TID, PROD_TID, CUST_TID = mm.TABLE_ID['供应商建档'], mm.TABLE_ID['产品型号'], mm.TABLE_ID['客户列表']


def link(tid, ids, texts):
    return [{'text': ','.join(texts) if ids else None, 'type': 'text', 'table_id': tid,
             'text_arr': texts, 'record_ids': ids or None}]


def supplier_row(rid='s1', **over):
    fields = {'供应商厂家': '徐州恒通电子有限公司 ', '供应商厂家名称': None, '供应商代码': '00050002', '供应商类别': '磁芯',
              '类别代码': [{'text': '0003', 'type': 'text'}], '主营业务范围': None, '付款方式': '月结60天',
              '联系人': '', '电话': '13800000004', '邮箱': None, '关联': ['原边电容', '副边电容'],
              '子件建档': link(mm.TABLE_ID['子件建档'], ['z1'], ['PCB'])}   # 反向关联:不迁,但要原样带出来
    fields.update(over)
    text = {k: (v.strip() if isinstance(v, str) else v) for k, v in fields.items()}
    text['类别代码'] = '0003' if fields.get('类别代码') else None
    text['关联'] = ','.join(fields['关联']) if fields.get('关联') else None
    return {'record_id': rid, 'fields': fields, 'fields_text': text, 'links': {'子件建档': ['z1']},
            'created_time': '2025-11-06T22:26:28+08:00', 'last_modified_time': '2026-09-16T10:00:00+08:00',
            'created_by': '赵明远', 'last_modified_by': '陈立言'}


def test_rules_cover_every_migrated_field_and_column():
    for name in mm.ORDER:
        assert {e[0] for e in mm.RECON[name]} == mm.MAPPED_FIELDS[name], name
        row = mm.to_md(name, {'record_id': 'r', 'fields': {}, 'fields_text': {}, 'links': {}})
        assert set(row) - {'id'} - set(mm.META_COLS) == set(mm.data_cols(name)), name


def test_to_md_supplier():
    r = mm.to_md('供应商建档', supplier_row())
    assert r['name'] == '徐州恒通电子有限公司' and r['payment_method'] == '月结' and r['monthly_days'] == 60
    assert r['category_code'] == '0003' and r['supply_tags'] == ['原边电容', '副边电容'] and r['contact'] is None
    assert r['feishu_record_id'] == 's1' and r['source'] == 'feishu-import' and r['updated_by'] == '陈立言'


def test_unchanged_record_comes_back_exactly_as_the_mirror_had_it():
    base = supplier_row()
    md_row = {**mm.to_md('供应商建档', base), 'active': True}
    fields, rebuilt = mm.to_feishu('供应商建档', md_row, base, {})
    assert rebuilt == [] and fields == base['fields']          # 连尾空格、空串、反向关联都原样


def test_changed_fields_are_rebuilt_in_feishu_shape_and_the_rest_kept():
    base = supplier_row()
    md_row = {**mm.to_md('供应商建档', base), 'name': '徐州恒通电子', 'payment_method': '款到发货', 'monthly_days': None,
              'supply_tags': []}
    fields, rebuilt = mm.to_feishu('供应商建档', md_row, base, {})
    assert sorted(rebuilt) == sorted(['供应商厂家', '付款方式', '关联'])
    assert fields['供应商厂家'] == '徐州恒通电子' and fields['付款方式'] == '款到发货' and fields['关联'] is None
    assert fields['联系人'] == '' and fields['子件建档'] == base['fields']['子件建档']


def test_force_rebuild_formats():
    md_row = {'id': 'p1', 'part_no': 'ZZ-H2500011', 'auto_part_no': 'ZZ-H250001A', 'manual_part_no': None,
              'serial_no': 1, 'major_version': 'A', 'parasitic_part_no': None, 'parasitic_use_count': 0,
              'exclude_parasitic_serial': -2, 'name': '切换式谐振电源半成品', 'form': '电源半成品', 'winding': None,
              'status': '量产', 'remark': None, 'customer_ids': ['c1', 'c2'], 'customer_part_no': None,
              'customs_name': None, 'name_en': None, 'hs_code': '8504902000', 'material': None, 'net_kg': 2.58,
              'gross_kg': 2.65, 'approval_doc': None, 'usage': None, 'component_tags': [], 'register_date': '2025-04-07'}
    f, rebuilt = mm.to_feishu('产品型号', md_row, None, {'客户列表': {'c1': '乐马', 'c2': '乐马（苏州）'}}, force=True)
    assert len(rebuilt) == len(mm.RECON['产品型号'])
    assert f['产品料号'] == [{'text': 'ZZ-H2500011', 'type': 'text'}] and f['流水号'] == '0001'
    assert f['单件净重_KG'] == '2.58' and f['寄生料号使用次数'] == '0' and f['排除寄生流水号'] == '-2'
    assert f['创建时间'] == 1743955200000 and f['关联 1'] is None and f['手动料号'] is None
    assert f['客户'] == link(CUST_TID, ['c1', 'c2'], ['乐马', '乐马（苏州）'])


def test_links_follow_renames_and_empty_names():
    base = supplier_row()
    sub = {'record_id': 'z1', 'fields': {'物料编号': 'ZB-000001', '产品名称': 'PCB',
                                          '生产厂商list': link(SUP_TID, ['s1'], ['徐州恒通电子有限公司']),
                                          '关联产品': link(PROD_TID, ['p9'], ['']), '父记录 2': link(mm.TABLE_ID['子件建档'], [], [])},
           'fields_text': {'物料编号': 'ZB-000001', '产品名称': 'PCB'},
           'links': {'生产厂商list': ['s1'], '关联产品': ['p9'], '父记录 2': []}}
    md_row = mm.to_md('子件建档', sub)
    ctx = {'供应商建档': {'s1': '徐州恒通电子有限公司'}, '产品型号': {'p9': ''}, '子件建档': {}}
    fields, rebuilt = mm.to_feishu('子件建档', md_row, sub, ctx)
    assert rebuilt == [] and fields == sub['fields']                        # 名字为空的关联也原样
    ctx['供应商建档']['s1'] = '徐州恒通'                                          # 供应商改了名
    fields, rebuilt = mm.to_feishu('子件建档', md_row, sub, ctx)
    assert rebuilt == ['生产厂商list'] and fields['生产厂商list'] == link(SUP_TID, ['s1'], ['徐州恒通'])
    assert mm.build(('父记录 2', 'link1', 'parent_id', '子件建档'), {'parent_id': None}, ctx) == \
        [{'text': None, 'type': 'text', 'table_id': mm.TABLE_ID['子件建档'], 'text_arr': [], 'record_ids': None}]
    _ = base


# ---------------- md_sync ----------------

def test_sync_plan_writes_only_what_changed():
    a, b, c = supplier_row('s1'), supplier_row('s2', 供应商厂家='北磁'), supplier_row('s3')
    md_rows = [{**mm.to_md('供应商建档', a), 'active': True},
               {**mm.to_md('供应商建档', supplier_row('s2', 供应商厂家='旧名')), 'active': True, 'created_by': '原建档人'},
               {**mm.to_md('供应商建档', supplier_row('s4')), 'active': True},          # 镜像里已经没了
               {**mm.to_md('供应商建档', c), 'active': False}]                            # 之前停用、飞书又出现
    ups, gone, n, guard = md_sync.plan('供应商建档', [a, b, c, supplier_row('s5')], md_rows)
    assert {u['id'] for u in ups} == {'s2', 's3', 's5'} and gone == ['s4'] and guard is None
    assert n == {'mirror': 4, 'new': 1, 'changed': 1, 'reactivated': 1, 'unchanged': 1, 'deactivated': 1}
    s2 = next(u for u in ups if u['id'] == 's2')
    assert s2['name'] == '北磁' and s2['created_by'] == '原建档人' and s2['active'] is True


def test_sync_deactivation_guard_and_authority_switch(monkeypatch):
    md_rows = [{**mm.to_md('供应商建档', supplier_row(f's{i}')), 'active': True} for i in range(10)]
    ups, gone, n, guard = md_sync.plan('供应商建档', [supplier_row('s0')], md_rows)
    assert gone == [] and guard                                        # 一次少 9 条:不停用
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    assert md_sync.enabled() is False and 'skipped' in md_sync.sync(object())
    monkeypatch.setenv('MASTER_AUTHORITY', 'feishu')
    assert md_sync.enabled() is True
