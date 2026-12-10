# -*- coding: utf-8 -*-
"""工具闸门:谁能调哪个工具、参数要不要收窄。

为什么闸门放在这一层(而不是 ERP 或者 system_prompt):
  只有 run_tool 知道**正在调哪个工具、参数是什么**。ERP 看到的只是一个
  `GET /api/erp/ai/dossier?code=X`,它没法知道这是 AI 自己发起的还是人点的。
  所以这里判"能不能调",ERP 那边判"这一列该不该给这个人看" —— 两层都做。

这一层**不是**安全边界(安全边界是 identity.require_key + ERP 的 @require_auth),
它的作用是:让模型即使被诱导,也拿不到它不该拿的东西,并且在提示词之外再兜一道。

第一期的真实靶子(注意:现在 13 个工具里**没有任何一个返回金额**,
所以"金额档"目前约束不到东西,是给未来留的口子):
  read_feishu_doc    用 tenant token 能读任意飞书文档/云盘文件 —— 唯一的真实出口漏洞
  search_messages    不填 chat_name 时跨**全部群**搜,私聊群/管理层群会漏
  list_group_files   同上,全群文件
  list_tasks         返回全公司 open 任务,不过滤 owner
"""
import os

# 侧边栏能搜的群:第一期没有"人↔群"映射,所以非 admin 一律收窄到主群。
# 第二期建好人↔群映射后再放开。
RESTRICT_GROUPS_TO_MAIN = os.getenv('COO_RESTRICT_GROUPS', '1') != '0'

# Links retain their object type through the ERP request. Wiki nodes resolve to
# their underlying document; bare tokens cannot select a different reader.
DOC_ALLOW_KINDS = ('docx', 'docs', 'file', 'wiki', 'sheets', 'base')
DOC_LINK_RE = r'/(docx|docs|file|sheets|wiki|base)/([A-Za-z0-9]+)'


def doc_kind_of(url_or_token):
    """从链接里认出文档类型。认不出返回 ('', '') —— **认不出不等于放行**。

    返回 (kind, token)。kind 为空表示这压根不是一段能识别的飞书文档链接。
    """
    import re
    from urllib.parse import urlsplit
    u = (url_or_token or '').strip()
    if not u:
        return '', ''
    if u.startswith('file://') or '..' in u:
        return 'local', ''
    parsed = urlsplit(u)
    host = (parsed.hostname or '').lower()
    if parsed.scheme != 'https' or not any(host.endswith('.' + domain) for domain in ('feishu.cn', 'larksuite.com')):
        return '', ''
    m = re.fullmatch(DOC_LINK_RE + '/?', parsed.path, re.I)
    if not m:
        return '', ''
    return m.group(1).lower(), m.group(2)

TIER = {
    'get_matter_context': 'own_task_or_admin',
    'list_people_matters': 'identified',
    'save_matter_plan': 'own_task_or_admin',
    'link_matter_source': 'own_task_or_admin',
    'verify_matter': 'own_task_or_admin',
    'get_customer_shipments': 'financial',
    'get_customer_shipment': 'financial',
    'get_sales_invoices': 'financial',
    # ---- 事实档:全员可读(料号/库存/交期/BOM/议题/群近况) ----
    'get_daily_facts': 'fact',
    'get_quality_issues': 'fact',
    'get_quality_issue': 'fact',
    'get_quality_issue_source': 'fact',
    'ensure_quality_issue': 'quality_write',
    'revise_quality_issue': 'quality_write',
    'attach_quality_image': 'quality_write',
    'get_product_dossier': 'fact',
    'get_subitem_application_options': 'identified',
    'get_subitem_application': 'identified',
    'submit_subitem_application': 'subitem_write',
    'get_technical_documents': 'group_scoped',
    'get_planning_summary': 'fact',
    'get_inventory': 'fact',
    # 金蝶云·星空实时只读实账(单价/含税金额/销售客户名在 kingdee_tools 内按 actor.financial 物理剥离)
    'get_kingdee_material': 'fact',
    'get_kingdee_purchase_orders': 'fact',
    'get_kingdee_stock_movements': 'fact',
    'get_kingdee_sales_orders': 'fact',
    'audit_kingdee_anomalies': 'fact',
    'get_test_data': 'fact',
    'get_test_stations': 'fact',
    # 通用只读查询(ERP/Supabase/飞书):全员可用,财务表与金额字段在 data_tools 里按 actor.financial 再收
    'erp_catalog': 'fact',
    'erp_get': 'fact',
    'erp_write_catalog': 'erp_write',
    'erp_prepare_write': 'erp_write',
    'erp_execute_write': 'erp_write',
    'erp_get_write_receipt': 'erp_write',
    'supabase_tables': 'fact',
    'supabase_query': 'fact',
    'feishu_tables': 'fact',
    'feishu_records': 'fact',
    'feishu_docs': 'fact',
    'get_test_records': 'fact',
    'compare_test_stations': 'fact',
    'get_test_summary': 'fact',
    'get_test_journey': 'fact',
    'get_loadtest_run': 'fact',
    'list_loadtest_runs': 'fact',
    'get_loadtest_samples': 'fact',
    'get_chat_members': 'fact',
    'remember': 'fact',
    'add_task': 'fact',
    'get_task_options': 'fact',
    # ---- 需要"有个具体的人"在做:匿名(没还原出邮箱)不给 ----
    'ask_colleague': 'identified',
    'answer_inquiry': 'identified',
    'schedule_task': 'identified',
    # 外部互联网调研与安全网页抓取:需企业已识别身份(或系统定时统筹),匿名与外部邮件不开放
    'web_search': 'identified',
    'fetch_webpage': 'identified',
    # 写飞书文档:SOAI 对公司文档有完全编辑权(用户 2026-10-26 定),改完告知即可;
    # 但必须是认得出身份的人在用,编辑的链接也要过文档链接白名单。
    'create_feishu_doc': 'identified',
    'create_feishu_sheet': 'identified',
    'edit_feishu_sheet': 'doc_edit',
    'write_feishu_bitable': 'identified',
    'edit_feishu_doc': 'doc_edit',
    'insert_feishu_doc_images': 'doc_edit',
    'get_feishu_doc_images': 'doc_edit',
    # ---- 收窄档 ----
    'list_tasks': 'owner_scoped',
    'set_task': 'own_task_or_admin',
    'reassign_task': 'own_task_or_admin',
    'report_task_progress': 'own_task_or_admin',
    'update_task_assignment': 'own_task_or_admin',
    'search_messages': 'group_scoped',
    'list_group_files': 'group_scoped',
    'read_group_attachment': 'group_scoped',
    'list_group_tables': 'group_scoped',
    'read_feishu_doc': 'doc_guard',
    # 往品质议题挂附件:两头都要管 —— 它是**写操作**(匿名不给),而它读的文件来自
    # 群消息台账(和 list_group_files 同源,所以也按群收窄)。
    # 注意下面给的 chat_id 是**下限不是上限**:agent._group_file_rows 会把它和"这句话
    # 所在的群"并起来搜。附件本来就该在就地那个群里 —— 只搜主群会让这工具在最需要它的
    # 地方恒返回"没找到"(实测那份 8D 发在「22KW 变压器」群,不在主群)。
    'attach_file_to_issue': 'issue_file',
    'attach_file_to_technical_documents': 'technical_file',
    # ---- 侧边栏不许主动发群(只有飞书入口/定时任务可以) ----
    'send_group_message': 'sidebar_no_group_send',
}


def _doc_denied(url):
    """能不能读这篇文档。**认不出类型的链接一律拒**(白名单,不是黑名单)。"""
    kind, _tok = doc_kind_of(url)
    if not kind:
        return ('这不像一段飞书文档链接。请给完整链接(形如 https://xxx.feishu.cn/docx/…);'
                '只给一串 token 认不出类型,不给读')
    if kind == 'local':
        return '不接受本地路径'
    if kind not in DOC_ALLOW_KINDS:
        return f'尚未支持的文档类型：{kind}'
    return ''


def tier_of(tool):
    """工具属于哪一档。run_tool 里少数几处需要自己再做数据校验(比如 set_task 要核对
    "这条任务是不是你的"),从这儿取档位,免得把 TIER 表抄第二份。"""
    return TIER.get(tool)


def allowed(tool, args, actor):
    """返回 (ok, why, scope)。

    scope 是**强制作用域**,目前只有 {'chat_id': ...} 一种。它不能塞进工具参数里冒充
    模型填的值 —— 有的工具(如 list_group_files)压根没有 chat_name 参数,得由 run_tool
    显式传给下层查询。收窄发生在这一层,不指望模型自觉。
    """
    tier = TIER.get(tool)
    if tier is None:
        return False, f'未登记的工具 {tool},拒绝执行', None

    # 定时任务(coo 自己的派工/催办/延时任务):内部代码路径,放行。
    # 但 identity.system_actor() 的 roles 是空的,所以它天然进不了金额档。
    if tier == 'subitem_write' and (actor.surface == 'system' or not actor.email):
        return False, '提交子件申请需要真实企业员工身份与用户交办，定时系统身份不能自行提交', None
    if actor.surface == 'system':
        return True, '', None

    if tier in ('fact', 'owner_scoped', 'group_scoped', 'doc_guard'):
        pass
    elif tier == 'identified':
        if actor.anonymous:
            return False, '这件事需要先确认你的身份(你是哪位?)。让管理员把你的飞书邮箱补进通讯录', None
    elif tier == 'erp_write':
        if actor.anonymous:
            return False, 'ERP写操作需要已核实的企业员工或服务器授权的David服务身份', None
    elif tier == 'quality_write':
        if actor.anonymous or not (actor.roles & {'admin', 'quality'}):
            return False, '开品质议题或挂原图需要管理员或品质身份；保留来源并交品质继续处理', None
    elif tier == 'subitem_write':
        if actor.anonymous:
            return False, '提交子件申请需要先确认企业员工身份，审批仍由ERP现有审批人执行', None
    elif tier == 'own_task_or_admin':
        if actor.anonymous:
            return False, '改任务状态需要先确认你的身份', None
    elif tier == 'issue_file':
        if actor.anonymous:
            return False, '往议题上挂文件需要先确认你的身份(你是哪位?)。让管理员把你的飞书邮箱补进通讯录', None
    elif tier == 'technical_file':
        if actor.anonymous:
            return False, '归档技术资料需要先确认企业成员身份', None
    elif tier == 'doc_edit':
        if actor.anonymous:
            return False, '编辑飞书文档需要先确认企业成员身份', None
        why = _doc_denied((args or {}).get('url'))
        if why:
            return False, why, None
    elif tier == 'sidebar_no_group_send':
        if actor.surface == 'erp':
            return False, '侧边栏里不能替你往群里发消息。要我发的话,你到飞书群里 @ 我说', None
    elif tier == 'financial':
        if not actor.financial:
            return False, '金额/客户/财务相关的数据只有采购、财务和管理员能看', None
    else:
        return False, f'{tier} 需要更高权限', None

    scope = None
    if tier in ('group_scoped', 'issue_file', 'technical_file', 'subitem_write', 'erp_write') and RESTRICT_GROUPS_TO_MAIN and not actor.is_admin:
        import feishu
        scope = {'chat_id': feishu.MAIN_CHAT_ID}
    elif tier == 'doc_guard':
        why = _doc_denied((args or {}).get('url'))
        if why:
            return False, why, None

    return True, '', scope
