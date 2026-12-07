"""Exercise document-image authorization and durable effect errors without company HTTP."""
from contextlib import ExitStack
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jsonschema import ValidationError

from business import BusinessTools, coo_agent, identity
import doc_images
import doc_tools
import policy
import worker


NAME = 'insert_feishu_doc_images'
READ_NAME = 'get_feishu_doc_images'
DOCUMENT = 'https://example.feishu.cn/docx/DocumentFixture'
SOURCE = 'https://storage.example.invalid/storage/v1/object/public/tech-docs/quality-issue/fixture/photo.png'


def binding():
    return {'email': 'operator@example.invalid', 'name': '验证人员', 'roles': [],
            'surface': 'erp', 'allow_send': False}


def arguments(**changes):
    return {'url': DOCUMENT, 'images': [{'url': SOURCE, 'caption': '现场原图'}],
            'summary': '将原图插入现象与证据', **changes}


class DocImageIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.http = self.stack.enter_context(patch('requests.sessions.Session.request',
            side_effect=AssertionError('Company HTTP is forbidden in document-image integration tests')))
        self.stack.enter_context(patch.object(coo_agent.llm, 'chat_with_tools',
            side_effect=AssertionError('The COO model loop must not run in these tests')))
        # The production worker exits after each request; isolate its header adapter in-process here.
        self.stack.enter_context(patch.object(identity, 'outbound_headers', identity.outbound_headers))
        previous = identity.current()
        self.addCleanup(lambda: identity.set_current(previous))

    def test_catalog_exposes_the_image_tool_and_rejects_model_supplied_identity(self):
        tools = BusinessTools(binding())
        definitions = [tool for tool in tools.catalog() if tool['name'] == NAME]
        self.assertEqual(len(definitions), 1)
        self.assertEqual(definitions[0]['inputSchema']['required'], ['url', 'images', 'summary'])
        self.assertFalse(definitions[0]['inputSchema']['additionalProperties'])
        with patch.object(doc_images, 'execute') as execute:
            with self.assertRaises(ValidationError):
                tools.execute(NAME, arguments(actor={'roles': ['admin']}))
            execute.assert_not_called()
        self.http.assert_not_called()

    def test_anonymous_policy_cannot_dispatch_document_images(self):
        actor = identity.Actor(surface='erp')
        self.assertFalse(policy.allowed(NAME, arguments(), actor)[0])
        with patch.object(doc_images, 'execute') as execute:
            result = coo_agent.run_tool(NAME, arguments(), {'actor': actor, 'surface': actor.surface})
            self.assertIn('error', result)
            execute.assert_not_called()
        self.http.assert_not_called()

    def test_identified_business_tools_dispatch_with_the_verified_actor(self):
        tools = BusinessTools(binding())
        expected = {'ok': True, 'verified': True, 'image_count': 1,
                    'images': [{'block_id': 'image-block', 'sha256': 'fixture-digest'}]}
        previous = identity.current()

        def insert(name, args, actor=None):
            self.assertEqual(name, NAME)
            self.assertEqual(args, arguments())
            self.assertIs(actor, tools.actor)
            self.assertIs(identity.current(), tools.actor)
            return expected

        with patch.object(doc_images, 'execute', side_effect=insert) as execute:
            self.assertEqual(tools.execute(NAME, arguments()), expected)
            execute.assert_called_once()
        self.assertIs(identity.current(), previous)
        self.http.assert_not_called()

    def test_foreign_local_and_untyped_document_targets_fail_before_dispatch(self):
        tools = BusinessTools(binding())
        for url in ('https://foreign.invalid/docx/DocumentFixture',
                    'https://example.feishu.cn.evil.invalid/docx/DocumentFixture',
                    'file:///C:/private/document', 'DocumentFixture'):
            with self.subTest(url=url), patch.object(doc_images, 'execute') as execute:
                self.assertIn('error', tools.execute(NAME, arguments(url=url)))
                execute.assert_not_called()
        self.http.assert_not_called()

    def test_readonly_image_receipt_is_catalogued_and_uses_the_document_permission(self):
        tools = BusinessTools(binding())
        definitions = [tool for tool in tools.catalog() if tool['name'] == READ_NAME]
        self.assertEqual(len(definitions), 1)
        self.assertNotIn('summary', definitions[0]['inputSchema'].get('required', []))
        args = arguments()
        args.pop('summary')
        expected = {'ok': True, 'verified': True, 'url': DOCUMENT,
                    'images': [{'source_url': SOURCE, 'block_id': 'existing-image'}]}
        with patch.object(doc_images, 'receipt', return_value=expected) as receipt:
            self.assertEqual(tools.execute(READ_NAME, args), expected)
            receipt.assert_called_once_with(args)
        for actor, target in ((identity.Actor(surface='erp'), DOCUMENT),
                              (tools.actor, 'https://foreign.invalid/docx/DocumentFixture')):
            with self.subTest(actor=actor.email, target=target), \
                    patch.object(doc_images, 'receipt') as receipt:
                self.assertFalse(policy.allowed(READ_NAME, {**args, 'url': target}, actor)[0])
                result = coo_agent.run_tool(READ_NAME, {**args, 'url': target}, {'actor': actor})
                self.assertIn('error', result)
                receipt.assert_not_called()
        self.http.assert_not_called()

    def test_worker_preserves_unknown_image_effect_without_an_http_attempt(self):
        error = doc_images.DocImageError('图片创建结果待核实', effect_state='unknown')
        with patch.object(doc_images, 'execute', side_effect=error):
            result = worker.execute({'operation': 'execute', 'name': NAME, 'arguments': arguments(),
                                     'binding': binding(), 'operation_id': 'image-operation-unknown'})
        self.assertFalse(result['ok'])
        self.assertEqual(result['effect_state'], 'unknown')
        self.assertIn('图片创建结果待核实', result['error'])
        self.http.assert_not_called()

    def test_worker_reports_prewrite_image_rejection_as_not_started(self):
        error = doc_images.DocImageError('原图不属于允许的来源', effect_state='not_started')
        with patch.object(doc_images, 'execute', side_effect=error):
            result = worker.execute({'operation': 'execute', 'name': NAME, 'arguments': arguments(),
                                     'binding': binding(), 'operation_id': 'image-operation-rejected'})
        self.assertFalse(result['ok'])
        self.assertEqual(result['effect_state'], 'not_started')
        self.http.assert_not_called()

    def test_failed_document_resolution_does_not_inherit_another_documents_pending_image(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
                'SOAI_DSH_STATE': directory, 'SUPABASE_URL': 'https://storage.example.invalid'}):
            db = doc_images._database()
            try:
                db.execute('INSERT INTO doc_image(document_id,source_url,sha256,phase,section) VALUES(?,?,?,?,?)',
                           ('OtherDocument', SOURCE, '0' * 64, 'creating', ''))
                db.commit()
            finally:
                db.close()
            with patch.object(doc_tools, '_document', side_effect=RuntimeError('Wiki解析失败')):
                with self.assertRaisesRegex(doc_images.DocImageError, 'Wiki解析失败') as raised:
                    doc_images.insert(arguments())
            self.assertEqual(raised.exception.effect_state, 'not_started')
        self.http.assert_not_called()

    def test_worker_keeps_an_attempted_write_unknown_even_without_an_error_receipt(self):
        def interrupted(name, args, actor=None):
            try:
                worker.requests.post('https://open.feishu.cn/open-apis/docx/v1/documents/fixture/blocks/fixture/children',
                                     json={'children': [{'block_type': 27, 'image': {}}]}, timeout=1)
            except AssertionError:
                raise RuntimeError('图片写入的响应没有返回') from None

        with patch.object(doc_images, 'execute', side_effect=interrupted):
            result = worker.execute({'operation': 'execute', 'name': NAME, 'arguments': arguments(),
                                     'binding': binding(), 'operation_id': 'image-operation-interrupted'})
        self.assertFalse(result['ok'])
        self.assertEqual(result['effect_state'], 'unknown')
        self.assertEqual(self.http.call_count, 1)

    def test_markdown_images_are_rejected_before_any_block_batch_is_inserted(self):
        # The image follows the first 30 converted blocks: all batches must be checked before writing.
        text_ids = ['text-' + str(index) for index in range(31)]
        converted = {'first_level_block_ids': [*text_ids, 'picture'], 'blocks': [
            *[{'block_id': block, 'block_type': 2, 'text': {}} for block in text_ids],
            {'block_id': 'picture', 'block_type': 27, 'image': {}}]}

        def call(method, path, **kwargs):
            self.assertEqual((method, path), ('POST', '/docx/v1/documents/blocks/convert'),
                             'a converted image must be rejected before inserting any preceding text batch')
            return converted

        with patch.object(doc_tools, '_call', side_effect=call) as request:
            with self.assertRaisesRegex(ValueError, NAME):
                doc_tools._insert('DocumentFixture', '正文\n\n![现场原图](' + SOURCE + ')', 0)
            request.assert_called_once()
        self.http.assert_not_called()


if __name__ == '__main__':
    unittest.main()
