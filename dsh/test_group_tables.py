"""list_group_tables: 本群发过的表格候选 + 置顶动作时间,以及它按"就地群"取数、登记在只读档。"""
import json
import unittest
from unittest.mock import patch
from business import coo_agent  # noqa: F401  puts coo/ on the import path
import group_tables
import policy
import identity

SHEET = 'https://example.feishu.cn/sheets/X2UfsPUEehwCEUtYBTScuoLCnmc?sheet=1ATuh2'
BASE = 'https://example.feishu.cn/base/BaseFixtureToken0000000000?table=tblFixture01'


def msg(ts, text, sender='ou_sun', kind='text', sender_type='user'):
    return {'create_time': str(ts * 1000), 'msg_type': kind,
            'sender': {'id': sender, 'sender_type': sender_type},
            'body': {'content': json.dumps({'text': text}, ensure_ascii=False)}}


class ExtractTest(unittest.TestCase):
    def test_people_posted_sheet_ranks_before_bot_posted_base(self):
        rows, pinned = group_tables.extract([
            msg(1795000000, f'<p>{SHEET}</p>'),
            {'create_time': '1795500000000', 'msg_type': 'system', 'sender': {},
             'body': {'content': '{"template":"{name} clipped content to top."}'}},
            msg(1795600000, f'已写进 {BASE}', sender='cli_bot', sender_type='app'),
            msg(1795700000, f'再发一次 {BASE}', sender='cli_bot', sender_type='app'),
        ])
        self.assertEqual([r['kind'] for r in rows], ['sheets', 'base'])
        self.assertTrue(rows[0]['posted_by_people'])
        self.assertFalse(rows[1]['posted_by_people'])
        self.assertEqual(rows[1]['times'], 2)
        self.assertEqual(rows[0]['type'], '电子表格')
        self.assertTrue(pinned)
        self.assertNotIn('_ts', rows[0])

    def test_year_boundary_uses_timestamp_not_month_day_text(self):
        dec, jan = 1798646400, 1798819200   # 2026-12-31 / 2027-01-02 北京时间
        rows, _ = group_tables.extract([msg(jan, SHEET), msg(dec, BASE)])
        self.assertEqual(rows[0]['kind'], 'sheets')

    def test_no_links(self):
        self.assertEqual(group_tables.extract([msg(1, '在吗')]), ([], ''))


class ToolTest(unittest.TestCase):
    def test_registered_read_tier_and_uses_current_chat(self):
        self.assertEqual(policy.tier_of('list_group_tables'), 'group_scoped')
        seen = {}

        def fake_messages(chat_id, **kw):
            seen['chat'] = chat_id
            return [msg(1795000000, SHEET)]
        with patch.object(group_tables.feishu, 'messages', fake_messages), \
                patch.object(group_tables, '_title', lambda k, t: 'PMC 主出货排程表'):
            out = group_tables.list_tables('oc_delivery')
        self.assertEqual(seen['chat'], 'oc_delivery')
        self.assertEqual(out['tables'][0]['title'], 'PMC 主出货排程表')
        self.assertIn('先把候选链接发给对方确认', out['note'])

    def test_needs_chat(self):
        self.assertIn('error', group_tables.list_tables(''))


if __name__ == '__main__':
    unittest.main()
