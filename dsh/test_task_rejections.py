"""Only trusted task precondition responses can clear an attempted-mutation marker."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
import json
import os
import subprocess
import sys
import unittest


class TaskRejectionTests(unittest.TestCase):
    def test_task_precondition_receipt_is_distinct_from_other_http_failures(self):
        for status, body, expected in [
            (400, {'success': False, 'error': 'duplicate', 'effect_state': 'not_started'}, 'not_started'),
            (400, {'success': False, 'error': 'unspecified rejection'}, 'unknown'),
            (500, {'success': False, 'error': 'failed after write', 'effect_state': 'not_started'}, 'unknown'),
        ]:
            with self.subTest(status=status, body=body):
                class ERP(BaseHTTPRequestHandler):
                    def log_message(self, *_args):
                        pass

                    def do_POST(self):
                        self.rfile.read(int(self.headers['Content-Length']))
                        self.send_response(status)
                        self.send_header('Content-Type', 'application/json')
                        self.end_headers()
                        self.wfile.write(json.dumps(body).encode())
                server = ThreadingHTTPServer(('127.0.0.1', 0), ERP)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    env = {k: v for k, v in os.environ.items() if k in ('PATH', 'SystemRoot', 'SYSTEMROOT', 'TEMP', 'TMP', 'PATHEXT', 'HOME', 'USERPROFILE')}
                    env.update(ERP_BASE=f'http://127.0.0.1:{server.server_port}', PYTHONIOENCODING='utf-8', COO_SCHED='0', COO_INGEST='0')
                    request = {'operation': 'execute', 'name': 'add_task', 'operation_id': 'fixture-operation',
                               'arguments': {'title': '测试任务', 'owner': '验收人员', 'status': 'open', 'scope_kind': 'system', 'dept': 'other'},
                               'binding': {'email': 'reader@example.invalid', 'name': '验收人员', 'roles': [], 'surface': 'erp', 'allow_send': False}}
                    result = subprocess.run([sys.executable, str(Path(__file__).with_name('worker.py'))],
                        input=json.dumps(request), capture_output=True, text=True, encoding='utf-8', env=env, timeout=15, check=True)
                    response = json.loads(result.stdout)
                    self.assertFalse(response['ok'])
                    self.assertEqual(response['effect_state'], expected)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join()


if __name__ == '__main__':
    unittest.main()
