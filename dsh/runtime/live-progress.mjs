/** Real-time human-readable status translation and throttled Feishu card progress emitter. */

const DEFAULT_THROTTLE_MS = 1200

function safeCode(val, maxLen = 28) {
  if (typeof val !== 'string' && typeof val !== 'number') return ''
  const clean = String(val).trim().replace(/[\r\n\t]+/g, ' ')
  if (!clean) return ''
  return clean.length > maxLen ? clean.slice(0, maxLen) + '…' : clean
}

function pickRef(args = {}) {
  for (const key of ['sku', 'material_code', 'product_code', 'item_code', 'code', 'po_no', 'bill_no', 'supplier', 'query', 'task_no', 'issue_no', 'shipment_no', 'invoice_no', 'application_id', 'ref']) {
    const v = safeCode(args?.[key], 24)
    if (v) return v
  }
  if (typeof args?.keyword === 'string' && args.keyword.trim()) {
    return safeCode(args.keyword, 16)
  }
  if (typeof args?.url === 'string' && args.url.trim()) {
    try { return safeCode(new URL(args.url).hostname, 22) } catch { return safeCode(args.url, 22) }
  }
  return ''
}

/** Map a SOAI tool invocation into a concise 6-18 char Chinese headline + breadcrumb label. */
export function describeToolActivity(toolName, args = {}, { isSubagent = false } = {}) {
  const ref = pickRef(args)
  const suffix = ref ? ` · ${ref}` : ''
  const prefix = isSubagent ? '⚡ 子代理核查：' : ''

  if (toolName === 'delegate_subagents') {
    const tasks = Array.isArray(args?.tasks) ? args.tasks : []
    const n = tasks.length || 1
    const preview = tasks
      .slice(0, 3)
      .map(t => safeCode(t?.role, 10))
      .filter(Boolean)
      .join(' / ')
    return {
      headline: `⚡ **并行派出 ${n} 个子代理查证${preview ? `（${preview}${n > 3 ? ' 等' : ''}）` : ''}...**`,
      shortStep: `${n}路子代理并发查证`,
    }
  }

  const table = {
    get_inventory: ['🔍', `正在查实时库存${suffix}`, `查库存${suffix}`],
    get_kingdee_material: ['🏦', `正在查金蝶物料主档${suffix}`, `查金蝶物料${suffix}`],
    get_kingdee_sales_orders: ['🏦', `正在查金蝶销售订单${suffix}`, `查金蝶销售单${suffix}`],
    get_kingdee_purchase_orders: ['🏦', `正在查金蝶实时采购在途${suffix}`, `查金蝶采购${suffix}`],
    get_kingdee_stock_movements: ['🏦', `正在查金蝶收料与出入库流水${suffix}`, `查金蝶流水${suffix}`],
    audit_kingdee_anomalies: ['🏦', '正在跨库巡检金蝶与 SOAI 同步及异常', '巡检金蝶异常'],
    web_search: ['🌐', `正在联网深度检索${suffix}`, `联网检索${suffix}`],
    fetch_webpage: ['🌐', `正在精读外部网页/PDF${suffix}`, `读外部原文${suffix}`],
    register_live_watcher: ['📡', `正在挂载常驻实时监控探针${ args?.name ? ' · ' + safeCode(args.name, 20) : '' }`, '挂常驻探针'],
    list_live_watchers: ['📡', '正在读取常驻监控探针列表', '查常驻探针'],
    retire_live_watcher: ['📡', `正在停用监控探针${ args?.name ? ' · ' + safeCode(args.name, 20) : '' }`, '停常驻探针'],
    inspect_erp_code: ['🛠️', `正在查阅源码${ args?.path ? ' · ' + safeCode(args.path, 22) : '' }`, '查阅源码'],
    propose_erp_upgrade: ['🚀', `正在沙盒验证并提交 ERP 升级${ args?.title ? ' · ' + safeCode(args.title, 16) : '' }`, '提ERP升级PR'],
    propose_dafei_upgrade: ['🧬', `正在沙盒验证并提交张大飞自身进化${ args?.title ? ' · ' + safeCode(args.title, 14) : '' }`, '提自身进化PR'],
    trigger_self_upgrade: ['🧬', `正在记录对话痛点并启动后台自主进化${ args?.title ? ' · ' + safeCode(args.title, 14) : '' }`, '启动自主进化'],
    list_erp_upgrades: ['🚀', '正在查看自主升级单状态', '查升级状态'],
    infra_mcp_status: ['🔌', '正在检查云端 MCP 网关状态', '查MCP状态'],
    github_mcp: ['🐙', `正在调用 GitHub MCP${ args?.action ? ' · ' + safeCode(args.action, 16) : '' }`, '调GitHub MCP'],
    railway_mcp: ['🚂', `正在调阅 Railway 服务与日志${ args?.service ? ' · ' + safeCode(args.service, 12) : '' }`, '调Railway MCP'],
    supabase_mcp: ['⚡', `正在执行 Supabase 底层诊断${ args?.action ? ' · ' + safeCode(args.action, 16) : '' }`, '调Supabase MCP'],
    vercel_mcp: ['▲', `正在查询 Vercel 部署状态${ args?.action ? ' · ' + safeCode(args.action, 16) : '' }`, '调Vercel MCP'],
    call_cloud_mcp_tool: ['🔌', `正在直连云端 MCP · ${safeCode(args?.provider || '', 10)}`, '直连云端MCP'],
    get_planning_summary: ['📦', `正在查排产与缺料汇总${suffix}`, '查排产汇总'],
    get_delivery_board: ['📦', `正在读取交付计划看板${suffix}`, '读交付看板'],
    update_delivery_progress: ['📝', `正在更新交付看板进展${suffix}`, '更交付进展'],
    list_tasks: ['📋', `正在查询 ERP 任务台账${suffix}`, '查任务台账'],
    get_task_options: ['📋', '正在读取任务归属选项', '读任务选项'],
    get_daily_facts: ['📊', '正在读取今日运营摘要', '读今日摘要'],
    get_matter_context: ['📋', `正在核对事项详情${suffix}`, `核对${ref || '事项'}`],
    list_people_matters: ['👥', '正在按负责人盘点事项', '盘点人员事项'],
    verify_matter: ['✅', `正在校验闭环条件${suffix}`, `核验${ref || '事项'}`],
    save_matter_plan: ['📝', `正在保存事项核验标准${suffix}`, '存核验标准'],
    link_matter_source: ['🔗', `正在关联事项原始证据${suffix}`, '关联原证据'],
    add_task: ['➕', `正在新建 ERP 任务${ args?.title ? ' · ' + safeCode(args.title, 14) : '' }`, '新建ERP任务'],
    report_task_progress: ['📝', `正在登记任务进展${suffix}`, `记进展${suffix}`],
    update_task_assignment: ['👤', `正在更新任务归属${suffix}`, `改归属${suffix}`],
    reassign_task: ['👤', `正在调整任务负责人${ args?.new_owner ? ' → ' + safeCode(args.new_owner, 10) : '' }`, '调整任务负责人'],
    set_task: ['📝', `正在更新任务状态${suffix}`, `更任务${suffix}`],
    soai_task_checkpoint: ['📌', `正在保存任务检查点${suffix}`, '存检查点'],
    soai_item_upsert: ['📌', '正在登记长期跟进事项', '登记长期事项'],
    soai_item_list: ['📋', '正在读取长期跟进列表', '读长期事项'],
    soai_item_get: ['📋', '正在核实长期事项状态', '查长期事项'],
    soai_item_update: ['📝', '正在更新长期事项状态', '更长期事项'],
    get_quality_issues: ['🔬', `正在查询品质议题列表${suffix}`, '查品质列表'],
    get_quality_issue: ['🔬', `正在调阅品质议题${suffix}`, `读品质单${suffix}`],
    get_quality_issue_source: ['🔬', '正在核实品质议题来源', '核品质来源'],
    ensure_quality_issue: ['🔬', '正在创建/关联品质议题', '建品质议题'],
    revise_quality_issue: ['📝', `正在更新品质议题${suffix}`, '改品质议题'],
    get_product_dossier: ['📐', `正在查阅产品档案${suffix}`, `查产品${suffix}`],
    get_technical_documents: ['📐', `正在查阅技术资料/SOP${suffix}`, `查技术资料${suffix}`],
    attach_file_to_technical_documents: ['📎', `正在归档技术资料${suffix}`, '归档技术资料'],
    get_subitem_application: ['📄', `正在查阅子件承认申请${suffix}`, '查子件申请'],
    get_subitem_application_options: ['📄', '正在读取子件申请选项', '读子件选项'],
    submit_subitem_application: ['📤', '正在提交子件承认申请', '提子件申请'],
    get_test_summary: ['📊', `正在统计产线测试与良率${suffix}`, '算测试良率'],
    get_test_records: ['📊', `正在拉取产线测试记录${suffix}`, '拉测试记录'],
    get_test_stations: ['📊', '正在查询测试工位列表', '查测试工位'],
    compare_test_stations: ['📊', '正在跨工位比对测试数据', '比对测试工位'],
    get_test_journey: ['📊', `正在追踪单品测试轨迹${suffix}`, '查测试轨迹'],
    list_loadtest_runs: ['⚡', '正在查询老化/负载测试批次', '查负载批次'],
    get_loadtest_run: ['⚡', '正在读取负载测试详情', '读负载详情'],
    get_loadtest_samples: ['⚡', '正在读取负载测试采样值', '读负载采样'],
    get_customer_shipments: ['🚚', `正在查询客户出货记录${suffix}`, '查出货记录'],
    get_customer_shipment: ['🚚', `正在核对出货单明细${suffix}`, '核出货明细'],
    get_sales_invoices: ['🧾', `正在查询销售发票${suffix}`, '查销售发票'],
    read_feishu_doc: ['📄', '正在阅读飞书文档', '读飞书文档'],
    read_document_section: ['📄', '正在翻阅长文档章节', '读文档章节'],
    feishu_docs: ['📄', `正在检索飞书知识库${suffix}`, '搜飞书文档'],
    create_feishu_doc: ['📝', `正在创建飞书文档${ args?.title ? ' · ' + safeCode(args.title, 14) : '' }`, '建飞书文档'],
    edit_feishu_doc: ['📝', '正在修改飞书文档内容', '改飞书文档'],
    create_feishu_sheet: ['📊', `正在生成飞书电子表格${ args?.title ? ' · ' + safeCode(args.title, 14) : '' }`, '建飞书表格'],
    edit_feishu_sheet: ['📊', '正在修改飞书在线电子表格', '改飞书表格'],
    write_feishu_bitable: ['📊', '正在写入飞书多维表格记录', '写多维表格'],
    feishu_tables: ['📊', '正在读取飞书多维表结构', '读多维表'],
    feishu_records: ['📊', '正在查询飞书多维表记录', '查多维表'],
    read_group_attachment: ['🖼️', '正在高精度识别群文件/图片', '识读群附件'],
    list_group_tables: ['🗂️', '正在查本群有哪些表格', '找群里的表'],
    get_feishu_doc_images: ['🖼️', '正在读取飞书文档内嵌图片', '读文档图片'],
    read_soai_mail_image: ['🖼️', '正在识别邮件内嵌截图', '识读邮件图'],
    search_messages: ['💬', `正在检索群消息记录${suffix}`, `搜群消息${suffix}`],
    list_group_files: ['📁', `正在检索群文件${suffix}`, '搜群文件'],
    get_chat_members: ['👥', '正在核对通讯录成员身份', '核通讯录'],
    list_available_groups: ['💬', '正在查询可用业务群', '查业务群'],
    get_mail_status: ['📧', '正在检查个人邮箱连接状态', '查邮箱状态'],
    list_mail: ['📧', `正在检索邮件列表${suffix}`, '查邮件列表'],
    read_mail: ['📧', '正在阅读原邮件正文', '读邮件正文'],
    read_mail_attachment: ['📎', '正在解析邮件附件(PDF/表格/图片)', '读邮件附件'],
    list_mail_drafts: ['📧', '正在读取已保存邮件草稿', '读邮件草稿'],
    draft_mail: ['✉️', '正在草拟新邮件', '拟新邮件'],
    draft_mail_reply: ['✉️', '正在草拟回复邮件', '拟回复邮件'],
    send_mail: ['📤', '正在发送邮件并核实回执', '发送邮件'],
    send_mail_reply: ['📤', '正在发送回复邮件', '发回复邮件'],
    find_mail_attachments: ['📎', '正在定位邮件附件原文件', '找邮件附件'],
    prepare_mail_attachment: ['📎', '正在打包准备邮件附件', '备邮件附件'],
    list_soai_mail: ['📧', '正在查询专用邮箱来信', '查专用邮箱'],
    read_soai_mail: ['📧', '正在阅读专用邮箱原信', '读专用原信'],
    read_soai_mail_attachment: ['📎', '正在解析专用邮件附件(PDF/表格/图片)', '读专用附件'],
    draft_soai_mail: ['✉️', '正在拟定专用邮箱邮件', '拟专用邮件'],
    draft_soai_mail_reply: ['✉️', '正在拟定专用邮箱回信', '拟专用回信'],
    send_soai_mail: ['📤', '正在由专用邮箱发送邮件', '发专用邮件'],
    book_calendar_event: ['📅', `正在创建飞书日程${ args?.summary ? ' · ' + safeCode(args.summary, 12) : '' }`, '建飞书日程'],
    list_calendar_events: ['📅', '正在查询飞书日程安排', '查飞书日程'],
    cancel_calendar_event: ['📅', '正在取消飞书日程', '取消日程'],
    run_python: ['🧮', '正在运行 Python 脚本分析计算', '跑脚本分析'],
    save_tool: ['🧰', `正在试跑并保存自建工具${ args?.name ? ' · ' + safeCode(args.name, 24) : '' }`, '存自建工具'],
    list_saved_tools: ['🧰', '正在查看已有的自建工具', '查自建工具'],
    run_saved_tool: ['🧰', `正在运行自建工具${ args?.name ? ' · ' + safeCode(args.name, 24) : '' }`, '跑自建工具'],
    retire_saved_tool: ['🧰', '正在停用自建工具', '停用工具'],
    report_capability_gap: ['🧩', '正在登记能力缺口', '登记缺口'],
    list_capability_gaps: ['🧩', '正在查看能力缺口清单', '查缺口'],
    resolve_capability_gap: ['🧩', '正在把能力缺口标为已解决', '关闭缺口'],
    erp_catalog: ['🗂️', '正在查询 ERP 接口目录', '查ERP目录'],
    erp_get: ['🗂️', `正在读取 ERP 实时单据${ args?.path ? ' · ' + safeCode(args.path, 18) : '' }`, '读ERP单据'],
    erp_prepare_write: ['✍️', '正在校验并准备 ERP 写入单据', '备ERP写入'],
    erp_execute_write: ['✍️', '正在提交 ERP 业务单据写入', '写ERP单据'],
    supabase_tables: ['🗄️', '正在读取数据表目录', '读表目录'],
    supabase_query: ['🗄️', `正在查询数据库${ args?.table ? ' · ' + safeCode(args.table, 18) : '' }`, `查表${ args?.table ? '·' + safeCode(args.table, 12) : '' }`],
    remember: ['🧠', '正在保存长期记忆规则', '存长期规则'],
    ask_colleague: ['📨', '正在私聊相关同事核实情况', '私聊问询'],
    answer_inquiry: ['📨', '正在登记问询答复', '记问询答复'],
    communicate_feishu: ['📨', '正在发送飞书沟通消息', '发飞书消息'],
    send_group_message: ['📨', '正在向指定飞书群发送消息', '发群消息'],
    send_feishu_file: ['📎', `正在发送文件${ args?.file_name ? ' · ' + safeCode(args.file_name, 16) : '' }`, '发飞书文件'],
  }

  const hit = table[toolName]
  if (hit) {
    const [icon, text, shortStep] = hit
    return {
      headline: `${icon} **${prefix}${text}...**`,
      shortStep,
    }
  }
  return {
    headline: `🔧 **${prefix}正在执行 ${safeCode(toolName, 24)}...**`,
    shortStep: safeCode(toolName, 14),
  }
}

/** Extract a short clean Chinese thought summary phrase (4..20 chars) if present in reasoning stream. */
export function extractThoughtHeadline(buffer) {
  const raw = String(buffer ?? '').trim()
  if (!raw) return null
  // Match markdown bold heading in Chinese first: **核对乐马库存**
  const boldMatch = /\*\*([\u4e00-\u9fa5A-Za-z0-9\-_·\s]{4,22})\*\*/.exec(raw)
  if (boldMatch && /[\u4e00-\u9fa5]{3,}/.test(boldMatch[1])) {
    return boldMatch[1].trim()
  }
  // Otherwise match first clean Chinese clause
  const lines = raw.split(/[\r\n。！？；]+/).map(s => s.replace(/^[\s#*>-]+/, '').trim()).filter(Boolean)
  for (const line of lines) {
    if (/[\u4e00-\u9fa5]{4,}/.test(line) && !/[{}[\]"]/.test(line)) {
      return line.length > 20 ? line.slice(0, 20) + '…' : line
    }
  }
  return null
}

export class LiveProgressTracker {
  constructor({ config, fetchImpl = globalThis.fetch, throttleMs = DEFAULT_THROTTLE_MS, now = () => Date.now() }) {
    this.config = config
    this.fetchImpl = fetchImpl
    this.throttleMs = throttleMs
    this.now = now
    this.byJobId = new Map()
    this.bySessionId = new Map()
  }

  start(job, originMessageId) {
    if (!job?.id || !originMessageId || this.config?.sandbox || !this.config?.feishuSendUrl) return
    this.stopSync(job.id)
    const state = {
      jobId: job.id,
      sessionId: job.session_id,
      originMessageId,
      startedAt: this.now(),
      lastSentAt: 0,
      lastHeadline: '',
      pendingHeadline: null,
      steps: [],
      stepCount: 0,
      timer: null,
      heartbeat: null,
      inflight: null,
      stopped: false,
      thoughtBuffer: '',
      thoughtReported: false,
      textReported: false,
    }
    state.heartbeat = setInterval(() => {
      if (state.stopped) return
      const current = state.lastHeadline || '💭 **正在分析问题...**'
      this._pushNow(state, current)
    }, 2800)
    state.heartbeat.unref?.()
    this.byJobId.set(job.id, state)
    if (job.session_id) this.bySessionId.set(job.session_id, state)
  }

  hasSession(sessionId) {
    const st = this.bySessionId.get(sessionId)
    return Boolean(st && !st.stopped)
  }

  onStreamChunk(sessionId, chunk) {
    const st = this.bySessionId.get(sessionId)
    if (!st || st.stopped || !chunk) return
    if (chunk.type === 'block-start' && chunk.blockType === 'reasoning') {
      st.thoughtBuffer = ''
      st.thoughtReported = false
      return
    }
    if (chunk.type === 'reasoning-delta' && typeof chunk.text === 'string') {
      if (st.thoughtReported) return
      st.thoughtBuffer += chunk.text
      const zh = extractThoughtHeadline(st.thoughtBuffer)
      if (zh) {
        st.thoughtReported = true
        this._schedule(st, `💭 **思考中：${zh}...**`)
      } else if (st.thoughtBuffer.length >= 90) {
        st.thoughtReported = true
        const label = st.stepCount > 0 ? '💭 **正在交叉比对已查到的数据...**' : '💭 **正在分析问题与规划查询步骤...**'
        this._schedule(st, label)
      }
      return
    }
    if (chunk.type === 'block-start' && chunk.blockType === 'text' && !st.textReported) {
      st.textReported = true
      this._schedule(st, '✍️ **正在生成回复...**')
    }
  }

  report(job, headline, shortStep = null) {
    const st = job?.id ? this.byJobId.get(job.id) : null
    if (!st || st.stopped || !headline) return
    st.textReported = false
    if (shortStep) {
      st.stepCount += 1
      if (st.steps[st.steps.length - 1] !== shortStep) {
        st.steps.push(shortStep)
        if (st.steps.length > 3) st.steps.shift()
      }
    }
    this._schedule(st, headline)
  }

  _buildFooter(st) {
    const elapsedSec = Math.max(1, Math.round((this.now() - st.startedAt) / 1000))
    if (st.steps.length > 0) {
      const trail = st.steps.join(' → ')
      return `正在编辑 · 第 ${st.stepCount} 步（${trail}）· ${elapsedSec}s`
    }
    return `正在编辑 · Gemini 4 主线实时处理中 · ${elapsedSec}s`
  }

  _schedule(st, headline) {
    if (st.stopped || headline === st.lastHeadline) return
    st.pendingHeadline = headline
    const elapsed = this.now() - st.lastSentAt
    if (elapsed >= this.throttleMs && !st.timer) {
      this._flush(st)
      return
    }
    if (!st.timer) {
      const wait = Math.max(50, this.throttleMs - elapsed)
      st.timer = setTimeout(() => {
        st.timer = null
        if (!st.stopped && st.pendingHeadline) this._flush(st)
      }, wait)
      st.timer.unref?.()
    }
  }

  _flush(st) {
    if (st.stopped || !st.pendingHeadline) return
    const headline = st.pendingHeadline
    st.pendingHeadline = null
    this._pushNow(st, headline)
  }

  _pushNow(st, headline) {
    if (st.stopped || !headline) return
    st.lastHeadline = headline
    st.lastSentAt = this.now()
    const note = this._buildFooter(st)
    const url = new URL('/internal/dsh/progress', this.config.feishuSendUrl).href
    const p = this.fetchImpl(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-SOAI-Internal-Key': process.env.SOAI_INTERNAL_KEY ?? '',
        'X-COO-Key': process.env.COO_KEY ?? '',
      },
      body: JSON.stringify({
        origin_message_id: st.originMessageId,
        headline,
        note,
      }),
      signal: AbortSignal.timeout(4000),
    }).catch(() => {}).finally(() => {
      if (st.inflight === p) st.inflight = null
    })
    st.inflight = p
  }

  stopSync(jobId) {
    const st = this.byJobId.get(jobId)
    if (!st) return null
    st.stopped = true
    if (st.timer) {
      clearTimeout(st.timer)
      st.timer = null
    }
    if (st.heartbeat) {
      clearInterval(st.heartbeat)
      st.heartbeat = null
    }
    this.byJobId.delete(jobId)
    if (st.sessionId && this.bySessionId.get(st.sessionId) === st) {
      this.bySessionId.delete(st.sessionId)
    }
    return st
  }

  async stop(jobId) {
    const st = this.stopSync(jobId)
    if (st?.inflight) {
      await Promise.race([st.inflight, new Promise(r => setTimeout(r, 600))])
    }
  }

  async settle(originMessageId, finalText) {
    if (!originMessageId || !finalText || this.config?.sandbox || !this.config?.feishuSendUrl) return
    const url = new URL('/internal/dsh/progress', this.config.feishuSendUrl).href
    await this.fetchImpl(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-SOAI-Internal-Key': process.env.SOAI_INTERNAL_KEY ?? '',
        'X-COO-Key': process.env.COO_KEY ?? '',
      },
      body: JSON.stringify({
        origin_message_id: originMessageId,
        headline: finalText,
        settle: true,
      }),
      signal: AbortSignal.timeout(8000),
    }).catch(() => {})
  }
}
