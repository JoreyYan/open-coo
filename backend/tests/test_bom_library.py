import copy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bom_library_api as api

PRODUCTS = [{'record_id': 'p1', 'name': 'Product A', 'part_no': 'PN-1'}]
POSITIONS = [{'id': 1, 'product_name': 'Product A', 'product_feishu_id': 'p1',
              'position_name': 'Core', 'unit_qty': 2, 'loss_rate': 0, 'self_procured': False}]
BINDINGS = [{'id': 2, 'position_id': 1, 'subitem_code': 'ZB-1', 'approval_status': '已承认', 'is_active': True},
            {'id': 3, 'position_id': 1, 'subitem_code': 'ZB-2', 'approval_status': '未送审', 'is_active': True}]
MATERIALS = [{'code': 'ZB-1', 'name': 'Core One', 'record_id': 'm1', 'maker': 'Factory', 'model': 'M1', 'unit': 'pcs'},
             {'code': 'ZB-2', 'name': 'Core Two', 'record_id': 'm2', 'maker': 'Factory', 'model': 'M2', 'unit': 'pcs'}]


def snapshot():
    row = api.build_snapshots(PRODUCTS, POSITIONS, BINDINGS, MATERIALS, [])[0]
    return {**row, 'revision': 1, 'audit': []}


class SnapshotTests(unittest.TestCase):
    def test_candidates_share_qty_and_do_not_invent_primary(self):
        row = snapshot()
        self.assertEqual(len(row['positions']), 1)
        self.assertEqual(row['positions'][0]['qty'], 2)
        self.assertEqual(len(row['positions'][0]['materials']), 2)
        self.assertIsNone(row['positions'][0]['primary_id'])
        self.assertFalse(row['positions'][0]['self_procured'])
        self.assertEqual(row['positions'][0]['loss_rate'], 0)
        self.assertEqual(row['positions'][0]['materials'][1]['state'], '待确认')

    def test_ambiguous_product_names_not_merged(self):
        products = PRODUCTS + [{**PRODUCTS[0], 'record_id': 'p2'}]
        positions = [{**POSITIONS[0], 'product_feishu_id': None}]
        rows = api.build_snapshots(products, positions, [], [], [])
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(len(r['positions']) for r in rows if r['source_key'].startswith('product:')), 0)
        self.assertEqual(sum(len(r['positions']) for r in rows if r['source_key'].startswith('legacy:')), 1)

    def test_explicit_product_id_wins_over_name(self):
        positions = [{**POSITIONS[0], 'product_name': 'old name'}]
        rows = api.build_snapshots(PRODUCTS, positions, [], [], [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['positions'][0]['id'], '1')

    def test_missing_or_duplicate_material_never_guessed(self):
        rows = api.build_snapshots(PRODUCTS, POSITIONS, BINDINGS, [MATERIALS[0], MATERIALS[0]], [])
        choices = rows[0]['positions'][0]['materials']
        self.assertTrue(all(m['material_record_id'] is None for m in choices))
        self.assertEqual(len(rows[0]['warnings']), 2)

    def test_empty_positions_and_missing_qty_preserved(self):
        rows = api.build_snapshots(PRODUCTS, [{**POSITIONS[0], 'unit_qty': None}], [], [], [])
        self.assertIsNone(rows[0]['positions'][0]['qty'])
        self.assertEqual(rows[0]['positions'][0]['materials'], [])
        self.assertIn('存在未绑定物料的位置', rows[0]['warnings'])

    def test_orphan_bindings_block_incomplete_copy(self):
        with self.assertRaises(ValueError):
            api.build_snapshots(PRODUCTS, [], BINDINGS, MATERIALS, [])

    def test_version_is_reference_only_and_raw_source_preserved(self):
        approval = {'id': 1, 'product_name': 'Product A', 'rev': 'V2', 'created_at': '2026-09-23'}
        row = api.build_snapshots(PRODUCTS, POSITIONS, BINDINGS, MATERIALS, [approval])[0]
        self.assertEqual(row['source_revision'], 'V2')
        self.assertTrue(any('未提供' in w for w in row['warnings']))
        self.assertEqual(row['source_snapshot']['bindings'], BINDINGS)

    def test_add_uses_pending_and_does_not_mutate_source(self):
        row = snapshot()
        original = copy.deepcopy(row)
        material = {**MATERIALS[0], 'code': 'ZB-3', 'record_id': 'm3'}
        result = api.mutate_copy(row, {'action': 'add', 'position_id': '1', 'note': 'trial'}, 'actor', material)
        self.assertEqual(row, original)
        self.assertEqual(result['positions'][0]['materials'][-1]['state'], '待确认')
        self.assertEqual(result['revision'], 2)
        self.assertEqual(result['audit'][-1]['by'], 'actor')
        self.assertNotIn('source_snapshot', result)

    def test_duplicate_including_inactive_is_rejected(self):
        row = snapshot(); row['positions'][0]['materials'][0]['state'] = '停用'
        with self.assertRaises(ValueError):
            api.mutate_copy(row, {'action': 'add', 'position_id': '1'}, 'actor', MATERIALS[0])

    def test_unconfirmed_cannot_be_primary_and_disabling_clears_primary(self):
        row = snapshot()
        with self.assertRaises(ValueError):
            api.mutate_copy(row, {'action': 'primary', 'position_id': '1', 'material_id': 'source:3'}, 'actor')
        patch_row = api.mutate_copy(row, {'action': 'primary', 'position_id': '1', 'material_id': 'source:2'}, 'actor')
        row.update(patch_row)
        changed = api.mutate_copy(row, {'action': 'state', 'state': '停用', 'position_id': '1', 'material_id': 'source:2'}, 'actor')
        self.assertIsNone(changed['positions'][0]['primary_id'])
        self.assertEqual(len(changed['audit']), 2)

    def test_import_is_insert_only_ignore_duplicates(self):
        sb = Mock(); query = sb.table.return_value
        query.upsert.return_value = query
        query.execute.return_value = SimpleNamespace(data=[])
        self.assertEqual(api.import_copies(sb, [snapshot()], 'actor'), 0)
        sb.table.assert_called_once_with('bom_library')
        self.assertTrue(query.upsert.call_args.kwargs['ignore_duplicates'])
        self.assertEqual(query.upsert.call_args.kwargs['on_conflict'], 'source_key')
        query.update.assert_not_called()

    def test_fingerprint_detects_changed_usage(self):
        first = snapshot(); second = copy.deepcopy(first)
        second['positions'][0]['qty'] = 3
        self.assertNotEqual(api.fingerprint([first]), api.fingerprint([second]))

    def test_pagination_reads_beyond_500(self):
        sb = Mock(); q = sb.table.return_value
        for name in ('select', 'order', 'range'):
            getattr(q, name).return_value = q
        q.execute.side_effect = [SimpleNamespace(data=[{'id': i} for i in range(500)]), SimpleNamespace(data=[{'id': 500}])]
        self.assertEqual(len(api.all_rows(sb, 'bom_position')), 501)
        q.range.assert_any_call(500, 999)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__); app.register_blueprint(api.library_bp)
        self.client = app.test_client()

    def test_no_auth_cannot_read_or_write(self):
        with patch.object(api, 'identity', side_effect=PermissionError('login')), patch.object(api, 'sb_client') as sb:
            self.assertEqual(self.client.get('/api/erp/bom-library/list').status_code, 401)
            self.assertEqual(self.client.post('/api/erp/bom-library/import', json={}).status_code, 401)
            sb.assert_not_called()

    def test_changed_source_prevents_import(self):
        with patch.object(api, 'identity', return_value='actor'), patch.object(api, 'sb_client'), \
                patch.object(api, 'source_snapshots', return_value=[snapshot()]), patch.object(api, 'import_copies') as write:
            self.assertEqual(self.client.post('/api/erp/bom-library/import', json={'fingerprint': 'stale'}).status_code, 409)
            write.assert_not_called()

    def test_stale_revision_prevents_write(self):
        with patch.object(api, 'identity', return_value='actor'), patch.object(api, 'sb_client') as sb, \
                patch.object(api, 'get_library', return_value=snapshot()):
            response = self.client.post('/api/erp/bom-library/x/change', json={'revision': 0})
            self.assertEqual(response.status_code, 409)
            sb.return_value.table.assert_not_called()

    def test_concurrent_revision_conflict(self):
        sb = Mock(); q = sb.table.return_value
        q.update.return_value = q; q.eq.return_value = q; q.execute.return_value = SimpleNamespace(data=[])
        with patch.object(api, 'identity', return_value='actor'), patch.object(api, 'sb_client', return_value=sb), \
                patch.object(api, 'get_library', return_value=snapshot()):
            response = self.client.post('/api/erp/bom-library/x/change', json={
                'revision': 1, 'action': 'state', 'position_id': '1', 'material_id': 'source:2', 'state': '停用'})
            self.assertEqual(response.status_code, 409)
            sb.table.assert_called_once_with('bom_library')
            q.eq.assert_any_call('revision', 1)


if __name__ == '__main__':
    unittest.main()
