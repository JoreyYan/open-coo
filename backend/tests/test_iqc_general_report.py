"""The Dongci export follows company form QM-04040001C and keeps real samples."""
import sys
import unittest
from pathlib import Path
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from iqc_general_report import TEMPLATE, general_iqc_report


class GeneralReportTests(unittest.TestCase):
    def inspection(self):
        return {'id':'example','iqc_no':'IQC-EXAMPLE','material':'北磁磁芯','material_code':'ZB-000010',
                'supplier_name':'北磁','qty':512,'result':'完全合格','inspector':'original@example.invalid',
                'sampling':{'II|计量':{'n':13,'k':1.86},'II|计数':{'n':20}},
                'receiving_context':{'batch_number':'EXAMPLE-LOT'},
                'checks':[{'item':'外观','category':'外观','tol_type':'目视','pass':True},
                          {'item':'尺寸 A','category':'尺寸','nominal':'108.6','tol_type':'±值','tol_val':'0.5',
                           'samples':['108.5','108.6'],'vl':'II','judge':'计量'},
                          {'item':'Lx_2-3','category':'电气','nominal':'65.75','tol_type':'±%','tol_val':'2.5',
                           'samples':[str(65+i/100) for i in range(13)],'evidence_status':'supplier_report'}]}

    def test_form_keeps_company_sections_and_uses_planned_count(self):
        wb=load_workbook(general_iqc_report(self.inspection()))
        ws=wb.active
        values=[c.value for rr in ws for c in rr]
        # 表头公司名照模板原样保留(模板里印的是本公司全称,开源版里是占位)
        self.assertEqual(ws['A1'].value,load_workbook(TEMPLATE).active['A1'].value)
        self.assertEqual(ws['I3'].value,'文件编号：QM-04040001C')
        self.assertIn('MIL-STD-1916',ws['B8'].value)
        self.assertNotIn('GB2828',ws['B8'].value)
        self.assertEqual(ws['B7'].value,512)
        self.assertIn('13 PCS',ws['B5'].value)
        self.assertIn('特性项目',values)
        self.assertIn('尺寸(mm)',values)
        self.assertIn('EXAMPLE-LOT',' '.join(str(v) for v in values))
        self.assertEqual(ws['B15'].value,108.5)
        self.assertIsNone(ws['B17'].value)  # Never pad missing dimensions with made-up values.
        self.assertTrue(ws.sheet_properties.pageSetUpPr.fitToPage)

    def test_more_than_ten_items_use_form_continuation(self):
        insp=self.inspection()
        insp['checks']=[{'item':f'DCR {i}','category':'电气','samples':['10.5']} for i in range(11)]
        wb=load_workbook(general_iqc_report(insp))
        self.assertEqual(wb.sheetnames,['检验报告','检验报告续1'])
        self.assertEqual(wb.worksheets[1]['B22'].value,'DCR 10')
        self.assertEqual(wb.worksheets[1]['B26'].value,10.5)

    def test_source_fail_is_visible_without_rewriting_historical_disposition(self):
        insp=self.inspection()
        insp['checks'][-1]['sample_sources']=[{'identifier':'2409','record_id':'source','timestamp':'2026-08-28','overall':'FAIL'}]
        wb=load_workbook(general_iqc_report(insp))
        text=' '.join(str(c.value) for rr in wb.active for c in rr)
        self.assertIn('北磁厂测末次 FAIL：2409',text)
        self.assertIn('原记录：完全合格',text)

    def test_date_grouped_review_is_identified_in_existing_form(self):
        insp=self.inspection()
        insp['receiving_context']['dongci_measurement_import']={'association':'date_window','window_from':'2026-09-21','window_to':'2026-09-29'}
        wb=load_workbook(general_iqc_report(insp))
        text=' '.join(str(c.value) for rr in wb.active for c in rr)
        self.assertIn('IQC 数据复核（北磁厂测按时间归集）',text)
        self.assertIn('按时间归集，批次对应未核定',text)


if __name__=='__main__':
    unittest.main()
