import contextlib
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rd_purchase_api as rd
import generate_po_pdf_table as pdf


def query(data):
    q = Mock()
    for method in ('select', 'eq', 'in_', 'order', 'insert', 'update'):
        getattr(q, method).return_value = q
    q.execute.return_value = SimpleNamespace(data=data)
    return q


class RdPdfSpecTests(unittest.TestCase):
    def test_approval_snapshots_spec_by_rd_code(self):
        tables = {'rd_subitem': query([{'spec': '3UEW, 0.1×100'}]),
                  'erp_po': query([{'id': 'po1'}]), 'erp_po_item': query([])}
        sb = Mock(); sb.table.side_effect = tables.__getitem__
        with patch.object(rd, '_sb', return_value=sb), patch('po_draft_api._next_order_no', return_value='P1'), patch.object(rd, 'build_po_pdf'):
            rd.create_po_from_draft({'source': 'rd', 'rd_code': 'ZBR-000023', 'qty': 10, 'price': 2})
        tables['rd_subitem'].eq.assert_called_with('code', 'ZBR-000023')
        self.assertEqual(tables['erp_po_item'].insert.call_args.args[0]['model_spec'], '3UEW, 0.1×100')

    def test_legacy_pdf_fills_spec_without_overwriting_snapshot(self):
        tables = {'erp_po': query([{'id': 'p1', 'order_no': 'P1'}]),
                  'erp_po_item': query([{'rd_code': 'ZBR-1'}, {'rd_code': 'ZBR-2', 'model_spec': 'saved'}]),
                  'rd_subitem': query([{'code': 'ZBR-1', 'spec': 'legacy'}, {'code': 'ZBR-2', 'spec': 'new'}])}
        sb = Mock(); sb.table.side_effect = tables.__getitem__
        with patch.object(rd, '_sb', return_value=sb), patch.object(pdf, 'generate_po_pdf', return_value=b'pdf') as render:
            rd.build_po_pdf('p1', force=True)
        lines = render.call_args.args[0]['data']['record']['fields']['_pdf_lines']
        self.assertEqual([x['model_spec'] for x in lines], ['legacy', 'saved'])
        tables['erp_po_item'].update.assert_not_called()

    def rows(self, fields):
        with patch.object(pdf.SimpleDocTemplate, 'build') as build, contextlib.redirect_stdout(io.StringIO()):
            pdf.generate_po_pdf({'data': {'record': {'fields': fields}}}, Path('__no_assets__'))
        table = next(e for e in build.call_args.args[0] if isinstance(e, pdf.Table) and e._cellvalues[0][0] == '编码')
        return [[v.getPlainText() if isinstance(v, pdf.Paragraph) else v for v in row] for row in table._cellvalues]

    def test_pdf_model_column_preserves_commas_and_row_alignment(self):
        lines = [{'rd_code': 'ZBR-1', 'item_name': 'wire', 'model_spec': '3UEW, 0.1×100', 'maker_part_no': 'OTHER', 'qty': 10, 'unit_price': 2, 'amount': 22.6},
                 {'rd_code': 'ZBR-2', 'item_name': 'core', 'model_spec': 'PQ32', 'qty': 3, 'unit_price': 5, 'amount': 16.95}]
        rows = self.rows(rd._po_fields({'tax_rate': '0.13'}, lines))
        self.assertEqual([(r[0], r[3]) for r in rows[1:3]], [('ZBR-1', '3UEW, 0.1×100'), ('ZBR-2', 'PQ32')])
        self.assertEqual(rows[-1][12], '39.55')
        self.assertEqual(len(rows), 5)

    def test_rd_empty_spec_uses_part_number(self):
        rows = self.rows(rd._po_fields({'tax_rate': '0.13'}, [{'rd_code': 'ZBR-1', 'maker_part_no': 'PN1', 'qty': 1}]))
        self.assertEqual(rows[1][3], 'PN1')

    def test_feishu_existing_model_mapping_unchanged(self):
        with patch.object(pdf, '_resolve_zb_codes', return_value=['ZB-1']):
            rows = self.rows({'采购标的': 'core', '型号规格': 'PQ32', '数量': '1', '单价': '2'})
        self.assertEqual(rows[1][0], 'ZB-1')
        self.assertEqual(rows[1][3], 'PQ32')


if __name__ == '__main__':
    unittest.main()
