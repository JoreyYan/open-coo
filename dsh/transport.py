"""Production HTTP entrances preserve COO authentication and use the dsh runtime."""
import hmac
import json
import os
import threading
from production import Transport
from flask import jsonify, request, Response, stream_with_context
_schedule = {key: os.environ.get(key) for key in ['COO_SCHED', 'COO_INGEST']}
os.environ['COO_SCHED'] = '0'
os.environ['COO_INGEST'] = '0'
import app as legacy
for _key, _value in _schedule.items():
    if _value is None:
        os.environ.pop(_key, None)
    else:
        os.environ[_key] = _value

transport = Transport(os.environ['SOAI_DSH_STATE'], os.environ['SOAI_INTERNAL_KEY'])
app = legacy.app
legacy.agent.chat = transport.chat
def _no_old_model(*_args, **_kwargs):
    raise RuntimeError('Models run only in dsh')
legacy.llm.complete_text = _no_old_model
legacy.llm.chat_with_tools = _no_old_model
threading.Thread(target=transport.tick, daemon=True).start()
threading.Thread(target=transport.directory_tick, daemon=True).start()
from meeting_bot import INVITE_EVENT, OBSERVED_EVENTS, MeetingBot
meetings = MeetingBot.for_transport(transport)
transport.meeting_requests = meetings.request_from_message
threading.Thread(target=meetings.run, daemon=True).start()


def health():
    """Health is ready only when the private dsh runtime and fresh directory are ready."""
    try:
        transport.directory()
        status = transport.call('GET', '/health')
        return jsonify({**status, 'service': 'soai-coo', 'persistent': True, 'directory': transport.directory_health()})
    except Exception:
        return jsonify({'ok': False, 'service': 'soai-coo', 'runtime': 'dsh',
                        'directory': transport.directory_health()}), 503


def feishu_event():
    """Decrypt, authenticate, and durably enqueue before acknowledging Feishu."""
    body = request.get_json(silent=True) or {}
    try:
        if body.get('encrypt'):
            body = legacy._decrypt(body['encrypt'])
        token = (body.get('header') or {}).get('token') or body.get('token') or ''
        expected = os.environ.get('FEISHU_VERIFICATION_TOKEN', '')
        if not expected or not hmac.compare_digest(str(token), expected):
            return jsonify({'code': 1, 'msg': 'bad token'}), 403
        if body.get('type') == 'url_verification':
            return jsonify({'challenge': body.get('challenge')})
        header = body.get('header') or {}
        if header.get('event_type') == 'im.message.receive_v1':
            transport.accept_event(header.get('event_id'), body.get('event') or {})
        elif header.get('event_type') == INVITE_EVENT:
            meetings.accept_invite(header.get('event_id'), body.get('event') or {})
        elif header.get('event_type') in OBSERVED_EVENTS:
            meetings.observe(header['event_type'], body.get('event') or {})
        return jsonify({'code': 0})
    except ValueError:
        return jsonify({'code': 1, 'msg': 'invalid event'}), 400


app.view_functions['health'] = health
app.view_functions['feishu_event'] = feishu_event


@app.route('/internal/dsh/delivery', methods=['POST'])
def delivery():
    """Only the private runtime can drain the durable notification outbox."""
    if not hmac.compare_digest(request.headers.get('X-SOAI-Internal-Key', ''), transport.key):
        return jsonify({'success': False}), 403
    value = request.get_json() or {}
    try:
        mid = transport.send(request.headers.get('Idempotency-Key', ''), value['user_id'], value['text'],
                             value.get('kind'), reply_to=value.get('reply_to'), reply_chat_id=value.get('reply_chat_id'),
                             origin_message_id=value.get('origin_message_id'))
        return jsonify({'success': True, 'message_id': mid})
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 503


@app.route('/internal/dsh/progress', methods=['POST'])
def progress():
    """Push real-time tool/thinking progress onto an active Feishu placeholder card."""
    if not hmac.compare_digest(request.headers.get('X-SOAI-Internal-Key', ''), transport.key):
        return jsonify({'success': False}), 403
    value = request.get_json() or {}
    ok = transport.update_progress(
        value.get('origin_message_id'),
        value.get('headline'),
        value.get('note'),
        settle=bool(value.get('settle', False)),
    )
    return jsonify({'success': True, 'updated': ok})


@app.route('/work/state')
def work_state():
    """Expose the current person's durable work through the existing service authentication."""
    actor = legacy._actor_from_headers(default_system=False)
    return jsonify(transport.call('GET', '/state', transport.user(actor.email)))


@app.route('/work/accounts')
def work_accounts():
    """Resolve only the authenticated caller's current Feishu principal and ERP aliases."""
    actor = legacy._actor_from_headers(default_system=False)
    try:
        user = transport.user(actor.email)
    except ValueError:
        return jsonify({'success': True, 'identity_linked': False, 'accounts': [actor.email]})
    accounts = {user['id'], actor.email, *user.get('emails', [])}
    if user.get('email'):
        accounts.add(user['email'])
    return jsonify({'success': True, 'identity_linked': True, 'accounts': sorted(accounts)})


@app.route('/work/board')
def work_board():
    """Read registered company work for an ERP-authenticated administrator, without running routines."""
    import task_board
    try:
        actor = legacy._actor_from_headers(default_system=False)
    except ValueError:
        return jsonify({'success': False, 'error': '需要管理员身份'}), 403
    if actor.surface != 'erp' or not actor.is_admin:
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    result = task_board.build(lambda: transport.call('GET', '/board/items', transport.user(actor.email))['items'])
    try:
        transport.refresh()
        result['people'] = [{'id': p['id'], 'name': p['name']} for p in transport.directory() if p['active']]
        result['directory_ok'] = True
    except Exception:
        result.update(people=[], directory_ok=False)
    return jsonify(result)


@app.route('/work/board/people')
def board_people():
    """Return active Feishu identities for assigning work; credentials and account aliases remain private."""
    try:
        actor = legacy._actor_from_headers(default_system=False)
        if actor.surface != 'erp' or not actor.is_admin:
            raise ValueError('Administrator required')
    except ValueError:
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    try:
        transport.refresh()
        return jsonify({'success': True, 'people': [{'id': p['id'], 'name': p['name']}
                        for p in transport.directory() if p['active']]})
    except Exception:
        return jsonify({'success': False, 'error': '飞书通讯录暂不可用'}), 503


# Internal delivery/progress routes have their own process secret; all public data routes keep X-COO-Key.
legacy.OPEN_ROUTES.update({'delivery', 'progress'})


@app.route('/work/matters', methods=['GET'])
@app.route('/work/matters/<task_no>', methods=['GET'])
def work_matters(task_no=None):
    """Read people, task scope and recorded verification without running work or sending messages."""
    try:
        actor = legacy._actor_from_headers(default_system=False)
        if actor.surface != 'erp' or not actor.is_admin:
            raise ValueError('Administrator required')
    except ValueError:
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    q, person = request.args.get('q', '').strip(), request.args.get('person', '').strip()
    if len(q) > 200 or len(person) > 100:
        return jsonify({'success': False, 'error': '查询条件过长'}), 400
    try:
        offset = int(request.args.get('offset', '0'))
        if offset < 0:
            raise ValueError('Invalid offset')
    except ValueError:
        return jsonify({'success': False, 'error': '历史记录页码无效'}), 400
    import matter_service
    try:
        value = (matter_service.context(task_no, actor, event_offset=offset, event_limit=50) if task_no else
                 matter_service.list_view(actor, q=q, person=person))
        if not value.get('success'):
            return jsonify({'success': False, 'error': '未找到该事项'}), 404
    except PermissionError:
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    except ValueError:
        return jsonify({'success': False, 'error': '台账尚未就绪或查询条件无效，请稍后重试'}), 400
    except Exception:
        return jsonify({'success': False, 'error': '人员与事项台账暂时读取失败，请稍后重试'}), 503
    result = jsonify(value)
    result.headers['Cache-Control'] = 'no-store'
    return result


@app.route('/work/receipts', methods=['GET'])
def work_receipts():
    """Expose only bounded administrator receipt diagnostics; reading never resumes or repeats work."""
    try:
        actor = legacy._actor_from_headers(default_system=False)
        if actor.surface != 'erp' or not actor.is_admin:
            return jsonify({'success': False, 'error': '仅管理员可见'}), 403
        value = transport.call('GET', '/receipts', transport.user(actor.email))
        response = jsonify(value)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except ValueError:
        return jsonify({'success': False, 'error': '无法核实管理员身份'}), 403
    except Exception:
        return jsonify({'success': False, 'error': '回执诊断暂不可读'}), 503


def _ops_authorized():
    expected = os.environ.get('COO_KEY', '')
    provided = request.headers.get('X-COO-Key', '') or request.args.get('key', '')
    return bool(expected and provided and hmac.compare_digest(str(provided), str(expected)))


@app.route('/work/ops/summary', methods=['GET'])
def ops_summary():
    """Read-only operational summary for administrators (lanes, attention buckets, receipts, health)."""
    if not _ops_authorized():
        return jsonify({'success': False, 'error': 'Forbidden'}), 403
    try:
        data = transport.call('GET', '/ops/panel')
        data['directory'] = transport.directory_health()
        response = jsonify(data)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 503


@app.route('/work/ops/panel', methods=['GET'])
def ops_panel():
    """Lightweight dark-mode HTML dashboard for SOAI runtime lanes and human-attention items."""
    if not _ops_authorized():
        return Response('Forbidden', status=403, mimetype='text/plain')
    from ops_panel_ui import PANEL_HTML
    response = Response(PANEL_HTML, status=200, mimetype='text/html; charset=utf-8')
    response.headers['Cache-Control'] = 'no-store'
    return response


legacy.OPEN_ROUTES.update({'ops_summary', 'ops_panel'})


@app.route('/internal/dsh/groups', methods=['POST'])
def groups():
    """List live bot groups under the configured communication grant."""
    if not hmac.compare_digest(request.headers.get('X-SOAI-Internal-Key', ''), transport.key):
        return jsonify({'success': False}), 403
    value = request.get_json() or {}
    try:
        user = transport.communication_user(value['user_id'], value['job_id'])
        return jsonify({'success': True, 'groups': transport.available_groups(user)})
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 400


@app.route('/internal/dsh/group-message', methods=['POST'])
def group_message():
    """Execute an authorized work's explicit group communication through the durable sender."""
    if not hmac.compare_digest(request.headers.get('X-SOAI-Internal-Key', ''), transport.key):
        return jsonify({'success': False}), 403
    value = request.get_json() or {}
    try:
        from david_identity import autonomy_enabled
        if autonomy_enabled():
            mid = transport.communicate(request.headers.get('Idempotency-Key', ''), {**value, 'channel': 'group'})
        else:
            transport.communication_user(value['user_id'], value['job_id'], group=True)
            mid = transport.send(request.headers.get('Idempotency-Key', ''), value['user_id'],
                                 value['text'], chat_id=value['chat_id'], mention_ids=value.get('mention_ids'))
        return jsonify({'success': True, 'message_id': mid, 'chat_id': value['chat_id']})
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 400


legacy.OPEN_ROUTES.update({'groups', 'group_message'})


@app.route('/internal/dsh/communicate', methods=['POST'])
def communicate():
    """Apply the server-owned David grant to a currently leased internal work item."""
    if not hmac.compare_digest(request.headers.get('X-SOAI-Internal-Key', ''), transport.key):
        return jsonify({'success': False}), 403
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        return jsonify({'success': False, 'error': 'Invalid communication request'}), 400
    try:
        key = request.headers.get('Idempotency-Key', '')
        mid = transport.communicate(key, value)
        if value['channel'] == 'dm':
            return jsonify(transport.communication_receipt(key, value, mid))
        return jsonify({'success': True, 'message_id': mid, 'channel': value['channel'],
                        **({'chat_id': value['chat_id']} if value['channel'] == 'group' else {})})
    except (ValueError, KeyError) as error:
        return jsonify({'success': False, 'error': str(error)}), 400
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 503


legacy.OPEN_ROUTES.add('communicate')


@app.route('/internal/dsh/send-file', methods=['POST'])
def send_file():
    """Upload and send a file created in the session's Python workspace to an authorized Feishu target."""
    if not hmac.compare_digest(request.headers.get('X-SOAI-Internal-Key', ''), transport.key):
        return jsonify({'success': False}), 403
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        return jsonify({'success': False, 'error': 'Invalid file send request'}), 400
    try:
        key = request.headers.get('Idempotency-Key', '')
        return jsonify(transport.send_file(key, value))
    except (ValueError, KeyError) as error:
        return jsonify({'success': False, 'error': str(error)}), 400
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 503


legacy.OPEN_ROUTES.add('send_file')


@app.route('/internal/dsh/routine-delivery', methods=['POST'])
def routine_delivery():
    """The durable routine worker uses the same persistent notification transport."""
    if not hmac.compare_digest(request.headers.get('X-SOAI-Internal-Key', ''), transport.key):
        return jsonify({'success': False}), 403
    try:
        mid = transport.routine_delivery(request.get_json() or {})
        return jsonify({'success': True, 'message_id': mid})
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 503


legacy.OPEN_ROUTES.add('routine_delivery')


def operational(action):
    """Preserve existing HTTP entry points while dsh owns every execution."""
    def execute():
        options = {'dry': request.method == 'GET' or request.args.get('dry') == '1',
                   'judge': request.args.get('judge', '1') != '0', 'force': request.args.get('force') == '1'}
        value = request.get_json(silent=True) or {}
        for key in ['chat_id', 'chat_name']:
            if value.get(key):
                options[key] = value[key]
        try:
            return jsonify(transport.routine(action, options))
        except Exception as error:
            return jsonify({'success': False, 'error': str(error)}), 503
    return execute


for _endpoint, _action in {'preview': 'preview', 'post_now': 'post', 'remind_now': 'remind',
        'evening_now': 'evening-dispatch', 'receipt_now': 'receipt', 'watch_now': 'watch', 'poll_now': 'poll-manual'}.items():
    app.view_functions[_endpoint] = operational(_action)


@app.route('/events/ops', methods=['POST'])
def events_ops():
    """Receive write-time shop-floor/ERP impulses (authenticated by X-COO-Key in legacy._gate)."""
    payload = request.get_json(silent=True) or {}
    try:
        transport.ops_poke(payload if isinstance(payload, dict) else {})
        return jsonify({'success': True})
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 503

