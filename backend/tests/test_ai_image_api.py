"""Vision failures remain explicit and cannot masquerade as image observations."""
import base64
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch
from flask import Flask
from PIL import Image
from ai_image_api import ai_image_bp


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class ImageApiTests(unittest.TestCase):
    def setUp(self):
        app=Flask(__name__);app.register_blueprint(ai_image_bp);self.client=app.test_client()
        data=BytesIO();Image.new('RGB',(50,50),'white').save(data,format='PNG')
        self.body={'image_base64':base64.b64encode(data.getvalue()).decode('ascii')}

    def test_service_auth_and_invalid_bytes_reject_before_provider(self):
        with patch.dict(os.environ,{'COO_KEY':'test-key','DEEPSEEK_API_KEY':'k'}),patch('llm.requests.post') as post:
            self.assertEqual(self.client.post('/api/erp/ai/inspect-image',json=self.body).status_code,401)
            self.assertEqual(self.client.post('/api/erp/ai/inspect-image',json={'image_base64':'bad'},headers={'X-COO-Key':'test-key'}).status_code,400)
            post.assert_not_called()

    def test_unconfigured_provider_is_reported_not_faked(self):
        env={k:v for k,v in os.environ.items() if k not in ('DEEPSEEK_API_KEY','DEEPSEEK_KEY')}
        with patch.dict(os.environ,{**env,'COO_KEY':'test-key'},clear=True),patch('llm.requests.post') as post:
            result=self.client.post('/api/erp/ai/inspect-image',json=self.body,headers={'X-COO-Key':'test-key'}).json
            self.assertFalse(result['visual_complete']);post.assert_not_called()

    def test_real_image_content_block_and_explicit_balance_failure(self):
        ok=_Resp(200,{'model':'deepseek-flash','choices':[{'message':{'content':'可见PCB和磁芯，根因不能确认'}}]})
        with patch.dict(os.environ,{'COO_KEY':'test-key','DEEPSEEK_API_KEY':'fixture-key'}), \
                patch('llm.requests.post',return_value=ok) as post:
            result=self.client.post('/api/erp/ai/inspect-image',json=self.body,headers={'X-COO-Key':'test-key'}).json
            self.assertTrue(result['visual_complete']);self.assertEqual(result['model'],'deepseek-flash')
            body=json.loads(post.call_args.kwargs['data'].decode('utf-8'))
            image=body['messages'][1]['content'][1]
            self.assertEqual(image['type'],'image_url')
            url=image['image_url']['url'];self.assertTrue(url.startswith('data:image/jpeg;base64,'))
            self.assertTrue(base64.b64decode(url.split(',',1)[1]).startswith(b'\xff\xd8'))   # re-encoded as JPEG
            post.return_value=_Resp(402,{'error':{'message':'Insufficient Balance for account 42'}})
            result=self.client.post('/api/erp/ai/inspect-image',json=self.body,headers={'X-COO-Key':'test-key'}).json
            self.assertFalse(result['visual_complete']);self.assertEqual(result['reason'],'图片服务余额不足')
            self.assertEqual(result['provider_status'],402)
            self.assertNotIn('observations',result);self.assertNotIn('account',json.dumps(result,ensure_ascii=False))
            post.return_value=_Resp(200,{'model':'deepseek-flash','choices':[{'message':{'content':'  '}}]})
            result=self.client.post('/api/erp/ai/inspect-image',json=self.body,headers={'X-COO-Key':'test-key'}).json
            self.assertFalse(result['visual_complete'])                           # empty answer is not an observation


if __name__=='__main__':unittest.main()
