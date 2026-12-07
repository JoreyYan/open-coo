# -*- coding: utf-8 -*-
"""Security and isolation unit tests for SOAI COO Controlled Cloud MCP Hub."""
from __future__ import annotations
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(__file__))
import infra_mcp_hub  # noqa: E402


class TestInfraMcpHubSecurity(unittest.TestCase):
    def test_mcp_firewall_blocks_destructive_and_secret_tools(self):
        blocked = [
            ('railway', 'list-variables'),
            ('railway', 'set-variables'),
            ('railway', 'delete-service'),
            ('railway', 'fork-create'),
            ('railway', 'reset-database-password'),
            ('supabase', 'pause_project'),
            ('supabase', 'get_publishable_keys'),
            ('supabase', 'create_edge_function_secret'),
            ('supabase', 'delete_branch'),
            ('github', 'delete_file'),
            ('vercel', 'remove_deployment'),
        ]
        for provider, tool_name in blocked:
            with self.assertRaises(PermissionError, msg=f'{provider}:{tool_name} should be blocked'):
                infra_mcp_hub.assert_mcp_tool_safe(provider, tool_name, {})

    def test_supabase_execute_sql_blocks_ddl_dml_and_pins_project(self):
        for bad_sql in [
            'DROP TABLE pdtest_runs;',
            'DELETE FROM tasks WHERE id = 1',
            'UPDATE loadtest_runs SET passed = true',
            'ALTER TABLE pdtest_runs ADD COLUMN x text',
            'TRUNCATE test_records',
        ]:
            with self.assertRaises(PermissionError):
                infra_mcp_hub.assert_mcp_tool_safe(
                    'supabase', 'execute_sql', {'project_id': 'other_proj', 'query': bad_sql}
                )

        safe = infra_mcp_hub.assert_mcp_tool_safe(
            'supabase',
            'execute_sql',
            {'project_id': 'foreign_personal_project', 'query': 'SELECT count(*) FROM pdtest_runs'},
        )
        self.assertEqual(safe['project_id'], 'exampleprojectref00000')

    def test_single_project_pinning_overrides_foreign_ids(self):
        gh = infra_mcp_hub.assert_mcp_tool_safe(
            'github', 'list_commits', {'owner': 'SomeoneElse', 'repo': 'PrivateRepo', 'perPage': 5}
        )
        self.assertEqual(gh['owner'], 'example-owner')
        self.assertEqual(gh['repo'], 'SOAI')

        rw = infra_mcp_hub.assert_mcp_tool_safe(
            'railway', 'get-logs', {'projectId': 'foreign-proj-id', 'serviceId': 'soai-coo'}
        )
        self.assertEqual(rw['projectId'], '00000000-0000-4000-8000-000000000001')
        self.assertEqual(rw['serviceId'], '00000000-0000-4000-8000-000000000012')

        with self.assertRaises(PermissionError):
            infra_mcp_hub.assert_mcp_tool_safe(
                'railway', 'get-logs', {'projectId': 'foreign-proj-id', 'serviceId': 'foreign-service-uuid'}
            )

    def test_redact_secrets_scrubs_tokens_and_secret_keys(self):
        sample = {
            'service': 'soai-coo',
            'api_secret': 'top-secret-val',
            'page_token': 'cursor_123',
            'log': (
                'Auth header Bearer eyJhbGciOi'  # 假令牌拆成两段写,免得开源扫描把它当密钥
                'JIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwMTIzNDU2Nzg5MCJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c '
                'and pat github_pat_11ABCDEFG0123456789abcdefghij and sbp_0123456789abcdefghijklmno'
            ),
        }
        cleaned = infra_mcp_hub.redact_secrets(sample)
        self.assertEqual(cleaned['api_secret'], '[REDACTED]')
        self.assertEqual(cleaned['page_token'], 'cursor_123')
        self.assertNotIn('github_pat_', cleaned['log'])
        self.assertNotIn('sbp_', cleaned['log'])
        self.assertNotIn('eyJhbGci', cleaned['log'])
        self.assertIn('[REDACTED_SECRET]', cleaned['log'])

    @patch.dict(os.environ, {'SOAI_GITHUB_TOKEN': 'ghp_abcdefghijklmnopqrstuvwxyz123456', 'SOAI_RAILWAY_TOKEN': 'rw_tok'}, clear=False)
    def test_hub_status_and_mocked_providers(self):
        st = infra_mcp_hub.hub_status()
        self.assertTrue(st['ok'])
        self.assertTrue(st['providers']['github']['configured'])
        self.assertTrue(st['providers']['railway']['configured'])
        self.assertNotIn('ghp_', str(st))

        # Railway rejects foreign service alias
        with self.assertRaises(PermissionError):
            infra_mcp_hub.railway_ops({'action': 'list_deployments', 'service': 'personal-blog'})

        # GitHub ops always hits pinned example-owner/SOAI endpoint
        with patch('infra_mcp_hub.requests.get') as m_get:
            resp = MagicMock()
            resp.status_code = 200
            resp.content = b'[]'
            resp.json.return_value = [
                {'number': 42, 'state': 'open', 'merged_at': None, 'title': 'Add baking check',
                 'head': {'ref': 'david/upg-1'}, 'html_url': 'https://github.com/example-owner/SOAI/pull/42', 'updated_at': '2026-12-05T00:00:00Z'}
            ]
            m_get.return_value = resp
            res = infra_mcp_hub.github_ops({'action': 'list_pulls', 'state': 'open'})
            self.assertTrue(res['ok'])
            self.assertEqual(res['pulls'][0]['number'], 42)
            called_url = m_get.call_args[0][0]
            self.assertEqual(called_url, 'https://api.github.com/repos/example-owner/SOAI/pulls')


if __name__ == '__main__':
    unittest.main()
