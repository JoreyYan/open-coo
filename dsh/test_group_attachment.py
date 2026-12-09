"""Read real encrypted office bytes and bounded image pages without external network access."""
from io import BytesIO
from pathlib import Path
import json
from unittest.mock import Mock, patch
import tempfile
import os
from zipfile import ZipFile
import xml.etree.ElementTree as ET
import unittest
import msoffcrypto
import xlrd
from openpyxl import Workbook
from openpyxl.drawing.image import Image as SheetImage
from PIL import Image
from business import coo_agent
import group_attachment


class AttachmentTests(unittest.TestCase):
    def test_ocr_failure_does_not_prevent_visual_provider_and_credit_failure_is_truthful(self):
        data=BytesIO();Image.new('RGB',(10,10),'white').save(data,format='PNG')
        message={'message_id':'om_image','chat_id':'oc_group','msg_type':'image','body':{'content':json.dumps({'image_key':'img_source'})}}
        source=Mock();source.json.return_value={'code':0,'data':{'items':[message]}}
        visual=Mock();visual.json.return_value={'success':True,'visual_complete':False,'error':'图片服务余额不足'}
        with patch.object(group_attachment.requests,'get',return_value=source), \
                patch('image_reader.inspect',return_value=visual.json.return_value) as provider, \
                patch.object(group_attachment.feishu,'_h',return_value={}), \
                patch.object(group_attachment.feishu,'download',return_value=(data.getvalue(),None)), \
                patch.object(group_attachment,'ocr',side_effect=ValueError('OCR unavailable')):
            result=group_attachment.read({'message_id':'om_image'},{'oc_group'})
        provider.assert_called_once()
        self.assertFalse(result['visual_complete']);self.assertIn('OCR unavailable',result['ocr_error'])
        self.assertEqual(result['visual']['error'],'图片服务余额不足')

    def test_large_workbook_text_pages_and_related_sheet_images_are_readable(self):
        book=Workbook();book.active.title='其他工序'
        for i in range(200):book.active.append([f'工序{i}'+('x'*30)])
        sheet=book.create_sheet('套管要求');sheet.append(['小线圈套管伸入位置，大线圈平齐铁芯边'])
        image=BytesIO();Image.new('RGB',(10,10),'white').save(image,format='PNG');image.seek(0)
        sheet.add_image(SheetImage(image),'C1')
        data=BytesIO();book.save(data)
        with patch.dict(os.environ,{'COO_ATTACHMENT_TEXT_CHARS':'2000'}),patch.object(group_attachment,'ocr',return_value='套管要求'):
            first=group_attachment.extract(data.getvalue(),'large.xlsx')
            self.assertFalse(first['complete']);self.assertEqual(first['next_text_offset'],1000)
            second=group_attachment.extract(data.getvalue(),'large.xlsx',text_offset=first['next_text_offset'])
            self.assertNotEqual(first['sheets'][0]['text'],second['sheets'][0]['text'])
            found=group_attachment.extract(data.getvalue(),'large.xlsx',query='套管')
            self.assertEqual([p['sheet'] for p in found['sheets']],['套管要求'])
            self.assertEqual(found['image_text'][0]['sheets'],['套管要求'])
            self.assertTrue(found['complete']);self.assertEqual(found['coverage'],'matching_sections')
            self.assertEqual(found['image_count'],1)
            with self.assertRaisesRegex(ValueError,'不存在'):
                group_attachment.extract(data.getvalue(),'large.xlsx',sheet_name='missing')
    def test_editable_diagram_text_keeps_formatted_runs_in_one_paragraph(self):
        source=BytesIO(self.book());output=BytesIO()
        with ZipFile(source) as original,ZipFile(output,'w') as rewritten:
            for entry in original.infolist():
                value=original.read(entry.filename)
                if entry.filename=='xl/drawings/drawing1.xml':
                    root=ET.fromstring(value)
                    paragraph=ET.SubElement(root,'{http://schemas.openxmlformats.org/drawingml/2006/main}p')
                    for word in ['大线圈套管伸入需','平齐铁芯边']:
                        run=ET.SubElement(paragraph,'{http://schemas.openxmlformats.org/drawingml/2006/main}r')
                        ET.SubElement(run,'{http://schemas.openxmlformats.org/drawingml/2006/main}t').text=word
                    value=ET.tostring(root)
                rewritten.writestr(entry,value)
        result=group_attachment.extract(output.getvalue(),'SOP.xlsx',query='大线圈',ocr_images=False)
        self.assertIn('大线圈套管伸入需平齐铁芯边',result['sheets'][0]['text'])
        self.assertEqual(result['next_image_offset'],0)
        self.assertFalse(result['complete'])
    def book(self):
        book=Workbook();sheet=book.active;sheet.title='SOP'
        sheet.append(['67kW','套管伸入需平齐铁芯边'])
        image=BytesIO();Image.new('RGB',(10,10),'white').save(image,format='PNG');image.seek(0)
        sheet.add_image(SheetImage(image),'C1')
        data=BytesIO();book.save(data);return data.getvalue()
    def test_encrypted_workbook_is_actually_decrypted_and_embedded_image_is_read(self):
        encrypted=BytesIO();msoffcrypto.OfficeFile(BytesIO(self.book())).encrypt('01',encrypted)
        with patch.object(group_attachment,'ocr',return_value='大线圈套管伸入需平齐铁芯边') as ocr:
            result=group_attachment.extract(encrypted.getvalue(),'SOP.xlsx','01')
        self.assertTrue(result['decrypted']);self.assertTrue(result['complete'])
        self.assertIn('套管',result['sheets'][0]['text'])
        self.assertEqual(result['image_text'][0]['text'],'大线圈套管伸入需平齐铁芯边')
        ocr.assert_called_once()
        with self.assertRaises(ValueError):group_attachment.extract(encrypted.getvalue(),'SOP.xlsx')
    def test_exact_message_scope_precedes_download_and_index_is_not_required(self):
        message={'message_id':'om_file','chat_id':'oc_group','msg_type':'file','body':{'content':json.dumps({'file_key':'file_sop','file_name':'SOP.xlsx'})}}
        response=Mock();response.json.return_value={'code':0,'data':{'items':[message]}}
        args={'message_id':'om_file','file_name':'SOP.xlsx'}
        with tempfile.TemporaryDirectory() as cache,patch.dict(os.environ,{'COO_ATTACHMENT_CACHE_DIR':cache}),\
                patch.object(group_attachment.requests,'get',return_value=response),patch.object(group_attachment.feishu,'_h',return_value={}),\
                patch.object(group_attachment.feishu,'download',return_value=(self.book(),None)) as download,\
                patch.object(group_attachment,'ocr',return_value='现场图'):
            result=group_attachment.read(args,{'oc_group'})
            self.assertTrue(result['complete']);self.assertEqual(result['chat_id'],'oc_group')
            download.assert_called_once()
            group_attachment.read(args,{'oc_group'})
            download.assert_called_once()
            with self.assertRaisesRegex(ValueError,'不属于'):group_attachment.read(args,{'oc_other'})
            self.assertEqual(download.call_count,1)


FIXTURES=Path(__file__).parent/'fixtures'


_REPORT=FIXTURES/'quality-report.xls'


@unittest.skipUnless(_REPORT.exists(),'样例报表是真实业务数据,只在私有仓库里(公开版不带 dsh/fixtures)')
class LegacyWorkbookTests(unittest.TestCase):
    """Excel 97-2003 (.xls) workbooks, like the 制程品质统计 report colleagues send."""
    report=_REPORT.read_bytes() if _REPORT.exists() else b''

    def test_cells_read_as_the_sheet_shows_them(self):
        result=group_attachment.extract(self.report,'品质报表-SZZZFN-20261026 - key.xls')
        self.assertEqual(result['sheet_names'],['制程品质统计','不良明细'])
        report,detail=[p['text'] for p in result['sheets']]
        self.assertIn('单元格行3: 2026-10-26 / 22KW / 无 / 42 / 42 / 0 / 0.00% / 0.00%',report)
        self.assertIn('单元格行4: #DIV/0! / #DIV/0!',report)
        self.assertIn('单元格行2: NTC 阻值偏低 / 3 / 7.14%',detail)
        self.assertIn('单元格行3: 外观划伤 / 2.5 / TRUE',detail)
        self.assertTrue(result['complete']);self.assertNotIn('decrypted',result);self.assertNotIn('images_unread',result)

    def test_numbers_keep_the_places_their_format_shows(self):
        result=group_attachment.extract((FIXTURES/'number-formats.xls').read_bytes(),'KPI.xls')
        rows=result['sheets'][0]['text'].splitlines()[1:]
        self.assertEqual(rows,['单元格行2: 退货率 / 2929','单元格行3: 不良率 / (740)','单元格行4: 金额 / 1,234,567.89',
                               '单元格行5: 数量 / 3','单元格行6: 合格率 / 41%','单元格行7: 科学计数 / 1.23E+04',
                               '单元格行8: 单价 / ¥1,500','单元格行9: 常规 / 3.14159'])

    def test_number_format_rules_and_unsupported_formats(self):
        shown=group_attachment.formatted_number
        for code,value,expected in [('0.0#',3,'3.0'),('0.0#',3.14159,'3.14'),('0.0%',0.0714,'7.1%'),
                                    ('0;-0;"-"',0,'-'),('[$¥-804]#,##0.00',-12.5,'-¥12.50'),('#,##0,',1234567,'1,235'),
                                    ('000',7,'007'),('0.00_ ',3.14159,'3.14'),('0"pcs"',12.4,'12pcs')]:
            self.assertEqual(shown(code,value),expected,code)
        for code in ['General','# ?/?','[>=100]0;0.0','@','000-0000','']:
            self.assertIsNone(shown(code,5),code)

    def test_query_and_sheet_name_narrow_the_read(self):
        found=group_attachment.extract(self.report,'r.xls',query='NTC')
        self.assertEqual([p['sheet'] for p in found['sheets']],['不良明细'])
        self.assertEqual(found['coverage'],'matching_sections')
        one=group_attachment.extract(self.report,'r.xls',sheet_name='不良明细')
        self.assertEqual([p['sheet'] for p in one['sheets']],['不良明细'])
        with self.assertRaisesRegex(ValueError,'不存在'):group_attachment.extract(self.report,'r.xls',sheet_name='missing')

    def test_pictures_and_charts_keep_the_read_incomplete(self):
        result=group_attachment.extract((FIXTURES/'quality-report-picture.xls').read_bytes(),'trend.xls')
        self.assertIn('不良趋势图',result['sheets'][0]['text'])
        self.assertTrue(result['images_unread']);self.assertFalse(result['complete'])
        self.assertIn('图片、图表或图形',result['image_note'])

    def test_xls_name_with_newer_or_non_workbook_content(self):
        newer=group_attachment.extract(AttachmentTests().book(),'SOP.xls',ocr_images=False)
        self.assertEqual(newer['sheets'][0]['sheet'],'SOP')
        with self.assertRaisesRegex(ValueError,'不是Excel工作簿'):
            group_attachment.extract(b'<html><table><tr><td>22KW</td></tr></table></html>','export.xls')

    def test_encrypted_xls_needs_the_right_password(self):
        locked=group_attachment.OLE2+b'encrypted workbook'
        real_open=xlrd.open_workbook
        def open_workbook(**kwargs):
            if kwargs['file_contents']==locked:raise xlrd.XLRDError('Workbook is encrypted')
            return real_open(**kwargs)
        class Locked:
            format='xls97'
            def __init__(self,_file):pass
            def load_key(self,password):
                if password!='01':raise msoffcrypto.exceptions.InvalidKeyError('Failed to verify password')
            def decrypt(self,output):output.write(LegacyWorkbookTests.report)
        with patch.object(xlrd,'open_workbook',side_effect=open_workbook),patch.object(msoffcrypto,'OfficeFile',Locked):
            with self.assertRaisesRegex(ValueError,'需要密码'):group_attachment.extract(locked,'r.xls')
            with self.assertRaisesRegex(ValueError,'密码不正确'):group_attachment.extract(locked,'r.xls','02')
            result=group_attachment.extract(locked,'r.xls','01')
        self.assertTrue(result['decrypted']);self.assertIn('22KW',result['sheets'][0]['text'])


class WordDocumentTests(unittest.TestCase):
    """OOXML .docx SOP and specification files sent in Feishu chats."""
    def sample_docx(self, extra_files=None, repeat_body=1):
        w = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
        mc = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
        body_items = []
        for idx in range(repeat_body):
            body_items.append(
                f'<w:p><w:r><w:t>{idx + 1}. 目的：信赖性试验作业办法</w:t></w:r>'
                f'<w:del><w:r><w:delText>已废止旧条款</w:delText></w:r></w:del>'
                f'<w:ins><w:r><w:t>（现行有效）</w:t></w:r></w:ins>'
                f'<mc:AlternateContent>'
                f'<mc:Choice Requires="wps"><w:drawing><w:txbxContent><w:p><w:r><w:t>流程图框说明</w:t></w:r></w:p></w:txbxContent></w:drawing></mc:Choice>'
                f'<mc:Fallback><w:pict><w:txbxContent><w:p><w:r><w:t>流程图框说明</w:t></w:r></w:p></w:txbxContent></w:pict></mc:Fallback>'
                f'</mc:AlternateContent></w:p>'
                f'<w:tbl>'
                f'<w:tr><w:tc><w:p><w:r><w:t>项次</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>测试条件</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>草拟</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>版本</w:t></w:r></w:p></w:tc></w:tr>'
                f'<w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>85℃ / 85%RH 96h</w:t></w:r></w:p></w:tc><w:tc><w:p/></w:tc><w:tc><w:p><w:r><w:t>A/1</w:t></w:r></w:p></w:tc></w:tr>'
                f'</w:tbl>'
            )
        doc_xml = f'<w:document xmlns:w="{w}" xmlns:mc="{mc}"><w:body>{"".join(body_items)}</w:body></w:document>'
        hdr_xml = f'<w:hdr xmlns:w="{w}"><w:p><w:r><w:t>苏州示例科技 | 文件编号：ZZ-QE</w:t></w:r></w:p></w:hdr>'
        ftr_xml = f'<w:ftr xmlns:w="{w}"><w:p><w:r><w:t>第 </w:t></w:r><w:r><w:instrText> PAGE </w:instrText></w:r><w:r><w:t>1</w:t></w:r><w:r><w:t> 页</w:t></w:r></w:p></w:ftr>'
        notes_xml = (f'<w:footnotes xmlns:w="{w}">'
                     f'<w:footnote w:type="separator"><w:p><w:r><w:t>---</w:t></w:r></w:p></w:footnote>'
                     f'<w:footnote w:id="1"><w:p><w:r><w:t>参考 IEC 60068 标准</w:t></w:r></w:p></w:footnote>'
                     f'</w:footnotes>')
        out = BytesIO()
        with ZipFile(out, 'w') as zf:
            zf.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
            zf.writestr('docProps/thumbnail.wmf', b'\xd7\xcd\xc6\x9a')
            zf.writestr('word/header1.xml', hdr_xml)
            zf.writestr('word/header2.xml', hdr_xml)
            zf.writestr('word/document.xml', doc_xml)
            zf.writestr('word/footnotes.xml', notes_xml)
            zf.writestr('word/footer1.xml', ftr_xml)
            for name, payload in (extra_files or {}).items():
                zf.writestr(name, payload)
        return out.getvalue()

    def test_docx_preserves_order_tables_headers_footers_and_skips_deletions_and_field_codes(self):
        result = group_attachment.extract(self.sample_docx(), '信赖性试验作业办法_A0_v4.docx')
        self.assertTrue(result['complete'])
        self.assertEqual(result['coverage'], 'whole_attachment')
        self.assertNotIn('images_unread', result)
        text = result['text']
        self.assertEqual(text.count('页眉: 苏州示例科技 | 文件编号：ZZ-QE'), 1)
        self.assertIn('1. 目的：信赖性试验作业办法（现行有效）', text)
        self.assertNotIn('已废止旧条款', text)
        self.assertEqual(text.count('流程图框说明'), 1)
        self.assertIn('表格1行2: 1 | 85℃ / 85%RH 96h |  | A/1', text)
        self.assertIn('脚注: 参考 IEC 60068 标准', text)
        self.assertNotIn('---', text)
        self.assertIn('页脚: 第 1 页', text)
        self.assertNotIn('PAGE', text)

    def test_docx_query_pagination_embedded_ocr_and_vector_honesty(self):
        png = BytesIO(); Image.new('RGB', (10, 10), 'white').save(png, format='PNG')
        raw = self.sample_docx({'word/media/image1.png': png.getvalue()}, repeat_body=30)
        with patch.dict(os.environ, {'COO_ATTACHMENT_TEXT_CHARS': '2000'}), patch.object(group_attachment, 'ocr', return_value='试验接线图'):
            first = group_attachment.extract(raw, 'large.docx')
            self.assertFalse(first['complete'])
            self.assertEqual(first['next_text_offset'], 1000)
            self.assertEqual(first['image_count'], 1)
            self.assertEqual(first['image_text'][0]['text'], '试验接线图')
            matched = group_attachment.extract(raw, 'large.docx', query='IEC 60068', ocr_images=False)
            self.assertIn('IEC 60068', matched['text'])
            self.assertEqual(matched['coverage'], 'matching_sections')
            self.assertEqual(matched['next_image_offset'], 0)
            self.assertFalse(matched['complete'])
        with_emf = self.sample_docx({'word/media/flow.emf': b'emfdata'})
        unread = group_attachment.extract(with_emf, 'flow.docx')
        self.assertTrue(unread['images_unread'])
        self.assertFalse(unread['complete'])

    def test_encrypted_docx_and_doc_extension_handling(self):
        plain = self.sample_docx({'docProps/padding.bin': os.urandom(5000)})
        encrypted = BytesIO()
        msoffcrypto.OfficeFile(BytesIO(plain)).encrypt('01', encrypted)
        locked = encrypted.getvalue()
        with self.assertRaisesRegex(ValueError, '需要密码'):
            group_attachment.extract(locked, 'spec.docx')
        with self.assertRaisesRegex(ValueError, '密码不正确'):
            group_attachment.extract(locked, 'spec.docx', 'wrong')
        unlocked = group_attachment.extract(locked, 'spec.docx', '01')
        self.assertTrue(unlocked['decrypted'])
        self.assertTrue(unlocked['complete'])
        self.assertIn('85℃ / 85%RH 96h', unlocked['text'])
        self.assertTrue(group_attachment.extract(plain, 'renamed.doc')['complete'])
        self.assertTrue(group_attachment.extract(locked, 'encrypted.doc', '01')['decrypted'])
        with self.assertRaisesRegex(ValueError, '暂不支持旧版.doc'):
            group_attachment.extract(b'<html><body>legacy export</body></html>', 'legacy.doc')


if __name__=='__main__':unittest.main()
