"""PR-C:产品料号预览;产品 / 子件资料 / 供应商补字段经 /api/erp/master/* 写;供应商写完对账档案 supplier_profile 跟上。
用 test_md_write 的假飞书 + 假库(会发自动编号、按飞书公式算料号)。"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import md_write as mw  # noqa: E402
from test_md_write import api, env, md_row  # noqa: E402,F401


# ---------------- 产品料号预览 ----------------

def test_preview_new_product_estimates_next_serial(env):
    p = mw.preview_product({'name': '新变压器', 'form': '变压器', 'winding': '利兹线磁件', 'register_date': '2026-10-27'})
    assert p['serial_no'] == 2 and p['serial_estimated'] is True          # 假库里已有流水号 1
    assert (p['auto_part_no'], p['part_no'], p['major_version']) == ('ZL-T260002A', 'ZL-T260002A', 'A')
    assert p['duplicate'] is None and p['errors'] == {}


def test_preview_parasitic_manual_and_bad_input(env):
    p = mw.preview_product({'form': '电感', 'winding': 'PCB磁件', 'parasitic_part_no': 'ZZ-T250015A-X',
                            'parasitic_use_count': '1', 'net_kg': 'abc'})
    assert (p['major_version'], p['auto_part_no']) == ('C', 'ZZ-T250015C')     # 前 10 位 + CHAR(64+1+2)
    assert set(p['errors']) == {'net_kg'}
    pr1 = md_row(env, '产品型号', 'pr1')['part_no']
    p = mw.preview_product({'manual_part_no': pr1.lower()})
    assert p['part_no'] == pr1.lower() and p['duplicate']['id'] == 'pr1'        # 不分大小写查重名
    assert p['duplicate']['blocks'] is True


def test_preview_old_duplicate_only_blocks_when_part_no_changes(env):
    md_row(env, '产品型号', 'pr1')['manual_part_no'] = md_row(env, '产品型号', 'pr1')['part_no'] = 'X-1'
    env.sb.db['md_product'].append({**md_row(env, '产品型号', 'pr1'), 'id': 'pr9', 'name': '东拓版'})
    p = mw.preview_product({'name': '改个名'}, rid='pr1')
    assert p['duplicate']['id'] == 'pr9' and p['duplicate']['blocks'] is False
    p = mw.preview_product({'manual_part_no': 'X-2'}, rid='pr1')
    assert p['duplicate'] is None
    p = mw.preview_product({'manual_part_no': 'X-1 '}, rid='pr9')
    assert p['duplicate']['id'] == 'pr1' and p['duplicate']['blocks'] is False   # 首尾空格不算改
    p = mw.preview_product({'manual_part_no': 'x-1'}, rid='pr9')
    assert p['duplicate']['blocks'] is True                                     # 改了大小写算改,保存时会查重名


def test_preview_existing_product_uses_its_serial_and_ignores_itself(env):
    cur = md_row(env, '产品型号', 'pr1')
    p = mw.preview_product({'winding': '扁铜线磁件'}, rid='pr1')
    assert p['serial_estimated'] is False and p['serial_no'] == cur['serial_no']
    assert p['part_no'] == 'ZF-H250001A' and p['duplicate'] is None


def test_preview_route_is_not_taken_for_an_update(api):
    r = api.c.post('/api/erp/master/product/preview', json={'values': {'form': '磁芯', 'winding': '圆铜线磁件',
                                                                       'register_date': '2026-01-05'}})
    assert r.status_code == 200 and r.json['part_no'] == 'ZY-ZC260002A'
    assert api.env.fs.calls == []                                            # 只算不写
    api.who['email'] = 'nobody@x.com'                                        # 没有维护权限也能预览
    assert api.c.post('/api/erp/master/product/preview', json={'values': {}}).status_code == 200


# ---------------- 产品新建 / 修改:数字、日期、关联、多选 ----------------

def test_product_create_and_update_through_api(api):
    c, fs = api.c, api.env.fs
    r = c.post('/api/erp/master/product', json={'values': {
        'name': '新电感', 'form': '电感', 'winding': '扁铜线磁件', 'register_date': '2026-10-27',
        'customer_ids': ['c2'], 'net_kg': '0.065', 'component_tags': ['磁芯', '绕组PCB']}})
    assert r.status_code == 200, r.json
    row = r.json['row']
    assert (row['serial_no'], row['part_no']) == (49, 'ZF-L260049A')       # 流水号由飞书发(假飞书接着 48 发)
    sent = fs.calls[-1][3]
    assert sent['创建时间'] == 1793030400000 and sent['单件净重_KG'] == 0.065   # 日期传北京时间 0 点的毫秒;数字传数字
    assert sent['客户'] == ['c2'] and sent['关联 1'] == ['磁芯', '绕组PCB']
    rid = row['id']
    r = c.post(f'/api/erp/master/product/{rid}', json={'values': {'net_kg': 1, 'customer_ids': [], 'status': '量产'},
                                                         'base_updated_at': row['updated_at']})
    assert r.status_code == 200, r.json
    assert fs.calls[-1] == ('PUT', '产品型号', rid, {'单件净重_KG': 1, '客户': None, '状态': '量产'})
    assert md_row(api.env, '产品型号', rid)['customer_ids'] == []
    bad = c.post(f'/api/erp/master/product/{rid}', json={'values': {'part_no': 'X'}})
    assert bad.status_code == 400 and '系统生成' in bad.json['error']


# ---------------- 子件资料:只改不建 ----------------

def test_subitem_edit_links_and_numbers(api):
    c, fs = api.c, api.env.fs
    assert c.post('/api/erp/master/subitem', json={'values': {'name': '新料'}}).status_code == 403
    r = c.post('/api/erp/master/subitem/z2', json={'values': {
        'maker_ids': ['p1', 'p2'], 'product_ids': ['pr1'], 'lead_weeks': '3', 'self_procured': '全自采',
        'category': 'PCB', 'parent_id': 'z1'}})
    assert r.status_code == 200, r.json
    assert fs.calls[-1][3] == {'类型': 'PCB', '是否自采': '全自采', '生产厂商list': ['p1', 'p2'], '关联产品': ['pr1'],
                               '父记录 2': ['z1'], '备料周期（周）': 3}
    z = md_row(api.env, '子件建档', 'z2')
    assert (z['maker_ids'], z['lead_weeks'], z['parent_id']) == (['p1', 'p2'], 3, 'z1')
    assert c.post('/api/erp/master/subitem/z2', json={'values': {'parent_id': 'z2'}}).status_code == 400
    r = c.post('/api/erp/master/subitem/z1', json={'values': {'name': 'PCB 板'}})
    assert r.status_code == 400 and '改名' in r.json['error']                 # 改名只走申请页的改名流程
    c.post('/api/erp/master/supplier/p2/disable', json={})
    r = c.post('/api/erp/master/subitem/z1', json={'values': {'maker_ids': ['p1', 'p2']}})
    assert r.status_code == 400 and '停用' in r.json['error']                 # 不能新挂已停用的厂商
    r = c.post('/api/erp/master/subitem/z2', json={'values': {'lead_weeks': 4}})
    assert r.status_code == 200                                               # 原来挂着的停用厂商不拦


# ---------------- 供应商:补字段;对账档案跟上 ----------------

def test_supplier_extra_fields_and_profile_follow(api):
    c, env = api.c, api.env
    env.sb.db['supplier_profile'] = [{'feishu_record_id': 'p1', 'name': '徐州恒通电子有限公司', 'payment_method': '月结',
                                      'monthly_days': 60, 'iban': 'keep'}]
    r = c.post('/api/erp/master/supplier/p1', json={'values': {
        'full_name': '徐州恒通电子有限公司', 'business_scope': '磁芯加工', 'supply_tags': ['磁芯', '磁芯'],
        'payment_method': '月结', 'monthly_days': 30, 'remark': '只在 ERP'}})
    assert r.status_code == 200, r.json
    sent = env.fs.calls[-1][3]
    assert sent == {'供应商厂家名称': '徐州恒通电子有限公司', '主营业务范围': '磁芯加工', '付款方式': '月结30天',
                    '关联': ['磁芯', '磁芯']}                                  # 备注只在 ERP,不写飞书
    prof = env.sb.db['supplier_profile'][0]
    assert (prof['monthly_days'], prof['payment_method'], prof['iban']) == (30, '月结', 'keep')


def test_supplier_create_seeds_profile_and_default_contact_once(api):
    c, env = api.c, api.env
    r = c.post('/api/erp/master/supplier', json={'values': {'name': '新磁材', 'category': '磁芯', 'contact': '王五',
                                                            'phone': '138', 'payment_method': '款到发货'}})
    assert r.status_code == 200, r.json
    rid = r.json['id']
    assert r.json['row']['category_code'] == '0003'
    prof = next(p for p in env.sb.db['supplier_profile'] if p['feishu_record_id'] == rid)
    assert (prof['name'], prof['contact'], prof['payment_method']) == ('新磁材', '王五', '款到发货')
    assert [x['name'] for x in env.sb.db['supplier_contact']] == ['王五']
    c.post(f'/api/erp/master/supplier/{rid}', json={'values': {'phone': '139'}})
    assert len(env.sb.db['supplier_contact']) == 1                            # 修改不再播种


def test_profile_failure_does_not_fail_the_save(api):
    api.env.sb.fail[('supplier_profile', 'upsert')] = 'boom'
    r = api.c.post('/api/erp/master/supplier/p2', json={'values': {'email': 'a@b.c'}})
    assert r.status_code == 200 and md_row(api.env, '供应商建档', 'p2')['email'] == 'a@b.c'
