"""Railway supervisor and durable transport for the SOAI dsh composition."""
import dsh_config  # 本公司配置(值在 coo/site_config.json)
import hashlib
import hmac
import json
import os
import re
from pathlib import Path
import secrets
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / 'coo'))
import erp
import feishu
import identity
import requests
from david_identity import autonomy_enabled, addresses_david


def feishu_people():
    """Read the bot application's visible company directory, including members without email."""
    def pages(path, params, field):
        result, seen = [], set()
        while True:
            response = requests.get(feishu._FS + path, headers=feishu._h(), params=params, timeout=30)
            response.raise_for_status()
            value = response.json()
            if value.get('code') != 0:
                raise RuntimeError('Feishu directory unavailable: ' + str(value.get('code')))
            data = value.get('data') or {}
            result.extend(data.get(field) or [])
            if not data.get('has_more'):
                return result
            token = data.get('page_token')
            if not token or token in seen:
                raise RuntimeError('Invalid Feishu directory pagination')
            seen.add(token)
            params = {**params, 'page_token': token}
    departments = pages('/contact/v3/departments/0/children',
        {'department_id_type': 'department_id', 'fetch_child': 'true', 'page_size': 50}, 'items')
    result = {}
    for department in ['0'] + [d['department_id'] for d in departments]:
        for person in pages('/contact/v3/users/find_by_department',
            {'department_id_type': 'department_id', 'department_id': department,
             'user_id_type': 'open_id', 'page_size': 50}, 'items'):
            oid = person.get('open_id')
            status = person.get('status') or {}
            if oid and person.get('name') and not status.get('is_resigned') and not status.get('is_frozen'):
                result[oid] = person
    if not result:
        raise RuntimeError('Feishu company directory is empty')
    return list(result.values())


def _mention_open_id(mention):
    """Extract open_id whether Feishu sent Webhook v2 dict {'open_id': ...} or History API string 'ou_...'."""
    if not isinstance(mention, dict):
        return ''
    raw_id = mention.get('id')
    if isinstance(raw_id, dict):
        return str(raw_id.get('open_id') or '')
    if isinstance(raw_id, str):
        return raw_id
    return ''


def _format_card_markdown(text):
    """Normalize Markdown headings so Feishu interactive card markdown renders them cleanly."""
    return re.sub(r'(?m)^#{1,6}\s+(.+)$', r'**\1**', str(text or ''))


def _build_feishu_card(text, status_note=None):
    """Build a shared Feishu interactive card payload that supports in-place PATCH updates."""
    elements = [{'tag': 'markdown', 'content': _format_card_markdown(text)}]
    if status_note:
        elements.append({
            'tag': 'note',
            'elements': [{'tag': 'plain_text', 'content': status_note}],
        })
    return json.dumps({
        'config': {'wide_screen_mode': True, 'update_multi': True},
        'elements': elements,
    }, ensure_ascii=False)


class Transport:
    """Persist verified events before acknowledging them and resolve identities from ERP."""

    def __init__(self, state, internal_key, runtime_port=8767, live_feedback=None):
        self.state = Path(state)
        self.state.mkdir(parents=True, exist_ok=True)
        self.key = internal_key
        self.base = f'http://127.0.0.1:{runtime_port}'
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.state / 'transport.sqlite', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS inbox(id TEXT PRIMARY KEY,event TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending',error TEXT,attempts INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS sends(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,
                text TEXT NOT NULL,started REAL NOT NULL,message_id TEXT,error TEXT);
        ''')
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(sends)')}
        for column in ['target_type', 'target_id']:
            if column not in columns:
                self.db.execute(f'ALTER TABLE sends ADD COLUMN {column} TEXT')
        if 'mention_ids' not in columns:
            self.db.execute("ALTER TABLE sends ADD COLUMN mention_ids TEXT NOT NULL DEFAULT '[]'")
        for column in ['autonomy_grant', 'communication_job_id']:
            if column not in columns:
                self.db.execute(f'ALTER TABLE sends ADD COLUMN {column} TEXT')
        self.db.commit()
        self.db.execute('CREATE TABLE IF NOT EXISTS group_poll_cursor(chat_id TEXT PRIMARY KEY,at_ms INTEGER NOT NULL)')
        poll_columns={row['name'] for row in self.db.execute('PRAGMA table_info(group_poll_cursor)')}
        for column,kind in [('page_token','TEXT'),('end_ms','INTEGER')]:
            if column not in poll_columns:self.db.execute(f'ALTER TABLE group_poll_cursor ADD COLUMN {column} {kind}')
        self.db.execute('''CREATE TABLE IF NOT EXISTS placeholder_cards(
            origin_mid TEXT PRIMARY KEY,
            card_mid TEXT NOT NULL,
            chat_id TEXT,
            user_id TEXT,
            started REAL NOT NULL
        )''')
        self.db.execute('DELETE FROM placeholder_cards WHERE started < ?', (time.time() - 86400,))
        self.db.commit()
        from group_routing import setup
        setup(self.db)
        from group_risk_triage import setup as setup_risk
        setup_risk(self.db)
        # Recover any recent (<1h) group @mention events that previously hit the History API string mention['id'] crash
        now_ms = int(time.time() * 1000)
        with self.lock, self.db:
            stuck = self.db.execute(
                "SELECT id, event FROM inbox WHERE state='pending' AND attempts>=10 AND error LIKE \"%has no attribute 'get'%\""
            ).fetchall()
            for srow in stuck:
                try:
                    ev_obj = json.loads(srow['event'])
                    ctime = int(((ev_obj.get('message') or {}).get('create_time')) or 0)
                    if ctime and 0 <= now_ms - ctime <= 3600_000:
                        self.db.execute("UPDATE inbox SET attempts=0, error=NULL WHERE id=?", (srow['id'],))
                except Exception:
                    pass
        self.refresh_lock = threading.Lock()
        self.last_refresh = 0
        self.directory_last_attempt = None
        self.directory_failure = None
        self.directory_phase = 'idle'
        self.last_group_poll = 0
        self.inbox_wake = threading.Event()
        self.typing_lock = threading.Lock()
        self.typing_reactions = {}
        self.placeholder_cards = {}
        self.inflight_sends = set()
        if live_feedback is None:
            self.live_feedback = (
                os.getenv('SOAI_DSH_PRODUCTION') == '1'
                and os.getenv('SOAI_FEISHU_LIVE_FEEDBACK', 'on').strip().lower() not in ('off', 'false', '0')
            )
        else:
            self.live_feedback = bool(live_feedback)

    def directory(self):
        """Read a recent directory; stale identities cannot authorize any work."""
        value = json.loads((self.state / 'identities.json').read_text(encoding='utf-8'))
        if time.time() * 1000 - value['updated_at'] > 180000:
            raise RuntimeError('企业身份信息已过期，等待 ERP 恢复后继续')
        return value['users']

    def refresh(self, force=False):
        """Replace the entire trusted directory atomically, including removed roles and users."""
        # A foreground request may read an unexpired snapshot while another refresh runs.
        # directory() still rejects it after 180 seconds; concurrent calls do not wait for source I/O.
        if not self.refresh_lock.acquire(blocking=force):
            return
        try:
            if not force and time.time() - self.last_refresh < 30:
                return
            started_at, started = time.time(), time.monotonic()
            self.directory_last_attempt = int(started_at * 1000)
            def check_age():
                if time.monotonic() - started >= 180:
                    raise RuntimeError('Directory refresh exceeded the identity freshness window')
            old = identity.current()
            identity.set_current(identity.system_actor('dsh-directory'))
            try:
                self.directory_phase = 'erp_directory'
                people = erp.directory()
                check_age()
                if not isinstance(people, dict) or not people.get('success'):
                    raise RuntimeError('ERP directory unavailable')
                self.directory_phase = 'erp_roles'
                roles = erp.get('/api/erp/roles', timeout=45)
                check_age()
                if not isinstance(roles, dict) or not roles.get('success'):
                    raise RuntimeError('ERP roles unavailable')
                self.directory_phase = 'feishu_directory'
                members = feishu_people()
                check_age()
                self.directory_phase = 'identity_validation'
                users = []
                for row in members:
                    oid = row['open_id']
                    email = (row.get('enterprise_email') or row.get('email') or '').strip().lower()
                    # ERP supplies established account links by open_id; names cannot select a session.
                    emails = {p['email'].strip().lower() for p in people.get('people') or []
                              if p.get('open_id') == oid and p.get('email')}
                    if email:
                        emails.add(email)
                    if not email and len(emails) == 1:
                        email = next(iter(emails))
                    user = {'id': 'feishu:' + oid, 'email': email, 'emails': sorted(emails),
                        'name': row['name'], 'roles': [], 'tokens': {
                            'browser': secrets.token_urlsafe(32), 'erp': secrets.token_urlsafe(32)},
                        'feishuOpenId': oid, 'active': True}
                    user['roles'] = sorted(r for r, members in roles.get('roles', {}).items()
                                           if set(user['emails']) & set(members))
                    users.append(user)
                aliases = [email for user in users for email in user['emails']]
                if len(aliases) != len(set(aliases)):
                    raise RuntimeError('An ERP account is linked to multiple Feishu people')
                check_age()
                self.directory_phase = 'snapshot_publish'
                tmp = self.state / 'identities.json.tmp'
                tmp.write_text(json.dumps({'updated_at': int(started_at * 1000),
                    'users': users}, ensure_ascii=False), encoding='utf-8')
                os.chmod(tmp, 0o600)
                check_age()
                tmp.replace(self.state / 'identities.json')
                self.last_refresh = started_at
                self.directory_failure = None
            except Exception as error:
                self.directory_failure = {'source': self.directory_phase, 'kind': type(error).__name__}
                raise
            finally:
                self.directory_phase = 'idle'
                identity.set_current(old)
        finally:
            self.refresh_lock.release()

    def directory_health(self):
        """Expose freshness and failed source categories without directory entries or response bodies."""
        result = {'refreshing': self.refresh_lock.locked(), 'source': self.directory_phase,
                  'last_attempt_at': self.directory_last_attempt, 'failure': self.directory_failure}
        try:
            value = json.loads((self.state / 'identities.json').read_text(encoding='utf-8'))
            age = time.time() * 1000 - value['updated_at']
            return {**result, 'updated_at': value['updated_at'], 'age_ms': age, 'fresh': age <= 180000}
        except (OSError, ValueError, KeyError, TypeError):
            return {**result, 'fresh': False}

    def directory_tick(self, stop=None):
        """Refresh identities independently of message delivery, group polling and inbox processing."""
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                self.refresh()
            except Exception:
                print('[dsh] 身份目录刷新失败：' + json.dumps(self.directory_failure, ensure_ascii=False), flush=True)
            stop.wait(15)

    def _ensure_directory(self):
        """Avoid blocking foreground Feishu turns when directory_tick already keeps identities fresh."""
        try:
            value = json.loads((self.state / 'identities.json').read_text(encoding='utf-8'))
            if time.time() * 1000 - value['updated_at'] <= 90000:
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.refresh()

    def user(self, principal):
        """Accept only people currently present in the authoritative company directory."""
        self._ensure_directory()
        user = next((p for p in self.directory() if p['active'] and
            (p['id'] == principal or (principal and (p['email'] == principal or principal in p.get('emails', []))))), None)
        if not user:
            raise ValueError('无法确认飞书成员身份，请管理员核对飞书可见范围与 ERP 账号绑定')
        return user

    def call(self, method, path, user=None, source='erp', payload=None):
        """Call the private runtime using a process-owned secret and verified user id."""
        headers = {'X-SOAI-Internal-Key': self.key}
        if user:
            headers.update({'X-SOAI-User-Id': user['id'], 'X-SOAI-Source': source})
        response = requests.request(method, self.base + path, headers=headers, json=payload, timeout=20)
        response.raise_for_status()
        value = response.json()
        if value.get('error') and 'state' not in value:
            raise RuntimeError(value['error'])
        return value

    def chat(self, text, actor, surface='erp', history=None, session_id=None,
             chat_id=None, allow_send=False, on_event=None):
        """Use dsh's persisted per-person history; caller-supplied history is not model input."""
        if not actor.email or actor.surface == 'system':
            raise ValueError('对话必须有已验证的企业邮箱')
        if not text.strip():
            raise ValueError('text 不能为空')
        user = self.user(actor.email)
        state = self.call('GET', '/state', user)
        if not state.get('has_history') and isinstance(history, list):
            quoted = [{'role': row.get('role'), 'content': str(row.get('content') or '')[:4000]}
                      for row in history[-24:] if isinstance(row, dict) and row.get('role') in ('user', 'assistant')]
            available = max(0, 23500 - len(text))
            if quoted and available > 0:
                text = 'ERP 入口已有的历史对话摘录（用于衔接，不替代当前业务证据）：\n' + json.dumps(quoted, ensure_ascii=False)[:available] + '\n\n当前消息：\n' + text
        payload = {'event_id': str(uuid4()), 'text': text}
        if session_id and re.fullmatch(r'[0-9a-fA-F-]{36}', str(session_id)):
            payload['context'] = {'origin_session_id': session_id}
        job = self.call('POST', '/messages', user, payload=payload)
        deadline = time.monotonic() + int(os.getenv('SOAI_CHAT_WAIT_SECONDS', '840'))
        while time.monotonic() < deadline:
            job = self.call('GET', '/jobs/' + job['id'], user)
            if job['state'] == 'done':
                if on_event:
                    on_event('delta', {'text': job['result']})
                return job['result']
            if job['state'] in ('failed', 'cancelled'):
                raise RuntimeError(job.get('error') or '工作已取消')
            time.sleep(0.5)
        raise RuntimeError('工作仍保存在队列中继续执行，请稍后查看工作状态，不要重复提交')

    def routine(self, action, options):
        """Operational HTTP routes enqueue the same durable work as the dsh clock."""
        job = self.call('POST', '/routines', payload={'action': action,
            'event_id': 'manual:' + str(uuid4()), 'options': options})
        deadline = time.monotonic() + 840
        while time.monotonic() < deadline:
            job = self.call('GET', '/routine-jobs/' + job['id'])
            if job['state'] == 'done':
                return json.loads(job['result'])
            if job['state'] in ('failed', 'cancelled'):
                raise RuntimeError(job.get('error') or 'Routine stopped')
            time.sleep(0.5)
        return {'success': False, 'pending': True, 'job_id': job['id'], 'error': '工作仍在持久队列中，请勿重复提交'}

    def ops_poke(self, payload=None):
        """Wake the real-time operational stream immediately upon ERP/instrument write."""
        return self.call('POST', '/ops-poke', payload=payload or {})

    def accept_event(self, event_id, event):
        """Commit the verified raw event before the HTTP acknowledgement."""
        if not isinstance(event_id, str) or not event_id or len(event_id) > 200:
            raise ValueError('Missing event id')
        encoded = json.dumps(event, sort_keys=True, ensure_ascii=False)
        with self.lock, self.db:
            old = self.db.execute('SELECT event FROM inbox WHERE id=?', (event_id,)).fetchone()
            if old and old['event'] != encoded:
                raise ValueError('Conflicting event id')
            mid=(event.get('message') or {}).get('message_id')
            if mid and self.db.execute("SELECT 1 FROM inbox WHERE json_extract(event,'$.message.message_id')=? LIMIT 1",(mid,)).fetchone():
                return
            self.db.execute('INSERT OR IGNORE INTO inbox(id,event) VALUES(?,?)', (event_id, encoded))
        self.inbox_wake.set()

    def _start_typing_indicator(self, user_id, message_id):
        """Attach Feishu's native Typing indicator in the background so the user gets <300ms visual feedback."""
        if not self.live_feedback or not user_id or not message_id or not str(message_id).startswith('om_'):
            return
        def _worker():
            try:
                resp = requests.post(
                    f'{feishu._FS}/im/v1/messages/{message_id}/reactions',
                    headers=feishu._h(),
                    json={'reaction_type': {'emoji_type': 'Typing'}},
                    timeout=4,
                )
                data = resp.json() if resp.status_code < 300 else {}
                rid = (data.get('data') or {}).get('reaction_id')
                if data.get('code') == 0 and rid:
                    with self.typing_lock:
                        now_ts = time.time()
                        stale = [k for k, v in self.typing_reactions.items() if now_ts - v[2] > 120]
                        for k in stale:
                            self.typing_reactions.pop(k, None)
                        self.typing_reactions[message_id] = (message_id, rid, now_ts, user_id)
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def _start_placeholder_card(self, user, origin_message_id, *, is_p2p, chat_id, plan_title=None):
        """Immediately send an editable placeholder card ('正在编辑...') and update it in-place when ready."""
        if not self.live_feedback or not origin_message_id or not str(origin_message_id).startswith('om_'):
            return
        entry = {
            'ready': threading.Event(),
            'done_event': threading.Event(),
            'card_mid': None,
            'chat_id': chat_id if not is_p2p else None,
            'user_id': user['id'],
            'started': time.time(),
            'custom_updated': False,
        }
        with self.typing_lock:
            now_ts = time.time()
            for k in [k for k, v in self.placeholder_cards.items() if now_ts - v['started'] > 1800]:
                self.placeholder_cards.pop(k, None)
            self.placeholder_cards[origin_message_id] = entry

        clean_title = str(plan_title or '').strip()
        initial_head = f'🧭 **Neon 已接单 · 正在规划：{clean_title}...**' if clean_title else '⏳ **正在理解问题与规划步骤...**'
        initial_note = '正在编辑 · Neon 深度规划轨已启动...'

        def _worker():
            try:
                body = {
                    'msg_type': 'interactive',
                    'content': _build_feishu_card(initial_head, status_note=initial_note),
                    'uuid': hashlib.sha256(('placeholder:' + origin_message_id).encode()).hexdigest()[:32],
                }
                if is_p2p:
                    url = f'{feishu._FS}/im/v1/messages'
                    params = {'receive_id_type': 'open_id'}
                    body['receive_id'] = user['feishuOpenId']
                else:
                    url = f'{feishu._FS}/im/v1/messages/{origin_message_id}/reply'
                    params = None
                resp = requests.post(url, headers=feishu._h(), params=params, json=body, timeout=8)
                data = resp.json() if resp.status_code < 500 else {}
                mid = (data.get('data') or {}).get('message_id')
                actual_chat = (data.get('data') or {}).get('chat_id')
                if data.get('code') == 0 and mid:
                    entry['card_mid'] = mid
                    if actual_chat:
                        entry['chat_id'] = actual_chat
                    try:
                        with self.lock, self.db:
                            self.db.execute(
                                'INSERT OR REPLACE INTO placeholder_cards(origin_mid,card_mid,chat_id,user_id,started) VALUES(?,?,?,?,?)',
                                (origin_message_id, mid, entry['chat_id'], user['id'], entry['started']),
                            )
                    except Exception:
                        pass
                else:
                    print(f"[dsh] 占位卡片未发出 status={resp.status_code} code={data.get('code')} msg={data.get('msg')}", flush=True)
            except Exception as err:
                print(f"[dsh] 占位卡片异常: {type(err).__name__}: {err}", flush=True)
            finally:
                entry['ready'].set()

            # Fallback heartbeat at 4s only if no real tool/thinking step has updated the card yet
            if entry['card_mid'] and not entry['done_event'].wait(timeout=4.0):
                try:
                    if not entry['done_event'].is_set() and not entry['custom_updated']:
                        requests.patch(
                            f"{feishu._FS}/im/v1/messages/{entry['card_mid']}",
                            headers=feishu._h(),
                            json={'content': _build_feishu_card('💭 **正在拉取业务上下文...**', status_note='正在编辑 · Neon 规划准备中...')},
                            timeout=6,
                        )
                except Exception:
                    pass
        threading.Thread(target=_worker, daemon=True).start()

    def _pop_persisted_placeholder(self, origin_mid):
        if not origin_mid:
            return None
        try:
            with self.lock, self.db:
                row = self.db.execute(
                    'SELECT card_mid, chat_id, user_id FROM placeholder_cards WHERE origin_mid=?',
                    (origin_mid,),
                ).fetchone()
                if row:
                    self.db.execute('DELETE FROM placeholder_cards WHERE origin_mid=?', (origin_mid,))
                    return {'card_mid': row['card_mid'], 'chat_id': row['chat_id'], 'user_id': row['user_id']}
        except Exception:
            pass
        return None

    def _peek_persisted_placeholder(self, origin_mid):
        if not origin_mid:
            return None
        try:
            with self.lock:
                row = self.db.execute(
                    'SELECT card_mid, chat_id, user_id FROM placeholder_cards WHERE origin_mid=?',
                    (origin_mid,),
                ).fetchone()
                if row:
                    return {'card_mid': row['card_mid'], 'chat_id': row['chat_id'], 'user_id': row['user_id']}
        except Exception:
            pass
        return None

    def _find_orphaned_placeholder_card(self, chat_id, origin_mid):
        """Locate a pre-restart in-flight placeholder card replying to origin_mid so we can PATCH it in place."""
        if not self.live_feedback or not chat_id or not origin_mid:
            return None
        try:
            resp = requests.get(
                f'{feishu._FS}/im/v1/messages',
                headers=feishu._h(),
                params={
                    'container_id_type': 'chat',
                    'container_id': chat_id,
                    'page_size': 40,
                    'sort_type': 'ByCreateTimeDesc',
                },
                timeout=5,
            )
            val = resp.json() if resp.status_code < 300 else {}
            if val.get('code') != 0:
                return None
            for item in (val.get('data') or {}).get('items') or []:
                if item.get('parent_id') != origin_mid or item.get('msg_type') != 'interactive':
                    continue
                if (item.get('sender') or {}).get('sender_type') != 'app':
                    continue
                raw = str((item.get('body') or {}).get('content') or '')
                if '正在编辑' in raw or '正在拉取业务上下文' in raw or '已接单' in raw:
                    return item.get('message_id')
        except Exception:
            pass
        return None

    def update_progress(self, origin_message_id, headline, note=None, settle=False):
        """Update an in-flight placeholder card with the current real-time step, or settle it on background handoff."""
        if not self.live_feedback or not origin_message_id or not headline:
            return False
        if settle:
            with self.typing_lock:
                entry = self.placeholder_cards.pop(origin_message_id, None)
            persisted = self._pop_persisted_placeholder(origin_message_id)
            if entry:
                entry['done_event'].set()
                entry['ready'].wait(timeout=2.0)
                card_mid = entry.get('card_mid') or (persisted or {}).get('card_mid')
                uid = entry.get('user_id') or (persisted or {}).get('user_id')
            elif persisted:
                card_mid = persisted.get('card_mid')
                uid = persisted.get('user_id')
            else:
                return False
            self._clear_typing_indicator(uid, origin_message_id)
            if not card_mid:
                return False
            try:
                resp = requests.patch(
                    f'{feishu._FS}/im/v1/messages/{card_mid}',
                    headers=feishu._h(),
                    json={'content': _build_feishu_card(str(headline)[:12000], status_note=None)},
                    timeout=10,
                )
                return resp.status_code < 300 and (resp.json() or {}).get('code') == 0
            except Exception:
                return False

        with self.typing_lock:
            entry = self.placeholder_cards.get(origin_message_id)
        if entry:
            if entry['done_event'].is_set():
                return False
            entry['ready'].wait(timeout=1.5)
            with self.typing_lock:
                still_active = self.placeholder_cards.get(origin_message_id) is entry and not entry['done_event'].is_set()
                card_mid = entry.get('card_mid') if still_active else None
                if still_active:
                    entry['custom_updated'] = True
        else:
            persisted = self._peek_persisted_placeholder(origin_message_id)
            card_mid = (persisted or {}).get('card_mid')
        if not card_mid:
            return False
        try:
            resp = requests.patch(
                f'{feishu._FS}/im/v1/messages/{card_mid}',
                headers=feishu._h(),
                json={'content': _build_feishu_card(str(headline)[:300], status_note=str(note or '')[:160] or None)},
                timeout=5,
            )
            return resp.status_code < 300 and (resp.json() or {}).get('code') == 0
        except Exception:
            return False

    def _clear_typing_indicator(self, user_id, origin_message_id=None):
        """Remove active Typing reaction for the specific message (or fallback to user_id)."""
        entry = None
        with self.typing_lock:
            if origin_message_id and origin_message_id in self.typing_reactions:
                entry = self.typing_reactions.pop(origin_message_id, None)
            elif user_id:
                for k, v in list(self.typing_reactions.items()):
                    if len(v) >= 4 and v[3] == user_id:
                        entry = self.typing_reactions.pop(k, None)
                        break
        if not entry:
            return
        orig_mid, rid = entry[0], entry[1]
        def _worker():
            try:
                requests.delete(
                    f'{feishu._FS}/im/v1/messages/{orig_mid}/reactions/{rid}',
                    headers=feishu._h(),
                    timeout=4,
                )
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def communication_user(self, user_id, job_id, *, group=False):
        """Bind cross-channel communication to a live work lease and its verified requester."""
        if not isinstance(job_id, str) or not re.fullmatch(r'[0-9a-fA-F-]{36}', job_id):
            raise ValueError('Invalid work id')
        if autonomy_enabled():
            job = self.call('GET', '/communication-jobs/' + job_id)
            if job.get('user_id') != user_id or job.get('state') != 'running' or (job.get('lease_until') or 0) <= time.time()*1000:
                raise ValueError('当前工作已结束或不属于你，不能继续发送消息')
            if user_id.startswith('system:'):
                context = json.loads(job.get('context_json') or '{}')
                review = (job.get('source') == 'system' and user_id.startswith('system:coo-review:')
                          and str(job.get('event_id') or '').startswith('coo-review:'))
                mail = (job.get('source') == 'business-mail'
                        and re.fullmatch(r'soai-mail:[a-f0-9]{64}', str(job.get('event_id') or ''))
                        and user_id == 'system:business-mail:' + job['event_id'][10:]
                        and context.get('business_mail_principal') == 'soai-business-mail')
                routine = user_id == 'system:coo' and job.get('source') == 'system'
                if not (review or mail or routine):
                    raise ValueError('Unsupported autonomous communication identity')
                return {'id': user_id, 'name': '张大飞 / David Zhang', 'active': True, 'feishuOpenId': ''}
            return self.user(user_id)
        user = self.user(user_id)
        job = self.call('GET', '/jobs/' + job_id, user)
        if job.get('user_id') != user_id or job.get('state') != 'running' or (job.get('lease_until') or 0) <= time.time()*1000:
            raise ValueError('当前工作已结束或不属于你，不能继续发送消息')
        # Only a person's own request may post to a group; automatic task work stays private.
        if group and (job.get('item_id') or str(job.get('event_id') or '').startswith(('erp-task:', 'task-private-reply:'))):
            raise ValueError('自动续办和催办只允许私聊，不能向群发送')
        return user

    def available_groups(self, user):
        """List bot groups under David's grant, otherwise groups shared with the requester."""
        if autonomy_enabled():
            return feishu.chats()
        return [chat for chat in feishu.chats() if any(
            member['open_id'] == user['feishuOpenId'] for member in feishu.members(chat['chat_id'], refresh=True))]

    def send(self, key, user_id, text, kind=None, reply_to=None, chat_id=None, reply_chat_id=None, mention_ids=None, origin_message_id=None):
        """Use Feishu's uuid deduplication and stop ambiguous retries after its one-hour window."""
        user = self.user(user_id)
        if chat_id is not None and (reply_to is not None or not isinstance(chat_id, str)
                                   or not re.fullmatch(r'oc_[A-Za-z0-9_-]{1,197}', chat_id)):
            raise ValueError('Invalid group target')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('消息内容不能为空')
        target_type = 'directed_chat' if chat_id else 'reply' if reply_to else 'open_id'
        target_id = chat_id or reply_to or user['feishuOpenId']
        if reply_to is not None and not re.fullmatch(r'om_[A-Za-z0-9_-]{1,197}', reply_to):
            raise ValueError('Invalid reply message id')
        if reply_chat_id is not None and (not reply_to or not re.fullmatch(r'oc_[A-Za-z0-9_-]{1,197}',reply_chat_id)):
            raise ValueError('Invalid reply chat id')
        if user['feishuOpenId'].startswith('unavailable:'):
            raise ValueError('责任人未绑定飞书，结果已保存在工作状态中')
        if len(text.encode('utf-8')) > 18000:
            result = None
            for index, offset in enumerate(range(0, len(text), 4000)):
                result = self._send_target(f'{key}:{index}', user_id, target_type,
                                           target_id, text[offset:offset+4000], reply_chat_id, mention_ids,
                                           origin_message_id=(origin_message_id if index == 0 else None))
                if not reply_to and not chat_id:
                    self.record_dm(user, text[offset:offset+4000], result, kind)
            return result
        result = self._send_target(key, user_id, target_type, target_id, text, reply_chat_id, mention_ids,
                                   origin_message_id=origin_message_id)
        if not reply_to and not chat_id:
            self.record_dm(user, text, result, kind)
        return result

    def record_dm(self, user, text, mid, kind):
        """Keep existing COO receipts aware of new inquiry and work notifications."""
        if kind not in ('inquiry', 'nudge'):
            return
        import store
        store.log_dm(kind, text, to_open_id=user['feishuOpenId'], to_email=user['email'] or user['id'],
                     to_name=user['name'], message_id=mid)

    def _send_open_id(self, key, user_id, open_id, text):
        """The recipient is resolved from ERP or a verified inbound Feishu event."""
        return self._send_target(key, user_id, 'open_id', open_id, text)

    def _group_mentions(self, user_id, chat_id, mention_ids, *, autonomous=False):
        """Check the bot, mentions and, without standing authorization, the requester."""
        if autonomous:
            if not autonomy_enabled():
                raise ValueError('David自主通信授权未开启')
            if not any(chat['chat_id'] == chat_id for chat in feishu.chats()):
                raise ValueError('David不在目标群，不能发送消息')
            requester = None
        else:
            requester = self.user(user_id)
        members = feishu.members(chat_id, refresh=True)
        if requester and not any(member['open_id'] == requester['feishuOpenId'] for member in members):
            raise ValueError('只能向你与 SOAI 都在的群发送消息，请核对群名')
        mentioned = []
        for oid in mention_ids:
            person = next((m for m in members if m['open_id'] == oid), None)
            if not person:
                raise ValueError('要 @ 的同事不在这个群里')
            mentioned.append({'tag': 'at', 'user_id': oid, 'user_name': person.get('name') or ''})
        return mentioned or ([{'tag': 'at', 'user_id': requester['feishuOpenId'], 'user_name': requester['name']}] if requester else [])

    def communicate(self, key, value):
        """Deliver David's leased work to a verified member or a bot-visible group."""
        if not autonomy_enabled():
            raise ValueError('David自主通信授权未开启')
        user_id, job_id = value['user_id'], value['job_id']
        self.communication_user(user_id, job_id, group=value.get('channel') == 'group')
        if value.get('channel') == 'group':
            target_type, target = 'directed_chat', value.get('chat_id')
            if not isinstance(target, str) or not re.fullmatch(r'oc_[A-Za-z0-9_-]{1,197}', target):
                raise ValueError('Invalid group target')
            if value.get('recipient_id'):
                raise ValueError('群消息不能同时指定私聊收件人')
        elif value.get('channel') == 'dm':
            if value.get('chat_id') or value.get('mention_ids'):
                raise ValueError('私聊消息不能指定群或群提及')
            recipient = self._communication_recipient(value.get('recipient_id'))
            target_type, target = 'open_id', recipient['feishuOpenId']
        else:
            raise ValueError('通信渠道必须为dm或group')
        return self._send_target(key, user_id, target_type, target, value.get('text'),
                                 mention_ids=value.get('mention_ids'), autonomy_grant='david-v1',
                                 communication_job_id=job_id)

    def send_file(self, key, value):
        """Upload a file from the session's Python workspace and send it to an authorized Feishu group or DM."""
        import hashlib
        from uuid import NAMESPACE_URL, uuid5
        user_id, job_id = value['user_id'], value['job_id']
        session_id = str(value.get('session_id') or '')
        file_name = str(value.get('file_name') or '').strip()
        channel = value.get('channel') or ('group' if value.get('chat_id') else 'dm')
        if not file_name or '/' in file_name or '\\' in file_name or file_name in ('.', '..'):
            raise ValueError('file_name 只能是当前工作目录下的纯文件名，不能包含路径')
        if not session_id:
            raise ValueError('缺少会话编号，无法定位工作目录文件')
        self.communication_user(user_id, job_id, group=(channel == 'group'))
        digest = hashlib.sha256(session_id.encode('utf-8')).hexdigest()[:24]
        slug = re.sub(r'[^A-Za-z0-9_-]', '', session_id)[:24] or 'session'
        workspace = (self.state / 'python-workspaces' / f'{slug}-{digest}').resolve()
        target_path = (workspace / file_name).resolve()
        if target_path.parent != workspace or not target_path.is_file():
            raise ValueError(f'当前会话工作目录中找不到文件：{file_name}（请先用 run_python 在 soai.workspace 下生成）')
        data = target_path.read_bytes()
        if not data:
            raise ValueError(f'文件为空，不能发送：{file_name}')
        if len(data) > 30 * 1024 * 1024:
            raise ValueError('文件超过 30MB 飞书发送上限')
        if channel == 'group':
            chat_id = str(value.get('chat_id') or '').strip()
            if not re.fullmatch(r'oc_[A-Za-z0-9_-]{1,197}', chat_id):
                raise ValueError('Invalid group target')
            if not any(chat['chat_id'] == chat_id for chat in feishu.chats()):
                raise ValueError('机器人不在目标群，不能发送文件')
            if not autonomy_enabled():
                requester = self.user(user_id)
                if not any(m['open_id'] == requester['feishuOpenId'] for m in feishu.members(chat_id, refresh=True)):
                    raise ValueError('只能向你与 SOAI 都在的群发送文件')
            receive_type, receive_id = 'chat_id', chat_id
        elif channel == 'dm':
            recipient_id = str(value.get('recipient_id') or user_id).strip()
            recipient = self._communication_recipient(recipient_id) if autonomy_enabled() else self.user(user_id)
            if not autonomy_enabled() and recipient_id not in (recipient['id'], recipient['feishuOpenId']):
                raise ValueError('未开启自主通信时只能发送文件给自己')
            receive_type, receive_id = 'open_id', recipient['feishuOpenId']
        else:
            raise ValueError('channel 必须为 group 或 dm')
        file_key = feishu.upload_file(file_name, data)
        req_uuid = str(uuid5(NAMESPACE_URL, 'soai-dsh-file:' + key))[:50] if key else None
        mid = feishu.send_file(receive_type, receive_id, file_key, uuid=req_uuid)
        return {'success': True, 'message_id': mid, 'file_key': file_key, 'file_name': file_name,
                'bytes': len(data), 'channel': channel, receive_type: receive_id}

    def _communication_recipient(self, target):
        """Resolve one active company member without accepting names or arbitrary open IDs."""
        self.refresh()
        matches = [p for p in self.directory() if p.get('active') and target in (p['id'], p['feishuOpenId'])]
        if len(matches) != 1:
            raise ValueError('私聊收件人不是当前已验证企业成员，请使用通讯录中的成员id')
        return matches[0]

    def communication_receipt(self, key, value, message_id):
        """Return a DM's actual conversation from the durable send or a read of that exact message."""
        recipient = self._communication_recipient(value.get('recipient_id'))
        with self.lock:
            row = self.db.execute('SELECT * FROM sends WHERE id=?', (key,)).fetchone()
        if (not row or row['target_type'] != 'open_id' or row['target_id'] != recipient['feishuOpenId']
                or row['message_id'] != message_id or row['user_id'] != value.get('user_id')
                or row['text'] != value.get('text') or row['communication_job_id'] != value.get('job_id')
                or row['autonomy_grant'] != 'david-v1'):
            raise ValueError('私聊回执与原发送对象或消息不一致')
        result = {'success': True, 'channel': 'dm', 'message_id': message_id, 'recipient_id': recipient['id']}
        chat_id = row['conversation_chat_id']
        if not chat_id:
            try:
                response = requests.get(feishu._FS + '/im/v1/messages/' + message_id,
                                        headers=feishu._h(), timeout=30)
                response.raise_for_status()
                body = response.json()
                data = body.get('data') if isinstance(body, dict) else None
                items = data.get('items') if isinstance(data, dict) else None
                if isinstance(body, dict) and body.get('code') == 0 and isinstance(items, list) and len(items) == 1:
                    item = items[0]
                    if (isinstance(item, dict) and item.get('message_id') == message_id
                            and item.get('chat_type', 'p2p') == 'p2p'):
                        chat_id = item.get('chat_id')
            except (requests.RequestException, ValueError, TypeError):
                # Delivery is already recorded; a failed read must never cause another send.
                chat_id = None
            if isinstance(chat_id, str) and re.fullmatch(r'oc_[A-Za-z0-9_-]{1,197}', chat_id):
                with self.lock, self.db:
                    current = self.db.execute('SELECT conversation_chat_id FROM sends WHERE id=?', (key,)).fetchone()
                    if current['conversation_chat_id'] not in (None, chat_id):
                        raise ValueError('原私聊回执的会话不一致')
                    self.db.execute('UPDATE sends SET conversation_chat_id=? WHERE id=? AND conversation_chat_id IS NULL',
                                    (chat_id, key))
        if isinstance(chat_id, str) and re.fullmatch(r'oc_[A-Za-z0-9_-]{1,197}', chat_id):
            return {**result, 'chat_id': chat_id, 'conversation_verified': True}
        return {**result, 'conversation_verified': False,
                'receipt_note': '消息已经发送，但真实私聊会话尚未核验，暂不能登记事项问询；不要重复发送。'}

    def _send_target(self, key, user_id, target_type, target_id, text, conversation_chat_id=None, mention_ids=None,
                     autonomy_grant=None, communication_job_id=None, origin_message_id=None):
        """Persist delivery intent and send Markdown in Feishu's native post content.

        'directed_chat' is a leased David communication or a group post explicitly requested by a person;
        routine broadcasts to a group ('chat_id') stay disabled."""
        if target_type not in ('open_id', 'reply', 'directed_chat'):
            raise ValueError('派工、通知等主动消息只允许私聊，群里只发当次回复或提问人明确要求的消息')
        if not isinstance(key, str) or not key or len(key) > 200:
            raise ValueError('Invalid delivery id')
        if not isinstance(text, str) or not text.strip() or len(text.encode('utf-8')) > 18000:
            raise ValueError('消息内容不能为空，且单次不能超过18000字节')
        if not isinstance(mention_ids, (list, type(None))) or any(
                not isinstance(oid, str) or not re.fullmatch(r'ou[-_][A-Za-z0-9_-]{1,197}', oid) for oid in (mention_ids or [])):
            raise ValueError('Invalid mention IDs')
        if len(mention_ids or []) > 50:
            raise ValueError('一次最多提及50位群成员')
        if target_type == 'directed_chat':
            conversation_chat_id = target_id
        mention_ids=sorted(set(mention_ids or []))
        if mention_ids and target_type != 'directed_chat':
            raise ValueError('私聊消息不使用群提及')
        head = None
        if target_type == 'directed_chat':
            with self.lock:
                done = self.db.execute('SELECT message_id, started FROM sends WHERE id=?', (key,)).fetchone()
            # Skip the live membership call when the row is already sent or too old to retry.
            if not (done and (done['message_id'] or time.time() - done['started'] > 3500)):
                head = self._group_mentions(user_id, target_id, mention_ids, autonomous=autonomy_grant == 'david-v1')
        if autonomy_grant:
            if autonomy_grant != 'david-v1' or not communication_job_id:
                raise ValueError('Invalid communication grant')
            # Sent receipts remain readable after revocation; unsent intents stop immediately.
            with self.lock:
                saved = self.db.execute('SELECT message_id FROM sends WHERE id=?', (key,)).fetchone()
            if not (saved and saved['message_id']):
                if not autonomy_enabled():
                    raise ValueError('David自主通信授权未开启')
                if target_type == 'open_id':
                    self._communication_recipient(target_id)
        with self.lock, self.db:
            row = self.db.execute('SELECT * FROM sends WHERE id=?', (key,)).fetchone()
            if row and (row['user_id'] != user_id or row['text'] != text or row['target_id'] != target_id or row['target_type'] != target_type
                        or json.loads(row['mention_ids'])!=mention_ids
                        or row['autonomy_grant'] != autonomy_grant or row['communication_job_id'] != communication_job_id
                        or (row['conversation_chat_id'] is not None and row['conversation_chat_id']!=conversation_chat_id
                            and not (target_type == 'open_id' and conversation_chat_id is None))):
                raise ValueError('Delivery id conflicts with another message')
            if row and row['conversation_chat_id'] is None and conversation_chat_id is not None:
                self.db.execute('UPDATE sends SET conversation_chat_id=? WHERE id=? AND conversation_chat_id IS NULL',
                                (conversation_chat_id,key))
            if row and row['message_id']:
                return row['message_id']
            if row and time.time() - row['started'] > 3500:
                raise RuntimeError('送达状态待人工核对，超过去重窗口后不自动重发')
            self.db.execute('INSERT OR IGNORE INTO sends(id,user_id,text,started,target_type,target_id,conversation_chat_id,mention_ids,autonomy_grant,communication_job_id) VALUES(?,?,?,?,?,?,?,?,?,?)',
                            (key, user_id, text, time.time(), target_type, target_id,conversation_chat_id,json.dumps(mention_ids),autonomy_grant,communication_job_id))
            self.inflight_sends.add(key)
        try:
            lookup_orig = origin_message_id or (target_id if target_type == 'reply' else None)
            if lookup_orig and not head and target_type in ('open_id', 'reply'):
                with self.typing_lock:
                    card_entry = self.placeholder_cards.pop(lookup_orig, None)
                persisted_card = self._pop_persisted_placeholder(lookup_orig)
                resolved_card_mid = None
                resolved_card_chat = None
                if card_entry:
                    card_entry['done_event'].set()
                    card_entry['ready'].wait(timeout=2.5)
                    resolved_card_mid = card_entry.get('card_mid') or (persisted_card or {}).get('card_mid')
                    resolved_card_chat = card_entry.get('chat_id') or (persisted_card or {}).get('chat_id')
                elif persisted_card:
                    resolved_card_mid = persisted_card.get('card_mid')
                    resolved_card_chat = persisted_card.get('chat_id')
                elif target_type == 'reply' and conversation_chat_id:
                    resolved_card_mid = self._find_orphaned_placeholder_card(conversation_chat_id, lookup_orig)
                    resolved_card_chat = conversation_chat_id
                if resolved_card_mid:
                    try:
                        patch_resp = requests.patch(
                            f'{feishu._FS}/im/v1/messages/{resolved_card_mid}',
                            headers=feishu._h(),
                            json={'content': _build_feishu_card(text, status_note=None)},
                            timeout=20,
                        )
                        patch_val = patch_resp.json() if patch_resp.status_code < 300 else {}
                        if patch_resp.status_code < 300 and patch_val.get('code') == 0:
                            with self.lock, self.db:
                                self.db.execute('UPDATE sends SET message_id=? WHERE id=?', (resolved_card_mid, key))
                                if (target_type == 'open_id' and isinstance(resolved_card_chat, str)
                                        and re.fullmatch(r'oc_[A-Za-z0-9_-]{1,197}', resolved_card_chat)):
                                    self.db.execute('UPDATE sends SET conversation_chat_id=? WHERE id=? AND conversation_chat_id IS NULL',
                                                    (resolved_card_chat, key))
                            self._clear_typing_indicator(user_id, lookup_orig)
                            return resolved_card_mid
                    except Exception:
                        pass
                    if card_entry or persisted_card:
                        def _cleanup_orphan(mid_to_del=resolved_card_mid):
                            try:
                                requests.delete(f'{feishu._FS}/im/v1/messages/{mid_to_del}', headers=feishu._h(), timeout=5)
                            except Exception:
                                pass
                        threading.Thread(target=_cleanup_orphan, daemon=True).start()
            body = {'msg_type': 'post', 'content': json.dumps({
                        'zh_cn': {'content': [[{'tag': 'md', 'text': text}]]}}, ensure_ascii=False),
                    'uuid': hashlib.sha256(key.encode()).hexdigest()[:32]}
            if head:
                body['content'] = json.dumps({'zh_cn': {'content': [head, [{'tag': 'md', 'text': text}]]}}, ensure_ascii=False)
            if target_type == 'reply':
                url, params = feishu._FS + '/im/v1/messages/' + target_id + '/reply', None
            else:
                receive = 'chat_id' if target_type == 'directed_chat' else target_type
                url, params = feishu._FS + '/im/v1/messages', {'receive_id_type': receive}
                body['receive_id'] = target_id
            response = requests.post(url, headers=feishu._h(), params=params, json=body, timeout=30)
            response.raise_for_status()
            value = response.json()
            mid = value.get('data', {}).get('message_id')
            if value.get('code') != 0 or not mid:
                raise RuntimeError('飞书送达失败：' + str(value.get('code')))
            with self.lock, self.db:
                self.db.execute('UPDATE sends SET message_id=? WHERE id=?', (mid, key))
                actual_chat = (value.get('data') or {}).get('chat_id')
                if (target_type == 'open_id' and isinstance(actual_chat, str)
                        and re.fullmatch(r'oc_[A-Za-z0-9_-]{1,197}', actual_chat)
                        and (value.get('data') or {}).get('chat_type', 'p2p') == 'p2p'):
                    self.db.execute('UPDATE sends SET conversation_chat_id=? WHERE id=? AND conversation_chat_id IS NULL',
                                    (actual_chat, key))
            self._clear_typing_indicator(user_id, lookup_orig)
            return mid
        finally:
            with self.lock:
                self.inflight_sends.discard(key)

    def routine_delivery(self, value):
        """Allow delivery only while the code-owned routine holds its durable lease."""
        job = self.call('GET', '/routine-jobs/' + value['job_id'])
        if job['state'] != 'running' or job['lease_until'] <= time.time()*1000:
            raise ValueError('Routine lease is not active')
        mode = value['mode']
        recipient = value['recipient']
        if mode == 'dm':
            if not any(p['feishuOpenId'] == recipient for p in self.directory()):
                raise ValueError('Routine recipient is not a company Feishu member')
            kind = 'open_id'
        elif mode == 'chat':
            raise ValueError('派工、通知及其他主动消息只能私聊，不能广播到群')
        else:
            raise ValueError('Unknown notification mode')
        return self._send_target(value['key'], 'routine:' + mode + ':' + recipient,
                                 kind, recipient, value['text'])

    def retry_deliveries(self):
        """Continue committed notifications even if their original worker has exited."""
        with self.lock:
            all_rows = self.db.execute('SELECT * FROM sends WHERE message_id IS NULL AND target_id IS NOT NULL LIMIT 10').fetchall()
            rows = [r for r in all_rows if r['id'] not in self.inflight_sends]
        for row in rows:
            try:
                if row['target_type'] == 'open_id' and not any(p['feishuOpenId'] == row['target_id'] for p in self.directory()):
                    raise ValueError('Recipient is no longer in the company directory')
                self._send_target(row['id'], row['user_id'], row['target_type'], row['target_id'], row['text'],row['conversation_chat_id'],json.loads(row['mention_ids']),
                                  autonomy_grant=row['autonomy_grant'], communication_job_id=row['communication_job_id'])
            except Exception as error:
                with self.lock, self.db:
                    self.db.execute('UPDATE sends SET error=? WHERE id=?', (str(error), row['id']))

    def process_event(self, event_id, event):
        """Persist the verified conversation and quoted message for replies at their origin."""
        import re
        import ingest
        import store
        msg = event.get('message') or {}
        oid = ((event.get('sender') or {}).get('sender_id') or {}).get('open_id')
        if (event.get('sender') or {}).get('sender_type','user')!='user':
            return
        is_p2p = msg.get('chat_type') == 'p2p'
        mentions = msg.get('mentions') or []
        bot = feishu.bot_info() if not is_p2p else {}
        bot_id = bot.get('open_id')
        if oid==bot_id:
            return
        with self.lock:
            related = any(self.db.execute(
                "SELECT 1 FROM sends WHERE message_id=? AND (conversation_chat_id=? OR (target_type='directed_chat' AND target_id=?))",
                (mid, msg.get('chat_id'),msg.get('chat_id'))).fetchone() for mid in [msg.get('parent_id'), msg.get('root_id')] if mid)
        explicit=is_p2p or related or any(_mention_open_id(m) == bot_id for m in mentions)
        if not explicit and not mentions and not (msg.get('parent_id') or msg.get('root_id')):
            from message_intake import normalized
            if addresses_david(normalized(event)['text'], bot.get('name')):
                # A display-name salutation cannot make a foreign chat a trusted entrance.
                explicit = any(chat['chat_id'] == msg.get('chat_id') for chat in feishu.chats())
        self._ensure_directory()
        user = next((u for u in self.directory() if u['feishuOpenId'] == oid), None)
        if not user:
            if oid and explicit:
                self._send_target('unbound:' + event_id, 'feishu:' + oid,
                    'open_id' if is_p2p else 'reply', oid if is_p2p else msg['message_id'],
                    '收到消息了。当前应用可见的企业飞书通讯录里还没有你的账号，暂时不能读取个人会话或操作业务。请管理员核对应用的通讯录可见范围后重试；使用飞书助手不要求企业邮箱。')
            return
        meeting_requests = getattr(self, 'meeting_requests', None)
        if explicit and meeting_requests:
            from message_intake import normalized
            if meeting_requests(event_id, event, user, normalized(event)['text']):
                return
        try:
            store.upsert_msgs([ingest.row_from_event(event, None, {oid: user['name']})])
            if is_p2p:
                store.remember_p2p(oid, msg.get('chat_id'), user['name'])
        except Exception as error:
            print('[dsh] 飞书附件索引暂不可用：' + type(error).__name__, flush=True)
        from erp_evolver import handle_group_reply
        if handle_group_reply(self, event_id, event, user):
            return
        from message_intake import prompt, recent_evidence, task_reply
        if task_reply(self,event_id,event,user,bot_id):
            return
        continuation=None
        if not explicit:
            if msg.get('message_type') not in ('text','post'):
                return
            from group_routing import continuation as route_continuation
            continuation=route_continuation(self,event_id,event,user)
            if not continuation:
                from group_risk_triage import inspect_unmentioned
                inspect_unmentioned(self, event_id, event, user)
                return
        text = prompt(event,recent_evidence(self,event))
        for mention in mentions:
            text = text.replace(mention.get('key') or '\0',
                ' ' if _mention_open_id(mention) == bot_id else '@' + mention.get('name', ''))
        text = text.strip()
        if text:
            context = {'chat_id': msg['chat_id'], 'chat_type': 'p2p' if is_p2p else 'group',
                       'message_id': msg['message_id']}
            if msg.get('parent_id'):
                context['parent_id'] = msg['parent_id']
            if continuation:
                text='群内接话：你此前在本群对我说：'+json.dumps(continuation,ensure_ascii=False)+'\n\n我现在接着回答：'+text
            mid = msg.get('message_id')
            self._start_typing_indicator(user['id'], mid)
            job = self.call('POST', '/messages', user, 'feishu', {'event_id': event_id, 'text': text,
                'context': context})
            job_meta = job if isinstance(job, dict) else {}
            if job_meta.get('track') != 'fast':
                self._start_placeholder_card(
                    user, mid, is_p2p=is_p2p, chat_id=msg.get('chat_id'),
                    plan_title=job_meta.get('plan_title'),
                )

    def poll_waiting_groups(self):
        """Recover unmentioned colleague replies and continuously sense watched internal groups."""
        interval=int(os.getenv('COO_WAITING_GROUP_POLL_SECONDS','30'))
        if interval<1:raise ValueError('COO_WAITING_GROUP_POLL_SECONDS must be positive')
        if time.time()-self.last_group_poll<interval:return
        self.last_group_poll=time.time()
        groups=list(self.call('GET','/waiting-groups').get('groups',[]))
        seen={g['chat_id'] for g in groups if g.get('chat_id')}
        ambient_on=autonomy_enabled() and os.getenv('SOAI_AMBIENT_GROUP_POLL','on').strip().lower() not in ('off','false','0')
        if ambient_on:
            from group_risk_triage import allowed_chats
            from erp_evolver import upgrade_chat_id
            now_ms=int(time.time()*1000)
            watched_chats=set(allowed_chats())
            upg_chat=upgrade_chat_id()
            if upg_chat:
                watched_chats.add(upg_chat)
            for chat_id in sorted(watched_chats):
                if chat_id and chat_id not in seen:
                    groups.append({'chat_id':chat_id,'since_ms':now_ms,'ambient_only':True})
                    seen.add(chat_id)
        for group in groups:
            chat=group['chat_id']
            with self.lock:
                cursor=self.db.execute('SELECT * FROM group_poll_cursor WHERE chat_id=?',(chat,)).fetchone()
            start_ms=cursor['at_ms'] if cursor else group['since_ms']
            end_ms=cursor['end_ms'] if cursor and cursor['page_token'] else int(time.time()*1000)
            overlap_sec=60 if (not cursor and group.get('ambient_only')) else 300
            params={'container_id_type':'chat','container_id':chat,'page_size':50,'sort_type':'ByCreateTimeAsc',
                'start_time':max(1,int(start_ms/1000)-overlap_sec),'end_time':int(end_ms/1000)}
            if cursor and cursor['page_token']:params['page_token']=cursor['page_token']
            response=requests.get(feishu._FS+'/im/v1/messages',headers=feishu._h(),params=params,timeout=30)
            response.raise_for_status();value=response.json()
            if value.get('code')!=0:raise RuntimeError('等待群消息读取失败：'+str(value.get('code')))
            page=value.get('data') or {};messages=page.get('items') or []
            for message in messages:
                sender=message.get('sender') or {}
                if sender.get('sender_type')!='user':continue
                norm_mentions=[
                    {'key':m.get('key'),'name':m.get('name'),
                     'id':m.get('id') if isinstance(m.get('id'),dict) else {'open_id':str(m.get('id') or '')}}
                    for m in (message.get('mentions') or []) if isinstance(m,dict)
                ]
                event={'sender':{'sender_type':'user','sender_id':{'open_id':sender.get('id')}},
                    'message':{'chat_id':chat,'chat_type':'group','message_id':message['message_id'],
                        'message_type':message.get('msg_type'),'content':(message.get('body') or {}).get('content') or '{}',
                        'create_time':message.get('create_time'),'mentions':norm_mentions,
                        **{key:message[key] for key in ('parent_id','root_id') if message.get(key)}}}
                self.accept_event('poll:'+message['message_id'],event)
            token=page.get('page_token') if page.get('has_more') else None
            if page.get('has_more') and (not token or cursor and token==cursor['page_token']):
                raise RuntimeError('等待群分页游标无效，保留原水位')
            with self.lock,self.db:
                self.db.execute('''INSERT INTO group_poll_cursor(chat_id,at_ms,page_token,end_ms) VALUES(?,?,?,?)
                    ON CONFLICT(chat_id) DO UPDATE SET at_ms=excluded.at_ms,page_token=excluded.page_token,end_ms=excluded.end_ms''',
                    (chat,start_ms if token else end_ms,token,end_ms))

    def _drain_inbox(self):
        """Process live inbound Feishu events immediately ahead of background polling."""
        while True:
            with self.lock:
                rows = self.db.execute("SELECT * FROM inbox WHERE state='pending' AND attempts<10 ORDER BY rowid LIMIT 10").fetchall()
            if not rows:
                return
            for row in rows:
                try:
                    self.process_event(row['id'], json.loads(row['event']))
                    with self.lock, self.db:
                        self.db.execute("UPDATE inbox SET state='done',error=NULL WHERE id=?", (row['id'],))
                except Exception as error:
                    with self.lock, self.db:
                        self.db.execute('UPDATE inbox SET attempts=attempts+1,error=? WHERE id=?',
                                        (str(error), row['id']))

    def tick(self, stop=None):
        """Recover pending transport events after either process or container restart."""
        stop = stop or threading.Event()
        while not stop.is_set():
            self.inbox_wake.clear()
            try:
                self._drain_inbox()
                self.retry_deliveries()
                self.poll_waiting_groups()
                self._drain_inbox()
                from erp_evolver import process_due_upgrades
                process_due_upgrades(self.state, transport=self)
            except Exception as error:
                print('[dsh] 入口暂时受阻：' + type(error).__name__, flush=True)
            if stop.is_set():
                break
            self.inbox_wake.wait(timeout=5)


def _switch(name, default):
    """Read an on/off Railway variable; anything else stops startup instead of guessing."""
    value = os.getenv(name, default).strip().lower()
    if value in ('on', 'true', '1'):
        return True
    if value in ('off', 'false', '0'):
        return False
    raise ValueError(name + ' must be on or off')


def _review_mode():
    """SOAI_COO_REVIEW: off, observe (judge and record, do not act) or on; anything else stops startup."""
    value = os.getenv('SOAI_COO_REVIEW', 'off').strip().lower()
    if value in ('on', 'true', '1'):
        return 'on'
    if value in ('off', 'false', '0'):
        return 'off'
    if value == 'observe':
        return 'observe'
    raise ValueError('SOAI_COO_REVIEW must be on, off or observe')


def _review_hours(value):
    """Read hours like 8-23 or 8,12,18 (China time); a malformed value stops startup."""
    hours = set()
    for part in [p.strip() for p in value.split(',') if p.strip()]:
        first, _, last = part.partition('-')
        if not first.isdigit() or (last and not last.isdigit()):
            raise ValueError('SOAI_COO_REVIEW_HOURS looks like 8-23 or 8,12,18')
        start, end = int(first), int(last or first)
        if start > end or end > 23:
            raise ValueError('SOAI_COO_REVIEW_HOURS must be within 0-23')
        hours.update(range(start, end + 1))
    if not hours:
        raise ValueError('SOAI_COO_REVIEW_HOURS is empty')
    return sorted(hours)


def _quiet_hours(value):
    """Quiet hours like 21:00-08:30 (China time) for proactive messages; off disables. Malformed stops startup."""
    value = value.strip()
    if value.lower() in ('off', 'false', '0', ''):
        return None
    m = re.fullmatch(r'([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)', value)
    if not m or m.group(1, 2) == m.group(3, 4):
        raise ValueError('SOAI_DSH_QUIET_HOURS looks like 21:00-08:30, or off')
    return value


def configuration(state, public_port):
    """Build a production-only composition without demo accounts or simulation endpoints."""
    deepseek_model = os.getenv('SOAI_DSH_MODEL', 'deepseek-v4-pro')
    deepseek_fast = os.getenv('SOAI_DSH_FAST_MODEL', 'deepseek-flash')
    gemini_key_present = bool(os.getenv('GEMINI_API_KEY', '').strip())
    requested_provider = os.getenv('SOAI_DSH_PROVIDER', '').strip()
    use_gemini = gemini_key_present and requested_provider != 'deepseek-official'
    gemini_model = os.getenv('SOAI_GEMINI_MODEL', 'gemini-4-neon').strip() or 'gemini-4-neon'
    gemini_fast = os.getenv('SOAI_GEMINI_FAST_MODEL', 'gemini-4-hydrogen').strip() or 'gemini-4-hydrogen'
    return {'sandbox': False, 'host': '127.0.0.1', 'port': 8767,
        'stateDir': str(state), 'identitiesPath': str(state / 'identities.json'),
        'pythonPath': sys.executable, 'erpUrl': erp.BASE,
        'llmUrl': (os.getenv('DEEPSEEK_BASE') or 'https://api.deepseek.com/anthropic').rstrip('/'),
        'feishuSendUrl': f'http://127.0.0.1:{public_port}/internal/dsh/delivery',
        'feishuVerificationToken': secrets.token_urlsafe(32), 'modelMode': 'live',
        'provider': 'gemini-official' if use_gemini else 'deepseek-official',
        'geminiEnabled': use_gemini,
        'model': gemini_model if use_gemini else deepseek_model,
        'fastModel': gemini_fast if use_gemini else deepseek_fast,
        'fallbackProvider': 'deepseek-official',
        'fallbackModel': deepseek_model,
        'fallbackFastModel': deepseek_fast,
        'geminiCooldownMs': int(os.getenv('SOAI_GEMINI_COOLDOWN_MS', '900000')),
        'reasoningEffort': os.getenv('SOAI_DSH_REASONING_EFFORT', 'high' if use_gemini else 'max'),
        'maxOutputTokens': int(os.getenv('SOAI_DSH_MAX_TOKENS', '32768')),
        'completionGate': _switch('SOAI_DSH_COMPLETION_GATE', 'on'),
        'davidAutonomy': autonomy_enabled(),
        'responsibilities': {'quality': dsh_config.get('QUALITY_OWNER'),
                             'warehouse': dsh_config.get('WAREHOUSE_OWNER')},
        'erpWrite': _switch('SOAI_ERP_WRITE', 'off'),
        'matterWork': _switch('SOAI_MATTER_WORK', 'off'),
        'closureReviewBatch': int(os.getenv('SOAI_MATTER_REVIEW_BATCH', '3')),
        'erpWriteDavidEmail': dsh_config.get('SOAI_ERP_SERVICE_EMAIL').strip().lower(),
        'gateMaxSteps': int(os.getenv('SOAI_DSH_GATE_MAX_STEPS', '2')),
        'taskMaxRounds': int(os.getenv('SOAI_DSH_TASK_MAX_ROUNDS', '20')),
        'llmRetries': int(os.getenv('SOAI_DSH_LLM_RETRIES', '3')),
        'repeatReminder': _switch('SOAI_DSH_REPEAT_REMINDER', 'on'),
        'timeContext': _switch('SOAI_DSH_TIME_CONTEXT', 'on'),
        # COO review lane ships off; it is turned on with Railway variables after deployment.
        'cooReview': _review_mode() != 'off',
        'cooReviewObserve': _review_mode() == 'observe',
        'cooReviewReasoningEffort': (os.getenv('SOAI_COO_REVIEW_REASONING_EFFORT', '').strip() or 'low'),
        'cooReviewTurnTimeoutMs': int(os.getenv('SOAI_COO_REVIEW_TURN_TIMEOUT_MS', '900000')),
        'cooMeetings': _switch('SOAI_COO_MEETINGS', 'off'),
        'cooReviewHours': _review_hours(os.getenv('SOAI_COO_REVIEW_HOURS', '8-21')),
        'cooDigestTo': os.getenv('SOAI_COO_DIGEST_TO', '').strip() or dsh_config.default('SOAI_COO_DIGEST_TO'),
        'businessMail': bool(os.getenv('COO_SOAI_MAILBOX_JSON', '').strip()),
        'businessMailPollMs': int(os.getenv('COO_SOAI_MAIL_POLL_MS', '60000')),
        'businessMailBatchSize': int(os.getenv('COO_SOAI_MAIL_BATCH_SIZE', '20')),
        'businessMailReasoningEffort': os.getenv('SOAI_BUSINESS_MAIL_REASONING_EFFORT', 'low').strip() or 'low',
        'businessMailTurnTimeoutMs': int(os.getenv('SOAI_BUSINESS_MAIL_TURN_TIMEOUT_MS', '900000')),
        'taskSyncCacheMs': int(os.getenv('SOAI_TASK_SYNC_CACHE_MS', '30000')),
        'dualTrack': _switch('SOAI_DUAL_TRACK', 'on'),
        'backgroundProvider': os.getenv('SOAI_BACKGROUND_PROVIDER', 'gemini-official' if use_gemini else 'deepseek-official').strip() or ('gemini-official' if use_gemini else 'deepseek-official'),
        'backgroundModel': os.getenv('SOAI_BACKGROUND_MODEL', (os.getenv('SOAI_GEMINI_ARGON_MODEL', 'gemini-4-argon').strip() or 'gemini-4-argon') if use_gemini else deepseek_model).strip() or ((os.getenv('SOAI_GEMINI_ARGON_MODEL', 'gemini-4-argon').strip() or 'gemini-4-argon') if use_gemini else deepseek_model),
        'backgroundReasoningEffort': os.getenv('SOAI_BACKGROUND_REASONING_EFFORT', 'low' if use_gemini else 'off').strip() or ('low' if use_gemini else 'off'),
        'chatConcurrency': int(os.getenv('SOAI_CHAT_CONCURRENCY', '6')),
        'mailConcurrency': int(os.getenv('SOAI_MAIL_CONCURRENCY', '1')),
        'backgroundConcurrency': int(os.getenv('SOAI_BACKGROUND_CONCURRENCY', '1')),
        'wecomChat': _switch('SOAI_WECOM_CHAT', 'off'),
        'wecomAccountOwner': os.getenv('SOAI_WECOM_ACCOUNT_OWNER', '').strip(),
        'wecomStreamMaxAgeMs': int(os.getenv('SOAI_WECOM_STREAM_MAX_AGE_MS', '240000')),
        'toolPruneThresholdChars': int(os.getenv('SOAI_TOOL_PRUNE_THRESHOLD_CHARS', '96000')),
        'toolPruneHeadChars': int(os.getenv('SOAI_TOOL_PRUNE_HEAD_CHARS', '64000')),
        'toolPruneTailChars': int(os.getenv('SOAI_TOOL_PRUNE_TAIL_CHARS', '20000')),
        'pythonExec': _switch('SOAI_PYTHON_EXEC', 'on'),
        'pythonExecTimeoutMs': int(os.getenv('SOAI_PYTHON_EXEC_TIMEOUT_MS', '120000')),
        'pythonExecMaxToolCalls': int(os.getenv('SOAI_PYTHON_EXEC_MAX_TOOL_CALLS', '80')),
        'subagents': _switch('SOAI_SUBAGENTS', 'on'),
        'subagentTimeoutMs': int(os.getenv('SOAI_SUBAGENT_TIMEOUT_MS', '90000')),
        'subagentParallelism': int(os.getenv('SOAI_SUBAGENT_PARALLELISM', '12')),
        'opsStream': _switch('SOAI_OPS_STREAM', 'on'),
        'opsStreamPollMs': int(os.getenv('SOAI_OPS_STREAM_POLL_MS', '30000')),
        'erpEvolver': _switch('SOAI_ERP_EVOLVER', 'on'),
        'mainChatId': feishu.MAIN_CHAT_ID or '',
        **({
            'subagentModel': os.getenv('SOAI_GEMINI_SUBAGENT_MODEL', 'gemini-4-hydrogen').strip() or 'gemini-4-hydrogen',
            'subagentArgonModel': os.getenv('SOAI_GEMINI_ARGON_MODEL', 'gemini-4-argon').strip() or 'gemini-4-argon',
        } if use_gemini else {}),
        **({'quietHours': q} if (q := _quiet_hours(os.getenv('SOAI_DSH_QUIET_HOURS', '21:00-08:30'))) else {}),
        'pollMs': 1000, 'leaseMs': 60000, 'retryMs': 30000, 'maxAttempts': 3,
        'followupMs': int(os.getenv('SOAI_FOLLOWUP_MS', '14400000')),
        'taskSyncMs': int(os.getenv('SOAI_TASK_SYNC_MS', '60000')),
        'turnTimeoutMs': 600000, 'maxIpcBytes': int(os.getenv('SOAI_MAX_IPC_BYTES', '8000000')), 'maxRequestBytes': 128000,
        'identityMaxAgeMs': 180000}


def main():
    """Stop both children together; Railway owns whole-service restart."""
    state = Path(os.environ.get('SOAI_DSH_STATE', '/data/soai-dsh')).resolve()
    if os.getenv('RAILWAY_ENVIRONMENT_ID') and not os.path.ismount('/data'):
        raise RuntimeError('/data 必须挂 Railway 持久卷，拒绝使用临时磁盘启动')
    for key in ['DEEPSEEK_API_KEY', 'COO_KEY', 'FEISHU_APP_ID', 'FEISHU_APP_SECRET', 'FEISHU_VERIFICATION_TOKEN']:
        if not os.getenv(key):
            raise RuntimeError(key + ' is required')
    os.environ['SOAI_INTERNAL_KEY'] = secrets.token_urlsafe(48)
    os.environ['SOAI_DSH_PRODUCTION'] = '1'
    os.environ['SOAI_DSH_STATE'] = str(state)
    transport = Transport(state, os.environ['SOAI_INTERNAL_KEY'])
    transport.refresh(force=True)
    transport.db.close()
    port = int(os.environ.get('PORT', '8080'))
    path = state / 'production.json'
    path.write_text(json.dumps(configuration(state, port)), encoding='utf-8')
    os.chmod(path, 0o600)
    children = []
    def stop(*_args):
        for child in children:
            child.terminate()
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        children.append(subprocess.Popen(['node', str(ROOT / 'runtime/main.mjs'), str(path)]))
        children.append(subprocess.Popen([sys.executable, '-m', 'gunicorn', '-w', '1', '-k', 'gthread',
            '--threads', '32', '--timeout', '900', '--graceful-timeout', '30', '--access-logfile', '-',
            '--error-logfile', '-', '-b', f'0.0.0.0:{port}', 'transport:app'], cwd=ROOT))
        while all(child.poll() is None for child in children):
            time.sleep(1)
        raise RuntimeError('dsh runtime or transport exited; supervisor is stopping')
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=35)
            except subprocess.TimeoutExpired:
                child.kill()


if __name__ == '__main__':
    main()
