"""Readable descriptions preserve original evidence and human-edited investigation content."""
import copy
import json
import unittest
from unittest.mock import Mock, patch
from flask import Flask
import quality_revision as revision
import quality_source
from quality_issue_doc import notice_text


def block(id,text,kind=2):
    return {'block_id':id,'block_type':kind,'text':{'elements':[{'text_run':{'content':text}}]}}


class QualityRevisionTests(unittest.TestCase):
    def test_revision_endpoint_keeps_status_photos_and_original_issue_identity(self):
        app=Flask(__name__);app.register_blueprint(revision.quality_revision_bp)
        prior={'id':'11111111-2222-3333-4444-555555555555','issue_no':'QI-20261020-001',
            'description':'旧口语描述【SOAI来源:om_source】','files':[{'title':'photo.jpg','file_url':'https://example.test/photo'}],
            'status':'开启'}
        query=Mock();query.select.return_value=query;query.eq.return_value=query;query.update.return_value=query
        query.execute.side_effect=[Mock(data=[prior]),Mock(data=[{'id':prior['id']}])]
        sb=Mock();sb.table.return_value=query
        body={'description':'HVCMC感值测试未通过并存在PCB固定不良，根因待品质核实。','expected_description':prior['description'],
            'material':'HVCMC','material_code':'ZZ-L2500031','product_code':'ZZ-L2500031',
            'source_evidence':{'message_id':'om_source','chat_id':'oc_group','quote':'原反馈'}}
        with patch('harness_api._coo_key_ok',return_value=True),patch('iqc_api._sb',return_value=sb), \
                patch('quality_source.save',return_value={'source_message_id':'om_source','kind':'source_evidence'}), \
                patch.object(revision,'sync_document',return_value={'verified':True}), \
                patch.object(revision,'sync_notification',return_value={'verified':True}):
            response=app.test_client().post('/api/erp/quality-issues/'+prior['id']+'/revise-description',
                json=body,headers={'X-Actor-Roles':'admin'})
        self.assertEqual(response.status_code,200);self.assertTrue(response.json['document_sync']['verified'])
        saved=query.update.call_args.args[0]
        self.assertEqual(saved['files'][0],prior['files'][0]);self.assertNotIn('status',saved)
        self.assertNotIn('issue_no',saved);self.assertEqual(saved['material'],'HVCMC')
        self.assertIn((('files',json.dumps(prior['files'],ensure_ascii=False)),{}),[(x.args,x.kwargs) for x in query.eq.call_args_list])

    def test_source_file_retains_original_quote_away_from_formal_description(self):
        sb=Mock();sb.storage.from_.return_value.get_public_url.return_value='https://example.test/evidence.json'
        source={'message_id':'om_source','chat_id':'oc_group','quote':'原话很margin，PCB会滑动'}
        saved=quality_source.save(sb,source,'admin','原始旧描述')
        payload=sb.storage.from_.return_value.upload.call_args.args[1]
        self.assertEqual(json.loads(payload)['quote'],source['quote'])
        self.assertEqual(saved['source_message_id'],'om_source')
        self.assertEqual(saved['title'],'群内原始反馈.json')

    def test_only_generated_description_changes_and_investigation_is_retained(self):
        blocks=[{'block_id':'doc','children':['title','old1','old2','evidence','cause']},
            block('title','三、问题描述',3),block('old1','原话很margin'),block('old2','原始内部来源'),
            block('evidence','四、现象与证据',3),block('cause','品质已填写的原因分析，必须保留')]
        old={'description':'原话很margin\n\n原始内部来源'}
        issue={'description':'HVCMC反馈测试未通过及PCB固定不良，根因待核实。','doc_url':'https://example.feishu.cn/docx/doc'}
        after=copy.deepcopy(blocks);after[0]['children'].remove('old2');after.pop(3)
        after[2]['text']['elements'][0]['text_run']['content']=issue['description']
        ok=Mock();ok.json.return_value={'code':0}
        with patch.object(revision,'_blocks',side_effect=[blocks,after]), \
                patch('feishu_doc_writer._token',return_value='fixture'), \
                patch.object(revision.requests,'patch',return_value=ok) as write, \
                patch.object(revision.requests,'delete',return_value=ok) as delete:
            self.assertTrue(revision.sync_document(issue,old)['verified'])
        self.assertEqual(write.call_count,1);self.assertTrue(write.call_args.args[0].endswith('/old1'))
        self.assertEqual(delete.call_args.kwargs['json'],{'start_index':2,'end_index':3})
        self.assertEqual(after[-1],blocks[-1])

    def test_human_edited_description_is_not_overwritten(self):
        blocks=[{'block_id':'doc','children':['title','human','end']},block('title','三、问题描述',3),
            block('human','品质刚补充了另一段结论'),block('end','四、现象与证据',3)]
        with patch.object(revision,'_blocks',return_value=blocks),patch('feishu_doc_writer._token',return_value='fixture'), \
                patch.object(revision.requests,'patch') as write:
            with self.assertRaisesRegex(ValueError,'另外编辑'):
                revision.sync_document({'description':'新的正式描述','doc_url':'https://example.feishu.cn/docx/doc'},{'description':'旧描述'})
            write.assert_not_called()

    def test_notice_uses_readable_first_paragraph_and_product(self):
        text=notice_text({'issue_no':'QI-20261020-001','material':'HVCMC','material_code':'ZZ-L2500031',
            'description':'HVCMC测试未通过、磁芯破损及PCB固定不良。\n\n当前对策：等待实物核实。'},'https://example.test/doc')
        self.assertIn('物料：HVCMC（ZZ-L2500031）',text)
        self.assertIn('描述：HVCMC测试未通过、磁芯破损及PCB固定不良。',text)
        self.assertNotIn('当前对策',text)


if __name__=='__main__':unittest.main()
