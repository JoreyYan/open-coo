"""Feishu calendar for COO meetings, as the app (bot) identity: free/busy, create with attendees, cancel.

Needs the app's calendar scopes (更新日历及日程信息, 读取日历忙闲信息). Slot rules live in runtime/coo-review.mjs;
this module only talks to Feishu.
"""
from datetime import datetime, timedelta, timezone
import time
import requests
from business import coo_agent

CHINA = timezone(timedelta(hours=8))


def _call(method, path, *, retry=False, **kwargs):
    feishu = coo_agent.feishu
    for attempt in range(3 if retry else 1):
        try:
            response = requests.request(method, feishu._FS + path, headers=feishu._h(), timeout=30, **kwargs)
            break
        except requests.exceptions.ConnectionError:
            if attempt == 2 or not retry:
                raise
            time.sleep(1 + attempt)
    try:
        value = response.json()
    except ValueError:
        value = {}
    if response.status_code >= 300 or value.get('code') != 0:
        raise RuntimeError(f'飞书日历接口失败 {path.split("?")[0]}: {value.get("code")} {value.get("msg") or response.status_code}')
    return value.get('data') or {}


def _rfc3339(seconds):
    return datetime.fromtimestamp(seconds, CHINA).isoformat()


def _seconds(value):
    return int(datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp())


def freebusy(request):
    """Busy intervals (unix seconds) of every attendee between time_min and time_max."""
    busy, by_person = [], {}
    for open_id in request['open_ids']:
        data = _call('POST', '/calendar/v4/freebusy/list?user_id_type=open_id', retry=True, json={
            'time_min': _rfc3339(request['time_min']), 'time_max': _rfc3339(request['time_max']), 'user_id': open_id})
        mine = [[_seconds(row['start_time']), _seconds(row['end_time'])] for row in data.get('freebusy_list') or []]
        busy.extend(mine)
        by_person[open_id] = mine
    return {'busy': busy, 'by_person': by_person}


def _primary():
    calendars = _call('POST', '/calendar/v4/calendars/primary?user_id_type=open_id', retry=True).get('calendars') or []
    calendar_id = ((calendars[0] if calendars else {}).get('calendar') or {}).get('calendar_id')
    if not calendar_id:
        raise RuntimeError('机器人没有主日历，请在飞书开放平台确认应用已开启机器人能力和日历权限')
    return calendar_id


def create(request):
    """Create the event on the bot's primary calendar (a Feishu video meeting unless video is off), then invite the attendees."""
    calendar_id = _primary()
    key = request['idempotency_key']
    uuid = '-'.join([key[:8], key[8:12], key[12:16], key[16:20], key[20:32]])
    body = {'summary': request['summary'][:255], 'description': request['description'],
            'need_notification': True, 'vchat': {'vc_type': 'vc' if request.get('video', True) else 'no_meeting'},
            'visibility': 'default', 'attendee_ability': 'can_see_others', 'free_busy_status': 'busy',
            'reminders': [{'minutes': 10}],
            'start_time': {'timestamp': str(int(request['start'])), 'timezone': 'Asia/Shanghai'},
            'end_time': {'timestamp': str(int(request['end'])), 'timezone': 'Asia/Shanghai'}}
    if request.get('location'):
        body['location'] = {'name': str(request['location'])[:255]}
    event = _call('POST', f'/calendar/v4/calendars/{calendar_id}/events?user_id_type=open_id&idempotency_key={uuid}',
                  json=body).get('event') or {}
    event_id = event.get('event_id')
    if not event_id:
        raise RuntimeError('飞书没有返回日程编号')
    _call('POST', f'/calendar/v4/calendars/{calendar_id}/events/{event_id}/attendees?user_id_type=open_id', json={
        'attendees': [{'type': 'user', 'user_id': open_id, 'is_optional': False} for open_id in request['open_ids']],
        'need_notification': True})
    link = event.get('app_link')
    try:
        detail = _call('GET', f'/calendar/v4/calendars/{calendar_id}/events/{event_id}', retry=True).get('event') or {}
        link = (detail.get('vchat') or {}).get('meeting_url') or link
    except Exception:
        pass  # The invitation already carries the video link; the message just falls back to the event link.
    return {'calendar_id': calendar_id, 'event_id': event_id, 'link': link}


def cancel(request):
    _call('DELETE', f"/calendar/v4/calendars/{request['calendar_id']}/events/{request['event_id']}?need_notification=true")
    return {'cancelled': True}


def run(request):
    actions = {'freebusy': freebusy, 'create': create, 'cancel': cancel}
    if request.get('action') not in actions:
        raise ValueError('Unknown meeting action')
    return actions[request['action']](request)
