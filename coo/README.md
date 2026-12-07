# soai-coo · AI COO 服务

SOAI 专用业务邮箱接入与个人邮箱分开：专用工具固定使用服务器指定的张大飞 / David Zhang / COO 邮箱，支持飞书/ERP 直接交办及服务器持续处理来信。邮箱、自主沟通和ERP业务写入分别由服务器授权，来信本身不能增加权限或替代人工审批。个人邮箱仍遵循本人直接交办及稳定身份隔离。[专用邮箱技能](../dsh/skills/business-mail/SKILL.md)随 native 运行时加载，持久队列、凭据隔离及运维配置见 [部署说明](../dsh/DEPLOYMENT.md) 和 [邮箱说明](../dsh/MAIL.md)。

ERP 写入由 `erp_write_catalog`、`erp_prepare_write`、`erp_execute_write`、`erp_get_write_receipt` 接通既有业务接口，含BOM与各业务模块。普通员工保留自身ERP权限，David通过独立服务身份及常驻授权办理；操作计划、输入指纹、原始来源和实际回执持久保存在ERP，网络不明时只查原回执。准备不表示业务已修改，敏感审批仍须对应内部明确指令和原业务权限；不会直接写数据库或回落旧飞书表。[操作技能](../dsh/skills/erp-write/SKILL.md)说明办理顺序，配置见[部署说明](../dsh/DEPLOYMENT.md)。

物料身份沿 `erp_catalog` → `erp_get /api/erp/materials/lookup?q=…` 查询，合并当前主档、厂家扩展档案和双料号对照。业务正式表达以已登记8位新号为主，旧ZB保留内部关联；前缀候选可展示完整厂家号和已登记新号，但不能替代精确版本的写入核实。接口来源、停用状态、人工确认和金蝶来源标记原样交给模型，不从单表空字段推断没有映射。超过工具输出上限时按实际返回条数推进游标，一项也容不下则明确拒绝部分结论。已授权David的后台任务仅对这个精确GET获得部署邮箱绑定；可信worker校验独立于ERP写开关，普通员工和其他system任务不升级身份，模型参数不能选择服务principal。详细编号规则见[数据地图技能](../dsh/skills/erp-map/SKILL.md)，业务响应和来源定义见[物料身份查询](../backend/MATERIAL_IDENTITY.md)。

品质描述提交前独立对照原始反馈校核事实，缺少依据的数字、根因或完成状态会退回草稿，尚不写入 ERP。事实校核调用为只读模型请求，拒绝草稿不会触发未知业务写入锁。任务关联判定的输出预算覆盖允许的最长进展引用；更正要求和提问不作为已发生进展。

完成性陈述还必须返回原始报告中的连续依据；程序核对引用确实存在，并拒绝把计划或待确认措辞作为完成回执。独立模型接受草稿也不能跳过这项核对。

群内明确交办开品质议题后，`ensure_quality_issue` 将模型整理的正式 `description` 与原文 `source_quote` 分开提交，按来源消息去重并回读 ERP；管理员或品质身份才能执行。未知数量、批次、根因保留待核实，不阻挡异常初始登记。`attach_quality_image` 校验原群及资源键，上传原图并回读附件，重放不重复上传。网络写入结果不明时，native effect 记录阻止重复写入，`get_quality_issue_source` 或 `get_quality_issue` 的实际回读可确认既有结果。原始反馈保存为独立 JSON 附件，正式描述不含内部消息编号。`revise_quality_issue` 沿原议题修订产品对象与描述，只更新原飞书文档的生成段落和对象字段，保留人工调查内容，并核实原群通知的编辑回执。后续品质任务使用原议题号、看板产品及分类，保存执行 checkpoint；品质新单及目标文档通知私聊已核实的开单人或负责人。

独立图片的 `read_group_attachment` 分别返回 OCR 与 `visual_complete`。视觉由 COO 直接发送图片内容块到 DeepSeek，复用其 `DEEPSEEK_API_KEY`，`COO_VISION_MODEL` 默认 `deepseek-flash`。可通过 `COO_VISION_BASE` 和 `COO_VISION_KEY` 配置视觉服务；沙箱不继承生产凭据。服务余额不足、未配置或调用失败均返回未完成状态，不能把 OCR 当成图片观察；已由同事报告的异常仍可登记。`COO_FEISHU_BASE` 可配置飞书服务地址，默认官方 Open APIs；本地验收使用回环外部服务替身。

融合版部署入口为 [`../dsh/production.py`](../dsh/production.py)：交互、例行工作和长期事项均由 dsh 执行，复用本文描述的鉴权及业务函数。群内当前问题原处答复；所有主动交办、派工、催办、巡检通知及延时结果一律私聊。native 工具、业务发送函数及最终传输均禁止群广播，旧配置及已排队的群发送也不例外。Railway 从仓库根使用 `coo/Dockerfile` 构建，必须挂 `/data` 持久卷。生产配置、验证与回退以 [部署说明](../dsh/DEPLOYMENT.md) 为准；下文单独启动 `app.py` 的方法仅运行原 COO。

融合版支持群内自然接话：SOAI 最近在同群对本人提问后，可以直接回选项、议题号或时间承诺，不要求再次 @；同群公开上下文用于判断，闲聊或对象有歧义时保持安静。默认识别最近 30 分钟的沟通，`COO_GROUP_CONTINUATION_SECONDS` 可调整；明确 @、引用回复继续直接接收。

跨人问询同时进入 ERP 收件箱和飞书持久投递队列。ERP 按当前登录人已验证的邮箱别名及飞书稳定标识读取历史消息；无邮箱时期的记录不会因后来绑定账号而丢失。账号关联及连接保活见[跨人通信说明](../docs/coo-colleague-communication.md)。

产品和子件资料使用 `get_technical_documents(product_code, zb_code?)` 查询，`attach_file_to_technical_documents` 从群内原消息归档完整文件名对应的文件。产品料号由 ERP 解析为产品名称；子件须在该产品精确匹配的 BOM 中唯一存在，组合加工子件可归档为允许类型 SOP。已有有效同类资料只接受真实的新 REV 和变更说明；归档不自动同步承认状态。确认须读回 ERP 记录并将文件内容与指定飞书原件比较，未知结果只读核对，不重传。

子件承认申请使用 `get_subitem_application_options` 查产品、分类及正式/待审候选，`submit_subitem_application` 沿ERP现有待审流程提交，`get_subitem_application` 按完整物料规格、申请ID或服务端request_key回读。申请人来自可信入口身份，原消息、图纸规格及原任务关联保存为真实依据；不提供自动审批、改BOM或直接生成正式ZB的工具。原图中的子组件型号、列标及不同参考点尺寸不能混为整件厂牌料号或单一长度，未定制造商、料号及测试阈值不编造。同规格复用原申请，近似旧料必须说明已核实的新旧区别；写入超时先读回，不重复创建。详见 [申请工作流程](../dsh/skills/subitem-applications/SKILL.md)。

同一产品料号匹配多个有效记录时，候选查询返回真实 `product_candidates`（ID、名称、状态）及 `requires_product_selection`，提交和完整规格回查必须携带已核实的 `product_id`。服务端校验ID与产品料号同时匹配，不按状态或顺序默认选择。回执保留原始与请求产品ID，同规格跨产品复用原申请，不改原归属，也不改变物料幂等键。

品质附件核查使用 `get_quality_issue(issue_no)`，读取指定议题（含已关闭）的当前 `files`。附件是否已挂载由 ERP 的完整文件名和链接确认，写入回执不明时先自行只读核查。

`read_feishu_doc` 接受完整飞书文档、Wiki、电子表格和多维表格链接，经 ERP `/api/erp/ai/feishu-file` 读取。Wiki 先解析真实对象编号及类型，文档返回完整正文，不按 12,000 字截断；电子表格读取全部工作表及行列区域，多维表格自动读取全部表和记录分页，分页异常不返回完整成功。文档中的链接保留在 `links`，图片、附件和嵌入对象列在 `resources`，正文读取成功不代表这些资源已被识别。查询使用应用已有阅读权限，不要求转存 ERP，也不修改文档共享设置；实际飞书权限错误保留 `stage`、`provider_code` 和原始说明。ERP 读取层与 COO 闸门须同时部署。

客户出货使用 `get_customer_shipments` 查出库记录、`get_customer_shipment` 按单号读完整批次明细，`get_sales_invoices` 查销售 INVOICE。查询接通 ERP 真实台账，区别客户出货、供应商 ASN 来料和委外发料，保留撤销及关联信息不完整状态；出库登记不代表客户签收。权限及筛选口径见[出货查询说明](../docs/coo-shipment-queries.md)。

测试成功case、PASS条数、去重合格数和良率优先使用 `get_test_summary`，直接调用产线看板 `/api/erp/production/batch-summary`，统一公司/产线/工位精确筛选与北京时间整日范围。当前看板筛选会随侧边栏消息传入；用户明确另给条件时以用户为准。工具同时返回 PASS 记录条数、去重当前合格数及待复测数，不要求用户反复选口径。

物料在库与结存使用 `get_inventory`，直接读取实时库存页同一接口，支持准确ZB料号和名称关键词；量产、研发和批次分别返回。[库存口径与完整性](../docs/coo-inventory.md)。

测试分析不能只查拉载总览便断言没有明细。`get_test_stations` 查询实际公司、产线及工位名称；`get_test_records` 使用 ERP `mode=raw` 保留各次 FQC 测值，不按最后 PASS 收敛；`get_test_journey` 按准确识别号读取跨工位记录。日期筛选的 YYYY-MM-DD 按北京时间整日解释，带时间时须提供时区。逐台分析须按识别号及拉载开始/结束时间选前后 FQC，同台多次测试不是多台，ERP 的跨测点 delta_pct 也不自动代表 FQC 前后变化。

`list_loadtest_runs` 查询轮次准确 run_key 与时间，`get_loadtest_run` 读取结局及阶段事件，`get_loadtest_samples` 读取云端校正后上传的 NTC 电阻、温度、故障标志及功率采样点，不使用界面降采样曲线代替逐点数据。云端上传值不等于产线本地 CSV 的全量原始值。`get_test_records` 按固定时间范围自动读取真实数据库分页，校验总数、游标与唯一记录ID；中途失败、重复、数量变化或超过100000条时拒绝部分成功。其他明细工具仍按页返回 next_offset；轮次达到1000行、追溯达到100000行、采样达到200000行时标记 possibly_truncated，不能按部分数据给全量结论。查询只使用固定 ERP GET 路由及原事实工具身份，不发送同事通知或执行同步、导入、测试写入。

品质附件下载上限由 `COO_ATTACHMENT_MAX_BYTES` 配置，默认 50 MiB；它独立于群消息索引的 20 MiB 下载上限。超过上限会在 ERP 上传前停止，飞书与 ERP 存储本身的限制仍适用。

和 ERP 后端分开跑的第二个 Railway 服务。ERP 负责"事实"(确定性规则、数据接口),这边负责"脑子":
**每天早上给每个人一条私聊**(你名下还没交付的事)、下班前逐人催办、每小时巡检新议题、
**每 6 小时把各群消息收进台账**、群里被 @ 时对话(登记任务/关任务/查议题/读文档/查历史消息/记规则)。

模型走 **DeepSeek**(OpenAI 兼容,只依赖 `requests`),不用 Anthropic SDK。
工具定义仍是与厂商无关的 JSON Schema,换模型只改 `llm.py`。

## 一个大脑,两个门

ERP 管理员可在「项目研发 → COO 任务看板」(`/erp/coo/tasks`) 汇总已登记任务与跟进记录。服务端只读 `/work/board` 要求服务密钥及 ERP 下发的管理员身份；不执行模型、例行任务、催办或台账写入。详见 [看板说明](../dsh/README.md#coo-任务看板)。

ERP 看板按“产品料号 / 系统 → 业务分类 → 事项责任记录”组织，并保留人员视图。料号取自 ERP 产品档案，历史事项通过原文准确料号或关联品质议题的产品匹配；依据不足与冲突保留待确认。多料号事项在总数只计一次。新增任务明确选择产品料号或系统，归属说明与验收要求一同保存在现有任务 detail 中，业务单号 ref 保持独立；不迁移或批量改写历史任务。产品目录与议题关联失败会显示提示，任务不会消失，读取不调用模型。

coo 是唯一的"脑子";飞书群和 ERP 侧边栏是它的两个入口。**per-user 隔离是行级的,不是进程级的**
—— 不是每人一个 agent,而是一个服务 + N 个会话(就像不是每人一台打印机,而是一个打印服务 + 每人一个队列)。

| 门 | 身份从哪来 | 说明 |
|---|---|---|
| 飞书群 | 事件里的 `open_id` → 姓名 → 邮箱 → 角色 | 群里 @ 它 |
| ERP 侧边栏 | ERP 的登录态(`request.user`) | 每个人自己的会话,彼此看不见 |
| system | 无(定时任务) | **永不放行金额档** |

身份由 ERP 唯一下发(`backend/assistant_api.py:_me()` 从 `role_api.get_role()` 取角色)。
**coo 不直连 `role_member` 表** —— 那张表有环境变量兜底(`_DEFAULT_ADMINS` 等),
绕过 ERP 读会在表未 bootstrap 时把所有人判成非 admin。

出站头**从零构造**,入站 `X-Actor-*` / `X-COO-*` 一律不透传:浏览器同源请求可以自带这些头,
信它们等于把隔离交给攻击者。

## 记忆分三层,都在 Supabase

| 层 | 表 | 谁写 | 干什么 |
|---|---|---|---|
| 群消息台账 | `feishu_msg` + `feishu_poll` | 本服务的 6h 轮询 | "之前群里说过什么/谁发的 8D 报告",按关键词、按群、按时间查 |
| 任务 | `harness_task` | 本服务 + ERP | T-编号任务台账,谁负责、什么时候到期、催过几次 |
| 脑子 | `coo_memory` | 本服务 | 人交代的规则/偏好/决定(`note`/`decision`)、已处理标记(`seen`)、发过的稿(`plan`) |
| 跨人问询 | `ai_inquiry` | 本服务 | Q-编号的"我替你问某人一件事",有收件人、正文、答复、状态 |
| 延时任务 | `ai_schedule` | 本服务 | "2 小时后给我拉今天的测试数据" —— 到点由每分钟的 tick 领走执行 |
| 事项 | `coo_open_item` | 本服务 | **谁 + 什么事**这个长期对象:第一次什么时候出现、催过几次、闭环了没有。见下面「事项台账」 |

**问询为什么不复用 `harness_task`**:那张表的生命周期绑在"主群广播 + 每日催办"上。
对任务是特性,对私密问询是事故 —— 私人问题会被广播到全公司,而且渲染只取 `title`,
收件人根本看不到正文。**语义不同就不要共享表。**

**延时任务为什么落表而不是只塞 APScheduler**:Railway 一重启/重新部署,内存里的 job 就没了。
落表之后重启不丢、可查、可取消;`ai_schedule` 用 CAS(把 `pending` PATCH 成 `running`)认领,
所以将来多 worker 也不会跑两遍。

**记忆不放在任何 agent 的会话里。** 会话日志是"单机单操作者、回放用";这三张表是"团队共享、可查询、跨重启"。
`feishu_msg` 只追加、不改正文,`message_id` 唯一,重复拉不会写两遍。

进对话时,`agent.system_prompt()` 会把 **该群最近 12 条消息 + 记住的规则** 一起拼进系统提示 ——
这就是"它"和"那个"能被接住的原因。

## Railway 上怎么加第二个服务

1. Railway 项目里 **New → GitHub Repo**,选同一个仓库 `example-owner/SOAI`。
2. 新服务 **Settings → Source → Root Directory** 填 `coo`(只构建这个目录)。

   Procfile 里是 `gunicorn -w 1 -k gthread --threads 32 --timeout 900`。**`-w 1` 是硬约束**:
   `app.py` 在模块级就 `start_scheduler()`,每个 worker import 一次就起一个调度器,
   **`-w 2` = 每天发两遍派工**。并发靠线程不靠进程。
   `--timeout 900` 不是"允许 900 秒的流",而是"worker 900 秒没报活就被 kill" ——
   gthread 在主线程报心跳,侧边栏一个长回合会把 worker 拖过线,然后 gunicorn
   杀掉整个 worker(连带上面几个正常请求一起 500)。所以还叠了三道:
   `--threads 32` 留余量、`COO_TURN_BUDGET`(墙钟预算,侧边栏 150s / 飞书 600s)、
   定时任务走独立 `threading.Thread` 不占这个池。
   ⚠️ 仓库根的 `railway.json` 写的是 `"dockerfilePath": "Dockerfile"`,`coo/` 下没有这个文件。
   在 `coo/` 放一个 `railway.json` 明确走 NIXPACKS(用 Procfile),别让它继承根配置。
3. **Variables** 加:

| 变量 | 值 |
|---|---|
| FEISHU_APP_ID / FEISHU_APP_SECRET | 和 ERP 服务一样(**同一个 soai 应用,飞书后台不用重新认证**) |
| **COO_KEY** | **必配。** ERP 和 coo 之间的服务级共享密钥,**两个服务都要配同一个值**。没配 = 所有请求被拒(本地调试可 `COO_ALLOW_NO_KEY=1` 绕过)。生成一个长随机串,别用现成的别的密钥 |
| DEEPSEEK_API_KEY | DeepSeek 的 key |
| SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY | 和 ERP 服务一样 |
| ERP_BASE | `https://erp-api.example.com` |
| HARNESS_CHAT_ID | 主群 `oc_test_main_chat` |
| HARNESS_OWNERS(可选) | `{"purchase":"钱立新","quality":"冯岩"}` |
| COO_MODEL(可选) | 默认 `deepseek-v4-pro`。**别写死模型名**,见下 |
| COO_FAST_MODEL(可选) | 默认 `deepseek-flash`,给分类/摘要这类批量活用 |
| DEEPSEEK_BASE(可选) | 默认 `https://api.deepseek.com` |
| **COO_MAX_STEPS**(可选) | 默认 `25`。一轮对话最多几步工具调用。**卡住一轮的应该是墙钟 `COO_TURN_BUDGET`,不是步数** —— 步数先到等于把模型在查到一半时缴械,而步数用尽后收口那一轮是**不带工具**的(见 `llm.py` 的 `_WRAP_UP`)。默认原来是 5,实测出过"工具明明返回了 30 条品质议题、收口时却说没查到" |
| **COO_INGEST**(可选) | 默认 `1`。**群消息入库**(每 6h:07)。见下面「入库和派工是两个开关」 |
| COO_POLL(可选) | 老名字,与 `COO_INGEST` 同义(留作兼容)。两个里任一个为 `0` 都停掉入库 |
| COO_SCHED / COO_WATCH(可选) | `0` 关掉**会往外发消息**的定时(早提醒/催办/巡检/延时任务)/ 只关巡检 |
| **COO_MAIN_POST**(可选) | 默认 **`0`**。08:30 那条**主群广播**。默认关着 —— 提醒改走每人私聊了 |
| COO_SUGGEST(可选) | 默认 `1`。早上跑一次 AI 建议(写 `harness_task` 的 proposed 行),点到的 owner 会在自己的私聊里看到。`0` = 一句模型都不调 |
| COO_INTERNAL_DOMAINS(可选) | 默认 `example.com`。**收件范围硬边界** —— 客户/供应商的邮箱一条都发不出去 |
| COO_EMAIL_ALIAS(可选) | 逗号分隔的 `别名=主邮箱`,折"第二个邮箱 / 不是人的称呼"。见下面「别名表」 |
| COO_CMD_DELEGATE(可选) | 默认 `1`。收到飞书消息时先问 ERP `/api/erp/harness/command` 认不认这条指令(T-编号 的完成/采纳/作废、任务、帮助)。`0` = 不问,全交给本服务的 LLM |
| **COO_RECEIPT_ON**(可选) | 默认 `1`。17:30 那条**私聊回执**(发给老板:近 24h 我私下跟谁说了什么、他回了没有、他名下的事还开着没有)。`0` = 只关回执,不动 `COO_SCHED` |
| COO_RECEIPT_TO(可选) | 默认 `zhao.mingyuan@example.com`。回执收件人,经 `remind.open_id_for()` 解析 |
| COO_RECEIPT_JUDGE(可选) | 默认 `1`。`0` = 回执右栏(模型读回复)**连缓存都不算,整块关掉**,一个 token 不花 |
| **COO_ITEMS**(可选) | 默认 `1`。**事项台账**(`coo_open_item`)。台账记的是「**谁 + 什么事**」这个长期对象 —— 不是每天一份的快照,`opened_at` 只是它第一次出现的时刻,当天那条私聊是它名下的第 N 条出站记录。`0` = 不建、不闭环、不扫(发消息完全不受影响) |
| **COO_NUDGE**(可选) | 默认 **`0`**。补催:对"今天没出现在他私聊稿里、但台账上还挂着"的事项,单独发一条短催。**默认关着是有意的** —— 事项现在全部来自 ERP `derive()`,而 ERP 事实本来就每天推给他一遍,开着的默认值会变成同一件事说两遍。它只对**掉出正文的**(比如被 `_LIMIT` 截断、或规则那天没命中)才有增量 |
| COO_ITEM_ESCALATE_AFTER(可选) | 默认 `3`。催过几次之后不再重复催,改列进「该升级」(`/items?filter=escalate`) |
| COO_ITEM_STALE_DAYS(可选) | 默认 `14`。**从 `opened_at` 算**挂了多久。注意这和「多久没提过」是两个问题,后者是 `escalate` 在说 |
| **FEISHU_VERIFICATION_TOKEN** | **必填。** 飞书事件订阅页的 Verification Token。`/feishu/event` 在 `OPEN_ROUTES` 里(飞书不发 X-COO-Key),**这个 token 是它唯一的门** —— 没配就直接 503 拒收所有事件(以前是"没配就不校验",而 open_id 可以从 `/api/erp/roles/directory` 查到,等于谁都能伪造一条"某总发来的消息"冒充本人,连 admin 都能扮) |

4. **Settings → Networking → Generate Domain**,拿到 `https://xxx.up.railway.app`。
5. Supabase 跑 `backend/sql/harness_task.sql`、`backend/sql/coo_memory.sql`、`backend/sql/feishu_msg.sql`、
   `backend/sql/ai_inquiry.sql`、`backend/sql/ai_schedule.sql`、`backend/sql/assistant_session_kind.sql`、
   `backend/sql/coo_dm_log.sql`(私聊台账 `coo_dm_log` + 私聊会话映射 `coo_p2p`)、
   `backend/sql/coo_open_item.sql`(事项台账 `coo_open_item`)。
   (DDL 由仓库负责人在 Supabase 执行;跑完跑一次 `python selftest.py`,表和 key 那几项会变 OK。)
6. **派工只能有一份。** coo 这边改成了每人私聊,所以:
   - 要每人私聊:coo 上 `COO_SCHED=1`,**同时 ERP 服务把 `HARNESS_POST=0`**
     —— 少设一半,ERP 那份 08:30 主群派工照发,副驾驶席就白改了;
   - 暂时不动:coo 上 `COO_SCHED=0`(**入库照跑**,`COO_INGEST` 默认 1),
     ERP 保持 `HARNESS_POST=1`。

   ⚠️ 以前这里写的是"把 ERP 的 `HARNESS_POST` 设回 0",但那时 coo 的 `COO_SCHED=0`
   是**连同入库一起关掉**的 —— 照做会让 `feishu_msg` 台账永远是空的(见上一节)。

7. 部署后确认入库真的在跑:带 `X-COO-Key` 调 `GET /msgs?days=30`,**有数据才算数**;
   空的话调 `POST /poll` 看它报什么错。

## 入库和派工是两个开关(别再把它们绑在一起)

`feishu_msg` 台账是 `search_messages` / `list_group_files` **唯一**的数据源。关掉入库,
AI 对"群里说过什么"就只能凭空编 —— 2026-10 就这么栽过一次,而且是两个问题叠在一起:

- `ingest.py` 用了 `time.time()` 却漏了 `import time`,`poll_one` 一进去就 `NameError`;
- `job_poll` 又和派工共用一个 `COO_SCHED` 开关,为了防双发派工把它关掉,顺带把入库也关了。

于是**入库一次都没成功过**,台账长期是空的,而表面上一切"正常"。现在拆成两个:

| 开关 | 管什么 | 什么时候关 |
|---|---|---|
| `COO_INGEST` | 群消息入库。**只读飞书、只写自己的表,不发消息、幂等,重复跑无害** | 基本不用关 |
| `COO_SCHED` | 会往外发消息的:08:30 每人私聊 / 17:30 逐人催办 / 巡检 / 延时任务 | 和 ERP 抢着发派工时 |

**防双发派工只需要关 `COO_SCHED`。** 查台账空不空:`GET /msgs?keyword=8D&days=30`
(带 `X-COO-Key`);要立刻补一轮用 `POST /poll`。

## 08:30 和 17:30 从"主群一条"改成"每人一条"

原来 ERP 的 `derive()` 产出的是**部门级规则** —— PO 在途、返修欠货、ASN、IQC 待检、品质议题
那批条目里**只有单号,没有任何"人"的字段**;最后靠 `_OWNERS_DEFAULT` 把采购/品质两段挂到
钱立新/冯岩两个人头上,再广播一条到主群。所以"只给采购和品质"不是漏了谁,是**规则层结构上
产生不了"每人一条"**。

现在 `remind.py` 按人聚合,**收件人每天现算,不是一张名单**:

| 来源 | 能不能挂到人 |
|---|---|
| `harness_task.owner`(姓名) | 能 —— 姓名经通讯录换邮箱 |
| `quality_issue.opened_by` / `handler` | 能 —— "你开的议题 / 你是处理人" |
| `ai_inquiry.to_email` | 发起时向收件人投递，未答问询可在 ERP 收件箱查看。早晚派工不重发问询或待答条数。 |
| `harness_task` 的 proposed(AI 建议) | 能 —— 原来只发主群,主群一停它就沉底了 |
| 那批规则项(只有单号) | **不能** —— 回落到该部门负责人。数据里就没写谁跟这张单 |

早晚派工与补催共用负责人台账里的最早跟进时间。已关闭、当天有进展、承诺时间未到的事项保留在看板。等待外部结果时按记录的节点复核；无节点的外部等待不触发日常派工。 收件范围硬限在 `COO_INTERNAL_DOMAINS`,
客户/供应商的邮箱一条都出不去。

⚠️ **AI 建议的防重闸在 coo 这边。** ERP 自己那个 `_store_suggestions()` 有"同标题 7 天不重复",
但 coo 入表走的是 `POST /api/erp/harness/task`,**绕开了它** —— 所以同一天跑两趟就攒出两条
一模一样的(2026-10-14 生产库里真有两对:`T-…-003/-005`、`T-…-002/-004`)。
现在 `agent._store_suggestions(sugg, existing)` 按 **(负责人, 标题)** 在"还挂着的 proposed"里挡一道,
`remind._dedup()` 再在渲染层兜一次。

主群**只剩每小时那条巡检**(新品质议题,全员该知道、常要多部门配合)。

预览(一个字都不发):`GET /remind` 或 `POST /remind?dry=1`;真发:`POST /remind`。
收工那条:`POST /evening?dry=1` 预览 / `POST /evening` 发。**没有测试环境,dry 是唯一的验证手段。**

预览里三个字段决定"能不能上":
- `people[].text` —— 会原样发出去的那段话;
- `people[].reachable` —— **这个人真发得出去吗**。false = 通讯录和群成员表里都取不到 open_id
  (见上面飞书后台那节)。⚠️ `true` 只代表**拿到了 open_id**,不代表这条私聊一定落得了地:
  对方不在飞书**应用可用范围**里的话发送仍会失败 —— 那只有真发才知道,会进 `failed[]`。
  dry 预览**做不到**这一层验证(验它就得真发一条);
- `unrouted` —— 内容有、但落不到人的条目 + 原因(负责人认不出邮箱 / 记的是外部邮箱按规则不发)。

## 别名表:一个人两个邮箱、一个不是人的称呼

2026-10-15 的 dry 预览里,有 5 条落不到人。原因不是数据脏,是三种**真实存在**的写法:

| 写法 | 出现在 | 为什么认不出 |
|---|---|---|
| `admin.personal@example.net` | 开单人字段 | 不在 `COO_INTERNAL_DOMAINS` 里,被判成外部 → 按规则不发 |
| `管理员` | 议题的处理人字段 | 通讯录里没有这个名字 |
| (`zhao.mingyuan@example.com`) | 同一人的正牌邮箱 | —— 上面两条其实都是他 |

所以 `remind.py` 里有一张**别名表**,把"第二个邮箱"和"不是真人的称呼"折到主邮箱:

```python
_ALIAS = {'admin.personal@example.net': 'zhao.mingyuan@example.com',
          '管理员':           'zhao.mingyuan@example.com'}
```

改人**不用改代码**,加 Railway 变量 `COO_EMAIL_ALIAS` 即可(逗号分隔的 `别名=主邮箱`,
大小写不敏感,同名时覆盖代码里的默认值):

```
COO_EMAIL_ALIAS=someone@gmail.com=zhang.san@example.com,管理员=zhang.san@example.com
```

**别名在查通讯录之前生效。** `_email_of()` 先过别名、再看有没有 `@`、最后才查通讯录;
`_resolve()` 也过一遍 —— 库外调用方(问询、延时任务)传进来的是原始邮箱,不过这一遍就漏了。
**别名命中就返回,不再回落通讯录**:否则通讯录要是不巧也认出了这个人,两条路各说各话。

一条人要收两遍的问题也顺手解决了:同一件事"开单人写 gmail"+"处理人写管理员"以前会分别
落进 `unrouted` 两次,现在归到同一个人名下、**同一议题号只出一条**。

## 通讯录每调一次重下一遍(修在 `identity.py`)

`_directory()` 缓存一小时,但读判据写的是 `if _dir_cache['by_open'] and …`,而**下面那次
写入的判据是 `if by_open or by_name`** —— 两边不一致。ERP 通讯录按**登录账号**建表,飞书
那边 `open_id` 拿不到时 26 条全是空字符串,于是 `by_open` **恒为 `{}`**,读判据永远不成立:
**每次调用都重下一遍整张通讯录,实测 4.2 秒/次。**

代价被 `build()` 放大了:第 4 步的部门负责人 `slot()` 原本写在逐条循环里,采购 30 + 品质 8 = 38 条
= 38 次同样的往返。一次 `/remind` 从 60 秒变成 **285 秒**(gunicorn `--timeout 900`,`-w 1`,
还没到超时所以只是慢,不报错 —— 这也是它一直没被发现的原因)。

两处一起修:
- `_directory()` 读判据改成 `if (by_open or by_name)`,**和写入判据一致**;
- `open_id_of_email()` 里清缓存时间戳的判据从"`by_email` 空"改成"**整张表空**"。前者在通讯录
  权限没开时结构性地恒为真,会把刚修好的缓存又清掉;
- `build()` 第 4 步**一个部门查一次负责人**,`slot()` 提到循环外。

`coo/test_remind.py` 的 6d 节盯着这件事:打桩数 `erp.directory()` 的调用次数 ——
只有姓名没有 open_id 的通讯录,连查多次**只许拉一次**;整张表空则允许重拉(不能被缓存一小时)。

## 模型名不要写死

DeepSeek 2026 年换过代。实测 `/v1/models` 返回的是 `deepseek-v4-pro` 和 `deepseek-flash`;
老名字 `deepseek-chat` 还能调通但**已经不在列表里**,随时可能没。
上线前跑 `python selftest.py`,它会拿模型列表对一遍 `COO_MODEL` 在不在里面。

## 一轮对话的步数、收口,和"在原地打转"

一次对话最多 `COO_MAX_STEPS` 步工具调用(默认 25),**墙钟**是 `COO_TURN_BUDGET`
(侧边栏 150s / 飞书 600s)。两个都可能先到,到了以后走的是同一条收口:再开一轮、
**不给工具**,让模型把已经查到的东西说清楚(`llm.py` 的 `_WRAP_UP`)。

这三件事都是 10-14 那次真事故逼出来的 —— 用户问"有哪些品质议题",收到的是
「没查到品质议题列表」,而当时那张 30 条的列表**已经在它的上下文里躺了三遍**:

1. **步数不该是先到的那个。** 那一轮发了 **7 次**工具调用,撞上 `MAX_STEPS = 5`。
   默认改 25,让墙钟去当那个界限 —— 步数先到只会让人在半路被缴械。
2. **收口那一轮不许把查到的东西说成"没有"。** 它没有工具可用了,于是把"我没定下来
   用哪一条"表述成了"系统里没有"。`_WRAP_UP` 里现在写死:上面工具返回过的内容,
   一个字都不许说成"没查到/没有/不存在/列表为空";真一个字没查到才可以说,而且要说清查了什么。
3. **同一个工具、同样参数、一模一样的返回 = 在原地打转。** `get_quality_issues` 是**无参**的,
   所以模型连调 3 遍拿回同一张列表。现在**照跑不拦**(拦了会挡掉真需要重查的场景),
   只在结果后面点破一句「这次的返回和那次一模一样,没有新信息,别再调它了」;
   返回不一样时一个字都不加。回归在 `test_remind.py::test_tool_loop`。

> 更根上的修法是给无参工具加过滤条件,让它第二遍能问出新东西 —— 那是各个工具自己的事,没在这次做。

## 飞书后台(让它能在群里被 @)

开发者后台 → soai 应用:

- **事件订阅**:请求地址填 `https://<coo 域名>/feishu/event`(先部署好再填,飞书会立刻校验);Encrypt Key **留空**;添加事件 `接收消息 im.message.receive_v1`。
- **权限**:`im:message`(发消息、读消息)、`im:message.group_at_msg:readonly`、`im:chat:readonly`、`im:chat.members:read`(读群成员拿 open_id)。已发布版本要重新发布一次才生效。

### 「给它发私聊它不回」怎么查(日志是唯一的线索)

`Procfile` 给 gunicorn 加了 `--access-logfile -`,**每个进来的请求都会留一行**;
`/feishu/event` 内部**每一条分支都各自打一行**。两者合起来,四种情况一眼分开:

| 日志里看到 | 意思 |
|---|---|
| 连访问日志都没有 | 飞书根本没发过来 —— 去开放平台看事件订阅地址存没存下、`im.message.receive_v1` 加没加、**版本发布了没有**(改了配置不发布不生效) |
| `拒收飞书事件:token 不匹配 … (收到长度=N, 配置长度=M)` | 送过来了,但两边 `FEISHU_VERIFICATION_TOKEN` 不是同一个值。**长度不同 = 配的是另一个应用的 token**;长度相同则要查是不是多了空白 |
| `这条不是给我的(chat_type=… at_me=False)` | 群里没 @ 到它 —— 通常是取不到 bot 自己的 open_id(上一行会吵) |
| `开始处理消息 … 正文N字` 之后没有 `已回复` | 走到了,但回不出去。下一行就是原因(`回复失败: …` / `没有 message_id`) |

**token 的值一个字都不进日志**(它是凭据),只报长度。`test_remind.py` 第 16 组用例
把这些分支连同"日志里不许出现 token 值"一起钉住了。

⚠️ **还差一个通讯录权限,而且症状是静默的。** 邮箱 → open_id 走的是 ERP 的
`/api/erp/roles/directory`,那个口要 `contact:contact.base:readonly`(或
`contact:department.organize:readonly` / `contact:contact:readonly` 等同族权限)才能读飞书通讯录。
**没开的时候它照样返回 200**,只是 `open_id` 整列是空的,并在 `feishu_error` 里写明要开哪个:

> Access denied. One of the following scopes is required: [contact:contact.base:readonly, …]

后果是**私聊一条都发不出去,而日志上一切正常** —— 2026-10 实测的 26 人里 0 人有 open_id,
每早的稿子会渲染得好好的、然后全部计入「发不出去」。查这个别去翻 coo 的日志,直接看
`GET /api/erp/roles/directory` 的 `feishu_error`。

⚠️ **但"开通权限"是两件事,`feishu_error` 只报得动第一件。** 2026-10-15 复查到的真实状态是
**26 人 / 0 个 open_id,而 `feishu_error: None`** —— 光看这一行会误判成"权限已经好了"。

| 缺哪一层 | `code` | `feishu_error` | 怎么修 |
|---|---|---|---|
| **API 权限范围**(应用能调这个接口吗) | `99991672` | 有,写明要开哪个 scope | 开放平台 → 权限管理,勾 `contact:contact.base:readonly`,**创建版本并发布** |
| **通讯录可见范围 / 数据权限**(这个应用能看见谁) | `0` | **`None`** | 开放平台 → 数据权限(或 admin.feishu.cn → 应用管理 → 该应用 → 通讯录权限范围),设成**根部门/全员**,再发布 |

第二层的症状是**接口成功、但飞书一个人都没返回**:`code=0`、`feishu_error` 干净,
目录里那 26 条**全部是 `source='ERP登录'`**(Supabase Auth 注册过的),`open_id` 整列为空。
所以判据不能只看 `feishu_error`,要**看 `source` 的分布** —— 只要有一条 `source` 不是
`ERP登录`,就说明飞书那侧开始有人了:

```bash
curl -s ".../api/erp/roles/directory" | python -c "import sys,json,collections; d=json.load(sys.stdin); \
ps=d.get('people') or []; \
print(len(ps), sum(1 for p in ps if p.get('open_id')), repr(d.get('feishu_error')), \
      dict(collections.Counter(p.get('source') for p in ps)))"
# 想要的是  open_id 数 ≈ 人数;  {'ERP登录': 26} 且 open_id=0 = 第二层没开
```

**这道口没开也不至于瘫:`remind._group_index()` 会回落到群成员表**(`im:chat.members:read`,
本来就开着),翻**机器人在的所有群**(`feishu.chats()`,10 个),按姓名**唯一命中**取 open_id ——
重名返回空,宁可这个人收不到,也不发给同名的另一个人。**是所有群不是主群**,虽然今天两者
恰好等价(见下),但主群不是"全公司"的同义词,新开一个项目群就可能多出主群里没有的人。

**⚠️ 但降级模式有个天花板,2026-10 实测的数据:**

| | 数 |
|---|---|
| 机器人在的群 | 10 个 |
| 群成员记录 | 154 条 → **18 个唯一姓名**(人在好几个群里,按 open_id 去重) |
| 主群口径 | 也是 18 个,**和全群一模一样** —— 今天没有一个人是"只在别的群" |
| 这 18 人里,通讯录能换出邮箱的 | **12 个** |
| **换不出的** | **6 个**:田雨、方舟、苏禾、陈立言、何一川、叶青 |

那 6 个**人就在公司群里,但 ERP 通讯录里没有这个姓名** —— 因为通讯录的姓名键是 ERP 登录名
(飞书显示名「何一川」对应登录名 `chenjiansheng@example.com`、「方舟」对应 `wangweihao@…`),
**而群成员接口只给显示名、给不了邮箱,两边接不上**。所以降级模式下这个人是拿不到 open_id 的,
就算他在群里。`/remind` 的 `unrouted` 会写明是这一种(不是"通讯录里查不到这个人"),别去白找。

**开了通讯录权限之后,"整列 open_id 是空的"解决了,这 6 个没有。** 2026-10-15 打开可见范围
后的实测:飞书回来 18 条、全带 open_id,但**只有 7 条有企业邮箱** —— 而这一行的第 4 列要的是
「邮箱 → open_id」,邮箱挂在 ERP 登录那批行上、open_id 挂在飞书这批行上。这两半由
`role_api.merge_directory()` 按姓名合并(PR #33),合完邮箱→open_id 从 7 条涨到 **12 条**,
仍没邮箱的**恰好就是上面这 6 个**,因为他们在飞书和 ERP 登录两边**都没有邮箱** —— 没有邮箱可合。

所以这 6 个要单独给:**去飞书后台把企业邮箱填上**(最干净),或者用下面别名表的
`COO_EMAIL_ALIAS` 一条条映射。这是"人有、邮箱没有"的第二种形态 —— 上一版文档写的是
"姓名两边接不上",那个说法在合并之后就不再是瓶颈了。

### 没有企业邮箱的同事:按姓名开格子(2026-10-15)

上面那句"要单独给"其实**没必要** —— 想清楚一件事就通了:**送达要的只是 `open_id`。
邮箱从来不是条件,它只是"格子上的键"和"内部/外部"的判据。**

`slot()` 现在有两条路:

| 情况 | 走哪条 | 键是什么 |
|---|---|---|
| 有内部邮箱 | 和以前完全一样 | 邮箱 |
| **没有邮箱,但姓名在公司通讯录里** | 新增 | 姓名(`email` 留空) |

所以方舟、何一川、田雨这几个**今天就能收到私聊** —— 他们在飞书通讯录里、有 open_id,
只是没有公司邮箱。`/remind` 里他们的 `email` 是空的、`name` 是他们自己,别以为是 bug。

**判据必须是公司通讯录,不能顺手用群成员表。** 群成员表覆盖客户群、代工厂群;
拿它开格子 = 把客户和供应商也放进来,破了"只发内部"这条硬边界。通讯录是本企业成员名册,
客户不在里面 —— **这才是"内部"的定义**(不是 `@example.com` 那个域名)。
两条路都要求**唯一命中**,重名一律作废。

配套改的是 `identity._directory()`:以前 `if not em: continue` **把没有邮箱的人整条丢掉**,
现在留下来进 `by_name_open`(姓名 → open_id)。**"整张表空"的两个判据也要把
`by_name_open` 算进去** —— 一张全是没邮箱的人的表,在 `by_open`/`by_name` 看来是空的,
判据漏了它,就又变回"每次调用重下整张通讯录"(见下面那节)。

**所有私聊都走 `remind.open_id_for(email, name='')` 这一个口**,不要直接调
`identity.open_id_of_email`:后者在权限没开时对全公司返回 `''`,而调用点写的是
`if not oid: continue`(不报错),于是**静默地一条都送不到**。原先踩这个坑的有三处:
`job_inquiries()`(待你答复)、`_run_schedule_row()`(延时任务)、
`agent._notify_inquiry()`(新问询当场送达)—— 都改过来了。

⚠️ **一个飞书应用只有一个事件订阅请求地址。** 填了 coo 的,ERP 的 `/api/erp/feishu/event` 就收不到了
—— 别以为两边都在收。

不过 **T-编号 那套指令不会因此丢。** coo 收到消息会先调 ERP 的 `POST /api/erp/harness/command`
问一句(带 `X-COO-Key`):「完成/采纳/作废 T-编号」「任务」「帮助」由 ERP 认领,coo 直接回它那句;
认领不了(`handled:false`)才交给 coo 的 LLM 答。这样两边不会各回一条,派活也不会被各建一个任务。
那个口只认 `X-COO-Key`、**没配 `COO_KEY` 就一律 403**(它能关任务、转正式,不能像取数接口那样
"没配就放行");调不通时 coo 按"没认领"处理、退回 LLM,群里那条消息不会石沉大海。
`COO_CMD_DELEGATE=0` 可整体关掉这个委派。

## 用法

- 群里 `@soai 某供应商的资质导入准备 @冯岩 下周三前` → 登记 T-编号并 @ 负责人
- `@soai 完成 T-20260903-001 已导入` / `采纳 T-…` / `作废 T-…` / `任务` / `恒通 IQC 为什么积压`
- `@soai 上周群里那份 8D 报告找一下` → 走 `search_messages` / `list_group_files` 查 `feishu_msg` 台账
- `@soai 把刚刚的 8D 报告挂到相应的品质议题上` → `attach_file_to_issue`:台账里按文件名找到那份文件,
  从飞书把字节下下来,经 ERP 的 `/api/erp/quality-issues/<id>/upload-file` 追加进议题附件。
  **文件必须先发在群里**(台账只收机器人在的群),同名多份时它会回候选、不猜。
  找文件的范围是**这句话所在的群 + 主群** —— 政策给的主群是下限:附件本来就发在就地那个群,
  只搜主群会让这工具在最需要它的地方恒返回"没找到"(那份 8D 在「22KW 变压器」群,不在主群)
- 早上 08:30 **给每个有内容的人一条私聊**(你名下还没交付的事),17:30 逐人催办逾期/到期的;
  新品质议题一小时内在群里点到人;每 6 小时收群消息
- `@soai 帮我问下冯岩 上批 IQC 报告出了没` → 开一条 Q-编号问询,走侧边栏 + 飞书私聊送达收件人
- `@soai 2 小时后给我拉一下今天的测试数据` → 落 `ai_schedule`,到点自己取数发回来
- 预览不发:`GET /preview`、`GET /remind`;手动发:`POST /post`、`POST /remind`、`POST /evening`;
  调试对话:`POST /chat {"text":"…","sender":"名字"}`
- 流式(侧边栏用):`POST /chat/stream`,SSE 事件 `start` / `delta` / `tool` / `tool_done` / `done` / `error`。
  本地验帧格式:`COO_ALLOW_NO_KEY=1 python test_stream_endpoint.py`
- 手动跑一轮入库:`POST /poll`;查台账:`GET /msgs?keyword=8D&days=30`
- 私聊回执:`GET /receipt`(预览,一个字不发)/ `POST /receipt`(真发给 `COO_RECEIPT_TO`)。
  `?judge=0` = 右栏只认缓存、不调模型;`?force=1` = 无视缓存重读。
  ERP 侧 `GET /api/erp/coo/receipt`(仅管理员)恒带 `dry=1`,页面结构上发不出消息。

## 私聊回执:发出去的话、他回的、和还开着的事

`coo_dm_log` 是**每一条私聊的台账**(谁、什么时候、原样发了什么、飞书 message_id、失败原因、
正文里真出现过的 T-编号)。以前这些只活在内存里,发完就没了,于是"我到底跟他说了什么"在数据上证不了。
写入点是唯一的漏斗 `remind._deliver` 加上另外三处问询/延时任务;时序铁律是**只在 `send_dm` 返回之后记**,
`dry` 一个字都不记 —— 先记会把一次发送失败记成"已发出"。

**回复怎么关联:按 `open_id`,绝不按姓名。** 私聊那一半需要知道"这是他跟机器人的会话",
而 `feishu_msg` **没有 `chat_type` 列**、飞书发私聊的接口**也不回 chat_id** —— 这个身份只在事件
回调那一瞬存在。所以`app._handle_message` 顺手记 `coo_p2p`(open_id → chat_id),
**不给 `feishu_msg` 加列**(`store.upsert_msgs` 失败即 raise,没有 `_write_drop_missing` 那种
"列还没加就跳过"的保护 —— 加列会让**整批入库被拒**,而入库是派工/抽取的地基)。
代价说清楚:**在任何人回过一次私聊之前 `coo_p2p` 是空表**,历史私聊一条都认不出来 ——
这时显示的是"暂无记录(还没建立私聊映射)",**不是"没回复"**。群那半不受影响,从头就能用
(`feishu_msg.sender_id` 本来就是发送人的 open_id)。

**两栏的措辞是这份回执的良心:** 左栏只印 ERP 的登记状态,"还开着"= **没登记关闭,不等于没做**;
右栏是模型读回复得出的,**每条都必须带一字不改的原文引用**,引用在源文里搜不到的会被机械丢掉
(`_quote_ok`),渲染时一律标「待核实,不是 ERP 事实」。

**群发言在私聊稿里折叠、在页面上展开是刻意的**:老板选的口径是"他在群里说的所有话",
当天说几十句全贴进私聊就翻不动了 —— 所以私聊稿里只贴"点到本条 T-编号"的那几条,其余折成条数,
并在脚注里写明这条规则(让人知道**没藏东西,只是压掉了**);`/erp/coo` 页面上点开可以看全。

**回执不等于部门任务清单。** `_OWNERS_DEFAULT` 把整个采购部门那些"只有单号、没有经办人"的规则项
挂到部门负责人头上,所以回执抬头把 `名下登记 N 件` / `等你一句话 N 件` / `本部门待盯 M 件`
**三个数分开印,永不合成一个**,并对部门那批写明"不是他一个人的活"。真正按人分需要 ERP 在
采购单/检验单上记"经办人",数据里现在没有这个字段。

## 事项台账:一个持续的对象,不是每天一份快照

`coo_open_item` 一行 = 「**谁 + 什么事**」(`item_key = owner|what`),从它第一次出现那天起一直在,
`opened_at` 只是它出生的时刻 —— **今天那条私聊是它名下的第 N 条出站记录,不是新的一条。**
这条区别是整个表存在的理由:按天重算的话,"这事挂了多久""催过几次了""是不是越催越没用"全都答不出来,
因为每天的那份都以为自己才是第一天。

**身份优先用号,不靠文案。** `no` 有值就用它(T-编号 / PO 号 / QI 号 —— 文案里的逾期天数天天变,
拿它当 key 等于每天新建一条);没号才退到 `item.key`;`key` 是空的部门前缀(光秃秃一个 `purchase:`)
也不认,再退到正文前 60 字。**同一件事两个人欠 = 两条**,查人不用 split 字符串。

**只增不关。** 今天没在正文里出现 ≠ 闭环 —— 可能只是今天没被那条规则命中。闭环只走 `reconcile`
这一条机械路径:**`ref` 从 ERP「未关闭」列表里消失 → closed(带 `close_reason` 照抄事实)**,号又回来了
→ 重开;人自己说"不做了"的不重开(机器不许推翻人)。没有号的条目一个字都不碰。

**取数不完整就一个字都不改。** `remind.build()` 的 `refs` 少一路(比如议题那条路挂了),
照着这个集合去关就是**把台账整本关干净** —— 所以 `build()` 带出 `verified`,`verified=False` 时
`reconcile` 整体跳过并打印一行说明。

**发的每一条都记在"他真看到的那段"上。** `seen_in` 从**最终渲染出的文本**里找号,不查 `p['items']` ——
`_section` 的 `_LIMIT` 和 `render_person` 的 `_MAX_CHARS` 都会截断,被截掉的对方根本没看见,
拿它去问责"你怎么没做"是错的。**宁可少算,不可多算。**

**催的频率挂在事项上**,不是挂在"今天跑没跑":`_BACKOFF_DAYS = (1,2,4,7,14)`,`nudge_count` 的意思是
「**已经**提过几次」(这个读法两种都讲得通,所以写死在注释里),对方给了时间的按"他说的点 + 2 小时";
催到 3 次不再重复催,改列进「该升级」。`stale` 从 `opened_at` 算 —— 「挂了多久」和「多久没提过」
是两个问题,后者是 `escalate` 在说。

**出站轨迹不在这张表里抄一份。** 发给谁、发了什么,归 `coo_dm_log`(按 `ref` 关联);事项表里只留
状态变迁,封顶 50 条(`history`)。再造一张只写不读的事件表,就是 `harness_event_log` 那个味儿。

**补催默认是关的**(`COO_NUDGE=0`)。事项现在全部来自 ERP `derive()`,而 ERP 事实本来就每天推给他一遍 ——
默认开着就是同一件事说两遍。`nudge_missed` 只挑**今天没出现在他稿子里**的那些(被 `_LIMIT` 截掉的、
那天没命中的),所以它只在真的掉出去时才有增量。

**表还没建时全程按空处理,不抛** —— `_read()` 会抛、`all_items()` 吞掉按空算;`sync` **走会抛的那个**,
因为读都读不到就别去写:全公司一上午几十条事项,每一条都是一次注定失败的 insert,日志刷满,
真正的错反而看不见。

只读看板:`GET /items?filter=due|escalate|stale|open|closed|all`。

## 边界

- 它自己想到的任务只会登记成"建议",人回复"采纳"才算正式;人明确指派的才直接登记。
- 数字和单号全部来自 ERP 接口,ERP 规则变了这里自动跟着变。
- 群消息入库只读飞书、只写自己的两张表,不碰任何 ERP 业务数据。

任务进展登记与提醒口径见 [COO 任务进展](../docs/coo-task-progress.md)。
