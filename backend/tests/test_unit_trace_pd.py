import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import unit_trace_api as ut

RECIPE = {'method': 3, 'module_model': 'A195005', 'stages': [
    {'stage': 1, 'voltage_v': 2100.0, 'frequency_hz': 50.0, 'rise_s': 1.0, 'test_s': 7.0, 'fall_s': 1.0,
     'pd_max_pc': 10.0, 'current_high_a': 0.003, 'pd_count': 1.0}]}
ROW = {'run_id': 'trace-pd-run', 'started_at': '2026-10-25T08:37:43+00:00', 'ended_at': '2026-10-25T08:37:52+00:00', 'status': 'complete',
       'judgment': 'PASS', 'method': 3, 'pd_max_pc': 0, 'sample_count': 33,
       'company': '示例科技', 'line': 'PD', 'station': 'PD局放', 'recipe': RECIPE}


def query():
    q = Mock()
    for name in ('select', 'eq', 'order', 'or_', 'range'):
        getattr(q, name).return_value = q
    return q


class UnitTracePdTests(unittest.TestCase):
    def test_pd_runs_are_looked_up_by_exact_code_without_demo_data(self):
        sb = Mock()
        q = query()
        sb.table.return_value = q
        with patch.object(ut, '_fetch_all', side_effect=lambda build: (build(), [ROW])[1]):
            runs = ut._pd(sb, '26AK00295')
        sb.table.assert_called_with('pdtest_runs')
        q.eq.assert_any_call('serial', '26AK00295')
        q.eq.assert_any_call('demo', False)
        self.assertNotIn('document,', q.select.call_args.args[0].replace(' ', ''))
        r = runs[0]
        self.assertEqual(r['run_id'], 'trace-pd-run')
        self.assertEqual((r['judgment'], r['status_label'], r['pd_max_pc'], r['module_model']), ('PASS', '已完成', 0.0, 'A195005'))
        self.assertEqual(r['stages'], [{'stage': 1, 'voltage_v': 2100.0, 'frequency_hz': 50.0, 'rise_s': 1.0, 'test_s': 7.0,
                                        'fall_s': 1.0, 'pd_limit_pc': 10.0, 'current_limit_ma': 3.0}])
        self.assertNotIn('samples', r)
        self.assertNotIn('report', r)

    def test_unfinished_runs_and_missing_recipe_are_labelled_not_dropped(self):
        rows = [{**ROW, 'status': 'stopped', 'judgment': 'UNKNOWN', 'recipe': None}]
        with patch.object(ut, '_fetch_all', return_value=rows):
            r = ut._pd(Mock(), '26AK00295')[0]
        self.assertEqual((r['status_label'], r['judgment'], r['stages'], r['module_model']), ('中途停止', 'UNKNOWN', [], None))

    def test_unit_endpoint_includes_pd_and_keeps_other_sections_when_pd_fails(self):
        app = Flask(__name__)
        app.register_blueprint(ut.unit_trace_bp)
        common = [patch.object(ut, 'SupabaseManager'), patch.object(ut, '_batch', return_value=None),
                  patch.object(ut, '_tests', return_value=[]), patch.object(ut, '_runs', return_value=[]),
                  patch.object(ut, '_loadtests', return_value=[]), patch.object(ut, '_cores', return_value=[])]
        common.append(patch.object(ut, '_signed_in', return_value=True))
        for p in common:
            p.start()
        self.addCleanup(patch.stopall)
        with patch.object(ut, '_pd', return_value=[{'judgment': 'PASS'}]):
            data = app.test_client().get('/api/public/unit/26AK00295').get_json()
        self.assertEqual(data['pd_tests'], [{'judgment': 'PASS'}])
        self.assertNotIn('errors', data)
        with patch.object(ut, '_pd', side_effect=RuntimeError('pdtest_runs down')):
            data = app.test_client().get('/api/public/unit/26AK00295').get_json()
        self.assertEqual(data['pd_tests'], [])
        self.assertIn('pd_tests', data['errors'])
        self.assertTrue(data['ok'])

    def test_load_summary_keeps_the_exact_run_key_for_opening_erp_detail(self):
        run = {'run_key': 'workflow-26AK00802', 'product_code': '26AK00802',
               'started_at': '2026-11-02T05:34:19+00:00', 'status': 'complete',
               'summary': {'erp': {'outcome': 'complete', 'dur_min': 25}}}
        lt = Mock()
        lt._erp_fresh.return_value = True
        lt._planned_min.return_value = 25
        lt._valid.return_value = True
        lt._OUTCOME_LABEL = {'complete': '完成'}
        with patch.dict(sys.modules, {'loadtest_api': lt}):
            rows = ut._loadtests(Mock(), '26AK00802', [run])
        self.assertEqual(rows[0]['run_key'], 'workflow-26AK00802')
        self.assertEqual(rows[0]['outcome'], 'complete')
        lt._compute_erp.assert_not_called()


@patch.dict('os.environ', {'COO_KEY': 'coo-secret'})
class UnitTraceLoginTests(unittest.TestCase):
    """2026-10-27 起扫码页要登录:没登录拿不到任何数据,也不去查库。"""
    PATHS = ('/api/public/unit/26AK00295', '/api/public/unit-materials/26AK00295')

    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(ut.unit_trace_bp)
        self.client = app.test_client()
        self.db = patch.object(ut, 'SupabaseManager', side_effect=AssertionError('must not touch the database'))
        self.db.start()
        self.addCleanup(patch.stopall)

    def auth_service(self, user):
        svc = Mock()
        svc.return_value.get_user_from_token.return_value = user
        return patch('services.auth_service.AuthService', svc)

    def test_no_token_is_401_without_db_access(self):
        for path in self.PATHS:
            r = self.client.get(path)
            self.assertEqual(r.status_code, 401, path)
            self.assertEqual(r.get_json(), {'ok': False, 'login_required': True, 'error': '请先登录后查看'})
            self.assertEqual(r.headers['Cache-Control'], 'no-store')

    def test_bad_or_expired_token_is_401(self):
        with self.auth_service(None):
            for path in self.PATHS:
                self.assertEqual(self.client.get(path, headers={'Authorization': 'Bearer expired'}).status_code, 401)
        self.assertEqual(self.client.get(self.PATHS[0], headers={'Authorization': 'Basic abc'}).status_code, 401)

    def test_auth_service_error_counts_as_not_signed_in(self):
        svc = Mock(side_effect=RuntimeError('supabase down'))
        with patch('services.auth_service.AuthService', svc):
            self.assertEqual(self.client.get(self.PATHS[0], headers={'Authorization': 'Bearer x'}).status_code, 401)

    def test_wrong_coo_key_is_401(self):
        self.assertEqual(self.client.get(self.PATHS[0], headers={'X-COO-Key': 'guess'}).status_code, 401)

    def test_signed_in_user_and_soai_assistant_get_through(self):
        # 过了登录这一关就会去查库;这里让码校验先挡住,确认走到的是 400 而不是 401
        with self.auth_service({'id': 'u1', 'email': 'a@example.com'}):
            r = self.client.get('/api/public/unit/BADCODE', headers={'Authorization': 'Bearer good'})
        self.assertEqual(r.status_code, 400)
        r = self.client.get('/api/public/unit-materials/BADCODE', headers={'X-COO-Key': 'coo-secret'})
        self.assertEqual(r.status_code, 400)


if __name__ == '__main__':
    unittest.main()
