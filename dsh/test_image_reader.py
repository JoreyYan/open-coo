"""Vision requests use Gemini multimodal when configured and reject blind text-only fallbacks."""
import unittest
from unittest.mock import Mock, patch
import requests
from business import coo_agent
import image_reader


class ImageReaderTests(unittest.TestCase):
    def test_gemini_multimodal_vision_is_preferred_when_gemini_key_is_present(self):
        response = Mock()
        response.json.return_value = {
            'modelVersion': 'gemini-4-neon',
            'candidates': [{'content': {'parts': [
                {'thought': True, 'text': 'internal thought'},
                {'text': '| 物料编码 | 结存 |\n|---|---|\n| 11010001 | 748 |'},
            ]}}],
        }
        with patch.dict('os.environ', {'GEMINI_API_KEY': 'gem-fixture', 'SOAI_GEMINI_MODEL': 'gemini-4-neon'}, clear=True), \
                patch.object(image_reader.requests, 'post', return_value=response) as post:
            value = image_reader.inspect(b'\x89PNG\r\n\x1a\nfixture', question='完整提取表格')
        self.assertTrue(value['visual_complete'])
        self.assertEqual(value['model'], 'gemini-4-neon')
        self.assertIn('11010001', value['observations'])
        self.assertNotIn('internal thought', value['observations'])
        self.assertIn('generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent', post.call_args.args[0])
        self.assertEqual(post.call_args.kwargs['headers']['x-goog-api-key'], 'gem-fixture')
        part = post.call_args.kwargs['json']['contents'][0]['parts'][1]
        self.assertEqual(part['inlineData']['mimeType'], 'image/png')

    def test_actual_image_block_is_sent_to_openai_compat_when_no_gemini_or_claude_key(self):
        response = Mock()
        response.json.return_value = {'model': 'deepseek-v4-pro', 'choices': [{'message': {'content': '可读M22-000395，疑似边缘破损，根因未确定'}}]}
        with patch.dict('os.environ', {}, clear=True), \
                patch.object(image_reader.llm, 'api_key', return_value='fixture'), \
                patch.object(image_reader.requests, 'post', return_value=response) as post:
            value = image_reader.inspect(b'fixture-image')
        self.assertTrue(value['visual_complete'])
        body = post.call_args.kwargs['json']
        self.assertEqual(body['model'], 'deepseek-v4-pro')
        self.assertEqual(body['messages'][1]['content'][1]['type'], 'image_url')
        self.assertTrue(body['messages'][1]['content'][1]['image_url']['url'].startswith('data:image/jpeg;base64,'))

    def test_custom_question_enables_thinking_and_high_precision_extraction(self):
        response = Mock()
        response.json.return_value = {'model': 'deepseek-v4-pro', 'choices': [{'message': {'content': '| 序号 | 测值 |\n|---|---|\n| 1 | 65.2 |'}}]}
        with patch.dict('os.environ', {}, clear=True), \
                patch.object(image_reader.llm, 'api_key', return_value='fixture'), \
                patch.object(image_reader.requests, 'post', return_value=response) as post:
            value = image_reader.inspect(b'\x89PNG\r\n\x1a\nfixture', question='逐行提取图中手写表格所有数字')
        self.assertTrue(value['visual_complete'])
        body = post.call_args.kwargs['json']
        self.assertEqual(body['thinking'], {'type': 'enabled'})
        self.assertEqual(body['max_tokens'], 8192)
        self.assertEqual(body['messages'][1]['content'][0]['text'], '逐行提取图中手写表格所有数字')
        self.assertTrue(body['messages'][1]['content'][1]['image_url']['url'].startswith('data:image/png;base64,'))

    def test_blind_model_apology_cannot_claim_visual_completion(self):
        blind = Mock()
        blind.json.return_value = {'model': 'deepseek-v4-pro', 'choices': [{'message': {'content': '无法读取到图片内容，图片未能成功加载 / 显示'}}]}
        with patch.dict('os.environ', {}, clear=True), \
                patch.object(image_reader.llm, 'api_key', return_value='fixture'), \
                patch.object(image_reader.requests, 'post', return_value=blind):
            result = image_reader.inspect(b'image')
        self.assertFalse(result['visual_complete'])

    def test_failed_request_or_empty_output_cannot_claim_visual_completion(self):
        response = Mock()
        response.json.return_value = {'choices': [{'message': {'content': ''}}]}
        with patch.dict('os.environ', {}, clear=True), \
                patch.object(image_reader.llm, 'api_key', return_value='fixture'), \
                patch.object(image_reader.requests, 'post', side_effect=[requests.Timeout(), response]):
            self.assertFalse(image_reader.inspect(b'image')['visual_complete'])
            self.assertFalse(image_reader.inspect(b'image')['visual_complete'])


if __name__ == '__main__':
    unittest.main()
