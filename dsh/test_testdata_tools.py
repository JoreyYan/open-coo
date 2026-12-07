"""Test detail queries through the operator-bound business catalog without external I/O."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from business import BusinessTools, coo_agent


class TestDataToolsTests(unittest.TestCase):
    def setUp(self):
        self.tools = BusinessTools({'email': 'reader@example.invalid', 'name': '读取人员',
                                    'roles': [], 'surface': 'erp', 'allow_send': False})
        self.addCleanup(patch.stopall)
        patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP forbidden')).start()
        self.read = patch.object(coo_agent.erp, 'get').start()

    def test_raw_records_keep_both_fqc_rounds_and_china_date_filters(self):
        rows = [{'id':1,'identifier': '2910', 'station': 'FQC', 'items': {'L': 100}},
                {'id':2,'identifier': '2910', 'station': 'FQC', 'items': {'L': 103}}]
        self.read.side_effect = [
            {'success':True,'mode':'raw','total':2,'offset':0,'items':rows[:1],'next_offset':1},
            {'success':True,'mode':'raw','total':2,'offset':1,'items':rows[1:],'next_offset':None},
        ]
        result=self.tools.execute('get_test_records',{'since':'2026-10-08','until':'2026-10-15','company':'苏州智子','station':'FQC'})
        self.assertEqual(result['total'],2)
        self.assertEqual([r['items']['L'] for r in result['items']],[100,103])
        self.assertTrue(result['complete'])
        self.assertIsNone(result['next_offset'])
        self.assertEqual(result['pages_read'],2)
        first=self.read.call_args_list[0].args[1];second=self.read.call_args_list[1].args[1]
        self.assertEqual(first['since'],'2026-10-08T00:00:00+08:00')
        self.assertEqual(first['until'],'2026-10-15T23:59:59.999999+08:00')
        self.assertEqual(first['match'],'exact')
        self.assertEqual({k:v for k,v in first.items() if k!='offset'},{k:v for k,v in second.items() if k!='offset'})

    def test_summary_calls_the_dashboard_endpoint_without_manual_counting(self):
        self.read.return_value={'success':True,'complete':True,'raw':{'total':321,'pass':129},
                                'units':{'qualified':83,'warning':1},'filters':{'since':'2026-10-08','until':'2026-10-16'}}
        result=self.tools.execute('get_test_summary',{'since':'2026-10-08','until':'2026-10-16','company':'北磁','product_code':'P'})
        self.assertEqual(result['units']['qualified'],83)
        path,params=self.read.call_args.args
        self.assertEqual(path,'/api/erp/production/batch-summary')
        self.assertEqual(params['product'],'P')
        self.assertEqual(params['to'],'2026-10-16T23:59:59.999999+08:00')

    def test_later_page_failure_or_nonadvancing_cursor_is_not_partial_success(self):
        first={'mode':'raw','total':2,'offset':0,'items':[{'id':1}],'next_offset':1}
        for second in [{'success':False,'error':'remote error'},
                       {'mode':'raw','total':2,'offset':1,'items':[{'id':1}],'next_offset':None},
                       {'mode':'raw','total':2,'offset':1,'items':[],'next_offset':None}]:
            self.read.side_effect=[first,second]
            result=self.tools.execute('get_test_records',{'since':'2026-10-08'})
            self.assertIn('error',result)
            self.assertNotIn('items',result)

    def test_samples_preserve_adjacent_fault_points_and_page_without_downsampling(self):
        self.read.return_value = {'ok': True, 'samples': [
            {'seq': 10, 'ts': '2026-10-08T01:00:00Z', 'ntc2_r_kohm': 3, 'ntc2_fault': None},
            {'seq': 11, 'ts': '2026-10-08T01:00:01Z', 'ntc2_r_kohm': 100, 'ntc2_fault': 'open'},
            {'seq': 12, 'ts': '2026-10-08T01:00:02Z', 'ntc2_r_kohm': 3, 'ntc2_fault': None}]}
        data = self.tools.execute('get_loadtest_samples', {'run_key': 'run-2910', 'offset': 1, 'limit': 1})
        self.assertEqual(data['items'][0]['seq'], 11)
        self.assertEqual(data['items'][0]['ntc2_fault'], 'open')
        self.assertEqual(data['next_offset'], 2)
        self.assertEqual(data['total'], 3)
        self.assertEqual(self.read.call_args.args[0], '/api/loadtest/run/run-2910/samples')
        self.assertIn('校正后', data['sampling'])

    def test_stations_and_journey_are_real_endpoints_with_measurements(self):
        self.read.return_value = [{'company': '苏州智子', 'station': 'FQC', 'count': 56}]
        self.assertEqual(self.tools.execute('get_test_stations', {})['stations'][0]['station'], 'FQC')
        self.read.return_value = {'ok': True, 'number': '2910', 'records': [{'values': {'DCR_7-8': 1.4}}]}
        journey = self.tools.execute('get_test_journey', {'number': '2910'})
        self.assertEqual(journey['records'][0]['values']['DCR_7-8'], 1.4)
        self.assertIn('跨工位', journey['note'])

    def test_detail_retains_events_without_presenting_downsampled_curve_as_raw(self):
        self.read.return_value = {'success': True, 'run': {'run_key': 'r1'}, 'events': [{'phase': 'abort'}],
                                 'series': {'T': [1, 100, 1]}, 'config': {}}
        data = self.tools.execute('get_loadtest_run', {'run_key': 'r1'})
        self.assertEqual(data['events'][0]['phase'], 'abort')
        self.assertNotIn('series', data)
        self.assertEqual(self.tools.execute('get_test_data', {'run_key': 'r1'})['events'][0]['phase'], 'abort')

    def test_run_discovery_returns_exact_keys_and_explicit_page_state(self):
        self.read.return_value = {'ok': True, 'runs': [{'run_key': 'r1', 'product_code': 'serial-2910',
                                                      'summary': {'internal': 'not needed'}}]}
        data = self.tools.execute('list_loadtest_runs', {'company': '苏州智子', 'product': 'serial-2910'})
        self.assertEqual(data['items'][0]['run_key'], 'r1')
        self.assertNotIn('summary', data['items'][0])
        self.assertFalse(data['possibly_truncated'])
        self.assertEqual(self.read.call_args.args[0], '/api/loadtest/runs')

    def test_failure_or_non_raw_response_is_not_an_empty_success(self):
        for response in [{'success': False, 'error': 'private remote error'},
                         {'success': True, 'mode': 'final', 'items': []}]:
            self.read.return_value = response
            result = self.tools.execute('get_test_records', {'since': '2026-10-08'})
            self.assertIn('error', result)
            self.assertNotIn('private remote error', str(result))

    def test_compare_stations_calls_core_trace_compare_with_china_dates(self):
        self.read.return_value = {'ok': True, 'labels': ['Lx_2-3(uH)'], 'a_total': 10, 'b_total': 8, 'both': 1,
                                  'rows': [{'identifier': '3646', 'delta_pct': {'Lx_2-3(uH)': -0.33}}]}
        result = self.tools.execute('compare_test_stations', {
            'a_company': '北磁', 'a_line': '22kw', 'a_station': '磁芯测试段',
            'b_company': '恒通', 'b_line': '智子专线', 'b_station': '磁芯检',
            'since': '2026-10-24', 'until': '2026-11-23',
        })
        self.assertTrue(result['success'])
        self.assertEqual(result['both'], 1)
        self.assertFalse(result['possibly_truncated'])
        self.assertIn('loadtest_runs', result['note'])
        path, params = self.read.call_args.args
        self.assertEqual(path, '/api/erp/core-trace/compare')
        self.assertEqual(params['a_company'], '北磁')
        self.assertEqual(params['b_station'], '磁芯检')
        self.assertEqual(params['from'], '2026-10-24T00:00:00+08:00')
        self.assertEqual(params['to'], '2026-11-23T23:59:59.999999+08:00')

    def test_path_filter_injection_and_ambiguous_timestamps_never_reach_erp(self):
        for name, args in [('get_test_journey', {'number': '1,overall.eq.PASS'}),
                           ('get_loadtest_samples', {'run_key': '../secrets'}),
                           ('get_test_records', {'since': '2026-10-08T10:00:00'}),
                           ('get_test_records', {'since': '2026-10-09', 'until': '2026-10-08'})]:
            with self.subTest(name=name, args=args):
                self.assertIn('error', self.tools.execute(name, args))
        self.read.assert_not_called()


if __name__ == '__main__':
    unittest.main()
