"""Unmentioned group continuations preserve speaker, group evidence and durable decisions."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch,Mock
from production import Transport


class GroupRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.transport=Transport(self.temp.name,'a'*32)
        self.user={'id':'member','email':'member@example.invalid','name':'同事','active':True,'feishuOpenId':'ou_member'}
        Path(self.temp.name,'identities.json').write_text(json.dumps({'updated_at':time.time()*1000,'users':[self.user]}),encoding='utf-8')
        self.transport.last_refresh=time.time()
        self.stack=[]
        for patcher in [patch('requests.sessions.Session.request',side_effect=AssertionError('No external requests')),
                        patch('production.feishu.bot_info',return_value={'open_id':'ou_bot'}),patch('store.upsert_msgs')]:
            patcher.start();self.addCleanup(patcher.stop)
        self.anchor('om_question','请确认：① QI-20260911-001，② QI-20260917-001？')

    def tearDown(self):
        self.transport.db.close();self.temp.cleanup()

    def anchor(self,mid,text,age=10,user='member',chat='oc_group',kind='reply'):
        with self.transport.db:
            self.transport.db.execute('INSERT INTO sends(id,user_id,text,started,target_type,target_id,message_id,conversation_chat_id) VALUES(?,?,?,?,?,?,?,?)',
                (mid,user,text,time.time()-age,kind,'om_request' if kind=='reply' else chat,mid,chat))

    def event(self,text='①',chat='oc_group',speaker='ou_member',age=0):
        return {'sender':{'sender_type':'user','sender_id':{'open_id':speaker}},'message':{
            'chat_type':'group','chat_id':chat,'message_id':'om_answer','create_time':str(int((time.time()-age)*1000)),
            'message_type':'text','content':json.dumps({'text':text})}}

    def test_unmentioned_choice_uses_own_session_and_current_group_reply_after_restart(self):
        event=self.event()
        with patch.object(self.transport,'call',return_value={'addressed':True}) as call:
            self.transport.process_event('choice',event)
            self.assertEqual(call.call_count,2)
            classification=call.call_args_list[0].args
            self.assertEqual(classification[1],'/group-continuation')
            self.assertEqual(classification[4]['anchor']['message_id'],'om_question')
            submitted=call.call_args_list[1].args
            self.assertEqual(submitted[2]['id'],'member')
            self.assertEqual(submitted[4]['context']['message_id'],'om_answer')
            self.assertIn('QI-20260911-001',submitted[4]['text'])
        self.transport.db.close();self.transport=Transport(self.temp.name,'b'*32);self.transport.last_refresh=time.time()
        with patch.object(self.transport,'call') as call:
            self.transport.process_event('choice',event)
            self.assertEqual(call.call_count,1)
            self.assertEqual(call.call_args.args[1],'/messages')

    def test_unrelated_chat_is_silent_and_its_decision_is_not_repeated(self):
        event=self.event('午饭吃什么')
        with patch.object(self.transport,'call',return_value={'addressed':False}) as call:
            self.transport.process_event('lunch',event)
            self.transport.process_event('lunch',event)
            self.assertEqual(call.call_count,1)
            self.assertEqual(call.call_args.args[1],'/group-continuation')

    def test_other_groups_people_mentions_threads_bots_and_expired_turns_do_not_classify(self):
        cases=[self.event(chat='oc_other'),self.event(speaker='ou_other'),self.event(age=3600),self.event(speaker='ou_bot')]
        mentioned=self.event();mentioned['message']['mentions']=[{'id':{'open_id':'ou_other'},'key':'@other'}];cases.append(mentioned)
        quoted=self.event();quoted['message']['parent_id']='om_other_person';cases.append(quoted)
        invalid=self.event();invalid['message']['create_time']='invalid';cases.append(invalid)
        bot_reply=self.event(speaker='ou_bot');bot_reply['message']['parent_id']='om_question';cases.append(bot_reply)
        with patch.object(self.transport,'call') as call:
            for index,event in enumerate(cases):self.transport.process_event('skip-'+str(index),event)
            call.assert_not_called()
        with self.transport.db:self.transport.db.execute('UPDATE sends SET started=?',(time.time()-3600,))
        with patch.object(self.transport,'call') as call:
            self.transport.process_event('expired',self.event())
            call.assert_not_called()

    def test_failed_classifier_retries_original_group_only_evidence_without_private_memory(self):
        self.transport.accept_event('same-group',self.event('请告诉我们议题号',speaker='ou_other',age=2))
        private=self.event('私聊机密',chat='oc_private',age=1);private['message']['chat_type']='p2p'
        self.transport.accept_event('private',private)
        event=self.event()
        with patch.object(self.transport,'call',side_effect=TimeoutError('Model unavailable')) as call:
            with self.assertRaises(TimeoutError):self.transport.process_event('retry',event)
            original=call.call_args.args[4]
            self.assertNotIn('私聊机密',json.dumps(original,ensure_ascii=False))
            self.assertIn('请告诉我们议题号',json.dumps(original,ensure_ascii=False))
        self.anchor('om_new','新的话题')
        with patch.object(self.transport,'call',return_value={'addressed':True}) as call:
            self.transport.process_event('retry',event)
            self.assertEqual(call.call_args_list[0].args[4],original)

    def test_invalid_decision_does_not_enqueue_work(self):
        with patch.object(self.transport,'call',return_value={'addressed':'yes'}) as call:
            with self.assertRaises(ValueError):self.transport.process_event('invalid',self.event())
            self.assertEqual(call.call_count,1)

    def test_ordinary_bot_reply_can_be_quoted_without_mention(self):
        event=self.event();event['message']['parent_id']='om_question'
        with patch.object(self.transport,'call') as call:
            self.transport.process_event('quote',event)
            self.assertEqual(call.call_count,1)
            self.assertEqual(call.call_args.args[1],'/messages')

    def test_origin_chat_survives_outbound_retry(self):
        with patch('production.requests.post',side_effect=[TimeoutError('lost'),Mock(json=lambda:{'code':0,'data':{'message_id':'om_sent'}})]), \
                patch('production.feishu._h',return_value={}):
            with self.assertRaises(TimeoutError):
                self.transport.send('retry-send','member','什么时间给资料？',reply_to='om_answer',reply_chat_id='oc_group')
            self.transport.db.close();self.transport=Transport(self.temp.name,'b'*32);self.transport.last_refresh=time.time()
            self.transport.retry_deliveries()
        row=self.transport.db.execute('SELECT * FROM sends WHERE id=?',('retry-send',)).fetchone()
        self.assertEqual(row['conversation_chat_id'],'oc_group')
        self.assertEqual(row['message_id'],'om_sent')

    def test_legacy_delivery_gains_chat_provenance_without_resending(self):
        with self.transport.db:
            self.transport.db.execute('UPDATE sends SET conversation_chat_id=NULL WHERE id=?',('om_question',))
        self.transport._send_target('om_question','member','reply','om_request',
            '请确认：① QI-20260911-001，② QI-20260917-001？','oc_group')
        self.assertEqual(self.transport.db.execute('SELECT conversation_chat_id FROM sends WHERE id=?',('om_question',)).fetchone()[0],'oc_group')
        with self.assertRaises(ValueError):
            self.transport._send_target('om_question','member','reply','om_request',
                '请确认：① QI-20260911-001，② QI-20260917-001？','oc_other')

    def test_upgrade_links_old_replies_only_to_the_verified_group_inbox(self):
        original=self.event();original['message']['message_id']='om_request'
        self.transport.accept_event('old-origin',original)
        with self.transport.db:
            self.transport.db.execute('ALTER TABLE sends DROP COLUMN conversation_chat_id')
        self.transport.db.close();self.transport=Transport(self.temp.name,'b'*32);self.transport.last_refresh=time.time()
        self.assertEqual(self.transport.db.execute('SELECT conversation_chat_id FROM sends WHERE id=?',('om_question',)).fetchone()[0],'oc_group')
        with patch.object(self.transport,'call',return_value={'addressed':True}) as call:
            self.transport.process_event('after-upgrade',self.event())
            self.assertEqual(call.call_args_list[0].args[1],'/group-continuation')
