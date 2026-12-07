"""大飞 joins a Feishu meeting when a colleague invites it, records captions and chat, and after the meeting
hands the transcript to the runtime so the inviter gets notes in a private chat.

Flow: the `vc.bot.meeting_invited_v1` event is stored before Feishu is acknowledged (`accept_invite`);
a background loop (`run`) joins with the event's `call_id`, polls `/vc/v1/bots/events` while the meeting
runs, and once it ends queues one durable job for the inviter. Everything lives in transport.sqlite, so a
restart resumes polling where it stopped.

The invite event's exact schema is not published; fields are found by name anywhere in the payload and
only the key names (never values) are logged, so a mismatch can be diagnosed from production logs.
"""
import json
import os
import re
import time
from pathlib import Path

INVITE_EVENT = 'vc.bot.meeting_invited_v1'
POLL_SECONDS = 15
MAX_MEETING_SECONDS = 4 * 3600          # leave on our own after this, in case no end signal ever arrives
ENDED_AFTER_FAILED_POLLS = 4            # consecutive failed polls after joining = the meeting is gone
LEAVE_MEETING_ENDED, LEAVE_KICKED = 2, 3
TEXT_LIMIT = 24000                      # runtime /messages text limit
HANDOFF_TRANSCRIPT_BUDGET = 21000


def enabled():
    return os.getenv('SOAI_MEETING_BOT', 'on').strip().lower() not in ('off', 'false', '0')


OBSERVED_EVENTS = ('vc.bot.meeting_started_v1',)   # logged only: their meaning for us is not documented yet
JOIN_WORDS = re.compile(r'进会|入会|进会议|参会|参加会议|加入会议|来开会|进来开会|旁听|听会|拉你进')
MEETING_LINK = re.compile(r'vc\.feishu\.cn/j/(\d{9})')
MEETING_NUMBER = re.compile(r'(?<![\d])(\d{3})[ -]?(\d{3})[ -]?(\d{3})(?![\d])')


def meeting_no_from_text(text):
    """A 9-digit meeting number only when the message also asks 大飞 to join; a bare number is not an
    instruction (someone may just be asking what a meeting covered)."""
    text = str(text or '')
    if not JOIN_WORDS.search(text):
        return None
    link = MEETING_LINK.search(text)
    if link:
        return link.group(1)
    number = MEETING_NUMBER.search(text)
    return ''.join(number.groups()) if number else None


def _walk(value, path=()):
    if isinstance(value, dict):
        for key, child in value.items():
            yield path + (key,), child
            yield from _walk(child, path + (key,))
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child, path)


def _first(event, names, test=lambda v: isinstance(v, (str, int)) and str(v).strip() != ''):
    for path, value in _walk(event):
        if path[-1] in names and test(value):
            return str(value).strip()
    return None


def invite_fields(event):
    """Pull meeting number, meeting id, call id, topic and inviter open_id out of an invite payload."""
    meeting_no = _first(event, ('meeting_no', 'meeting_number'), lambda v: re.fullmatch(r'\d{9}', str(v)) is not None)
    meeting_id = _first(event, ('meeting_id',))
    if not meeting_id:
        meeting = next((v for p, v in _walk(event) if p[-1] == 'meeting' and isinstance(v, dict)), None)
        if meeting and str(meeting.get('id') or '').strip():
            meeting_id = str(meeting['id']).strip()
    inviter = None
    for path, value in _walk(event):
        if path[-1] in ('inviter', 'invitor', 'operator', 'from_user', 'user', 'sender') and isinstance(value, dict):
            inviter = _first(value, ('open_id',), lambda v: str(v).startswith('ou_'))
            if not inviter and isinstance(value.get('id'), str) and value['id'].startswith('ou_'):
                inviter = value['id']
            if inviter:
                break
    if not inviter:
        inviter = _first(event, ('open_id',), lambda v: str(v).startswith('ou_'))
    return {'meeting_no': meeting_no, 'meeting_id': meeting_id, 'call_id': _first(event, ('call_id',)),
            'topic': _first(event, ('topic',)), 'inviter_open_id': inviter}


def _ms(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 10**12 else number * 1000


def _clock(ms):
    return time.strftime('%H:%M:%S', time.gmtime(ms / 1000 + 8 * 3600)) if ms else '--:--:--'


def event_lines(event):
    """Captions and chat from one `/bots/events` entry; also whether this entry says the meeting ended."""
    payload = event.get('payload') or {}
    fallback = _ms(event.get('event_time'))
    lines, ended = [], False
    for index, item in enumerate(payload.get('transcript_received_items') or []):
        text = str(item.get('text') or '').strip()
        if text:
            speaker = (item.get('speaker') or {}).get('user_name') or '未知发言人'
            lines.append((index, _ms(item.get('start_time_ms')) or fallback, 'speech', speaker, text))
    for index, item in enumerate(payload.get('chat_received_items') or []):
        content = str(item.get('content') or '').strip()
        if content and item.get('message_type') in (1, '1', None):
            sender = (item.get('operator') or {}).get('user_name') or '未知发送者'
            lines.append((1000 + index, _ms(item.get('send_time')) or fallback, 'chat', sender, content))
    for item in payload.get('participant_left_items') or []:
        if int(item.get('leave_reason') or 0) == LEAVE_MEETING_ENDED:
            ended = True
    return lines, ended


class MeetingBot:
    def __init__(self, db, lock, directory, call, send, state_dir, http, headers, base, now=time.time):
        self.db, self.lock, self.directory, self.call, self.send = db, lock, directory, call, send
        self.state_dir = state_dir
        self.http, self.headers, self.base, self.now = http, headers, base.rstrip('/'), now
        self._ready = False

    def _setup(self):
        """Create the tables on first use, so importing the entrance never touches the database."""
        if self._ready:
            return
        with self.lock, self.db:
            self.db.execute('''CREATE TABLE IF NOT EXISTS meeting_bot(
                id TEXT PRIMARY KEY, event TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'invited',
                meeting_no TEXT, meeting_id TEXT, call_id TEXT, topic TEXT, inviter_open_id TEXT,
                attempts INTEGER NOT NULL DEFAULT 0, failed_polls INTEGER NOT NULL DEFAULT 0, error TEXT,
                created REAL NOT NULL, joined REAL, last_poll REAL, last_event_ms INTEGER, ended REAL)''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS meeting_bot_lines(
                invite_id TEXT NOT NULL, event_id TEXT NOT NULL, idx INTEGER NOT NULL,
                at_ms INTEGER, kind TEXT NOT NULL, who TEXT NOT NULL, text TEXT NOT NULL,
                PRIMARY KEY(invite_id, event_id, idx))''')
        self._ready = True

    @classmethod
    def for_transport(cls, transport):
        import feishu
        import requests
        return cls(transport.db, transport.lock, transport.directory, transport.call, transport.send,
                   transport.state, requests, feishu._h, feishu._FS)

    # ---- intake -------------------------------------------------------------------------------------
    def accept_invite(self, event_id, event):
        """Store the invite durably; the HTTP acknowledgement must not wait for the join."""
        if not isinstance(event_id, str) or not event_id or len(event_id) > 200:
            raise ValueError('Missing event id')
        print('[dsh] 收到入会邀请，字段：' + ','.join(sorted({'.'.join(p) for p, _ in _walk(event)}))[:800], flush=True)
        if not enabled():
            return
        self._setup()
        fields = invite_fields(event)
        with self.lock, self.db:
            self.db.execute('''INSERT OR IGNORE INTO meeting_bot(id,event,meeting_no,meeting_id,call_id,topic,inviter_open_id,created)
                VALUES(?,?,?,?,?,?,?,?)''', (event_id, json.dumps(event, ensure_ascii=False), fields['meeting_no'],
                fields['meeting_id'], fields['call_id'], fields['topic'], fields['inviter_open_id'], self.now()))

    def observe(self, event_type, event):
        """Record only the field names of meeting events whose meaning is not documented yet."""
        print(f'[dsh] 收到 {event_type}，字段：' + ','.join(sorted({'.'.join(p) for p, _ in _walk(event)}))[:800], flush=True)

    def request_from_message(self, event_id, event, user, text):
        """"进会 123456789" (or a meeting link) said to 大飞 asks it to join now; returns True when handled."""
        meeting_no = meeting_no_from_text(text)
        if not meeting_no or not enabled():
            return False
        self._setup()
        message = event.get('message') or {}
        with self.lock, self.db:
            busy = self.db.execute("SELECT state FROM meeting_bot WHERE meeting_no=? AND state IN ('invited','joined')",
                                   (meeting_no,)).fetchone()
            if not busy:
                self.db.execute('''INSERT OR IGNORE INTO meeting_bot(id,event,meeting_no,inviter_open_id,created)
                    VALUES(?,?,?,?,?)''', ('chat:' + event_id, json.dumps({'source': 'chat', 'message_id': message.get('message_id')}),
                    meeting_no, user.get('feishuOpenId'), self.now()))
        shown = f'{meeting_no[:3]} {meeting_no[3:6]} {meeting_no[6:]}'
        text = (f'我已经在会议 {shown} 里了，散会后照常把纪要发给邀请我的人。' if busy and busy['state'] == 'joined' else
                f'我正在加入会议 {shown}。' if busy else
                f'好的，我现在加入会议 {shown}，散会后把纪要私聊发你。如果一分钟内参会人里没有我，我会告诉你原因。')
        reply_to = message.get('message_id') if str(message.get('message_id') or '').startswith('om_') else None
        self.send('meeting-request:' + event_id, user['id'], text, reply_to=reply_to)
        return True

    def _recipient(self, row):
        """The inviter if they are a current colleague, otherwise an administrator; resolved late because the
        directory file can be briefly stale and the webhook must not fail on that."""
        people = [p for p in self.directory() if p.get('active')]
        inviter = next((p for p in people if row['inviter_open_id'] and p.get('feishuOpenId') == row['inviter_open_id']), None)
        if inviter:
            return inviter
        return next((p for p in people if 'admin' in (p.get('roles') or [])), None)

    # ---- Feishu calls -------------------------------------------------------------------------------
    def _api(self, method, path, **kwargs):
        response = self.http.request(method, self.base + path, headers=self.headers(), timeout=20, **kwargs)
        try:
            value = response.json()
        except ValueError:
            value = {'code': response.status_code, 'msg': response.text[:200]}
        if value.get('code') != 0:
            raise RuntimeError(f"飞书会议接口 {path} 返回 {value.get('code')}：{str(value.get('msg') or '')[:200]}")
        return value.get('data') or {}

    def _join(self, row):
        if not row['meeting_no']:
            raise RuntimeError('邀请里没有找到 9 位会议号，无法入会')
        body = {'join_type': 1, 'join_identify': {'meeting_no': row['meeting_no']}}
        if row['call_id']:
            body['call_id'] = row['call_id']
        data = self._api('POST', '/vc/v1/bots/join', json=body)
        meeting = data.get('meeting') or {}
        meeting_id = str(meeting.get('id') or row['meeting_id'] or '').strip()
        if not meeting_id:
            raise RuntimeError('入会成功但没有返回会议 ID，无法拉取会中记录')
        with self.lock, self.db:
            self.db.execute("UPDATE meeting_bot SET state='joined',meeting_id=?,topic=COALESCE(?,topic),joined=?,error=NULL WHERE id=?",
                            (meeting_id, meeting.get('topic'), self.now(), row['id']))

    def _poll(self, row):
        """Fetch new events (dedupe by event id), store captions and chat, and report whether it ended."""
        params = {'meeting_id': row['meeting_id'], 'page_size': 100}
        if row['last_event_ms']:
            params['start_time'] = str(max(0, row['last_event_ms'] // 1000 - 60))
        ended, newest = False, row['last_event_ms'] or 0
        for _ in range(50):
            data = self._api('GET', '/vc/v1/bots/events', params=params)
            with self.lock, self.db:
                for event in data.get('events') or []:
                    lines, done = event_lines(event)
                    ended = ended or done
                    event_id = str(event.get('event_id') or event.get('event_time') or '')
                    for idx, at_ms, kind, who, text in lines:
                        self.db.execute('INSERT OR IGNORE INTO meeting_bot_lines VALUES(?,?,?,?,?,?,?)',
                                        (row['id'], event_id, idx, at_ms, kind, who, text))
                        newest = max(newest, at_ms or 0)
                    newest = max(newest, _ms(event.get('event_time')) or 0)
            token = data.get('page_token')
            if not data.get('has_more') or not token:
                break
            params['page_token'] = token
        with self.lock, self.db:
            self.db.execute('UPDATE meeting_bot SET last_poll=?,last_event_ms=?,failed_polls=0 WHERE id=?',
                            (self.now(), newest or None, row['id']))
        return ended

    def _leave(self, row):
        try:
            self._api('POST', '/vc/v1/bots/leave', json={'meeting_id': row['meeting_id']})
        except Exception as error:
            print('[dsh] 离会失败：' + str(error)[:200], flush=True)

    # ---- hand-off -----------------------------------------------------------------------------------
    def transcript(self, invite_id):
        with self.lock:
            rows = self.db.execute('SELECT * FROM meeting_bot_lines WHERE invite_id=? ORDER BY at_ms, event_id, idx',
                                   (invite_id,)).fetchall()
        return [f"[{_clock(r['at_ms'])}] {r['who']}{'（会中聊天）' if r['kind'] == 'chat' else ''}：{r['text']}" for r in rows]

    def handoff_text(self, row, lines, saved_name):
        inviter = next((p['name'] for p in self.directory()
                        if row['inviter_open_id'] and p.get('feishuOpenId') == row['inviter_open_id']), '同事')
        span = f"{_clock(row['joined'] * 1000)[:5]}–{_clock((row['ended'] or self.now()) * 1000)[:5]}"
        head = (f"（系统消息，不是本人发言）你刚应 {inviter} 的邀请，以大飞身份参加了飞书会议"
                f"《{row['topic'] or '未命名会议'}》（会议号 {row['meeting_no']}，北京时间 {span}，共 {len(lines)} 条发言和聊天）。"
                "下面是会中字幕和聊天原文，字幕是自动识别的，可能有错字和认错的人名。\n"
                "请整理成会议纪要私聊发给我：1）讨论了什么、定了什么；2）待办：谁、做什么、什么时候完成；"
                "3）和已有 ERP 任务、品质议题、交付有关的，先查证再说明，不要把会上一句话当成已完成。"
                "原文里没有说清的不要猜，标出来问我。\n\n")
        body = '\n'.join(lines)
        if len(body) > HANDOFF_TRANSCRIPT_BUDGET:
            keep_head = HANDOFF_TRANSCRIPT_BUDGET // 4
            keep_tail = HANDOFF_TRANSCRIPT_BUDGET - keep_head
            skipped = body[keep_head:len(body) - keep_tail].count('\n')
            body = (body[:keep_head] + f'\n……（中间约 {skipped} 条太长略去，完整原文在服务器 meetings/{saved_name}）……\n'
                    + body[len(body) - keep_tail:])
        return (head + body)[:TEXT_LIMIT]

    def _finish(self, row):
        lines = self.transcript(row['id'])
        folder = Path(self.state_dir) / 'meetings'
        folder.mkdir(parents=True, exist_ok=True)
        saved_name = re.sub(r'[^0-9A-Za-z_-]', '_', row['meeting_id'] or row['id']) + '.txt'
        (folder / saved_name).write_text('\n'.join(lines), encoding='utf-8')
        person = self._recipient(row)
        if not person:
            raise RuntimeError('找不到邀请人或管理员，会议记录只保存在服务器')
        if not lines:
            self.send('meeting-empty:' + row['id'], person['id'],
                      f"会议《{row['topic'] or row['meeting_no']}》结束了，我在会里没有收到任何字幕或聊天，所以没法整理纪要。"
                      '如果会上有人发言，可能是会议没开字幕或智能体旁听没生效。')
        else:
            self.call('POST', '/messages', person, 'feishu',
                      {'event_id': 'meeting-notes:' + row['id'], 'text': self.handoff_text(row, lines, saved_name)})
        with self.lock, self.db:
            self.db.execute("UPDATE meeting_bot SET state='handed',error=NULL WHERE id=?", (row['id'],))

    # ---- loop ---------------------------------------------------------------------------------------
    def step(self):
        """One pass over every unfinished invite; each failure is recorded on its own row."""
        self._setup()
        with self.lock:
            rows = self.db.execute("SELECT * FROM meeting_bot WHERE state IN ('invited','joined','ended')").fetchall()
        for row in rows:
            try:
                if row['state'] == 'invited':
                    self._join(row)
                    continue
                if row['state'] == 'joined':
                    if row['last_poll'] and self.now() - row['last_poll'] < POLL_SECONDS:
                        continue
                    try:
                        ended = self._poll(row)
                    except Exception as error:
                        failed = row['failed_polls'] + 1
                        with self.lock, self.db:
                            self.db.execute('UPDATE meeting_bot SET failed_polls=?,last_poll=?,error=? WHERE id=?',
                                            (failed, self.now(), str(error)[:500], row['id']))
                        ended = failed >= ENDED_AFTER_FAILED_POLLS
                    if not ended and self.now() - row['joined'] >= MAX_MEETING_SECONDS:
                        self._leave(row)
                        ended = True
                    if ended:
                        with self.lock, self.db:
                            self.db.execute("UPDATE meeting_bot SET state='ended',ended=? WHERE id=?", (self.now(), row['id']))
                    continue
                self._finish(row)
            except Exception as error:
                self._record_failure(row, error)

    def _record_failure(self, row, error):
        attempts = row['attempts'] + 1
        state = 'failed' if attempts >= 5 else row['state']
        with self.lock, self.db:
            self.db.execute('UPDATE meeting_bot SET attempts=?,error=?,state=? WHERE id=?',
                            (attempts, str(error)[:500], state, row['id']))
        print('[dsh] 会议机器人：' + str(error)[:300], flush=True)
        if state == 'failed' and row['state'] == 'invited':
            try:
                person = self._recipient(row)
                if person:
                    self.send('meeting-join-failed:' + row['id'], person['id'],
                              f"我没能加入会议（会议号 {row['meeting_no'] or '未知'}）：{str(error)[:200]}。"
                              '请确认会议正在进行、开了“允许智能体入会”，或把这句话转给管理员。')
            except Exception as send_error:
                print('[dsh] 入会失败通知没发出：' + str(send_error)[:200], flush=True)

    def run(self, stop=None):
        while not (stop and stop.is_set()):
            if enabled():
                try:
                    self.step()
                except Exception as error:
                    print('[dsh] 会议机器人暂时受阻：' + type(error).__name__, flush=True)
            time.sleep(5)
