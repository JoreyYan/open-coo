"""Rich group evidence stays indexed and wakes work through authenticated native routes."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch,Mock
from production import Transport
from message_intake import normalized


class RichMessageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.transport=Transport(self.temp.name,'a'*32)
        self.user={'id':'boss','email':'boss@example.invalid','name':'负责人','active':True,'feishuOpenId':'ou_boss'}
        Path(self.temp.name,'identities.json').write_text(json.dumps({'updated_at':time.time()*1000,'users':[self.user]}),encoding='utf-8')
        self.transport.last_refresh=time.time()
        for p in [patch('requests.sessions.Session.request',side_effect=AssertionError('No external network')),
                  patch('production.feishu.bot_info',return_value={'open_id':'ou_bot'}),patch('store.upsert_msgs')]:
            p.start();self.addCleanup(p.stop)
    def tearDown(self):
        self.transport.db.close();self.temp.cleanup()
    def event(self,mid,kind,body,mentions=None):
        return {'sender':{'sender_type':'user','sender_id':{'open_id':'ou_boss'}},'message':{
            'chat_id':'oc_group','chat_type':'group','message_id':mid,'message_type':kind,
            'create_time':str(int(time.time()*1000)),'mentions':mentions or [],'content':json.dumps(body)}}
    def test_file_and_password_are_indexed_without_calling_model_then_rich_at_is_processed(self):
        file=self.event('om_file','file',{'file_key':'file_sop','file_name':'SOP.xlsx'})
        password=self.event('om_password','text',{'text':'密码01'})
        for key,event in [('file',file),('password',password)]:
            self.transport.accept_event(key,event)
            with patch.object(self.transport,'call') as call:
                self.transport.process_event(key,event)
                call.assert_not_called()
        event=self.event('om_post','post',{'zh_cn':{'content':[[{'tag':'img','image_key':'img_sleeve'}],
            [{'tag':'text','text':'套管已经改进SOP'}]]}},[{'key':'@bot','name':'soai','id':{'open_id':'ou_bot'}}])
        with patch.object(self.transport,'call') as call:
            self.transport.process_event('rich',event)
        self.assertEqual(call.call_count,1)
        self.assertEqual(call.call_args.args[1],'/messages')
        submitted=call.call_args.args[4]
        self.assertIn('套管已经改进SOP',submitted['text'])
        self.assertIn('密码01',submitted['text'])
        self.assertIn('SOP.xlsx',submitted['text'])
        self.assertIn('img_sleeve',submitted['text'])
        self.assertEqual(submitted['context']['message_id'],'om_post')
    def test_inline_images_are_resources_even_when_rich_text_has_no_text(self):
        row=normalized(self.event('om_image','post',{'content':[[{'tag':'img','image_key':'img_only'}]]}))
        self.assertEqual(row['files'][0]['kind'],'image')
        self.assertEqual(row['files'][0]['file_key'],'img_only')
    def test_expected_colleague_reply_wakes_original_task_without_starting_an_unrelated_turn(self):
        with self.transport.db:
            self.transport.db.execute('INSERT INTO sends(id,user_id,text,started,message_id,target_type,target_id,conversation_chat_id,mention_ids) VALUES(?,?,?,?,?,?,?,?,?)',
                ('ask','owner','请确认IQC是否增加套管检验项',time.time()-3,'om_question','directed_chat','oc_group','oc_group',json.dumps(['ou_boss'])))
        event=self.event('om_reply','text',{'text':'IQC已增加套管检验项'})
        def route(method,path,user,source,payload):
            if path=='/task-reply-context':return {'questions':[{'task_no':'T-20261020-001','message_id':'om_question','text':'请确认IQC是否增加套管检验项'}]}
            if path=='/group-continuation':return {'addressed':True}
            if path=='/task-replies':return {'accepted':True}
            raise AssertionError(path)
        with patch.object(self.transport,'call',side_effect=route) as call:
            self.transport.process_event('colleague-reply',event)
        self.assertEqual([r.args[1] for r in call.call_args_list],['/task-reply-context','/group-continuation','/task-replies'])
        self.assertEqual(call.call_args_list[1].args[4]['purpose'],'task_answer')
        self.assertEqual(call.call_args.args[2]['id'],self.user['id'])
        self.assertEqual(call.call_args.args[4]['message_id'],'om_reply')
        self.assertEqual(call.call_args.args[4]['progress_quote'],'IQC已增加套管检验项')
    def test_new_direct_question_with_a_waiting_task_gets_its_own_reply(self):
        with self.transport.db:
            self.transport.db.execute("INSERT INTO sends(id,user_id,text,started,message_id,target_type,target_id,conversation_chat_id,mention_ids) VALUES(?,?,?,?,?,?,?,?,?)",
                ('ask','owner','请确认预计交付日期',time.time()-3,'om_question','directed_chat','oc_group','oc_group',json.dumps(['ou_boss'])))
        event=self.event('om_new','text',{'text':'@bot 11月11日后发到苏州多少颗？'},[{'key':'@bot','id':{'open_id':'ou_bot'}}])
        def route(method,path,user,source,payload):
            if path=='/task-reply-context':return {'questions':[{'task_no':'T-001','message_id':'om_question','text':'请确认预计交付日期'}]}
            if path=='/group-continuation':
                self.assertEqual(payload['purpose'],'task_answer')
                return {'addressed':False}
            self.assertEqual(path,'/messages')
            self.assertEqual(payload['context']['message_id'],'om_new')
        with patch.object(self.transport,'call',side_effect=route) as call:
            self.transport.process_event('new-question',event)
        self.assertEqual(call.call_args.args[1],'/messages')

    def test_waiting_group_poll_keeps_page_cursor_across_restart_and_deduplicates_push(self):
        message={'message_id':'om_poll_file','chat_id':'oc_group','msg_type':'file','create_time':str(int(time.time()*1000)),
            'sender':{'id':'ou_boss','sender_type':'user'},'body':{'content':json.dumps({'file_key':'file_sop','file_name':'SOP.xlsx'})}}
        pages=[Mock(json=lambda:{'code':0,'data':{'items':[message],'has_more':True,'page_token':'second'}}),
               Mock(json=lambda:{'code':0,'data':{'items':[message],'has_more':False}})]
        groups={'groups':[{'chat_id':'oc_group','since_ms':int((time.time()-10)*1000)}]}
        with patch.object(self.transport,'call',return_value=groups),patch('production.feishu._h',return_value={}),\
                patch('production.requests.get',return_value=pages[0]):
            self.transport.poll_waiting_groups()
        self.assertEqual(self.transport.db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)
        self.transport.db.close();self.transport=Transport(self.temp.name,'b'*32);self.transport.last_refresh=time.time()
        with patch.object(self.transport,'call',return_value=groups),patch('production.feishu._h',return_value={}),\
                patch('production.requests.get',return_value=pages[1]) as get:
            self.transport.poll_waiting_groups()
        self.assertEqual(get.call_args.kwargs['params']['page_token'],'second')
        self.assertEqual(self.transport.db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)
        self.assertIsNone(self.transport.db.execute('SELECT page_token FROM group_poll_cursor').fetchone()[0])


if __name__=='__main__':unittest.main()
