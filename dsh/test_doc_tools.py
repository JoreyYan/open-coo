"""SOAI's Feishu doc writing: section edits in Wiki pages, append, create, read-back and the permission tier."""
import unittest
from unittest.mock import patch, Mock
from business import coo_agent  # noqa: F401  puts coo/ on the import path
import doc_tools
import policy
import identity


def heading(level, text):
    return {'block_type': level + 2, f'heading{level}': {'elements': [{'text_run': {'content': text}}]}}


def para(text):
    return {'block_type': 2, 'text': {'elements': [{'text_run': {'content': text}}]}}


MEETING = [heading(1, '周一例会 2026.10.26'), heading(2, '采购'), para('钱立新'), heading(2, 'SOAI 统筹'),
           para('旧清单 1'), para('旧清单 2'), heading(2, '品质'), para('冯岩')]


class FakeFeishu:
    """Routes doc API calls by path and records them in order."""

    def __init__(self, children, raw='', fail=None):
        self.children, self.raw, self.fail, self.calls = children, raw, fail or set(), []

    def __call__(self, method, url, headers=None, timeout=None, json=None, **kwargs):
        path = url.split('open-apis', 1)[-1]
        self.calls.append((method, path.split('?')[0], json))
        data = {}
        if '/wiki/v2/spaces/get_node' in path:
            data = {'node': {'obj_type': 'sheet' if 'SHEETWIKI' in path else 'docx', 'obj_token': 'DOC'}}
        elif path.endswith('/blocks/convert'):
            data = {'first_level_block_ids': ['n1', 'n2'],
                    'blocks': [{'block_id': 'n1', 'block_type': 4, 'parent_id': ''}, {'block_id': 'n2', 'block_type': 2, 'parent_id': ''}]}
        elif '/children?' in path and method == 'GET':
            data = {'items': self.children, 'has_more': False}
        elif path.endswith('/raw_content'):
            data = {'content': self.raw}
        elif path.endswith('/docx/v1/documents') and method == 'POST':
            data = {'document': {'document_id': 'NEWDOC'}}
        elif path.endswith('/sheets/v3/spreadsheets') and method == 'POST':
            data = {'spreadsheet': {'spreadsheet_token': 'NEWSHEET', 'url': 'https://example.feishu.cn/sheets/NEWSHEET'}}
        elif path.endswith('/sheets/query') and method == 'GET':
            data = {'sheets': [{'sheet_id': 'sh001', 'title': 'Sheet1'}]}
        elif path.endswith('/metas/batch_query'):
            data = {'metas': [{'url': 'https://example.feishu.cn/docx/NEWDOC'}]}
        elif path.startswith('/docx/v1/documents/') and method == 'GET':
            data = {'document': {'title': '周一例会 2026.10.26'}}
        failed = any(word in path for word in self.fail)
        response = Mock(status_code=200)
        response.json.return_value = {'code': 99991672 if failed else 0, 'msg': 'denied' if failed else 'ok', 'data': data}
        return response

    def kinds(self):
        return [(m, p.rsplit('/', 1)[-1]) for m, p, _ in self.calls if m != 'GET']


class DocEditTests(unittest.TestCase):
    def run_with(self, fake, func, *args):
        with patch.object(doc_tools.requests, 'request', side_effect=fake), patch.object(doc_tools.feishu, '_h', return_value={}):
            return func(*args)

    def test_a_wiki_section_gets_new_content_first_then_the_old_range_is_removed(self):
        fake = FakeFeishu(MEETING, raw='周一例会 SOAI 统筹 华远充电模块采购 → 郑子墨 67kW 11-3 前交付 3K')
        result = self.run_with(fake, doc_tools.edit, {'url': 'https://x.feishu.cn/wiki/WIKITOKEN', 'mode': 'section',
                                                     'section': 'SOAI统筹', 'markdown': '- 华远充电模块采购 → 郑子墨\n- 67kW 11-3 前交付 3K',
                                                     'summary': '更新 SOAI 统筹清单'})
        self.assertEqual(fake.kinds(), [('POST', 'convert'), ('POST', 'descendant'), ('DELETE', 'batch_delete')])
        convert = next(j for m, p, j in fake.calls if p.endswith('/convert'))
        self.assertTrue(convert['content'].startswith('## SOAI 统筹\n\n- 华远'), 'the original heading is kept')
        insert = next(j for m, p, j in fake.calls if p.endswith('/descendant'))
        self.assertEqual(insert['index'], 6, 'inserted after the old section, before 品质')
        self.assertTrue(all('parent_id' not in b for b in insert['descendants']))
        self.assertEqual(next(j for m, p, j in fake.calls if p.endswith('/batch_delete')), {'start_index': 3, 'end_index': 6})
        self.assertEqual((result['changed'], result['title']), ('「SOAI 统筹」一节', '周一例会 2026.10.26'))
        self.assertIn('告诉相关的人', result['note'])

    def test_a_missing_section_is_added_at_the_end_without_deleting_anything(self):
        fake = FakeFeishu(MEETING[:3], raw='SOAI 统筹 新的一节内容')
        result = self.run_with(fake, doc_tools.edit, {'url': 'https://x.feishu.cn/docx/DOC', 'mode': 'section', 'section': 'SOAI 统筹',
                                                     'markdown': '新的一节内容', 'summary': '新增'})
        self.assertEqual(next(j for m, p, j in fake.calls if p.endswith('/descendant'))['index'], 3)
        self.assertNotIn(('DELETE', 'batch_delete'), fake.kinds())
        self.assertEqual(result['changed'], '文末新增「SOAI 统筹」一节')

    def test_a_failed_insert_leaves_the_original_text(self):
        fake = FakeFeishu(MEETING, fail={'/descendant'})
        with self.assertRaisesRegex(RuntimeError, '99991672'):
            self.run_with(fake, doc_tools.edit, {'url': 'https://x.feishu.cn/docx/DOC', 'mode': 'replace_all', 'markdown': '全新正文',
                                                 'summary': '重写'})
        self.assertNotIn(('DELETE', 'batch_delete'), fake.kinds())

    def test_a_write_that_cannot_be_read_back_is_reported_as_failed(self):
        fake = FakeFeishu(MEETING, raw='没有新内容')
        with self.assertRaisesRegex(RuntimeError, '读回没有找到新内容'):
            self.run_with(fake, doc_tools.edit, {'url': 'https://x.feishu.cn/docx/DOC', 'mode': 'append', 'markdown': '追加的一行',
                                                 'summary': '追加'})

    def test_only_new_docs_and_wiki_pages_holding_one_can_be_edited(self):
        for url in ('https://x.feishu.cn/sheets/SHEET', 'https://x.feishu.cn/wiki/SHEETWIKI', 'https://evil.example.com/docx/DOC'):
            with self.assertRaises(ValueError):
                self.run_with(FakeFeishu(MEETING), doc_tools.edit, {'url': url, 'mode': 'append', 'markdown': 'x', 'summary': 'x'})

    def test_read_back_ignores_markdown_emphasis_links_and_tables(self):
        probe = doc_tools._probe('| a | b |\n|---|---|\n- **coo_decisions** 见 [文档](https://x.feishu.cn/docx/A) 2*15pcs')
        self.assertIn(probe, doc_tools._norm('coo_decisions 见 文档 2*15pcs'))

    def test_a_new_doc_is_readable_by_link_and_its_requester_can_manage_it(self):
        fake = FakeFeishu([], raw='周会文档 正文第一行')
        actor = identity.Actor(email='boss@example.invalid', name='老板', surface='feishu')
        result = self.run_with(fake, doc_tools.create, {'title': '周会文档', 'markdown': '正文第一行',
                                                       'folder_url': 'https://x.feishu.cn/drive/folder/FOLDER'}, actor)
        create = next(j for m, p, j in fake.calls if m == 'POST' and p.endswith('/docx/v1/documents'))
        self.assertEqual(create, {'title': '周会文档', 'folder_token': 'FOLDER'})
        self.assertEqual(next(j for m, p, j in fake.calls if p.endswith('/descendant'))['index'], 0)
        self.assertEqual(next(j for m, p, j in fake.calls if m == 'PATCH')['link_share_entity'], 'tenant_readable')
        self.assertEqual(next(j for m, p, j in fake.calls if p.endswith('/members'))['member_id'], 'boss@example.invalid')
        self.assertEqual(result['url'], 'https://example.feishu.cn/docx/NEWDOC')

    def test_create_sheet_writes_rows_and_sets_company_permissions(self):
        fake = FakeFeishu([])
        actor = identity.Actor(email='boss@example.invalid', name='老板', surface='feishu')
        result = self.run_with(fake, doc_tools.create_sheet, {
            'title': '五端口辅源78颗测试数据',
            'sheet_title': '测试记录',
            'rows': [['序号', 'Lx', '结果'], [1, 65.2, 'PASS'], [2, 65.4, 'PASS']],
        }, actor)
        self.assertTrue(result['ok'])
        self.assertEqual(result['url'], 'https://example.feishu.cn/sheets/NEWSHEET')
        self.assertEqual((result['rows_written'], result['cols_written']), (3, 3))
        put_call = next(j for m, p, j in fake.calls if m == 'PUT' and p.endswith('/values'))
        self.assertEqual(put_call['valueRange']['range'], 'sh001!A1:C3')
        self.assertEqual(len(put_call['valueRange']['values']), 3)
        self.assertEqual(policy.tier_of('create_feishu_sheet'), 'identified')
        self.assertEqual(doc_tools._col_letter(27), 'AA')

    def test_editing_needs_a_known_colleague_and_a_feishu_doc_link(self):
        known = identity.Actor(email='boss@example.invalid', name='老板', surface='feishu')
        anonymous = identity.Actor(surface='feishu')
        self.assertTrue(policy.allowed('edit_feishu_doc', {'url': 'https://x.feishu.cn/wiki/W'}, known)[0])
        self.assertFalse(policy.allowed('edit_feishu_doc', {'url': 'https://x.feishu.cn/wiki/W'}, anonymous)[0])
        self.assertFalse(policy.allowed('edit_feishu_doc', {'url': 'https://example.com/docx/W'}, known)[0])
        self.assertTrue(policy.allowed('create_feishu_doc', {'title': 't', 'markdown': 'm'}, known)[0])
        self.assertIn('edit_feishu_doc', {t['name'] for t in coo_agent.TOOLS})


if __name__ == '__main__':
    unittest.main()
