"""Generic read-only ERP, Supabase and Feishu queries through the business catalog, without external I/O."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from jsonschema import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from business import BusinessTools, coo_agent
import worker

data_tools = coo_agent.data_tools


def tools(roles=()):
    return BusinessTools({'email': 'reader@example.invalid', 'name': '读取人员', 'roles': list(roles),
                          'surface': 'erp', 'allow_send': False})


def erp_response(payload, status=200, content_type='application/json'):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    return SimpleNamespace(status_code=status, headers={'Content-Type': content_type},
                           raw=SimpleNamespace(read=lambda n, decode_content=True: body[:n]))


def material_identity(**changes):
    """A merged business identity includes the source that supplied the manufacturer's part number."""
    return {'formal_material_code': '11010001', 'display_code': '11010001', 'internal_zb_code': 'ZB-000199',
            'name': 'PCB', 'maker_part_numbers': [{'value': 'NF36063AAS', 'source': 'subitem_profile.maker_part_no'}],
            'mapping_confidence': '确定', 'mapping_status': 'confirmed', 'query_match': 'exact',
            'confirmed_at': None, 'confirmed_by': None, 'disabled': False, 'kingdee_source_verified': False,
            'source_records': [{'source': 'subitem_profile', 'zb_code': 'ZB-000199'}], **changes}


class DataToolsTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        data_tools._cache.clear()
        patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP forbidden')).start()
        self.http = patch.object(data_tools.requests, 'get').start()

    def test_catalog_hides_side_effect_routes_and_filters_by_keyword(self):
        routes = [{'path': '/api/erp/deploy/param', 'path_args': [], 'doc': '工位 参数 query: ?deployment_id='},
                  {'path': '/api/erp/software/download', 'path_args': [], 'doc': '工位 软件下载'},
                  {'path': '/api/erp/inventory', 'path_args': [], 'doc': '库存'}]
        with patch.object(coo_agent.erp, 'get', return_value={'success': True, 'routes': routes}):
            hits = tools().execute('erp_catalog', {'keyword': '工位'})
            everything = tools().execute('erp_catalog', {})
        self.assertEqual([r['path'] for r in hits['routes']], ['/api/erp/deploy/param'])
        self.assertNotIn('/api/erp/software/download', everything['paths'])

    def test_erp_get_reads_json_and_strips_credentials_but_keeps_paging(self):
        self.http.return_value = erp_response({'ok': True, 'password_hash': 'x', 'api_key': 'y',
                                               'page_token': 'next', 'items': [{'name': 'Lx', 'unit_price': 3}]})
        result = tools().execute('erp_get', {'path': '/api/erp/deploy/params', 'params': {'deployment_id': 'A'}})
        self.assertNotIn('password_hash', result)
        self.assertNotIn('api_key', result)
        self.assertEqual(result['page_token'], 'next')
        self.assertEqual(result['items'][0]['unit_price'], '[需采购/财务/管理员权限]')
        self.assertEqual(self.http.call_args.kwargs['params'], {'deployment_id': 'A'})
        self.assertTrue(self.http.call_args.args[0].endswith('/api/erp/deploy/params'))
        self.assertEqual(tools(['procurement']).execute('erp_get', {'path': '/api/erp/deploy/params'})['items'][0]['unit_price'], 3)

    def test_material_aliases_and_identifiers_discover_the_registered_lookup(self):
        lookup = {'path': '/api/erp/materials/lookup', 'path_args': [], 'doc': 'Read merged material identities'}
        routes = [lookup, {'path': '/api/erp/material/list', 'path_args': [], 'doc': '旧物料列表'}]
        with patch.object(coo_agent.erp, 'get', return_value={'success': True, 'routes': routes}):
            for keyword in ['金蝶', '正式料号', '新料号', '厂牌', '厂家料号', 'NF36063AAS', '11010001', 'ZB-000199']:
                with self.subTest(keyword=keyword):
                    result = tools().execute('erp_catalog', {'keyword': keyword})
                    self.assertEqual(result['routes'][0], lookup)
                    self.assertIn('params.q', result['hint'])
        data_tools._cache.clear()
        with patch.object(coo_agent.erp, 'get', return_value={'success': True, 'routes': []}):
            result = tools().execute('erp_catalog', {'keyword': '正式料号'})
        self.assertEqual(result['count'], 0)
        self.assertEqual(result['routes'], [])
        self.assertIn('未提供', result['hint'])

    def test_material_lookup_reads_the_merged_identity_without_relabeling_its_evidence(self):
        payload = {'success': True, 'complete': True, 'total': 1, 'offset': 0, 'next_offset': None,
                   'ambiguous': False, 'items': [material_identity()],
                   'sources_checked': ['md_material', 'md_material_zb', 'md_subitem', 'subitem_profile']}
        self.http.return_value = erp_response(payload)
        result = tools().execute('erp_get', {'path': data_tools.MATERIAL_LOOKUP_PATH, 'params': {'q': 'NF36063AAS'}})
        self.assertEqual(result, payload)
        self.assertEqual(result['items'][0]['display_code'], '11010001')
        self.assertIsNone(result['items'][0]['confirmed_at'])
        self.assertFalse(result['items'][0]['kingdee_source_verified'])
        self.assertEqual(self.http.call_args.kwargs['params'], {'q': 'NF36063AAS'})
        headers = self.http.call_args.kwargs['headers']
        self.assertEqual(headers['X-Actor-Email'], 'reader@example.invalid')
        self.assertNotIn('X-SOAI-ERP-Principal', headers)

    def test_lookup_preserves_prefix_candidates_disabled_and_unmapped_records(self):
        items = [material_identity(display_code=None, query_match='candidate', needs_verification=True),
                 material_identity(formal_material_code='11010002', display_code=None, mapping_status='candidate', mapping_confidence='较可能'),
                 material_identity(display_code=None, mapping_status='disabled', disabled=True),
                 material_identity(formal_material_code=None, display_code=None, mapping_status='unmapped')]
        payload = {'success': True, 'complete': True, 'ambiguous': True, 'total': 4, 'items': items}
        self.http.return_value = erp_response(payload)
        result = tools().execute('erp_get', {'path': data_tools.MATERIAL_LOOKUP_PATH, 'params': {'q': 'NF36063A'}})
        self.assertEqual(result, payload)
        self.assertTrue(all(row['display_code'] is None for row in result['items']))

    def test_lookup_failure_is_not_an_empty_mapping_or_a_feishu_fallback(self):
        self.http.return_value = erp_response({'success': False, 'complete': False, 'error': 'profile source unavailable'}, status=503)
        result = tools().execute('erp_get', {'path': data_tools.MATERIAL_LOOKUP_PATH, 'params': {'q': 'NF36063AAS'}})
        self.assertEqual(result['http_status'], 503)
        self.assertFalse(result['error']['complete'])
        self.assertNotIn('items', result)
        self.http.assert_called_once()

    def test_material_lookup_tool_truncation_resumes_at_the_last_item_actually_returned(self):
        items = [material_identity(name='x' * 500, formal_material_code=str(11010001 + i)) for i in range(50)]
        payload = {'success': True, 'complete': True, 'offset': 10, 'limit': 50, 'total': 80,
                   'next_offset': 60, 'items': items}
        self.http.return_value = erp_response(payload)
        with patch.object(data_tools, 'MAX_CHARS', 5000):
            result = tools().execute('erp_get', {'path': data_tools.MATERIAL_LOOKUP_PATH, 'params': {'q': 'PCB', 'offset': 10}})
        self.assertTrue(result['truncated'])
        self.assertGreater(len(result['items']), 0)
        self.assertLess(len(result['items']), 50)
        self.assertEqual(result['next_offset'], 10 + len(result['items']))
        self.assertEqual(result['items'], items[:len(result['items'])])
        self.http.return_value = erp_response({**payload, 'items': [material_identity(name='x' * 10000)]})
        with patch.object(data_tools, 'MAX_CHARS', 1000):
            result = tools().execute('erp_get', {'path': data_tools.MATERIAL_LOOKUP_PATH, 'params': {'q': 'PCB'}})
        self.assertIn('超过工具上限', result['error'])
        self.assertNotIn('items', result)

    def test_raw_material_table_does_not_claim_complete_identity_when_profile_is_absent(self):
        response = Mock(status_code=200, headers={'Content-Range': '0-0/1'})
        response.json.return_value = [{'zb_code': 'ZB-000199', 'maker_part_no': None}]
        self.http.return_value = response
        result = tools().execute('supabase_query', {'table': 'md_subitem'})
        self.assertEqual(result['items'][0]['maker_part_no'], None)
        self.assertIn('单表', result['identity_scope'])
        self.assertIn(data_tools.MATERIAL_LOOKUP_PATH, result['hint'])

    def test_verified_david_worker_reads_only_lookup_without_enabling_writes_or_leaking_identity(self):
        request = {'operation': 'material_lookup_read', 'name': 'erp_get', 'operation_id': 'lookup-fixture',
                   'material_read_principal': 'david',
                   'arguments': {'path': data_tools.MATERIAL_LOOKUP_PATH, 'params': {'q': 'NF36063AAS'}}}
        self.http.return_value = erp_response({'success': True, 'complete': True, 'items': [material_identity()]})
        previous = coo_agent.identity.current()
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'on', 'SOAI_ERP_WRITE': 'off',
                                     'SOAI_ERP_SERVICE_EMAIL': 'david.zhang@example.invalid'}):
            result = worker.run(request)
        self.assertEqual(result['items'][0]['display_code'], '11010001')
        headers = self.http.call_args.kwargs['headers']
        self.assertEqual(headers['X-Actor-Surface'], 'system')
        self.assertEqual(headers['X-Actor-Email'], 'david.zhang@example.invalid')
        self.assertEqual(headers['X-SOAI-ERP-Principal'], 'david')
        self.assertNotIn('X-Actor-Roles', headers)
        self.assertIs(coo_agent.identity.current(), previous)
        tools().execute('erp_get', {'path': data_tools.MATERIAL_LOOKUP_PATH, 'params': {'q': '11010001'}})
        self.assertNotIn('X-SOAI-ERP-Principal', self.http.call_args.kwargs['headers'])

    def test_material_read_marker_cannot_be_supplied_by_model_or_used_for_another_operation(self):
        with self.assertRaises(ValidationError):
            tools().execute('erp_get', {'path': data_tools.MATERIAL_LOOKUP_PATH, 'material_read_principal': 'david'})
        invalid = [
            {'operation': 'execute', 'name': 'erp_get', 'material_read_principal': 'david'},
            {'operation': 'material_lookup_read', 'name': 'erp_get', 'material_read_principal': 'other',
             'arguments': {'path': data_tools.MATERIAL_LOOKUP_PATH}},
            {'operation': 'material_lookup_read', 'name': 'erp_get', 'material_read_principal': 'david',
             'arguments': {'path': '/api/erp/inventory/current'}},
            {'operation': 'material_lookup_read', 'name': 'erp_execute_write', 'material_read_principal': 'david',
             'arguments': {'path': data_tools.MATERIAL_LOOKUP_PATH}},
        ]
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'on'}):
            for request in invalid:
                with self.subTest(request=request), self.assertRaises(ValueError):
                    worker.run(request)
        self.http.assert_not_called()

    def test_erp_get_refuses_downloads_placeholders_and_finance_for_others(self):
        for path in ['/api/erp/software/download', '/api/erp/thing/<id>', '/api/erp/../secret', '/health']:
            self.assertIn('error', tools().execute('erp_get', {'path': path}))
        denied = tools().execute('erp_get', {'path': '/api/erp/recon/statement'})
        self.assertIn('财务', denied['error'])
        self.http.assert_not_called()
        self.http.return_value = erp_response({'ok': True})
        self.assertEqual(tools(['finance']).execute('erp_get', {'path': '/api/erp/recon/statement'}), {'ok': True})

    def test_erp_get_rejects_non_json_responses(self):
        self.http.return_value = erp_response({}, content_type='application/pdf')
        self.assertIn('JSON', tools().execute('erp_get', {'path': '/api/erp/po/1'})['error'])

    def test_erp_get_keeps_its_streaming_size_limit_before_json_parsing(self):
        self.http.return_value = erp_response({'items': ['x' * (5 * 1024 * 1024 + 100)]})
        result = tools().execute('erp_get', {'path': data_tools.MATERIAL_LOOKUP_PATH, 'params': {'q': 'PCB'}})
        self.assertIn('超过 5MB', result['error'])
        self.assertNotIn('items', result)

    def test_supabase_query_builds_filters_and_reports_total(self):
        response = Mock(status_code=200, headers={'Content-Range': '0-1/37'})
        response.json.return_value = [{'id': 1, 'ww_no': 'WW-26AC'}, {'id': 2, 'ww_no': 'WW-26AF'}]
        self.http.return_value = response
        result = tools().execute('supabase_query', {
            'table': 'ww_order', 'select': 'id, ww_no', 'order': 'created_at.desc', 'limit': 2,
            'filters': [{'column': 'status', 'op': 'eq', 'value': '有效'},
                        {'column': 'po_no', 'op': 'in', 'value': ['PO-1', 'PO 2']},
                        {'column': 'note', 'op': 'is', 'value': 'null'},
                        {'column': 'item_name', 'op': 'ilike', 'value': '*磁芯*'}]})
        self.assertEqual(result['total'], 37)
        self.assertEqual(len(result['items']), 2)
        params = self.http.call_args.kwargs['params']
        self.assertIn(('select', 'id,ww_no'), params)
        self.assertIn(('status', 'eq.有效'), params)
        self.assertIn(('po_no', 'in.(PO-1,"PO 2")'), params)
        self.assertIn(('note', 'is.null'), params)
        self.assertIn(('item_name', 'ilike.*磁芯*'), params)
        self.assertIn(('order', 'created_at.desc'), params)
        self.assertEqual(self.http.call_args.kwargs['headers']['Prefer'], 'count=exact')

    def test_supabase_query_rejects_bad_names_and_finance_tables(self):
        for args in [{'table': 'ww_order;drop'}, {'table': 'ww_order', 'select': 'id),(x'},
                     {'table': 'ww_order', 'filters': [{'column': 'a=b', 'op': 'eq', 'value': 1}]},
                     {'table': 'ww_order', 'order': 'id;drop'}]:
            self.assertIn('error', tools().execute('supabase_query', args))
        self.assertIn('财务', tools().execute('supabase_query', {'table': 'customer_invoice'})['error'])
        self.http.assert_not_called()

    def test_supabase_tables_lists_columns_without_secret_ones(self):
        response = Mock()
        response.json.return_value = {'definitions': {
            'supplier_accounts': {'properties': {'username': {'type': 'string'}, 'password_hash': {'type': 'string'}}},
            'ww_order': {'properties': {'ww_no': {'type': 'string'}}}}}
        self.http.return_value = response
        result = tools().execute('supabase_tables', {'keyword': 'supplier'})
        self.assertEqual(result['tables'], {'supplier_accounts': {'username': 'string'}})

    def feishu(self, responses):
        def fake(url, params=None, headers=None, timeout=None):
            for key, value in responses.items():
                if url.endswith(key):
                    return Mock(status_code=200, json=Mock(return_value={'code': 0, 'data': value}))
            raise AssertionError('unexpected Feishu call ' + url)
        self.http.side_effect = fake
        patch.object(coo_agent.feishu if hasattr(coo_agent, 'feishu') else data_tools.feishu, 'token', return_value='t').start()

    def test_feishu_records_flattens_cells_and_gates_finance_tables(self):
        self.feishu({
            '/tables': {'items': [{'table_id': 'tblOrders001', 'name': '订单'}, {'table_id': 'tblInvoice01', 'name': '发票明细'}]},
            '/tblOrders001/records': {'total': 1, 'has_more': True, 'page_token': 'p2', 'items': [{'record_id': 'rec1', 'fields': {
                '订单号码': [{'type': 'text', 'text': '0100'}, {'type': 'text', 'text': '188966'}],
                '产品': {'link_record_ids': ['recP']},
                '负责人': [{'id': 'ou_1', 'name': '钱立新', 'email': 'x'}],
                '单价': 12.5, '数量': 400}}]},
        })
        result = tools().execute('feishu_records', {'table_id': 'tblOrders001', 'filter': 'CurrentValue.[订单号码]="0100188966"'})
        fields = result['items'][0]['fields']
        self.assertEqual(fields['订单号码'], '0100188966')
        self.assertEqual(fields['产品'], {'record_ids': ['recP']})
        self.assertEqual(fields['负责人'], ['钱立新'])
        self.assertEqual(fields['单价'], '[需采购/财务/管理员权限]')
        self.assertEqual(fields['数量'], 400)
        self.assertTrue(result['has_more'])
        self.assertEqual(result['page_token'], 'p2')
        self.assertIn('财务', tools().execute('feishu_records', {'table_id': 'tblInvoice01'})['error'])
        self.assertIn('error', tools().execute('feishu_records', {'table_id': 'tblUnknown01'}))

    def test_feishu_docs_indexes_wiki_tree_and_drive_folders_then_matches_titles(self):
        responses = {
            '/wiki/v2/spaces': {'items': [{'space_id': 'sp1', 'name': '品质'}]},
            '/wiki/v2/spaces/sp1/nodes': None,
            '/drive/explorer/v2/root_folder/meta': {'token': 'fldRoot'},
            '/drive/v1/files': None,
        }

        def fake(url, params=None, headers=None, timeout=None):
            params = params or {}
            if url.endswith('/wiki/v2/spaces/sp1/nodes'):
                data = ({'items': [{'title': '磁芯 SOP', 'obj_type': 'docx', 'node_token': 'wikA', 'has_child': True}]}
                        if not params.get('parent_node_token') else
                        {'items': [{'title': '北磁 磁芯检验规范', 'obj_type': 'sheet', 'node_token': 'wikB', 'has_child': False}]})
            elif url.endswith('/drive/v1/files'):
                data = ({'files': [{'name': '计划', 'type': 'folder', 'token': 'fldPlan'},
                                   {'name': '会议纪要 1022', 'type': 'docx', 'url': 'https://x.feishu.cn/docx/d1'}]}
                        if params.get('folder_token') == 'fldRoot' else
                        {'files': [{'name': '22kW 交付计划表', 'type': 'sheet', 'url': 'https://x.feishu.cn/sheets/s1'}]})
            else:
                data = next(v for k, v in responses.items() if url.endswith(k))
            return Mock(status_code=200, json=Mock(return_value={'code': 0, 'data': data}))
        self.http.side_effect = fake
        patch.object(data_tools.feishu, 'token', return_value='t').start()
        hits = tools().execute('feishu_docs', {'keyword': '磁芯 规范'})
        self.assertEqual([d['title'] for d in hits['docs']], ['北磁 磁芯检验规范'])
        self.assertTrue(hits['docs'][0]['url'].endswith('/wiki/wikB'))
        self.assertEqual(hits['docs'][0]['where'], '知识库:品质')
        nested = tools().execute('feishu_docs', {'keyword': '交付计划'})
        self.assertEqual(nested['docs'][0]['where'], '机器人云空间/计划')
        overview = tools().execute('feishu_docs', {})
        self.assertEqual(overview['count'], 4)
        self.assertFalse(overview['partial'])

    def test_oversized_results_say_what_was_cut(self):
        rows = [{'i': i, 'text': 'x' * 500} for i in range(400)]
        fitted = data_tools._fit({'items': rows, 'total': 400})
        self.assertTrue(fitted['truncated'])
        self.assertEqual(fitted['truncation']['total_items'], 400)
        self.assertLess(fitted['truncation']['shown_items'], 400)
        self.assertLessEqual(data_tools._size(fitted), data_tools.MAX_CHARS + 500)

    def test_every_data_tool_is_registered_with_policy_and_catalog(self):
        names = {t['name'] for t in tools().catalog()}
        for name in data_tools.NAMES:
            self.assertIn(name, names)
            self.assertEqual(coo_agent.policy.tier_of(name), 'fact')


if __name__ == '__main__':
    unittest.main()
