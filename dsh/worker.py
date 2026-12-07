"""One business operation for the native dsh plugin; no model or scheduler runs here."""
import dsh_config  # 本公司配置(值在 coo/site_config.json)
import json
import sys
from urllib.parse import urlparse
import requests
from business import BusinessTools, coo_agent
import mail_tools
import wecom_mail
import delivery_board
import business_mail
import david_work


def erp_write(request):
    """Use a verified employee or the deployment-owned David identity, never mail From or model JSON."""
    import os
    import erp_write_tools
    if os.getenv('SOAI_ERP_WRITE') != 'on' or request.get('name') not in erp_write_tools.NAMES:
        raise ValueError('ERP写操作服务未由服务器启用')
    context = {'erp_write_human_instruction': request.get('erp_write_human_instruction') is True}
    source_message = request.get('source_message')
    principal = request.get('erp_write_principal')
    if principal not in (None, 'david'):
        raise ValueError('ERP写操作服务身份无效')
    if principal == 'david':
        if os.getenv('SOAI_DAVID_AUTONOMY') != 'on':
            raise ValueError('David ERP常驻办理授权未开启')
        context.update(erp_write_principal='david', erp_write_human_instruction=False)
        email = dsh_config.get('SOAI_ERP_SERVICE_EMAIL').strip().lower()
        binding = {'email': email, 'name': 'David Zhang / COO', 'surface': 'erp',
                   'roles': ['admin'], 'allow_send': False}
        if request.get('erp_write_source_kind') == 'email':
            business_mail._scope(request)
            config = business_mail.configuration()
            if config is None or config['account']['address'].casefold() != email.casefold():
                raise ValueError('David ERP身份与专用邮箱配置不一致')
            box = business_mail._box(config)
            with box.database() as db:
                david_work._tables(db)
                source = david_work._source(request, box, db)
            context['mail_source'] = source
            source_message = source['quote']
    else:
        binding = request['binding']
    tools = BusinessTools(binding, source_message=source_message,
                          source_session_id=request.get('source_session_id'), erp_write_context=context)
    if principal == 'david':
        actor = coo_agent.identity.Actor(email=email, name='David Zhang / COO', surface='system',
                                        roles=frozenset({'admin'}), trace='david-erp:' + request['operation_id'])
        tools.actor = actor
        tools._context['actor'] = actor
    headers = coo_agent.identity.outbound_headers
    def bound_headers(actor, extra=None):
        return headers(actor, {**(extra or {}), 'Idempotency-Key': request['operation_id']})
    coo_agent.identity.outbound_headers = bound_headers
    try:
        return tools.execute(request['name'], request['arguments'])
    finally:
        coo_agent.identity.outbound_headers = headers


def material_lookup_read(request):
    """Bind David only for the exact material GET selected by an authorized native job."""
    import os
    from data_tools import MATERIAL_LOOKUP_PATH
    if (request.get('material_read_principal') != 'david' or request.get('name') != 'erp_get'
            or request.get('arguments', {}).get('path') != MATERIAL_LOOKUP_PATH
            or os.getenv('SOAI_DAVID_AUTONOMY') != 'on'):
        raise ValueError('物料身份只读服务授权无效')
    email = dsh_config.get('SOAI_ERP_SERVICE_EMAIL').strip().lower()
    tools = BusinessTools({'email': email, 'name': 'David Zhang / COO', 'roles': [],
                           'surface': 'erp', 'allow_send': False},
                          erp_write_context={'material_read_principal': 'david'})
    actor = coo_agent.identity.Actor(email=email, name='David Zhang / COO', surface='system',
                                    trace='david-material-read:' + request['operation_id'])
    tools.actor = actor
    tools._context['actor'] = actor
    return tools.execute(request['name'], request['arguments'])


def run(request):
    if request.get("operation") == "operator_coaching":
        from operator_coaching import run as coach
        return coach(request)
    """Consume identity from trusted plugin IPC, never from model arguments."""
    if request.get('material_read_principal') is not None and request.get('operation') != 'material_lookup_read':
        raise ValueError('物料身份授权只能用于精确只读查询')
    if request['operation'] == 'material_lookup_read':
        return material_lookup_read(request)
    if request['operation'] == 'model_status':
        import model_status
        return model_status.run(request)
    if request['operation'] in ('matter_receipt', 'matter_recover'):
        import matter_bridge
        return matter_bridge.receipt(request, resume=request['operation'] == 'matter_recover')
    if request['operation'] in ('matter_tool', 'matter_context', 'matter_verify'):
        import matter_bridge
        return matter_bridge.run(request)
    if request['operation'] == 'erp_write':
        return erp_write(request)
    if request['operation'] == 'mail':
        return mail_tools.run(request)
    if request['operation'] == 'business_mail':
        return business_mail.run(request)
    if request['operation'] == 'business_mail_scan':
        return business_mail.scan(request)
    if request['operation'] == 'business_mail_work':
        return david_work.run(request)
    if request['operation'] == 'delivery_board':
        return delivery_board.run(request)
    if request['operation'] == 'task_snapshot':
        import task_board
        import task_progress
        import items
        tasks = task_board.read_table('harness_task')
        if request.get('matter_work'):
            import matter_bridge
            import matter_service
            matter_actor = matter_bridge.service_actor('matter-poll')
            matter_service.authorize(matter_actor)
            consolidated = task_progress.reconcile_owners(tasks, matter_bridge.directory_users())
            if consolidated:
                print(json.dumps({'verified_owner_consolidation': consolidated}, ensure_ascii=False), file=sys.stderr)
        progress = task_progress.read()
        snapshot = [{**row, 'progress': task_progress.for_task(progress, row)} for row in tasks]
        reminders = {}
        for row in progress:
            after = items.reminder_after(row)
            if after and row.get('source') == 'task' and items.is_open(row):
                key = row.get('ref'), row.get('owner_name')
                reminders[key] = max(after, reminders.get(key, after))
        for task in snapshot:
            after = reminders.get((task['task_no'], task.get('owner')))
            if task.get('status') == 'open' and after:
                task['owner_reminder_after'] = after.isoformat()
        if request.get('matter_work'):
            import matter_service
            import matter_bridge
            matter_bridge.sync_imports(tasks, progress, matter_actor)
            snapshot = matter_service.snapshot(snapshot, matter_actor,
                                               pending_plan_tasks=matter_bridge.pending_plan_tasks())
        errors = delivery_board.sync(snapshot)
        if errors:
            print(json.dumps({'delivery_board_sync_errors': errors}, ensure_ascii=False), file=sys.stderr)
        return snapshot
    if request['operation'] == 'routine':
        from routine_provider import run as routine
        return routine(request)
    if request['operation'] in ('legacy','context'):
        from legacy_tools import run as legacy, context
        return (legacy if request['operation'] == 'legacy' else context)(request)
    if request['operation'] in ('coo_read', 'coo_inquiry'):
        import coo_lane
        return (coo_lane.read if request['operation'] == 'coo_read' else coo_lane.inquiry)(request)
    if request['operation'] == 'ops_stream_scan':
        import ops_stream
        return ops_stream.scan(request)
    if request['operation'] == 'erp_evolver':
        import erp_evolver
        return erp_evolver.run(request)
    if request['operation'] == 'infra_mcp':
        import infra_mcp_hub
        return infra_mcp_hub.run(request)
    if request['operation'] == 'meeting':
        import meetings
        return meetings.run(request)
    if request['operation'] == 'catalog':
        return BusinessTools({'email': 'catalog@example.invalid', 'name': 'catalog',
                              'roles': [], 'surface': 'erp', 'allow_send': False}).catalog() + mail_tools.CATALOG + business_mail.CATALOG + delivery_board.CATALOG + david_work.CATALOG[:2]
    tools = BusinessTools(request['binding'], source_message=request.get('source_message'),
                          source_session_id=request.get('source_session_id'), progress_document=request.get('progress_document'))
    if 'human_message' in request:
        tools._context['human_message'] = request['human_message'] is True
    operation_id = request['operation_id']
    original = coo_agent.identity.outbound_headers
    def headers(actor, extra=None):
        return original(actor, dict(extra or {}, **{'Idempotency-Key': operation_id}))
    coo_agent.identity.outbound_headers = headers
    original_request = requests.sessions.Session.request
    def checked_request(session, *args, **kwargs):
        response = original_request(session, *args, **kwargs)
        response.raise_for_status()
        if not kwargs.get('stream') and 'application/json' in response.headers.get('Content-Type', ''):
            value = response.json()
            if isinstance(value, dict) and (value.get('error') or value.get('success') is False):
                raise RuntimeError(value.get('error') or 'ERP rejected the operation')
        return response
    requests.sessions.Session.request = checked_request
    if request['operation'] == 'verify_close':
        previous = coo_agent.identity.current()
        coo_agent.identity.set_current(tools.actor)
        try:
            if request['ref'].startswith('T-'):
                task = next((row for row in coo_agent.erp.tasks('done')
                             if row.get('task_no') == request['ref'] and row.get('status') == 'done'), None)
                return {'verified': bool(task), 'ref': request['ref'],
                        'status': (task or {}).get('status'), 'task': task}
            issue = coo_agent.erp.quality_issue_by_no(request['ref'])
            files = (issue or {}).get('files') or []
            return {'verified': bool(issue and issue.get('status') == '关闭' and files),
                    'ref': request['ref'], 'status': (issue or {}).get('status'),
                    'files': files}
        finally:
            coo_agent.identity.set_current(previous)
    return tools.execute(request['name'], request['arguments'])


def execute(request):
    """Distinguish rejected calls from uncertain writes using actual outbound mutation attempts."""
    original = requests.sessions.Session.request
    original_smtp = mail_tools.smtplib.SMTP_SSL
    original_wecom_send = wecom_mail.send_command
    attempted = False
    def wecom_send(*args, **kwargs):
        nonlocal attempted
        attempted = True
        return original_wecom_send(*args, **kwargs)
    def smtp(*args, **kwargs):
        client = original_smtp(*args, **kwargs)
        original_send = client.send_message
        def send(*send_args, **send_kwargs):
            nonlocal attempted
            attempted = True
            return original_send(*send_args, **send_kwargs)
        client.send_message = send
        return client
    def tracked(session, method, url, *args, **kwargs):
        nonlocal attempted
        parsed = urlparse(url)
        auth = parsed.path in ('/open-apis/auth/v3/tenant_access_token/internal',
                                      '/open-apis/auth/v3/app_access_token/internal',
                                      '/kapi/oauth2/getToken')
        model_base = urlparse(coo_agent.llm.BASE)
        model_read = (
            (parsed.netloc == model_base.netloc and parsed.path == model_base.path.rstrip('/')+'/chat/completions')
            or parsed.path.endswith(':generateContent')
        )
        kingdee_read = (
            parsed.path.startswith('/kapi/v2/')
            and parsed.path.endswith(('/getList', '/batchQuery', '/query'))
        )
        receipt_read = (parsed.netloc == urlparse(coo_agent.erp.BASE).netloc
                        and parsed.path in ('/api/erp/ai/subitem-applications/receipt',))
        # This RPC only selects the task and its evidence; other Supabase RPCs may mutate.
        import matter_store
        matter_base = urlparse(matter_store.store.URL)
        matter_read = (bool(matter_base.netloc) and parsed.scheme == matter_base.scheme
                       and parsed.netloc == matter_base.netloc
                       and parsed.path == matter_base.path.rstrip('/') + '/rest/v1/rpc/coo_matter_context')
        before = attempted
        if method.upper() in ('POST','PUT','PATCH','DELETE') and not auth and not model_read and not (
                method.upper() == 'POST' and (receipt_read or matter_read or kingdee_read)):
            attempted = True
        response = original(session, method, url, *args, **kwargs)
        matter_writes = ('coo_matter_save_plan', 'coo_matter_append_event', 'coo_matter_verify')
        if (method.upper() == 'POST' and bool(matter_base.netloc) and response.url == url
                and (parsed.scheme, parsed.netloc) == (matter_base.scheme, matter_base.netloc)
                and parsed.path in {matter_base.path.rstrip('/') + '/rest/v1/rpc/' + rpc for rpc in matter_writes}
                and matter_store.is_version_conflict(response)):
            # Only this RPC rolled back. Earlier successful writes still need their receipts.
            attempted = before
        # Only ERP can confirm that its POST did not reach a database mutation: the task precondition
        # responses, and quality-issue creation failing before it writes the issue row.
        # Other errors preserve the uncertain-write stop.
        task_route = parsed.path == '/api/erp/harness/task' or parsed.path.startswith('/api/erp/harness/task/')
        quality_route = parsed.path == '/api/erp/quality-issues/create'
        subitem_route = parsed.path == '/api/erp/ai/subitem-applications'
        erp_write_route = parsed.path in ('/api/erp/ai/write/prepare', '/api/erp/ai/write/execute')
        confirmed = (task_route and response.status_code in (400, 404)) or (
            quality_route and response.status_code in (400, 403, 500)) or (
            subitem_route and response.status_code in (400, 401, 403, 404, 409, 422, 500)) or (
            erp_write_route and response.status_code in (400, 401, 403, 404, 409, 422, 500, 503))
        if method.upper() == 'POST' and confirmed and (
                parsed.netloc == urlparse(coo_agent.erp.BASE).netloc == urlparse(response.url).netloc):
            try:
                rejection = response.json()
            except ValueError:
                rejection = None
            if isinstance(rejection, dict) and rejection.get('success') is False and rejection.get('effect_state') == 'not_started':
                attempted = before
        return response
    requests.sessions.Session.request = tracked
    if request['operation'] in ('mail', 'business_mail'):
        mail_tools.smtplib.SMTP_SSL = smtp
        wecom_mail.send_command = wecom_send
    try:
        # This process-local probe lets durable service receipts release a write
        # rejected before any business mutation, without trusting model JSON.
        value = run(dict(request, _write_effect_probe=lambda: attempted))
        if isinstance(value, dict) and (value.get('error') or value.get('success') is False):
            if request.get('name') in ('erp_write_catalog', 'erp_prepare_write', 'erp_execute_write', 'erp_get_write_receipt'):
                raise coo_agent.erp_write_tools.ErpWriteProblem(value)
            if request.get('name') in ('get_subitem_application_options', 'get_subitem_application', 'submit_subitem_application'):
                raise coo_agent.subitem_tools.SubitemProblem(value)
            failure = RuntimeError(value.get('error') or 'ERP rejected the operation')
            if request.get('name') == 'insert_feishu_doc_images' and value.get('effect_state') == 'unknown':
                failure.effect_state = 'unknown'
            raise failure
        return {'ok': True, 'value': value}
    except Exception as error:
        result = {'ok': False, 'error': str(error), 'effect_state': 'unknown' if attempted or getattr(error, 'effect_state', '') == 'unknown' else 'not_started'}
        if request.get('name') in ('get_subitem_application_options', 'get_subitem_application', 'submit_subitem_application',
                                   'erp_write_catalog', 'erp_prepare_write', 'erp_execute_write', 'erp_get_write_receipt'):
            details = getattr(error, 'details', None)
            if isinstance(details, dict):
                result['details'] = details
        return result
    finally:
        requests.sessions.Session.request = original
        mail_tools.smtplib.SMTP_SSL = original_smtp
        wecom_mail.send_command = original_wecom_send


if __name__ == '__main__':
    output = sys.stdout
    sys.stdout = sys.stderr
    try:
        output.write(json.dumps(execute(json.loads(sys.stdin.read())), ensure_ascii=False) + '\n')
    except Exception as error:
        output.write(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False) + '\n')
    output.flush()
