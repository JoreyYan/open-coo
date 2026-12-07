"""Product scopes never merge different work or turn missing evidence into system ownership."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from coo_projects import classify, decorate, registration, catalog_from_records
from coo_tasks import parse_task
from harness_task_identity import same_work

CATALOG = [{'code': 'ZZ-H2500011', 'name': '22kW电源半成品'},
           {'code': 'ZL-T250015A', 'name': '67kW电感'}]


class ProjectTests(unittest.TestCase):
    def test_issue_product_column_can_contain_the_exact_product_number(self):
        catalog = [*CATALOG, {'code': 'ZZ-H2500031', 'name': 'CMCDMC'}]
        row = {'ref': 'QI-20260818-006'}
        for material in ('ZZ-H2500031', ' zz-h2500031 '):
            result = classify(row, catalog, {'QI-20260818-006': {'material': material, 'material_code': ''}})
            self.assertEqual(result['product_codes'], ['ZZ-H2500031'])
        for material in ('ZZ-H25000310', 'CMCDMC相关产品'):
            result = classify(row, catalog, {'QI-20260818-006': {'material': material, 'material_code': ''}})
            self.assertEqual(result['scope_kind'], 'unassigned')

    def test_product_number_is_unique_even_with_historical_name_aliases(self):
        rows = [{'fields': {'产品料号': 'ZZ-H2500011', '产品名称': name}} for name in ('22kW旧名称', '22kW新名称')]
        catalog = catalog_from_records(rows)
        self.assertEqual(len(catalog), 1)
        self.assertEqual(catalog[0]['names'], ['22kW新名称', '22kW旧名称'])
        result = classify({'ref': 'QI-20261015-001'}, catalog,
                          {'QI-20261015-001': {'material': '22kW旧名称'}})
        self.assertEqual(result['product_codes'], ['ZZ-H2500011'])
    def test_same_subject_for_different_registered_products_is_different_work(self):
        row = {'title': '确认交期', 'owner': '甲', 'ref': '会议A', 'detail': '归属产品料号：ZZ-H2500011'}
        self.assertFalse(same_work(row, {**row, 'detail': '归属产品料号：ZL-T250015A'}))
        self.assertTrue(same_work(row, {**row}))
    def test_exact_codes_do_not_match_longer_codes_or_approximate_product_names(self):
        for text in ('ZZ-H25000110', '22kW', '采购苏州发票'):
            self.assertEqual(classify({'title': text}, CATALOG, {})['scope_kind'], 'unassigned')
        self.assertEqual(classify({'title': '影响 ZZ-H2500011 缺口 12'}, CATALOG, {})['product_codes'], ['ZZ-H2500011'])

    def test_quality_issue_uses_its_actual_product_not_assignee_or_customer(self):
        result = classify({'ref': 'QI-20261015-001', 'owner': '研发同事'}, CATALOG,
                          {'QI-20261015-001': {'material_code': 'ZZ-H2500011'}})
        self.assertEqual(result['product_codes'], ['ZZ-H2500011'])

    def test_component_issue_keeps_all_authoritative_parent_products(self):
        result = classify({'ref': 'QI-20261015-001'}, CATALOG, {'QI-20261015-001': {
            'material_code': 'ZB-000010', 'product_codes': ['ZZ-H2500011', 'ZL-T250015A']}})
        self.assertEqual(result['product_codes'], ['ZL-T250015A', 'ZZ-H2500011'])

    def test_company_wide_patrol_is_system_not_an_unknown_product(self):
        for ref in ('patrol:2026-10-18', 'issues', 'iqc'):
            self.assertEqual(classify({'ref': ref}, CATALOG, {})['scope_kind'], 'system')

    def test_registered_system_takes_precedence_over_background_product_mention(self):
        detail = registration({'scope_kind': 'system', 'detail': '规则覆盖 ZZ-H2500011'}, CATALOG)
        self.assertEqual(classify({'detail': detail}, CATALOG, {})['scope_kind'], 'system')

    def test_registration_validates_catalog_and_preserves_business_reference(self):
        body = dict(title='催交期', owner_id='real', category='purchase', ref='00000299-PO',
                    request_key='eec01362-b038-4e9e-911a-dd84f0081300',
                    scope_kind='product', product_code='ZZ-H2500011', detail='需要供应商回交期')
        _, fields = parse_task(body, [{'id': 'real', 'name': '同事'}], CATALOG)
        self.assertEqual(fields['ref'], '00000299-PO')
        self.assertEqual(classify(fields, CATALOG, {})['product_codes'], ['ZZ-H2500011'])
        self.assertIn('需要供应商回交期', fields['detail'])
        for change in ({'product_code': 'FAKE'}, {'scope_kind': 'system'}, {'scope_kind': 'fake'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_task({**body, **change}, [{'id': 'real', 'name': '同事'}], CATALOG)

    def test_same_matter_shares_product_scope_without_losing_responsibilities(self):
        board = {'items': [{'matter_key': 'ref:QI-1', 'title': 'ZZ-H2500011', 'owner': '甲'},
                           {'matter_key': 'ref:QI-1', 'title': '验证', 'owner': '乙'}]}
        decorate(board, CATALOG)
        self.assertEqual(len(board['items']), 2)
        self.assertEqual({tuple(i['product_codes']) for i in board['items']}, {('ZZ-H2500011',)})

    def test_multiple_products_remain_one_matter_and_conflicts_remain_visible(self):
        board = {'items': [{'matter_key': 'work', 'title': 'ZZ-H2500011 / ZL-T250015A'}]}
        decorate(board, CATALOG)
        self.assertEqual(len(board['items']), 1)
        self.assertEqual(len(board['items'][0]['product_codes']), 2)
        board['items'].append({'matter_key': 'work', 'detail': '事项归属：系统'})
        decorate(board, CATALOG)
        self.assertTrue(all(i['scope_kind'] == 'unassigned' for i in board['items']))

    def test_no_catalog_preserves_explicit_system_work_and_never_erases_tasks(self):
        board = {'items': [{'matter_key': 'system', 'detail': '事项归属：系统'},
                           {'matter_key': 'product', 'detail': '归属产品料号：ZZ-H2500011'}]}
        decorate(board, [])
        self.assertEqual([i['scope_kind'] for i in board['items']], ['system', 'unassigned'])

    def test_po_ro_orders_and_progress_evidence_resolve_authoritative_parent_products(self):
        row_po = {'matter_key': 'po-1', 'ref': '00000441-PO', 'title': '补交期：横店北磁 剩 264'}
        orders = {'orders': {'00000441-PO': ['ZZ-H2500011']}, 'subitems': {'ZB-000123': ['ZL-T250015A']}}
        self.assertEqual(classify(row_po, CATALOG, {}, orders)['product_codes'], ['ZZ-H2500011'])
        row_ev = {'matter_key': 't-1', 'ref': 'T-20261124-099', 'title': '跟进磁芯来料异常',
                  'progress_evidence': [{'text': '邮件确认涉及子件 ZB-000123，次日退回'}]}
        self.assertEqual(classify(row_ev, CATALOG, {}, orders)['product_codes'], ['ZL-T250015A'])
        row_hist = {'matter_key': 't-2', 'ref': 'T-20261124-100', 'title': '跟进客户交期',
                    'history': [{'kind': 'progress', 'text': '群内确认对应产品 ZZ-H2500011 出货批次'}]}
        self.assertEqual(classify(row_hist, CATALOG, {}, orders)['product_codes'], ['ZZ-H2500011'])

    def test_rd_projects_multi_product_customer_code_and_scheme_a_new_product(self):
        rows = [{'fields': {'产品料号': 'ZF-L260026A', '产品名称': '60kW PFC正向耦合电感', '客户料号': 'M12-000999'}}]
        projects = [
            {'part_no': 'ZY-L260027A', 'product_name': '54KW三相共模电感', 'stage': '量产'},
            {'part_no': 'ZZ-H260030A', 'product_name': 'CMC-DMC加大AE版', 'stage': '立项研发', 'customer_part_no': 'LEMA-AE'},
        ]
        catalog = catalog_from_records(rows, projects)
        self.assertEqual([p['code'] for p in catalog], ['ZF-L260026A', 'ZY-L260027A', 'ZZ-H260030A'])

        # Multi-product + customer_code registration (like 63760HF-2000-90)
        detail = registration({
            'scope_kind': 'product',
            'product_code': 'ZY-L260027A, ZF-L260026A',
            'customer_code': '63760HF-2000-90',
            'detail': '发货乐马剩余30个PFC和20个三相共模',
        }, catalog)
        self.assertTrue(detail.startswith('归属产品料号：ZF-L260026A, ZY-L260027A｜客户料号：63760HF-2000-90\n'))
        classified = classify({'detail': detail}, catalog, {})
        self.assertEqual(classified['scope_kind'], 'product')
        self.assertEqual(classified['product_codes'], ['ZF-L260026A', 'ZY-L260027A'])
        self.assertEqual(classified['customer_code'], '63760HF-2000-90')

        # Customer part number mentioned in unassigned text resolves to ExampleCo Z-code
        by_cust = classify({'title': '来料 M12-000999 短少通知'}, catalog, {})
        self.assertEqual(by_cust['product_codes'], ['ZF-L260026A'])

        # Scheme A: genuine pre-part-number new sample gets its own NEW: card, and auto-upgrades once part_no exists
        new_detail = registration({'scope_kind': 'new_product', 'customer_code': '华远 CLC', 'detail': '样机试制'}, catalog)
        self.assertEqual(new_detail, '归属新品项目：华远 CLC\n样机试制')
        new_cls = classify({'detail': new_detail}, catalog, {})
        self.assertEqual(new_cls['scope_kind'], 'new_product')
        self.assertEqual(new_cls['product_codes'], ['NEW:华远 CLC'])
        later_catalog = [*catalog, {'code': 'ZL-T260099A', 'name': '华远 CLC', 'names': ['华远 CLC'], 'customer_codes': ['华远 CLC']}]
        upgraded = classify({'detail': new_detail}, later_catalog, {})
        self.assertEqual(upgraded['scope_kind'], 'product')
        self.assertEqual(upgraded['product_codes'], ['ZL-T260099A'])


if __name__ == '__main__':
    unittest.main()
