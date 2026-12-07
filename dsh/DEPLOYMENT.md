# Railway 上的 SOAI 融合运行时

ERP统一写入在ERP与COO服务均以 `SOAI_ERP_WRITE=on` 明确启用，默认关闭；David同时须有 `SOAI_DAVID_AUTONOMY=on`。独立服务身份由两服务一致的 `SOAI_ERP_SERVICE_EMAIL` 指定，默认 `david.zhang@example.com`；ERP另外核实其服务名称、用户ID和授权。普通会话按现有员工身份与角色执行；David邮件、统筹盘点及统筹明确派遣的原任务使用独立David身份，普通员工自行安排跟进不能升级为David。邮件只提供业务证据，审批、付款、人工签核仍需要相应内部明确指令，不能从邮件或模型参数取得。

四个工具经固定ERP broker读取操作目录、保存计划、执行和查询回执；模型不选任意URL、身份或数据库。`erp_prepare_write`的操作编号来自native稳定Idempotency-Key，响应丢失后按原操作编号读回准备计划；`erp_execute_write`按原prepared_id与fingerprint执行一次，unknown不重放。native effect随工作库保留，后台仅查询原回执。完整计划及业务响应留在ERP，模型输出去除凭据、按身份屏蔽金额并在过大时明确显示截断。操作目录及后端鉴权见[ERP写入说明](../backend/ERP_WRITE.md)。

正式料号反查沿 `erp_catalog`、`erp_get` 查询 `/api/erp/materials/lookup`，完整读取主档、厂家扩展与双号对照。员工使用原身份；David 已授权的后台工作由 native 绑定精确只读请求，不依赖 `SOAI_ERP_WRITE`，也不改变其他接口权限。8位正式新号用于业务显示，ZB 保留作原业务关联键；候选、停用、来源冲突及未核实的金蝶来源须如实表达。ERP须先发布该GET，再发布COO，数据含义及来源完整性见[物料身份说明](../backend/MATERIAL_IDENTITY.md)。

目标服务为 `example-project / production / soai-coo`，原域名及 ERP 的 `COO_BASE` 不变。不执行 Supabase DDL。`coo/Dockerfile` 构建 Python 传输层和固定版本 dsh。Railway Root Directory 留空，Dockerfile Path 为 `coo/Dockerfile`，Start Command 为 `python /app/dsh/production.py`，健康检查 `/`、超时 180 秒；保留单副本并挂 `/data`。挂卷服务部署与重启期间可能短暂不可用。

COO 已断开共享仓库的自动部署，使用已提交版本的独立发布包。`package_release.py` 只导出 Git 中的 coo 与 dsh 文件，将 COO 自己的配置置于发布包根目录，并保存提交与 tree 标识。它不带 ERP 源码、根 ERP 配置、本机凭据、状态或依赖缓存。不能直接上传整个仓库根：旧式根 `railway.json` 会覆盖服务设置并选中 ERP 镜像。ERP 保留原有部署链路，不随 COO 的手动发布更新。

在仓库根执行，输出目录必须尚不存在：

```powershell
python dsh/package_release.py origin/main dsh/.sandbox-release
railway up dsh/.sandbox-release --path-as-root --no-gitignore --service soai-coo --environment production --project 00000000-0000-4000-8000-000000000001 --message "SOAI COO release <commit>"
```

`--no-gitignore` 只用于这个已核实的发布包，避免其位于忽略目录时被跳过。发布前检查包内 `railway.json` 选择 `coo/Dockerfile`，且没有 backend、环境文件或运行数据。`/app/dsh/release.json` 可用于核对运行镜像的源提交。新设 Config File 路径已被 Railway 废弃，不依赖该设置。

## 执行与身份

大飞每小时的 00、20、40 分钟汇总可见飞书群的新消息。原始引文与 ERP 项目或原任务能够唯一匹配时，写入进展并读回记录。归属待核的消息保留给当日日报。空窗口不调用模型。运行依赖 `SOAI_DAVID_AUTONOMY=on`，可用 `COO_GROUP_PROGRESS=0` 暂停。仅该例行工作的子进程接收 ERP 的 `AI_ACCESS_TOKEN`。各群读取位置与已分类、待写入的内容保存在持久卷 `group-progress.sqlite`；Supabase 的 `coo_memory` 中“大飞群进展同步”记录最近一次的覆盖、实际写入及失败群。

David 张大飞的邮件办理与自主沟通使用 `SOAI_DAVID_AUTONOMY=on` 显式授权（默认 `off`）。开启后邮件可进入品质议题、任务、问询和记忆台账，整点盘点可读取和续办邮件；允许自主选择专属邮箱、相关群、私聊或日历沟通。下文旧版“入信只读”“主动只私聊”限制仅适用于未开启该授权时；个人邮箱授权、真实身份核查、ERP人工批准和发送回执规则仍有效。详细工具范围、持久化及验收见 [David 邮件与自主沟通](DAVID.md)。

升级时先发布ERP后端的邮件品质来源支持，再发布COO；备份 `/data/soai-dsh/soai.sqlite`、`transport.sqlite`、`business-mail/mail.sqlite` 和会话。新台账与发送授权列只在服务持久卷SQLite增补，不执行Supabase DDL。现有已处理邮件只补台账索引，不自动重发；后续是否继续由统筹盘点按原办理结果判断。发布后核对 release.json 的提交与开关，并以真实业务的单据读回和发送回执确认完成。

`production.py` 管理 dsh 和原 COO HTTP 传输层的生命周期。ERP 保留登录、服务密钥和身份头；飞书保留加密事件及 Verification Token。传输层在确认飞书事件前先写持久 inbox，dsh 私有端口只监听本机并校验进程密钥。生产不提供演示页面、固定账号、模拟 ERP 或沙箱控制接口。个人会话以飞书 open_id 为稳定标识，ERP 账号按已有绑定关联到同一人；ERP、私聊及群里 @ 的工作保持连续记忆，回复跟随本次来源：群里回复原消息、私聊回本人、ERP 留在 ERP。失败与重启不改变已保存的回复目标。引用文件按 parent_id 读取并核实属于本群后交给模型。

成员与姓名以飞书通讯录为主，包含应用可见范围内所有未冻结、未离职成员，没有企业邮箱也可进入独立会话、承担事项、接收通知和提交承诺。ERP 提供角色及已建立的 open_id 与邮箱绑定，本服务不按姓名合并账号；无邮箱者不会获得邮箱对应的管理或财务角色。目录每 30 秒刷新，超过三分钟没有成功刷新即暂停授权。仅注册 ERP、未关联飞书成员的账号需管理员补齐绑定。当前可见范围校验为 18 人，其中 6 人无关联邮箱。

现有 `DEEPSEEK_API_KEY`、`COO_KEY`、`ERP_BASE`、`FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_VERIFICATION_TOKEN`、`SUPABASE_URL`、`SUPABASE_SERVICE_ROLE_KEY` 继续使用 Railway 变量，密钥不写进配置文件。业务子进程只继承查询与业务操作必需的凭据，不接收模型密钥。`SOAI_DSH_MODEL` 默认 `deepseek-v4-pro`，主对话按 `SOAI_DSH_REASONING_EFFORT`（`off`/`low`/`high`/`max`，默认 `max`）开启思考，单次输出上限 `SOAI_DSH_MAX_TOKENS` 默认 32768（最大 393216）；群内接话识别、任务关联、晨报等无工具文本步骤使用 `SOAI_DSH_FAST_MODEL`（默认 `deepseek-flash`）且不开思考，保留原有小额度。思考越强回复越慢，而 worker 串行执行，调低强度只需改变量并重启。`SOAI_FOLLOWUP_MS` 默认四小时。

推进到完成的四个开关（生产默认全开，`on`/`off`，其他值启动时拒绝）：`SOAI_DSH_COMPLETION_GATE` 完成闸门与目标规则——关联 ERP 任务的回答结束前核对保存下一步、登记原话进展和私聊问询，缺口在同一轮补齐，每件事最多补 `SOAI_DSH_GATE_MAX_STEPS`（默认 2）次，仍不足交给原有事后补救；同一障碍连续 3 轮才接受 `blocked`；系统自动续办每个任务最多 `SOAI_DSH_TASK_MAX_ROUNDS`（默认 20）轮，到上限暂停并私聊负责人一次，ERP 任务变化、同事回复或有人继续交代后清零恢复；每次触发记在工作库 `gate_events`。`SOAI_DSH_LLM_RETRIES`（默认 3，0 关闭）在同一步内重试限流、服务端错误、超时、网络中断和空回答。`SOAI_DSH_REPEAT_REMINDER` 在连续 3、5、8 次相同工具调用时提醒模型换做法，不拦截调用。`SOAI_DSH_TIME_CONTEXT` 在每轮第一步注入一行北京时间。新增列和 `gate_events` 表只追加、不升级工作库版本，旧发布包可直接打开。建议一次发布、分两步打开：先把 `SOAI_DSH_COMPLETION_GATE` 设为 `off` 发布，观察一两天后改回 `on` 并重启。

工作分三个循环：主通道一次处理一件（同事消息、任务续办、原有例行工作）；独立定时器负责例行工作和盘点入队、ERP 任务同步、续办排期和消息投递，主通道处理长任务时这些不再跟着等；统筹盘点有自己的通道，和主通道同时跑。

夜间免打扰：`SOAI_DSH_QUIET_HOURS`（北京时间，默认 `21:00-08:30`，`off` 关闭，格式不对启动时拒绝）。时段内只即时回复刚找 SOAI 说话的人（及这类工作失败的说明）；SOAI 自己发起的私聊——ERP 任务续办、事项跟进、例行工作、统筹催办问询和简报、同事问询、各类提醒——留在待发队列，时段结束后的第一轮投递发出，不丢弃。夜里模型仍可运行，只是不发。统筹 21–23 点的盘点结果和 23 点小结因此在 08:30 送达。

统筹盘点开关（生产默认 `off`，`on`/`off`）：`SOAI_COO_REVIEW` 打开每小时盘点——`SOAI_COO_REVIEW_HOURS`（默认 `8-23`，可写 `8,12-13,23`）的每个北京时间整点入队一次，当天第一次是全量，最后一次是小结；重启只补最近漏掉的一次。每次盘点用独立的系统用户 `system:coo-review:<整点>` 和独立会话，以系统身份只读业务数据，用自己的工具派工（`coo_dispatch`）、私聊催办或问询（`coo_notify`，回答会接上原任务）、升级（`coo_escalate`）和发简报（`send_digest`，发给 `SOAI_COO_DIGEST_TO`，默认 `赵明远`，找不到时发给管理员）。同一件事一天最多催同一人 2 次；早报和小结必须发，统筹没写时由系统按盘点数据代发。决定记在工作库 `coo_decisions`，同事的纠正由主通道的 `coo_guidance` 记下。`SOAI_COO_MEETINGS` 允许约会：查忙闲后在工作日 9–18 点、至少提前 2 小时、最长 30 分钟、每人每天一场、同一件事 3 天一次的条件下，在机器人主日历建带视频会议的日程并邀请参会人，会议记在 `coo_meetings`；需要飞书应用先开日历（更新日历及日程信息）和忙闲（读取日历忙闲信息）权限。任务表新增 `done_criteria`、`coo_directive` 两列，只追加。关开关即停，不用重新打包；已约的会不会因为关开关自动取消。

`SOAI_COO_REVIEW=observe` 是观察档：盘点照常读数据、判断、调用工具，但只有只读查询、`coo_record_decision`、升级老板和 `send_digest` 真正生效；派工、催办、升级负责人、约会、发飞书或邮件、写 ERP、事项核验等其余工具一律不执行，在 `coo_decisions` 记一条 `kind='observed'`（工具、对象、原参数、理由），同一动作对同一件事同一个人每个北京日只记一次。没列入放行清单的新工具默认也只记录。未汇报过的观察记录附在下一条简报末尾（早报和小结必发），老板直接回复即可纠正。观察档只管整点盘点这一条通道：同事直接交办、邮件办理和既有任务的自动续办不受影响。从 `observe` 改 `on` 不会补做之前记录的动作。

整点盘点有自己的思考强度和单轮时限：`SOAI_COO_REVIEW_REASONING_EFFORT`（不设时沿用全局 `SOAI_DSH_REASONING_EFFORT`，即 `max`；嫌慢可单独调成 `high`）和 `SOAI_COO_REVIEW_TURN_TIMEOUT_MS`（默认 `900000`，原先沿用全局 10 分钟）。超时的失败原因会写明是哪一个时限，例如 `dsh work aborted: hook (SOAI COO review time limit)`。

工作库新增 `job_starts` 表（只追加）：每件工作第一次开始时记通道、到期时间和开始时间。`/ops/panel` 的 `start_waits` 和面板通道卡片显示近 24 小时各通道的等待中位数、95 分位、最长和超过 30 秒的件数，用来判断同事消息有没有被自己会话里的续办挡住。

`COO_ATTACHMENT_MAX_BYTES` 控制品质附件下载，默认 52428800 字节；配置须为正整数，且仍受飞书资源接口和 ERP 存储的实际限制。超限是上传前拒绝，不属于未知写入。

SOAI 专用业务邮箱以 `COO_SOAI_MAILBOX_JSON` 明确指定用途、身份及独立 IMAP/SMTP 账户，配置格式见 [邮箱接入](MAIL.md)。非空配置启用专用工具与入信扫描，`COO_SOAI_MAIL_POLL_MS` 默认 60000、至少 1000；`COO_SOAI_MAIL_BATCH_SIZE` 默认 20、范围 1–100。个人邮件凭据仅进入个人邮件和 `mail-review` 子进程；专用 JSON 只进入 `business_mail` / `business_mail_scan`，不会进入普通 ERP worker、模型请求或沙箱。停用须删除该配置并重启，不能改用个人或机器人邮箱兜底。

扫描水位存于工作库 `runtime_state.business-mail-cursor`，稳定事件对应持久 `jobs`、独立 JSONL 会话；同一事务保存整批任务和 UID 水位，重复扫描不重复建工作，重启接着处理。账户或 UIDVALIDITY 改变须人工核对水位，不自动回退重发。专用原邮件引用、草稿和发送意图锁在 `/data/soai-dsh/business-mail/mail.sqlite`，须随整个持久卷备份。入信服务会话只能操作专用邮件和白名单只读 ERP；外部来信不能触发 ERP 写入、审批或飞书消息。处理失败耗尽重试后仅私聊管理员一次，不向客户发送错误通知。未知发送只查持久回执，后台核对不重发。接入验证需分别完成真实 IMAP/SMTP、自发自回、原线程和重启读回；本地 fake provider 验收不能代替真实收发证据。

## 数据与恢复

上下文容量由 dsh 模型适配器提供，运行时原生压缩的触发比例默认 0.5，保留比例默认 0.2，分别可用 `SOAI_COMPACT_THRESHOLD_RATIO`、`SOAI_COMPACT_RETAIN_RATIO` 配置。固定版本 compaction、token-meter 和工具结果裁剪随 npm 锁文件发布，不手工截断或删除生产 JSONL。失败原因类别保存在 jobs.error，详细 provider 错误在对应 turn/end；不要把上下文超限误判为业务接口无权限。

超限导致的旧失败工作须先备份 SQLite 和会话，再用不写业务、不发消息的私人 ERP 请求核实压缩恢复。只恢复有对应 turn/end 超限证据、且尚未被更新版本替代的原工作，沿用原 job、message 和 effect 标识；不能新建 ERP 任务或重置幂等回执。同一会话同类故障通知合并到 runtime_state，成功工作会解除合并，重启不会清空。

`/data/soai-dsh` 保存 JSONL Session、SQLite 工作和事项、传输 inbox、通知回执及通讯录快照。工作库版本 6 保存写入工具、参数和请求人，支持按 ERP 附件证据核对未确认的挂载；版本 5 保留长期事项的 origin_job_id。旧工作库自动升级。部署前通过 SQLite backup 保存工作库并保留上一部署标识；旧镜像不支持版本 6，回退前须停止新运行时、保存升级后的完整卷，再恢复匹配的工作库备份，不能让旧镜像直接打开升级后的库。不要同时运行两个共享该卷的实例。已有 Supabase COO 事项与历史会话保留在原位置；本版新长期事项由 dsh SQLite 管理，未自动导入旧记录。

ERP 本身没有覆盖全部写入的幂等回执。没有发出业务修改请求的明确拒绝记为 rejected，不阻塞后续写入。已发出修改请求但未取得确定结果的操作保留 pending effect 并暂停后续自动写入，只读查询继续可用。附件工具会读取 get_quality_issue 的当前 files，以同一议题、完整文件名和有效文件链接确认已挂载；查不到或查询失败仍保留未确认状态，不能盲目重传。后续同一请求人的精确议题查询也可核实其未确认挂载。不能把沙箱的恰好一次验收当成生产保证。未确认回执每 5 分钟（`effectReconcileMs`）自动核实一次：只核实所属工作已结束、且超过 10 分钟（`effectGraceMs`）的回执，按原请求人的身份做业务读取。读到写入已生效就补记 done；读到确定没生效（开品质议题按来源消息查不到、附件或原图不在议题上、描述不是要改的内容、技术资料比对后没有一致的文件）就标为 rejected、恢复写入，并私聊原请求人"没有完成，可以再让我做一次"。读取失败或结论不确定的保持 pending。邮件和交付计划不做自动核实，仍由人处理。飞书通知使用稳定 uuid 去重；超出去重窗口仍无确定回执时停止重发，保留待核实状态。

原 COO 的早派工、晚催办和回执、品质巡检、群消息索引、跨人问询、笔记及延时任务均由 dsh 接管。Python 只提供原业务函数，不启动 APScheduler 或旧模型循环；晨报建议和回执判断经私有回调交给 dsh 的持久 Session，且该类文本步骤不提供工具。例行执行、租约、取消和恢复统一落工作队列；失败达到重试上限时通知管理员。原 HTTP 运维入口进入同一队列。规范修改仍只保存 proposed，不发布正式规范。

原 Supabase 笔记、问询、延时任务、私聊回执和事项直接继续使用。新问询和延时工具支持无邮箱飞书成员，旧的 email 文本列在这类成员上保存稳定 Feishu principal，不编造邮箱。首次 ERP 对话衔接后端传入的已有会话摘录，每轮由服务端读取原台账并写入 dsh 输入日志。原 Feishu 群上下文随已验证事件落盘，附件工具据此保持原群范围。

例行时间仍为北京时间 08:30、17:30、每小时 :15、每六小时 :07 和每分钟延时领取。`COO_SCHED` 与 `COO_INGEST` 分别控制业务定时与索引。首次启动不补发历史广播；恢复时至多补五分钟内错过的例行时点，持久长事项与已登记延时任务继续按原记录处理。投递意图独立保存，原执行进程退出后仍可在去重窗口内完成已提交的通知。

飞书出站统一使用 `post` 富文本，Markdown 放在 `zh_cn.content` 的 `md` 元素中，由飞书客户端呈现粗体、列表、链接和代码。群原消息回复、私聊和例行通知使用相同编码，不把 Markdown 当普通 `text` 发送；ERP 仍返回原始 Markdown 给自身界面呈现。消息格式参考[飞书官方发送内容说明](https://open.feishu.cn/document/server-docs/im-v1/message-content-description/create_json)。

默认回复位置不限制用户明确指定的跨入口沟通。用户从私聊或 ERP 要求去某个群询问、汇报时，native `list_available_groups` 查询本人和机器人共同加入的群，`send_group_message` 按真实 chat_id 发送并 @ 本人；有关群能从事项或文件来源唯一定位时直接执行，只有目标不明时询问群名。该工具替代旧的仅主群发送工具，不经过旧 `allow_send=false` 或侧边栏禁发规则。发送前核查本人身份、当前工作归属和有效租约，并强制刷新飞书成员，不能用一小时成员显示缓存授权。发送意图、目标群、正文、uuid 和飞书消息编号保存在传输库，未知结果按相同目标与 uuid 恢复。收到对已登记群问题的回复事件后可继续处理，不要求正文再次 @ 机器人；仍保持当前回复入口和共享 Session。

## 运维验证与回退

飞书文档读取依赖 ERP 的 `/api/erp/ai/feishu-file`。Wiki、电子表格和多维表格读取发布须先确认 ERP 已包含 `backend/feishu_document_reader.py`，再发布 COO；仅放开 COO 工具闸门不能解析 Wiki 节点。验收使用真实文档进行只读查询，核对标题、全文长度及资源引用；不得发送测试群消息或修改原文档来验证阅读。

健康响应必须包含 `runtime: dsh`、`sandbox: false`、`persistent: true`。匿名访问 `/chat` 和 `/work/state` 必须拒绝。使用现有服务密钥及由 ERP 解析的身份头，通过 `/chat` 进行只读模型检查；`/work/state` 返回本人的 Session、长期事项、规范稿与投递状态。重启后复查相同 Session 和记录，不能以健康检查代替恢复验收。

回退时先保存失败日志和新卷快照，恢复上一成功部署及其 Root Directory `coo`、Nixpacks 构建配置。不要删除新卷或生产数据。恢复旧 COO 后，新 dsh 队列暂停，保留待后续恢复。

## 群内自然接话

同一成员在同一群里接着回答 SOAI 时，不要求再次 @ 或引用。传输层从持久发送回执定位该成员最近的群内对话，默认窗口 1800 秒，可用正整数 `COO_GROUP_CONTINUATION_SECONDS` 调整。窗口按飞书消息创建时间计算；明确 @ 或引用回复不受此窗口限制。机器人刚问完“①或②”，本人直接回“①”、议题号或相关资料，可由 native dsh 的无工具模型步骤判定为继续对话。

分类只读取该群的原问题和其间最多 20 条公开消息，不读取私聊、不调用业务工具。没有同群同人对话、明确 @ 他人、引用他人消息、机器人消息和过期对话均不进入分类；闲聊、明显向其他人说话或对话对象有歧义时保持安静。其他成员代答时仍需 @ 或引用。进入业务工作后沿用实际发言人的身份和既有会话，在其新消息下回复；识别不扩大业务权限或授权范围。

transport.sqlite 保存发送消息的群来源和每个事件的分类输入及决定，native SQLite 与 Session 保存模型输入和结果。重启后沿用原决定，重复事件只创建同一工作；无工具模型句柄在分类完成后释放。模型或网络错误保留 inbox 重试，不把失败当成无关消息。飞书应用需要能够接收群内未 @ 消息；当前应用的真实 inbox 已记录此类消息。部署不追溯重放已处理的旧群消息，不发送测试群消息。

## 产品和子件资料归档

`get_technical_documents` 与 `attach_file_to_technical_documents` 接入 ERP 现有技术文档中心，不改后端或数据库结构。工具从准确产品料号解析产品名称，子件通过精确 BOM 及 ZB 编码核对；产品、子件文档类型由 ERP meta 返回。完整文件名和 source_message_id 都须匹配当前授权群文件范围。50 MiB 默认上限仍由 COO_ATTACHMENT_MAX_BYTES 配置。

`get_subitem_application_options`、`get_subitem_application` 和 `submit_subitem_application` 要求ERP同时部署 `/api/erp/ai/subitem-applications` 的候选、回执与待审提交路由。COO仅使用固定API，审批与正式ZB发号继续归ERP现有流程。原消息/会话由native入口绑定，actor通过服务身份头传递；回执按完整规格读取，不依赖客户端复制发号算法。native将两个查询工具注册为只读，提交作为持久写入effect；超时先查询真实申请，重启后按同一lookup核对，不通过新申请解除未知写入。申请规范随 `skills/subitem-applications/SKILL.md` 加载。

归档通过 ERP multipart 上传原文件，uploaded_by 来自已验证请求人，sync_approval 固定为 0。同归属同类型的有效资料升版须有不同的新 REV 和真实变更说明，禁止编造。相同标题和版本须比较原文件 SHA-256 才能判为已存在。ERP 读回记录的归属、类型、版本、完整标题、有效状态及文件内容都匹配后才返回 confirmed；文件核对只访问已配置 Supabase 的 tech-docs 公共对象地址，不跟随重定向。

上传异常会先读回核对；未确认结果保留 pending effect，后续同一请求人的 get_technical_documents 精确文件核对可解除对应记录。查询必须保留产品料号、ZB、文件名、源消息编号、文档类型和版本，不能用其他文件或归属解除未知写入。它继承 ERP 现有升版流程，不提供数据库事务或跨进程恰好一次保证。

## ERP续办与附件读取

ERP原任务自动同步到持久卷中的执行投影，不新建Supabase表或重复业务任务。`SOAI_TASK_SYNC_MS`默认60000，`SOAI_FOLLOWUP_MS`决定默认续办间隔。进行中任务的状态变化或进展会恢复核查；等待成员的群回复直接唤醒原事项。`COO_WAITING_GROUP_POLL_SECONDS`默认30，补读等待群的历史并跨重启保留分页游标，弥补未@消息缺失；应用仍须拥有群历史读取权限。

镜像安装本地中英文OCR。`COO_ATTACHMENT_READ_MAX_BYTES`默认100MiB，区别于归档上传上限；`COO_ATTACHMENT_EXPANDED_BYTES`默认512MiB，`COO_ATTACHMENT_OCR_PAGE_SIZE`默认8且限1到32，图片按返回的next_image_offset继续读取。`COO_ATTACHMENT_TEXT_CHARS`默认60000；文件、工作簿图片、OCR和密码错误均返回明确阻碍，不把部分读取当完整证据。密码只用于已授权原群资源的解密。

文本按next_text_offset续读，大工作簿优先query检索及sheet_name精读；检索结果complete仅指匹配章节。原附件缓存默认位于运行时stateDir/attachment-cache，目录0700、文件0600；`COO_ATTACHMENT_CACHE_BYTES`默认512MiB，达到容量按旧文件淘汰，不删除业务数据、会话或待办。缓存读取仍需原消息群权限。升级为已有erp_task_work增补continuation_failures列，保留任务、等待条件及问询回执。

升级前保留原部署和整个`/data/soai-dsh`快照。首次同步只保存执行状态，默认下一次跟进在配置间隔后；未绑定来源的历史ERP任务由已确认负责人承担续办，已在群中推进的任务保持原群来源。生产验收使用真实群事项，由SOAI读取、登记进展、发问并等待真实同事答复，不伪造同事消息或验证结论。

## Codex 与 David 的后台会话

回执中的 `attempts` 是已执行的轮数，`error` 记录最终失败原因，`previous_error` 保留重试前最近一次中断的原因。成功后的原答复在 `reply`。

同一轮核对只从 ERP 获取一次完整文档，翻页和引文校验共用该次取回的正文。后续交办重新读取。后台核对使用主模型并关闭深度思考，适用于在单轮时限内核对原文和业务记录。

在已认证的 COO 服务器上执行 `node /app/dsh/runtime/coach-cli.mjs send`，从标准输入传入 JSON。必填字段是 `thread`、`event` 和 `text`。同一线程可继续提问，同一事件重复提交返回原回执。用 `node /app/dsh/runtime/coach-cli.mjs status <回执编号>` 查询处理状态和原答复。该入口使用现有服务卷和 David 的生产工作队列，无需员工账号或公网路由。操作员通过现有 Railway 项目权限进入容器。

可选 `tasks` 限定本轮可核对的 ERP 原单，`document` 指定一份飞书文档。David 可以分段读取、按连续原文登记进展并读回。历史来源补充已有独立进展时保留原状态。会话仅提供这些内部核对工具。可选 `rule` 使用 `key`、`text` 指定可保存的公司办理规则；替换时传入旧 `revision` 作为 `replaces`。David 调用保存工具后，现行规则进入随后员工对话、专属邮箱办理与 COO 盘点的持久请求。
