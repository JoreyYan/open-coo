"""COO review lane: read business data as the system, and open COO inquiries whose replies resume ERP tasks."""
from jsonschema import Draft202012Validator
from business import coo_agent, identity

# Must match reviewReadTools in runtime/plugin.mjs.
READ_TOOLS = {'get_daily_facts', 'list_tasks', 'get_task_options', 'get_quality_issues', 'get_quality_issue',
              'get_planning_summary', 'get_inventory', 'get_kingdee_material', 'get_kingdee_purchase_orders',
              'get_kingdee_stock_movements', 'get_kingdee_sales_orders', 'audit_kingdee_anomalies',
              'web_search', 'fetch_webpage',
              'get_technical_documents', 'get_product_dossier', 'search_messages',
              'read_group_attachment', 'list_group_files', 'list_group_tables', 'read_feishu_doc',
              'get_test_stations', 'get_test_summary', 'get_test_records', 'compare_test_stations', 'get_test_journey',
              'list_loadtest_runs', 'get_loadtest_run', 'get_loadtest_samples',
              'get_customer_shipments', 'get_customer_shipment', 'get_sales_invoices',
              'erp_catalog', 'erp_get', 'supabase_tables', 'supabase_query', 'feishu_tables', 'feishu_records', 'feishu_docs'}
# Inquiry rows need a sender address. No colleague owns this one, so answers notify nobody by mail;
# the runtime resumes the ERP task instead.
SENDER_EMAIL = 'soai-coo@system.invalid'
SENDER_NAME = 'SOAI 统筹'


def read(request):
    """Run one read-only business tool as the system actor, like the scheduled routines do."""
    name = request['name']
    if name not in READ_TOOLS:
        raise ValueError('统筹盘点不能调用 ' + name)
    definition = next((t for t in coo_agent.TOOLS if t['name'] == name), None)
    if definition is None:
        raise ValueError('Unknown business tool: ' + name)
    Draft202012Validator(definition['input_schema']).validate(request['arguments'])
    from group_risk_triage import allowed_chats
    requested_chat = (request.get('chat_id') or '').strip()
    watched = allowed_chats()
    scoped_chat = requested_chat if requested_chat and requested_chat in watched else (
        getattr(coo_agent.feishu, 'MAIN_CHAT_ID', None) or None
    )
    actor = identity.system_actor('dsh-coo-review')
    previous = identity.current()
    identity.set_current(actor)
    try:
        return coo_agent.run_tool(name, request['arguments'],
                                  {'actor': actor, 'surface': 'system', 'allow_send': False, 'chat_id': scoped_chat})
    finally:
        identity.set_current(previous)


def inquiry(request):
    """Open an inquiry from SOAI 统筹; a retry with the same operation id returns the existing row instead of a duplicate."""
    store = coo_agent.store
    if not store.ok():
        raise RuntimeError('COO record storage is not configured')
    key = request['operation_id']
    for row in store.select('ai_inquiry', {'select': '*', 'from_email': 'eq.' + SENDER_EMAIL,
                                           'context_json->>operation_id': 'eq.' + key, 'limit': '5'}):
        if (row.get('context_json') or {}).get('operation_id') == key and row.get('thread_no'):
            return {'thread_no': row['thread_no'], 'reused': True}
    actor = identity.Actor(email=SENDER_EMAIL, name=SENDER_NAME, surface='system', trace='dsh-coo-review')
    row = store.inquiry_add(actor, request['to'], request['question'], to_name=request.get('to_name') or '',
                            context_ref=request.get('context_ref') or '',
                            context_json={'operation_id': key, 'by': 'coo-review'}, surface='feishu')
    if not row or not row.get('thread_no'):
        raise RuntimeError('问询没有取得持久化回执')
    # reused:对方在这件任务上还有一条没答的问询,这次接在它上面,没有新开单号
    return {'thread_no': row['thread_no'], **({'reused': True, 'asks': row.get('asks')} if row.get('reused') else {})}
