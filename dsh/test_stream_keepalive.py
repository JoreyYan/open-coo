"""The real sidebar stream emits a heartbeat while its worker has no model output."""
from pathlib import Path
import os
import subprocess
import sys
import unittest


class StreamKeepaliveTests(unittest.TestCase):
    def test_waiting_worker_keeps_stream_alive_before_done(self):
        script = '''
from pathlib import Path
import sys, queue
from unittest.mock import patch
sys.path.insert(0,str(Path.cwd().parent/'coo'))
with patch('requests.sessions.Session.request',side_effect=AssertionError('External HTTP forbidden')):
    import app
    class Events:
        def __init__(self): self.values=[]; self.first=True
        def put(self,value): self.values.append(value)
        def get(self,timeout):
            assert timeout <= 10
            if self.first:
                self.first=False
                raise queue.Empty()
            return self.values.pop(0)
    class Worker:
        def __init__(self,target,**kwargs): self.target=target
        def start(self): self.target()
    with patch('queue.Queue',Events), patch.object(app.threading,'Thread',Worker), \
            patch.object(app.agent,'chat',return_value='已登记测试问询'):
        response=app.app.test_client().post('/chat/stream',json={'text':'测试'},headers={
            'X-COO-Key':'fixture-key','X-Actor-Surface':'erp','X-Actor-Email':'caller@example.invalid'})
        assert response.status_code==200
        content=response.get_data(as_text=True)
        assert ': keep-alive\\n\\n' in content
        assert 'event: done' in content
        assert 'event: error' not in content
        assert content.index(': keep-alive') < content.index('event: done')
'''
        environment = {k:v for k,v in os.environ.items() if not k.startswith(('COO_', 'FEISHU_', 'SUPABASE_'))}
        environment.update(COO_KEY='fixture-key', COO_SCHED='0', COO_INGEST='0', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).parent,
                                env=environment, capture_output=True, encoding='utf-8', timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__': unittest.main()
