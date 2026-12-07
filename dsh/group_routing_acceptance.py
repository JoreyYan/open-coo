"""Feed fictional unmentioned messages through the real Python transport and private native gateway."""
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch
from production import Transport


if __name__=='__main__':
    base,state,directory,event_id,text=sys.argv[1:]
    transport=Transport(state,'fixture-internal')
    transport.base=base
    Path(state,'identities.json').write_text(Path(directory).read_text(encoding='utf-8'),encoding='utf-8')
    transport.last_refresh=time.time()
    user=transport.directory()[0]
    with transport.db:
        transport.db.execute('INSERT OR IGNORE INTO sends(id,user_id,text,started,target_type,target_id,message_id,conversation_chat_id) VALUES(?,?,?,?,?,?,?,?)',
            ('fixture-question',user['id'],'这份报告挂哪条议题？① QI-20260911-001；② QI-20260917-001。',
             time.time()-10,'directed_chat','oc_fixture','om_fixture_question','oc_fixture'))
    saved=transport.db.execute('SELECT event FROM inbox WHERE id=?',(event_id,)).fetchone()
    event=json.loads(saved['event']) if saved else {'sender':{'sender_type':'user','sender_id':{'open_id':user['feishuOpenId']}},
        'message':{'chat_type':'group','chat_id':'oc_fixture','message_id':'om_'+event_id,'create_time':str(int(time.time()*1000)),
                   'message_type':'text','content':json.dumps({'text':text})}}
    transport.accept_event(event_id,event)
    with patch('production.feishu.bot_info',return_value={'open_id':'ou_bot'}),patch('store.upsert_msgs'):
        transport.process_event(event_id,event)
    result=transport.db.execute('SELECT decision FROM group_routes WHERE event_id=?',(event_id,)).fetchone()
    print(json.dumps({'decision':bool(result['decision']) if result else None}))
    transport.db.close()
