"""coo → ERP 的出站头:没有"当前说话的人"时也要带服务密钥。

ERP 后端总闸默认要身份。定时任务、后台工作调 ERP 时没有具体的人,以前一个凭据都不带,
上线日志里能看到 /api/erp/harness/tasks、/api/erp/roles/directory 被记成 would-block。
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import erp  # noqa: E402
import identity  # noqa: E402


class OutboundHeaders(unittest.TestCase):
    def test_service_key_without_a_current_actor(self):
        with patch.object(identity, 'SERVICE_KEY', 'svc-key'), patch.object(identity, 'current', return_value=None):
            h = erp._h()
        self.assertEqual(h['X-COO-Key'], 'svc-key')
        self.assertNotIn('X-Actor-Email', h)

    def test_actor_headers_still_added_and_key_not_duplicated_wrongly(self):
        actor = identity.Actor(surface='erp', email='someone@example.invalid', name='某同事')
        with patch.object(identity, 'SERVICE_KEY', 'svc-key'), patch.object(identity, 'current', return_value=actor):
            h = erp._h()
        self.assertEqual(h['X-COO-Key'], 'svc-key')
        self.assertEqual(h['X-Actor-Surface'], 'erp')
        self.assertEqual(h['X-Actor-Email'], 'someone@example.invalid')
        self.assertNotEqual(h['X-Actor-Name'], '某同事')          # 中文要 percent-encode
        h['X-Actor-Name'].encode('latin-1')

    def test_no_key_configured_sends_none(self):
        with patch.object(identity, 'SERVICE_KEY', ''), patch.object(identity, 'current', return_value=None):
            self.assertNotIn('X-COO-Key', erp._h())

    def test_file_upload_headers_keep_no_content_type(self):
        with patch.object(identity, 'SERVICE_KEY', 'svc-key'), patch.object(identity, 'current', return_value=None):
            h = erp._h(json_body=False)
        self.assertNotIn('Content-Type', h)
        self.assertEqual(h['X-COO-Key'], 'svc-key')


if __name__ == '__main__':
    unittest.main()
