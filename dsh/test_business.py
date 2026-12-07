"""Offline business and real stdio MCP checks; all HTTP stays on localhost."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlparse, unquote
import asyncio
import json
import sys
import unittest

from jsonschema import ValidationError
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from business import BusinessTools, coo_agent, identity


def binding(**changes):
    value = {'email': 'operator@example.invalid', 'name': '验收人员',
             'roles': [], 'surface': 'erp', 'allow_send': False}
    return dict(value, **changes)


class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch('requests.sessions.Session.request',
                                       side_effect=AssertionError('External HTTP is forbidden')))
        self.stack.enter_context(patch.object(coo_agent.llm, 'chat_with_tools',
                                              side_effect=AssertionError('COO model loop is forbidden')))
        self.stack.enter_context(patch.object(coo_agent.task_progress, 'read', return_value=[]))

    def test_catalog_contains_existing_reads_and_writes(self):
        tools = BusinessTools(binding()).catalog()
        self.assertEqual({t['name'] for t in tools}, {t['name'] for t in coo_agent.TOOLS})
        self.assertTrue({'read_feishu_doc', 'add_task', 'ask_colleague', 'schedule_task'}
                        <= {t['name'] for t in tools})
        tools[0]['inputSchema']['properties']['actor'] = {}
        self.assertNotIn('actor', BusinessTools(binding()).catalog()[0]['inputSchema']['properties'])

    def test_missing_or_system_identity_is_rejected(self):
        for value in ({}, binding(email=''), binding(surface='system'),
                      binding(allow_send=True), binding(surface='feishu')):
            with self.subTest(value=value), self.assertRaises((ValidationError, ValueError)):
                BusinessTools(value)

    def test_model_cannot_override_identity_or_delivery_scope(self):
        tools = BusinessTools(binding())
        for arguments in ({'actor': {'roles': ['admin']}}, {'surface': 'system'},
                          {'chat_id': 'other'}, {'allow_send': True}):
            with self.subTest(arguments=arguments), self.assertRaises(ValidationError):
                tools.execute('get_quality_issues', arguments)

    def test_verified_feishu_member_without_email_can_update_only_their_own_task(self):
        tools = BusinessTools(binding(email='', surface='feishu', feishu_open_id='ou_directory_member'))
        with patch.object(coo_agent.erp, 'tasks', return_value=[
                {'task_no': 'T-1', 'owner': '验收人员', 'status': 'open'},
                {'task_no': 'T-2', 'owner': '其他人', 'status': 'open'}]), \
                patch.object(coo_agent.erp, 'task_action', return_value={'success': True}) as action:
            self.assertTrue(tools.execute('set_task', {'task_no': 'T-1', 'action': 'done'})['success'])
            self.assertIn('error', tools.execute('set_task', {'task_no': 'T-2', 'action': 'done'}))
            self.assertEqual(action.call_count, 1)

    def test_model_arguments_are_validated_before_writes(self):
        tools = BusinessTools(binding())
        with patch.object(coo_agent.erp, 'task_add') as write:
            for args in ({'title': 'Missing status'}, {'title': 5, 'status': 'open'},
                         {'title': 'Bad status', 'status': 'done'}):
                with self.subTest(args=args), self.assertRaises(ValidationError):
                    tools.execute('add_task', args)
            write.assert_not_called()

    def test_policy_scopes_tasks_and_rejects_protected_documents(self):
        tools = BusinessTools(binding())
        with patch.object(coo_agent.erp, 'tasks', return_value=[
            {'task_no': 'T-1', 'owner': '验收人员'}, {'task_no': 'T-2', 'owner': '其他人'},
        ]):
            self.assertEqual([r['no'] for r in tools.execute('list_tasks', {})], ['T-1'])
        self.assertIn('error', tools.execute('read_feishu_doc', {'url': 'raw-token'}))
        self.assertIn('error', tools.execute('send_group_message', {'text': 'test'}))

    def test_task_reads_retain_context_needed_to_supplement_the_original_work(self):
        with patch.object(coo_agent.erp, 'tasks', return_value=[{'task_no': 'T-1', 'owner': '验收人员',
                'title': '核对交期', 'ref': '会议记录', 'detail': '原验收要求', 'ai_note': '截止日期补充'}]):
            row = BusinessTools(binding()).execute('list_tasks', {})[0]
        self.assertEqual(row['ref'], '会议记录')
        self.assertEqual(row['detail'], '原验收要求')
        self.assertEqual(row['note'], '截止日期补充')

    def test_actor_reaches_erp_and_previous_context_is_restored(self):
        previous = identity.system_actor('test-previous')
        token = identity._current.set(previous)
        self.addCleanup(identity._current.reset, token)
        def add(*args, **kwargs):
            self.assertEqual(identity.current().email, 'operator@example.invalid')
            self.assertEqual(kwargs['by'], '验收人员')
            return {'item': {'task_no': 'T-1'}}
        with patch.object(coo_agent.erp, 'task_add', side_effect=add):
            self.assertEqual(BusinessTools(binding()).execute(
                'add_task', {'title': '补充品质报告', 'status': 'open', 'scope_kind': 'system', 'dept': 'quality'})['task_no'], 'T-1')
        self.assertIs(identity.current(), previous)
        self.assertNotIn('app', sys.modules)


class ProtocolTests(unittest.TestCase):
    def test_meeting_quality_task_flow_through_real_stdio(self):
        records, tasks = [], []
        class ERP(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, value):
                payload = json.dumps(value, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                records.append((self.path, dict(self.headers)))
                path = urlparse(self.path).path
                if path == '/api/erp/ai/feishu-file':
                    self.reply({'title': '品质复盘会议', 'text': '议题 QI-TEST-001 缺少验证报告，请品质责任人补齐。'})
                elif path == '/api/erp/quality-issues':
                    self.reply({'items': [{'issue_no': 'QI-TEST-001', 'status': '处理中',
                                          'description': '缺少验证报告'}]})
                elif path == '/api/erp/harness/tasks':
                    self.reply({'items': tasks})
                elif path == '/rest/v1/coo_open_item':
                    self.reply([])
                else:
                    self.send_error(404)

            def do_POST(self):
                records.append((self.path, dict(self.headers)))
                if self.path != '/api/erp/harness/task':
                    self.send_error(404)
                    return
                value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                task = dict(value, task_no='T-TEST-001')
                tasks.append(task)
                self.reply({'success': True, 'item': task})

        http = ThreadingHTTPServer(('127.0.0.1', 0), ERP)
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            with TemporaryDirectory(prefix='soai-dsh-test-') as temporary:
                path = Path(temporary) / 'binding.json'
                path.write_text(json.dumps(binding()), encoding='utf-8')
                async def check():
                    params = StdioServerParameters(
                        command=sys.executable,
                        args=[str(Path(__file__).with_name('server.py')), '--binding', str(path)],
                        env={'ERP_BASE': f'http://127.0.0.1:{http.server_port}',
                             'SUPABASE_URL': f'http://127.0.0.1:{http.server_port}',
                             'SUPABASE_SERVICE_ROLE_KEY': 'offline-test-storage',
                             'COO_KEY': 'offline-test-key', 'PYTHONIOENCODING': 'utf-8'},
                        cwd=temporary,
                    )
                    async with stdio_client(params) as (read, write):
                        async with ClientSession(read, write) as client:
                            await client.initialize()
                            catalog = await client.list_tools()
                            self.assertEqual(len(catalog.tools), len(coo_agent.TOOLS))
                            result = await client.call_tool('read_feishu_doc',
                                {'url': 'https://example.feishu.cn/docx/MeetingTest'})
                            self.assertFalse(result.isError)
                            self.assertIn('品质复盘', result.content[0].text)
                            result = await client.call_tool('read_feishu_doc',
                                {'url': 'https://example.feishu.cn/wiki/MeetingWikiTest'})
                            self.assertFalse(result.isError)
                            self.assertIn('品质复盘', result.content[0].text)
                            result = await client.call_tool('get_quality_issues', {})
                            self.assertIn('QI-TEST-001', result.content[0].text)
                            bad = await client.call_tool('add_task',
                                {'title': 'Bad', 'status': 'open', 'actor': {'roles': ['admin']}})
                            self.assertTrue(bad.isError)
                            self.assertEqual(len(tasks), 0)
                            result = await client.call_tool('add_task', {
                                'title': '补齐品质验证报告', 'status': 'open', 'owner': '验收人员',
                                'dept': 'quality', 'scope_kind': 'product', 'product_code': 'SANDBOX-PART', 'ref': 'QI-TEST-001',
                                'detail': '会议复盘要求；应附验证证据',
                            })
                            self.assertFalse(result.isError)
                            self.assertIn('T-TEST-001', result.content[0].text)
                            result = await client.call_tool('list_tasks', {})
                            self.assertIn('T-TEST-001', result.content[0].text)
                            denied = await client.call_tool('send_group_message', {'text': 'test'})
                            self.assertTrue(denied.isError)
                asyncio.run(asyncio.wait_for(check(), timeout=30))
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]['by'], '验收人员')
            self.assertEqual(tasks[0]['ref'], 'QI-TEST-001')
            for url, headers in records:
                if urlparse(url).path.startswith('/rest/v1/'):
                    self.assertEqual(headers['apikey'], 'offline-test-storage')
                    continue
                self.assertEqual(headers['X-COO-Key'], 'offline-test-key')
                self.assertEqual(headers['X-Actor-Email'], 'operator@example.invalid')
                self.assertEqual(unquote(headers['X-Actor-Name']), '验收人员')
                self.assertEqual(headers['X-Actor-Surface'], 'erp')
            self.assertTrue(any('wiki%2FMeetingWikiTest' in url for url, _ in records))
        finally:
            http.shutdown()
            http.server_close()
            thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
