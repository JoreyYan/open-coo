"""Persist group-only evidence for unmentioned replies to recent SOAI messages."""
import json
import os
import time


def setup(db):
    """Retain chat provenance and stable routing inputs across delivery and process restarts."""
    if 'conversation_chat_id' not in {row['name'] for row in db.execute('PRAGMA table_info(sends)')}:
        db.execute('ALTER TABLE sends ADD COLUMN conversation_chat_id TEXT')
        db.execute("UPDATE sends SET conversation_chat_id=target_id WHERE target_type IN ('directed_chat','chat_id')")
        db.execute('''UPDATE sends SET conversation_chat_id=(
            SELECT json_extract(inbox.event,'$.message.chat_id') FROM inbox
            WHERE json_extract(inbox.event,'$.message.message_id')=sends.target_id
            AND json_extract(inbox.event,'$.message.chat_type')='group' LIMIT 1)
            WHERE target_type='reply' ''')
    db.execute('''CREATE TABLE IF NOT EXISTS group_routes(
        event_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,chat_id TEXT NOT NULL,
        input_json TEXT NOT NULL,decision INTEGER)''')
    db.commit()


def continuation(transport, event_id, event, user):
    """Classify same-group replies to the speaker or David's recorded communication recipients."""
    msg=event['message']
    if msg.get('mentions') or msg.get('parent_id') or msg.get('root_id'):
        return None
    from message_intake import normalized
    text=normalized(event)['text'].strip()
    if not text or len(text)>6000:
        return None
    with transport.lock:
        saved=transport.db.execute('SELECT * FROM group_routes WHERE event_id=?',(event_id,)).fetchone()
    if saved:
        if saved['user_id']!=user['id'] or saved['chat_id']!=msg['chat_id']:
            raise ValueError('Conflicting group routing identity')
        snapshot=json.loads(saved['input_json'])
        if snapshot['message_id']!=msg['message_id'] or snapshot['text']!=text:
            raise ValueError('Conflicting group routing message')
    else:
        window=int(os.getenv('COO_GROUP_CONTINUATION_SECONDS','1800'))
        if window<1:
            raise ValueError('COO_GROUP_CONTINUATION_SECONDS must be positive')
        try:
            created=int(msg.get('create_time','0'))/1000
        except (TypeError,ValueError):
            return None
        if created<=0 or created>time.time()+60:
            return None
        with transport.lock:
            anchor=transport.db.execute('''SELECT message_id,text,started FROM sends
                WHERE (user_id=? OR (autonomy_grant='david-v1' AND
                    (mention_ids='[]' OR EXISTS(SELECT 1 FROM json_each(sends.mention_ids) WHERE value=?))))
                AND message_id IS NOT NULL AND started<=? AND started>=?
                AND (conversation_chat_id=? OR (target_type='directed_chat' AND target_id=?))
                ORDER BY started DESC,rowid DESC LIMIT 1''',
                (user['id'],user['feishuOpenId'],created,created-window,msg['chat_id'],msg['chat_id'])).fetchone()
            if not anchor:
                return None
            recent=transport.db.execute('''SELECT event FROM inbox
                WHERE json_extract(event,'$.message.chat_id')=?
                AND id!=? ORDER BY rowid DESC LIMIT 20''',(msg['chat_id'],event_id)).fetchall()
        context=[]
        for row in reversed(recent):
            item=json.loads(row['event']);message=item.get('message') or {}
            try:
                at=int(message.get('create_time','0'))/1000
                content=json.loads(message.get('content') or '{}').get('text','')
            except (ValueError,TypeError):
                continue
            if anchor['started']<=at<=created and message.get('message_type')=='text':
                context.append({'speaker':((item.get('sender') or {}).get('sender_id') or {}).get('open_id') or 'unknown',
                                'text':content[:2000]})
        snapshot={'event_id':event_id,'chat_id':msg['chat_id'],'message_id':msg['message_id'],
            'speaker':user['feishuOpenId'],'text':text,
            'anchor':{'message_id':anchor['message_id'],'text':anchor['text'][:8000]},'recent':context}
        with transport.lock,transport.db:
            transport.db.execute('INSERT INTO group_routes(event_id,user_id,chat_id,input_json) VALUES(?,?,?,?)',
                (event_id,user['id'],msg['chat_id'],json.dumps(snapshot,ensure_ascii=False)))
    if saved and saved['decision'] is not None:
        addressed=bool(saved['decision'])
    else:
        result=transport.call('POST','/group-continuation',user,'feishu',snapshot)
        if type(result.get('addressed')) is not bool:
            raise ValueError('Invalid group continuation decision')
        addressed=result['addressed']
        with transport.lock,transport.db:
            transport.db.execute('UPDATE group_routes SET decision=? WHERE event_id=?',(int(addressed),event_id))
    return snapshot['anchor'] if addressed else None
