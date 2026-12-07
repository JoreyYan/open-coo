"""Original-image document writes use Feishu's media protocol and survive uncertain receipts."""
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import uuid

from PIL import Image
import requests

from business import coo_agent  # noqa: F401 puts coo/ on the import path
import doc_images


BASE = 'https://fixture-project.supabase.co'
SOURCE = BASE + '/storage/v1/object/public/quality/first.png'
DOC = 'https://company.feishu.cn/docx/DOC'
SECTION = '四、现象与证据'


def picture(color='red'):
    output = io.BytesIO()
    Image.new('RGB', (3, 2), color).save(output, format='PNG')
    return output.getvalue()


def heading(block_id, name):
    return {'block_id': block_id, 'block_type': 4, 'heading2': {'elements': [{'text_run': {'content': name}}]}}


class Response:
    def __init__(self, *, value=None, data=b'', status=200, headers=None, chunks=None):
        self.value, self.data, self.status_code = value, data, status
        self.headers = headers if headers is not None else {'Content-Length': str(len(data))}
        self.chunks = chunks

    def json(self):
        return self.value

    def iter_content(self, size):
        yield from (self.chunks if self.chunks is not None else (self.data[i:i + size] for i in range(0, len(self.data), size)))

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


class FeishuProtocol:
    """HTTP-shaped fake retaining remote effects even when their responses are lost."""
    def __init__(self):
        self.blocks = [heading('Evidence', SECTION),
                       {'block_id': 'OriginalText', 'block_type': 2, 'text': {'elements': [{'text_run': {'content': '他人原有文字'}}]}},
                       heading('Analysis', '五、原因分析')]
        self.original = copy.deepcopy(self.blocks)
        self.sources = {SOURCE: picture(), SOURCE.replace('first', 'second'): picture('blue')}
        self.media, self.writes, self.reads = {}, [], []
        self.lose, self.source_response, self.media_response = None, None, None
        self.during_upload = None
        self.revision = 11
        self.before_create = None
        self.before_patch = None

    def request(self, method, url, *, json=None, **kwargs):
        parsed = urlsplit(url)
        path = parsed.path.split('/open-apis', 1)[1]
        if method == 'GET':
            self.reads.append((url, kwargs))
            if path.startswith('/wiki/v2/spaces/get_node'):
                data = {'node': {'obj_type': 'docx', 'obj_token': 'DOC'}}
            elif path.endswith('/blocks/DOC/children'):
                data = {'items': copy.deepcopy(self.blocks), 'has_more': False}
            elif path == '/docx/v1/documents/DOC':
                data = {'document': {'document_id': 'DOC', 'revision_id': self.revision}}
            else:
                block_id = path.rsplit('/', 1)[1]
                found = next((b for b in self.blocks if b['block_id'] == block_id), {})
                data = {'block': copy.deepcopy(found)}
            return Response(value={'code': 0, 'data': data})
        self.writes.append((method, path, copy.deepcopy(json), kwargs))
        assert kwargs.get('allow_redirects') is False
        client_token = parse_qs(parsed.query)['client_token'][0]
        assert str(uuid.UUID(client_token)) == client_token
        if method == 'POST' and path.endswith('/children'):
            if self.before_create:
                self.before_create()
            if int(parse_qs(parsed.query)['document_revision_id'][0]) != self.revision:
                return Response(value={'code': 1770003, 'msg': 'revision mismatch'})
            assert json['children'][0] == {'block_type': 27, 'image': {}}
            assert json['children'][1]['block_type'] == 2
            children = copy.deepcopy(json['children'])
            for child in children:
                child['block_id'] = 'Block' + str(len(self.blocks) + 1)
                self.blocks.insert(json['index'] + children.index(child), child)
            data = {'children': copy.deepcopy(children)}
            self.revision += 1
            self._lost('create')
        elif method == 'PATCH':
            if self.before_patch:
                self.before_patch()
            if int(parse_qs(parsed.query)['document_revision_id'][0]) != self.revision:
                return Response(value={'code': 1770003, 'msg': 'revision mismatch'})
            block = next(b for b in self.blocks if b['block_id'] == path.rsplit('/', 1)[1])
            block['image'] = copy.deepcopy(json['replace_image'])
            data = {'block': copy.deepcopy(block)}
            self.revision += 1
            self._lost('replace')
        else:
            raise AssertionError((method, path))
        return Response(value={'code': 0, 'data': data})

    def post(self, url, **kwargs):
        assert url.endswith('/drive/v1/medias/upload_all')
        assert kwargs['allow_redirects'] is False
        assert kwargs['headers'] == {'Authorization': 'Bearer fixture-token'}
        fields = kwargs['data']
        assert fields['parent_type'] == 'docx_image'
        assert json.loads(fields['extra']) == {'drive_route_token': 'DOC'}
        assert any(b['block_id'] == fields['parent_node'] and b['block_type'] == 27 for b in self.blocks)
        filename, data, mime = kwargs['files']['file']
        assert str(len(data)) == fields['size']
        assert filename == fields['file_name'] and mime == 'image/png'
        assert 'Content-Type' not in kwargs['headers'], 'requests must set the multipart boundary'
        self.writes.append(('UPLOAD', url, data, kwargs))
        token = 'Media' + str(len(self.media) + 1)
        self.media[token] = data
        if self.during_upload:
            callback, self.during_upload = self.during_upload, None
            callback()
        self._lost('upload')
        return Response(value={'code': 0, 'data': {'file_token': token}})

    def get(self, url, **kwargs):
        self.reads.append((url, kwargs))
        assert kwargs['allow_redirects'] is False and kwargs['stream'] is True
        if url.startswith(BASE):
            assert not kwargs.get('headers'), 'ERP image downloads must not receive Feishu or Supabase credentials'
            return self.source_response or Response(data=self.sources[url], headers={'Content-Type': 'application/octet-stream'})
        assert kwargs['headers'] == {'Authorization': 'Bearer fixture-token'}
        token = urlsplit(url).path.split('/')[-2]
        return self.media_response or Response(data=self.media[token])

    def _lost(self, stage):
        if self.lose == stage:
            self.lose = None
            raise requests.Timeout('fixture lost response after remote commit')


class DocumentImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fake = FeishuProtocol()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {'SUPABASE_URL': BASE, 'SOAI_DSH_STATE': self.temp.name}).start()
        patch.object(doc_images.feishu, 'token', return_value='fixture-token').start()
        patch.object(doc_images.doc_tools.feishu, '_h', return_value={'Authorization': 'Bearer fixture-token'}).start()
        patch.object(doc_images.requests, 'request', side_effect=self.fake.request).start()
        patch.object(doc_images.requests, 'post', side_effect=self.fake.post).start()
        patch.object(doc_images.requests, 'get', side_effect=self.fake.get).start()
        self.args = {'url': DOC, 'section': SECTION, 'images': [{'url': SOURCE, 'caption': '实物原图'}], 'summary': '补充原图证据'}

    def insert(self, **changes):
        return doc_images.insert({**self.args, **changes})

    def test_original_bytes_are_embedded_in_section_and_verified_retries_do_not_write_again(self):
        result = self.insert(images=[{'url': SOURCE, 'caption': '实物原图'}, {'url': SOURCE.replace('first', 'second')}])
        self.assertTrue(result['verified'])
        self.assertEqual([b['block_type'] for b in self.fake.blocks], [4, 2, 27, 2, 27, 2, 4])
        self.assertEqual([b for b in self.fake.blocks if b['block_id'] in {'Evidence', 'OriginalText', 'Analysis'}], self.fake.original)
        self.assertEqual(list(self.fake.media.values()), list(self.fake.sources.values()))
        captions = [b for b in self.fake.blocks if b['block_type'] == 2 and b['block_id'] != 'OriginalText']
        for caption, receipt in zip(captions, result['images']):
            elements = caption['text']['elements']
            self.assertTrue(any(e['text_run'].get('text_element_style', {}).get('link', {}).get('url') == receipt['source_url'] for e in elements))
            visible = ''.join(e['text_run']['content'] for e in elements)
            self.assertIn('原始附件', visible)
            self.assertNotIn(receipt['sha256'], visible)
            self.assertNotIn(receipt['source_url'], visible)
        writes = len(self.fake.writes)
        again = self.insert(images=[{'url': SOURCE}, {'url': SOURCE.replace('first', 'second')}])
        self.assertTrue(all(r['reused'] for r in again['images']))
        self.assertEqual(len(self.fake.writes), writes)
        self.assertTrue(Path(self.temp.name, 'doc-images.sqlite').is_file())

    def test_wiki_is_resolved_and_no_section_means_append_without_touching_text(self):
        result = self.insert(url='https://company.feishu.cn/wiki/WIKI', section='')
        self.assertEqual(result['document_id'], 'DOC')
        self.assertEqual(self.fake.blocks[:3], self.fake.original)

    def test_unknown_or_repeated_section_never_creates_a_placeholder(self):
        for section in ('不存在', '重复'):
            if section == '重复':
                self.fake.blocks.extend([heading('H1', section), heading('H2', section)])
            with self.assertRaisesRegex(doc_images.DocImageError, '章节不存在或标题重复') as raised:
                self.insert(section=section)
            self.assertEqual(raised.exception.effect_state, 'not_started')
        self.assertEqual(self.fake.writes, [])

    def test_only_configured_public_storage_is_fetched_without_query_credentials_or_path_escape(self):
        forbidden = ['file:///C:/private.png', 'https://evil.invalid/storage/v1/object/public/x/y.png',
                     SOURCE + '?token=secret', SOURCE + '#fragment', SOURCE.replace('https://', 'https://user:password@'),
                     SOURCE.replace('/public/', '/sign/'), SOURCE.replace('quality/first.png', 'quality/%2e%2e/first.png'),
                     SOURCE.replace('quality/first.png', 'quality/%252e%252e/first.png'),
                     SOURCE.replace('.supabase.co', '.supabase.co.evil.invalid'),
                     SOURCE.replace('/quality/', '/quality\\'), 'http://127.0.0.1/storage/v1/object/public/a/x.png']
        for url in forbidden:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.insert(images=[{'url': url}])
        self.assertEqual(self.fake.reads, [])
        self.assertEqual(self.fake.writes, [])
        for base in ('https://127.0.0.1', 'https://localhost', 'https://host.local', 'http://fixture-project.supabase.co'):
            with patch.dict(os.environ, {'SUPABASE_URL': base}), self.assertRaises(ValueError):
                doc_images._source_url(base + '/storage/v1/object/public/a/x.png')

    def test_redirect_html_and_truncated_image_are_not_uploaded(self):
        responses = [Response(data=picture(), status=302),
                     Response(data=b'<html>not an image</html>', headers={'Content-Type': 'image/png'}),
                     Response(data=picture()[:-15], headers={'Content-Type': 'image/png'})]
        for response in responses:
            self.fake.source_response = response
            with self.assertRaises((ValueError, RuntimeError)):
                self.insert()
        self.assertEqual(self.fake.writes, [])

    def test_stream_limit_is_enforced_even_without_content_length(self):
        self.assertEqual(doc_images.MAX_BYTES, 20 * 1024 * 1024)
        self.fake.source_response = Response(chunks=[b'x' * 10, b'y' * 11], headers={})
        with patch.object(doc_images, 'MAX_BYTES', 20), self.assertRaisesRegex(doc_images.DocImageError, '超过20MiB'):
            self.insert()
        self.assertEqual(self.fake.writes, [])

    def test_unknown_create_is_not_reissued_after_reopening_its_durable_state(self):
        self.fake.lose = 'create'
        with self.assertRaises(doc_images.DocImageError) as raised:
            self.insert()
        self.assertEqual(raised.exception.effect_state, 'unknown')
        writes = len(self.fake.writes)
        with self.assertRaisesRegex(RuntimeError, '待核实.*creating'):
            self.insert()
        self.assertEqual(len(self.fake.writes), writes)
        self.assertEqual(len([b for b in self.fake.blocks if b['block_type'] == 27]), 1)

    def test_unknown_upload_is_not_repeated_and_a_matching_manually_attached_image_can_be_read_back(self):
        self.fake.lose = 'upload'
        with self.assertRaisesRegex(RuntimeError, '上传结果未知'):
            self.insert()
        writes = len(self.fake.writes)
        with self.assertRaisesRegex(RuntimeError, '待核实.*uploading'):
            self.insert()
        self.assertEqual(len(self.fake.writes), writes)
        block = next(b for b in self.fake.blocks if b['block_type'] == 27)
        block['image']['token'] = next(iter(self.fake.media))
        self.assertTrue(self.insert()['verified'])
        self.assertEqual(len(self.fake.writes), writes)

    def test_unknown_replace_is_resolved_by_token_and_hash_without_resending_a_patch(self):
        self.fake.lose = 'replace'
        with self.assertRaises(doc_images.DocImageError) as raised:
            self.insert()
        self.assertEqual(raised.exception.effect_state, 'unknown')
        writes = len(self.fake.writes)
        result = self.insert()
        self.assertTrue(result['images'][0]['reused'])
        self.assertEqual(len(self.fake.writes), writes)

    def test_concurrent_request_does_not_duplicate_an_upload_in_progress(self):
        def concurrent():
            with self.assertRaisesRegex(RuntimeError, '待核实.*uploading'):
                self.insert()
        self.fake.during_upload = concurrent
        self.assertTrue(self.insert()['verified'])
        self.assertEqual([w[0] for w in self.fake.writes], ['POST', 'UPLOAD', 'PATCH'])

    def test_hash_mismatch_is_not_success_and_later_readback_recovers_without_writing(self):
        self.fake.media_response = Response(data=picture('green'))
        with self.assertRaisesRegex(RuntimeError, 'SHA-256 不一致'):
            self.insert()
        writes = len(self.fake.writes)
        self.fake.media_response = None
        self.assertTrue(self.insert()['verified'])
        self.assertEqual(len(self.fake.writes), writes)

    def test_source_replacement_or_document_image_edits_are_preserved_and_reported(self):
        self.insert()
        writes = len(self.fake.writes)
        self.fake.sources[SOURCE] = picture('green')
        with self.assertRaisesRegex(doc_images.DocImageError, '原图内容已经变化') as raised:
            self.insert()
        self.assertEqual(raised.exception.effect_state, 'not_started')
        self.fake.sources[SOURCE] = picture()
        block = next(b for b in self.fake.blocks if b['block_type'] == 27)
        block['image']['token'] = 'SomeoneElsesImage'
        with self.assertRaisesRegex(RuntimeError, '未覆盖他人修改'):
            self.insert()
        block['image'] = {}
        with self.assertRaisesRegex(RuntimeError, '图片块已清空'):
            self.insert()
        self.assertEqual(len(self.fake.writes), writes)

    def test_a_failed_retry_read_preserves_unknown_effect_state_without_new_http_writes(self):
        self.fake.lose = 'replace'
        with self.assertRaises(doc_images.DocImageError):
            self.insert()
        writes = len(self.fake.writes)
        self.fake.media_response = Response(status=503)
        with self.assertRaises(doc_images.DocImageError) as raised:
            self.insert()
        self.assertEqual(raised.exception.effect_state, 'unknown')
        self.assertEqual(len(self.fake.writes), writes)

    def test_stale_revision_does_not_insert_at_an_index_changed_by_another_editor(self):
        self.fake.before_create = lambda: setattr(self.fake, 'revision', self.fake.revision + 1)
        with self.assertRaisesRegex(doc_images.DocImageError, 'revision mismatch'):
            self.insert()
        self.assertEqual(self.fake.blocks, self.fake.original)

    def test_an_image_edited_during_upload_is_not_overwritten(self):
        def edit():
            block = next(b for b in self.fake.blocks if b['block_type'] == 27)
            block['image']['token'] = 'OtherEditorImage'
            self.fake.revision += 1
        self.fake.during_upload = edit
        with self.assertRaisesRegex(doc_images.DocImageError, '未覆盖他人修改'):
            self.insert()
        self.assertEqual([write[0] for write in self.fake.writes], ['POST', 'UPLOAD'])
        self.assertEqual(next(b for b in self.fake.blocks if b['block_type'] == 27)['image']['token'], 'OtherEditorImage')

    def test_revision_guard_protects_an_image_changed_after_the_final_empty_block_read(self):
        def edit():
            block = next(b for b in self.fake.blocks if b['block_type'] == 27)
            block['image']['token'] = 'OtherEditorImage'
            self.fake.revision += 1
        self.fake.before_patch = edit
        with self.assertRaisesRegex(doc_images.DocImageError, 'revision mismatch'):
            self.insert()
        self.assertEqual(next(b for b in self.fake.blocks if b['block_type'] == 27)['image']['token'], 'OtherEditorImage')

    def test_reordered_or_moved_images_are_not_reported_as_the_requested_section(self):
        images = [{'url': SOURCE}, {'url': SOURCE.replace('first', 'second')}]
        self.insert(images=images)
        writes = len(self.fake.writes)
        with self.assertRaisesRegex(doc_images.DocImageError, '顺序或章节不符'):
            self.insert(images=list(reversed(images)))
        moved = self.fake.blocks[2:4]
        del self.fake.blocks[2:4]
        self.fake.blocks.extend(moved)
        with self.assertRaisesRegex(doc_images.DocImageError, '顺序或章节不符'):
            self.insert(images=images)
        self.assertEqual(len(self.fake.writes), writes)

    def test_creation_slots_are_paced_across_reopened_connections(self):
        now = [1000.0]
        times = []
        def advance(duration):
            now[0] += duration
        with patch.object(doc_images.time, 'time', side_effect=lambda: now[0]), patch.object(doc_images.time, 'sleep', side_effect=advance):
            for _ in range(4):
                db = doc_images._database()
                try:
                    doc_images._pace_create(db)
                    times.append(now[0])
                finally:
                    db.close()
        self.assertTrue(all(b - a >= 1 / 3 for a, b in zip(times, times[1:])))

    def test_read_only_receipt_recovers_completed_replace_and_preserves_request_identity(self):
        self.fake.lose = 'replace'
        with self.assertRaises(doc_images.DocImageError):
            self.insert()
        writes = len(self.fake.writes)
        request = {key: value for key, value in self.args.items() if key != 'summary'}
        result = doc_images.receipt(request)
        self.assertTrue(result['verified'])
        self.assertEqual((result['url'], result['section']), (DOC, SECTION))
        self.assertEqual([r['source_url'] for r in result['images']], [SOURCE])
        self.assertTrue(all(r['verified'] and r['sha256'] and r['block_id'] and r['file_token'] for r in result['images']))
        self.assertEqual(len(self.fake.writes), writes)

    def test_read_only_receipt_keeps_missing_and_unuploaded_images_pending_without_remote_writes(self):
        request = {key: value for key, value in self.args.items() if key != 'summary'}
        missing = doc_images.receipt(request)
        self.assertFalse(missing['verified'])
        self.assertEqual(missing['state'], 'pending')
        self.assertEqual(self.fake.writes, [])
        self.fake.lose = 'upload'
        with self.assertRaises(doc_images.DocImageError):
            self.insert()
        writes = len(self.fake.writes)
        pending = doc_images.receipt(request)
        self.assertFalse(pending['verified'])
        self.assertEqual(pending['state'], 'pending')
        self.assertEqual(len(self.fake.writes), writes)

    def test_reused_image_does_not_silently_accept_a_different_caption_or_target_section(self):
        self.insert()
        writes = len(self.fake.writes)
        with self.assertRaisesRegex(doc_images.DocImageError, '图注内容与本次要求不符') as raised:
            self.insert(images=[{'url': SOURCE, 'caption': '不是原来的图注'}])
        self.assertEqual(raised.exception.effect_state, 'not_started')
        with self.assertRaisesRegex(doc_images.DocImageError, '其他章节位置') as raised:
            self.insert(section='五、原因分析')
        self.assertEqual(raised.exception.effect_state, 'not_started')
        self.assertEqual(len(self.fake.writes), writes)
        result = doc_images.receipt({'url': DOC, 'section': SECTION,
                                     'images': [{'url': SOURCE, 'caption': '不是原来的图注'}]})
        self.assertFalse(result['verified'])
        self.assertEqual(len(self.fake.writes), writes)

    def test_partial_batch_and_unconfirmed_position_remain_unknown_on_later_reads(self):
        second = SOURCE.replace('first', 'second')
        self.fake.sources[second] = b'not an image'
        with self.assertRaises(doc_images.DocImageError) as raised:
            self.insert(images=[{'url': SOURCE}, {'url': second}])
        self.assertEqual(raised.exception.effect_state, 'unknown')
        writes = len(self.fake.writes)
        self.fake.source_response = Response(status=503)
        with self.assertRaises(doc_images.DocImageError) as raised:
            self.insert(images=[{'url': SOURCE}, {'url': second}])
        self.assertEqual(raised.exception.effect_state, 'unknown')
        self.assertEqual(len(self.fake.writes), writes)

    def test_media_redirect_is_not_followed_or_marked_verified(self):
        self.fake.media_response = Response(data=picture(), status=302, headers={'Location': 'https://evil.invalid/leak'})
        with self.assertRaisesRegex(RuntimeError, '不跟随重定向'):
            self.insert()
        writes = len(self.fake.writes)
        self.fake.media_response = None
        self.assertTrue(self.insert()['verified'])
        self.assertEqual(len(self.fake.writes), writes)


if __name__ == '__main__':
    unittest.main()
