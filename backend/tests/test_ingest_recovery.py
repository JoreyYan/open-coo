"""登录上游故障、采样重传回执和跨页标签优先级，全程离线。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import loadtest_api
import production_sync
from services.auth_service import AuthService


class SigninRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.service = AuthService.__new__(AuthService)
        self.service.client = MagicMock()
        self.auth = self.service.client.auth.sign_in_with_password

    def test_upstream_timeout_is_retryable_without_session(self):
        self.auth.side_effect = httpx.ReadTimeout("read timed out")
        response = self.service.sign_in("test@example.invalid", "test")
        self.assertTrue(response["retryable"])
        self.assertNotIn("session", response)
        self.service.client.table.assert_not_called()

    def test_invalid_credentials_keep_original_failure(self):
        self.auth.side_effect = ValueError("Invalid login credentials")
        response = self.service.sign_in("test@example.invalid", "test")
        self.assertFalse(response["success"])
        self.assertFalse(response.get("retryable"))
        self.assertNotIn("session", response)

    def test_profile_timeout_after_valid_login(self):
        self.auth.return_value = SimpleNamespace(user=SimpleNamespace(id="uid", email="test@example.invalid"),
                                                 session=SimpleNamespace(access_token="access", refresh_token="refresh"))
        self.service.client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.side_effect = httpx.ReadTimeout("timeout")
        response = self.service.sign_in("test@example.invalid", "test")
        self.assertTrue(response["success"])
        self.assertEqual(response["user"]["display_name"], "test@example.invalid")
        self.assertEqual(response["session"]["access_token"], "access")


class ProductionRecoveryTests(unittest.TestCase):
    def test_only_changed_label_fields_are_written(self):
        sb = MagicMock()
        rows = []
        current = []
        labels = {}
        for token, value in [('same', '1'), ('missing', None), ('different', '1.000001')]:
            labels[token] = {'number': token, 'table': '22MFG', 'table_id': 't', 'record_id': token}
            rows.append({'identifier': token, 'outcomes': [{'priority': 1, 'serial_code': token,
                         'record_number': None, 'items': {'turns': 1.0}}]})
            current.append({'record_id': token, 'fields': {'turns': value, '产品结果': 'PASS'}})
        sb.client.rpc.return_value.execute.side_effect = [
            SimpleNamespace(data=rows), SimpleNamespace(data=[])]
        with patch.object(production_sync, '_label_map', return_value=labels), \
                patch.object(production_sync, '_label_table_fields', return_value={'turns': 2, '产品结果': 1}), \
                patch.object(production_sync, '_list_records_in', return_value=current), \
                patch.object(production_sync, '_feishu_api') as send:
            stats = production_sync._writeback_labels(sb)
        self.assertEqual((stats['unchanged'], stats['updated']), (1, 2))
        self.assertEqual(send.call_args.kwargs['json']['records'], [
            {'record_id': 'missing', 'fields': {'turns': 1.0}},
            {'record_id': 'different', 'fields': {'turns': 1.0}}])

    def test_sample_batch_returns_transaction_total(self):
        app = Flask(__name__)
        app.register_blueprint(loadtest_api.loadtest_bp)
        client = MagicMock()
        client.rpc.return_value.execute.return_value.data = 9
        with patch.object(loadtest_api, 'SupabaseManager', return_value=SimpleNamespace(client=client)), patch.object(loadtest_api, 'INGEST_TOKEN', ''):
            resp = app.test_client().post('/api/loadtest/samples', json={
                'run_id': 'run', 'samples': [{'seq': 3, 'ts': 10, 'ntc2_fault': 'open'}]})
        self.assertEqual(resp.get_json(), {'ok': True, 'written': 1, 'total': 9})
        rpc, args = client.rpc.call_args.args
        self.assertEqual((rpc, args['p_run_id'], args['p_rows'][0]['seq']), ('loadtest_write_samples', 'run', 3))
        client.table.assert_not_called()

    def test_later_page_pass_overrides_earlier_failure_after_empty_outcomes(self):
        sb = MagicMock()
        def result(priority): return {'priority': priority, 'serial_code': 'token', 'record_number': None, 'items': {'x': priority}}
        pages = [[{'identifier': 'a', 'outcomes': [result(3)]}], [{'identifier': 'b', 'outcomes': []}],
                 [{'identifier': 'c', 'outcomes': [result(1)]}], []]
        sb.client.rpc.side_effect = [SimpleNamespace(execute=lambda p=p: SimpleNamespace(data=p)) for p in pages]
        labels = {'token': {'number': '2602N0147', 'table': '22MFG', 'table_id': 't', 'record_id': 'r'}}
        with patch.object(production_sync, '_label_map', return_value=labels), patch.object(production_sync, '_label_table_fields', return_value={'x': 2, '产品结果': 1}), patch.object(production_sync, '_list_records_in', return_value=[]), patch.object(production_sync, '_feishu_api') as send:
            stats = production_sync._writeback_labels(sb)
        self.assertEqual([c.args[1]['p_after'] for c in sb.client.rpc.call_args_list], [None, 'a', 'b', 'c'])
        self.assertEqual(send.call_args.kwargs['json']['records'][0]['fields'], {'x': 1, '产品结果': 'PASS'})
        self.assertEqual(stats['matched'], 1)
