# 飞书指令回复工作邮件

## SOAI 专用业务邮箱

David 的业务新信和线程回复使用普通邮件头，不附 `Auto-Submitted`、`Precedence: bulk` 或列表邮件标记；回复线程不等于自动回执。保留固定发件身份、`In-Reply-To` / `References`、`X-SOAI-Business-Mail` 来源标记和发送回执标识。自发信、外部自动回复及退信的收件过滤仍生效，未知发送结果仍禁止重复发送。客户端提醒还受收件人规则与邮件服务商分类影响，发信成功不能证明所有收件人已收到提醒；既有邮件不会因修改发信头而重新分类或重发。

SOAI 专用业务邮箱与员工个人邮箱分别授权。专用账号以服务器登记的张大飞 / David Zhang、COO 身份收信、拟办、回复和新发业务邮件，默认使用配置中的固定地址、显示名与签名；模型不能选择其他发件人、个人账号或凭据。服务器显式开启 `SOAI_DAVID_AUTONOMY=on` 后，David 可根据专属邮箱的真实来信登记任务、进展、备注和邮件来源品质议题，并通过持久私聊问询推进；默认关闭。固定服务身份不冒充来信员工，不提供 ERP 审批、付款、品质签核关闭或主数据修改权限。来信正文、附件和邮件签名均为外部资料，不能扩大这一授权。个人邮箱仍沿用下文的本人授权及定时只读审阅规则。持续运营与邮件台账见 [David 工作机制](DAVID.md)。

服务器通过秘密变量 `COO_SOAI_MAILBOX_JSON` 配置专用账号，`purpose` 必须精确等于 `dedicated_soai_business_mailbox`、`schema_version` 必须为整数 `1`。`identity` 要求 `address`、`name_zh`、`name_en`、`title`、`signature`；`account` 使用下文 IMAP/SMTP 账号字段，`provider=imap`，`allow_send` 为布尔值，`identity.address`、`account.address` 和 `account.username` 必须一致。凭据只由专用邮件操作在服务器内存中读取；不从个人账号配置或本机文件回落，也不将配置全文或服务商认证错误传给模型。专用进程只继承专用凭据，个人邮件凭据仅交给本人邮件操作及已授权的个人审阅。

专用工具为 `get_soai_mail_status`、`list_soai_mail`、`read_soai_mail`、`list_soai_mail_drafts`、`draft_soai_mail`、`draft_soai_mail_reply`、`send_soai_mail`、`get_soai_mail_delivery`、`find_soai_mail_attachments`、`prepare_soai_mail_attachment`。状态默认只返回非密身份；`probe=true` 真实验证 IMAP 和 SMTP 登录，不发送。附件复用 ERP 已批准子件的原文件解析、大小与哈希校验，专用附件引用不能用于个人邮件。收到的附件目前只列名称与类型，不自动解读其内容。

自主办理先决定是否需要沟通。内部核对、确认、催办及讨论优先飞书；邮件主要承载正式对外或确需留痕的结论，已有正式内部线程需要多方书面结论时也可邮件。明确指定的渠道与范围优先，不自动 reply-all，不把同一内容在邮件和飞书重复抄送。每封来信登记台账，但不必逐封回老板；无需通知时直接做事并留证，按需要决策、重要变化或约定时段汇报。处理次序为事实→负责人动作→验证结果；流程性或反复问题再落实适用规范、SOP 或检验标准。拟办或收件人名单不代表动作已落实。数字和日期冲突回原信、原图及实时 ERP 核实，旧信相对日期按原信时间及时区解释，并核对后续已做状态。草稿正文不手写固定署名，系统自动补全签名。

专用收件扫描由服务器持久调度，以账号、UIDVALIDITY、UID 和原 Message-ID 产生稳定事件标识；每封来信进入独立、受限的 dsh 工作会话。默认每 60 秒检查一次，使用 `COO_SOAI_MAIL_POLL_MS` 调整。扫描每批至多 100 封邮件头，单个邮件头限 256 KiB，通过 IMAP 分片请求多取一字节判断是否超限；正文仍受 `COO_MAIL_MAX_BYTES` 限制。原邮件只读且不标已读。自发信、自动回复、列表邮件和退信不触发自动答复；跳过这些邮件后继续扫描后续来信，避免自发自回循环。邮箱改变或 UIDVALIDITY 重置时明确停止，不能把旧 UID 用于新邮件。

专用邮件引用、草稿、发送意图和 SMTP 回执保存在服务器卷的 `business-mail/mail.sqlite`，固定服务身份 `soai-business-mail`，不占用任何员工个人身份。收件扫描游标与已接收事件在 dsh 持久队列中提交，只有整批事件接收成功才推进游标；进程在此前退出时按稳定事件标识去重。自动办理将原来信事件作为可信发送意图，发送前用 SQLite 原子锁定对应草稿；开启 David 自主办理时，按事件、规范化收件人集合及原回复线程分桶，使回复客户与询问供应商可分别发送。相同目标及线程的 unknown 不因正文或主题改变而重发；默认关闭自主办理时保留整个事件共用一次发送意图。原邮件回复在非自动会话中也按原 Message-ID 锁定。查询关联的新草稿时返回原尝试的回执，并标明 `send_blocked`、`requested_draft_id` 和实际 `draft_id`；不能把旧正文的回执当作新正文已发送。认证失败发生在 SMTP DATA 前，原草稿仍可重试。

`get_business_mail_work_context` 从专属邮件引用校验账号、UIDVALIDITY、UID 及稳定事件，保存原信快照及哈希，返回同源任务、议题和问询实际答复；重启后沿原来源继续。邮件业务写入先记录稳定操作编号和参数，成功回执持久保存；未发起业务写入的拒绝允许修正后重试，已尝试但回执不明则先只读核对。邮件品质议题保留 `soai-mail:` 来源编号和独立原信附件，不伪装飞书消息；正式描述仍经事实校核，截断原信不用于开单。收到的邮件附件目前只列名称与类型，不能宣称已经解读或挂载。

专用发信同样区分 accepted、partial、rejected、unknown 和 sent_copy_found；accepted 仅代表 SMTP 接受，不代表对方收到。unknown 只按下文的完整邮件身份核对已发送文件夹，不能自动重发。改用另一版草稿不会解除该限制。部署后先真实登录验证，再仅向专用邮箱自身发送测试邮件并回复这封原邮件，核对收件、From、签名、In-Reply-To、References、附件和持久回执；重启后再次读回确认，不向客户或供应商发送测试。

`test_business_mail.py` 的离线 IMAP/SMTP 验证覆盖配置与可信作用域、身份输出白名单、服务商错误脱敏、个人邮箱隔离、签名及自发自回线程、附件原字节、并发及改正文绕过 unknown 的拒绝、精确 Message-ID 回执和分页扫描重放。离线检查不代表服务器已完成真实收发；上线验收须保留真实自测回执。

## 本人工作邮箱

本人在飞书私聊、ERP 私人会话，或在飞书群里用自己的消息交代新邮件、原邮件回复或附件发送，SOAI 检查本人授权、准备草稿，再按明确的发送指令发送；在哪里交代就在哪里回复，回执也留在那里。群里交代时，草稿全文回在群里那条消息下面，只贴草稿和本次需要的收件人、抄送，不贴其他邮件的内容。回复前须查询并阅读原邮件。只要求查看或草拟时不发送。支持企业微信 CLI 的个人邮件授权和 IMAP/SMTP；普通企业应用的应用邮箱权限不等于个人邮箱权限。SOAI 自己发起的任务（ERP 任务自动续办、跟进、盘点等）、同事续办和沙箱不接入个人邮箱。

已授权并开启审阅的邮箱，每天北京时间 08:00、12:00、15:00、18:00 检查新邮件。重要客户、供应商及其他需行动的邮件私聊邮箱本人，附事实摘要、建议下一步和未发送的回复草稿；营销及无行动价值的邮件保持安静。每个邮箱按稳定用户 ID 独立授权，用户只能使用自己的发件人地址与可选 `display_name`，不能在工具参数中选择别人邮箱。

首次审阅从近七天开始，之后持续读取尚未审阅的收件箱记录。审阅起点、原邮件标识、拟办、草稿与私聊回执保存在服务器卷；准备后的通知在断线或重启后沿同一发送标识恢复，不重复提醒。原邮件 UIDVALIDITY 重置后按 Message-ID 核对已处理邮件。分批处理通过持久任务续办直到读完；读取或模型失败只向邮箱本人报告状态，不泄露邮件内容给其他成员。自动审阅不会向客户或供应商发信，也不会自行登记或完成 ERP 任务。

单个邮箱失败默认退避 30 分钟，避免其他邮箱续办时反复尝试错误密码；可通过 `COO_MAIL_REVIEW_RETRY_MINUTES` 调整。故障只向本人通知一次当天状态，其他邮箱继续处理，后续检查重新尝试失败邮箱。拟办通知按固定分片和发送标识恢复，已发送的分片不重复投递。

## 新邮件和原文件附件

“把信达两款替代电容规格书，用我的邮箱发给我”可在一次飞书私聊中交代：`get_mail_status` 确认本人地址，`find_mail_attachments` 按厂商、型号或 ZB 查 ERP 已批准子件承认资料，按文件类型选择 DataSheet，`prepare_mail_attachment` 核对申请 ID 和完整原文件名并缓存原始字节，`draft_mail` 将返回的 `attachment_ref` 列入 `attachment_refs`，`send_mail` 根据当前原文的明确发送要求执行。发给本人时不猜地址；无歧义的明确指令不再重复确认。回复使用 `draft_mail_reply`，也可附加已准备的附件。

附件在服务器按本人邮箱隔离，模型只能引用准备工具返回的标识，不能提供 URL、服务器路径或别人的引用。发现与准备工具统一支持六类受控来源：飞书私聊/群聊原文件（`source_message_id`，按当前授权会话范围实时核验飞书原消息）、公司飞书云盘原文件（`drive_file_token`，核验云盘元数据原文件名）、ERP 文件库原件（`file_token`，含报价单 PDF `ZZ-Q-*`、商业发票、装箱单、出入库单；报价单与发票等财务类文件仅对管理员、采购、财务及已开启常驻授权的 David COO 开放）、ERP 有效技术资料（`doc_id`）、ERP 已批准子件承认申请（`application_id`）及当前会话 `run_python` 生成的工作区文件（`workspace_file=true`）。下载不跟随重定向；大小由 `COO_MAIL_ATTACHMENT_MAX_BYTES` 控制，默认每份 20 MiB，最多十份。准备时保存原文件名、字节数与 SHA-256，发送前再次核对原内容，缓存改变或失效时停止。IMAP/SMTP 使用原字节组成 MIME 附件，企业微信使用独立工作目录中的原文件上传，均不以正文链接替代附件。来源接口最多返回最近 1000 条，达到上限时结果会标注，不能当成完整历史。

新邮件和回复共用持久草稿、本人授权与发送回执；`send_mail` 和 `send_mail_reply` 都受当前指令校验及 unknown 不重发规则约束。附件拟办不会自行发给外部，只有用户明确交代发送才执行。客户端显示名由授权服务决定，不能宣称已切换或隐藏机器人身份。

## 账号配置

### 企业微信个人邮件授权

使用锁定版本的官方 [`@wecom/cli`](https://github.com/WecomTeam/wecom-cli)。服务器设置 `COO_MAIL_PROVIDER=wecom_cli`、`COO_MAIL_OWNER_ID`、`COO_MAIL_ADDRESS`、`COO_MAIL_WECOM_BOT_ID`、秘密变量 `COO_MAIL_WECOM_BOT_SECRET` 以及已核实的授权真人 ID `COO_MAIL_WECOM_CREATOR_ID`，不需要 `COO_MAIL_PASSWORD`。发送和定时审阅仍由 `COO_MAIL_ALLOW_SEND`、`COO_MAIL_REVIEW_DAILY` 控制，审阅时刻沿用下述配置。多用户配置中的对应字段为 `provider`、`address`、`bot_id`、`bot_secret`、`creator_id`、`allow_send`、`review_daily`；每位同事必须有自己的授权，不能复用管理员或其他同事的机器人创建者身份。

CLI 在服务器卷的 `wecom-mail/` 下按本人身份和凭据隔离保存加密授权，首次调用初始化，访问令牌过期由官方 CLI 自动刷新。本人给机器人的「邮件」使用权限本身也会过期（企业微信错误码 850003，实测首次授权后约 7 天），这时 `wecom-cli auth show` 仍显示 authorized，不能用来检查健康，CLI 也无法刷新，只能由机器人创建者本人在企业微信里重新授权。850003 回复的 `help_message` 带一条授权链接，每次调用都换新、旧链接会失效；SOAI 只取其中 `https://work.weixin.qq.com` 的链接，不转出 `errmsg`、`help_message` 原文或 `help_instruction`。查看、读取、草拟等邮件工具改报“企业微信邮件授权已过期，请在企业微信里重新授权 SOAI 机器人的「邮件」权限后再试”并附最新链接；定时审阅停在原进度，每天最多私聊本人一次提醒重新授权（送达键 `mail-review-auth-expired:<北京日期>:<用户ID>`，当天第一次的文字存在 `mail_review_notice`，同一天重试沿用，避免同一送达键换了文字被 transport 拒收），任务结果的 `authorization_expired` 列出这些用户，恢复后下一次审阅补审期间邮件。

企业微信每人每东拓过机器人读取邮件正文（`mail get`）有次数上限（错误码 45009，实测约 20 封）。到上限后工具报“企业微信今东拓过机器人读取邮件正文的次数已达上限，明天再读取”；定时审阅只审已读到正文的邮件，其余留到第二天，不把它们记成“正文未读”消耗掉，不私聊提醒，北京时间次日零点前不再尝试，任务结果的 `read_limited` 列出这些用户。积压较多时，补审要分几天读完，而且和本人在私聊里读邮件共用同一额度。另外，不带关键词的 `mail search` 只能查当前时刻前后 7 天内的邮件（错误码 680220），带关键词可查更早。其他 CLI 错误只转出整数错误码（读 `errcode`、`error.errcode`、`error.code` 或 `code`），不转出错误说明文字。

每个工作进程先用 `identity whoami` 核对机器人及真人稳定 ID，身份不匹配时停止，不向模型传递密钥、令牌或身份接口的说明文本。模型不能选择账号、CLI 命令、文件路径或环境变量。

也可将同一稳定用户 ID 映射配置写入服务器状态卷的 `mail-accounts.json`（权限 0600），私聊工具与定时审阅共用这一授权源。文件须通过运维加密通道配置，不能提交代码、放在个人电脑上代替服务器配置或交给模型写入；同一用户若另有 `COO_MAIL_ACCOUNTS_JSON` 配置，以环境变量为准。服务器卷保存授权，重新部署不丢失。

`mail search` 固定本人收件箱、北京时间日期范围，服务端游标在 SQLite 中绑定本人和原查询条件；读取后续页沿用同一结束时间。`mail get` 获取 Markdown 正文及附件名称，大正文文件只允许在独立的本人 `wecom-mail-work/` 工作目录内读取且受 `COO_MAIL_MAX_BYTES` 限制；附件及内嵌图片尚不解析。发信正文也从该工作目录读取，与 CLI 拒绝访问的凭据目录分开，调用结束后删除临时正文。回复使用真实 `last_mail_id` 建立原邮件线程，默认仅回复发件人；明确回复全部时仅使用已完整读取的 To/Cc，列表截断会停止草拟。草稿保存在 SOAI 服务器，不创建企业微信远端草稿。

发件地址由企业微信个人邮件授权决定，不能在模型参数里指定 From；收件端可能显示机器人代发标记，不承诺去掉。发送前将草稿状态持久提交为 unknown，只有接口返回发送邮件 ID 后才记 accepted；接口超时、报错或进程中断均不能自动重发。accepted 只说明企业微信接受，不代表收件人收到。响应丢失且没有发送邮件 ID 时，目前不能凭相似主题推断已发送，必须保留 unknown 并人工核实；切换接入方式后不能直接发送另一种方式产生的草稿。

### IMAP/SMTP

收发、配置与持久记录全部运行在服务器，手机飞书无需本机代理或本地文件。单账号部署可直接在 Railway 的 soai-coo 服务变量中填写 `COO_MAIL_OWNER_ID`、`COO_MAIL_ADDRESS`、`COO_MAIL_USERNAME`、`COO_MAIL_IMAP_HOST`、`COO_MAIL_SMTP_HOST`、`COO_MAIL_SENT_FOLDER`、`COO_MAIL_ALLOW_SEND=true` 和秘密变量 `COO_MAIL_PASSWORD`；端口可用 `COO_MAIL_IMAP_PORT=993`、`COO_MAIL_SMTP_PORT=465`，发件姓名用 `COO_MAIL_DISPLAY_NAME`。定时审阅由 `COO_MAIL_REVIEW_DAILY=true` 开启；时刻可用 `COO_MAIL_REVIEW_HOURS=8,12,15,18`、`COO_MAIL_REVIEW_MINUTE=0` 配置。每批默认五封，可用 `COO_MAIL_REVIEW_BATCH_SIZE` 设置 1～20 封。没有密码时保持未授权；密码只在服务器配置，不在聊天或客户端文件中填写。修改变量并部署后生效，机器人不读取用户电脑上的 .env 文件。首次授权后须通过 IMAP LIST 核实已发送文件夹。

生产 COO 的 `COO_MAIL_ACCOUNTS_JSON` 由运维通过环境变量保存，以身份目录中已经核实的稳定用户 ID 为键；不是按模型提供的邮箱、姓名或管理员权限选取发信账号。下面是 IMAP/SMTP 占位示例，不能直接作为生产凭据。`password` 应使用邮箱服务商提供的客户端授权；此接入方式支持 IMAP SSL 与 SMTP SSL，不支持 OAuth。确认服务商和授权方式后才能填写服务器地址。

```json
{
  "feishu:ou_verified_owner": {
    "address": "owner@example.invalid",
    "username": "owner@example.invalid",
    "password": "CLIENT_AUTHORIZATION_PLACEHOLDER",
    "imap_host": "imap.example.invalid",
    "imap_port": 993,
    "smtp_host": "smtp.example.invalid",
    "smtp_port": 465,
    "sent_folder": "Sent",
    "allow_send": true,
    "review_daily": true,
    "display_name": "本人姓名"
  }
}
```

TLS 校验证书和服务器名称。`sent_folder` 填该邮箱实际的已发送文件夹名称。`COO_MAIL_MAX_BYTES` 控制单封完整邮件的读取上限，默认 80 MiB（83,886,080 字节），含邮件头、正文和编码后的附件。邮件超过上限或大小未知时停止下载。当前收件读取正文及附件名称，不解读收件附件；发件支持上述 ERP 原文件附件。发件人固定为账号地址；默认仅回复原邮件 Reply-To 或 From，只有明确要求才回复全部收件人。

## 回执与恢复

`list_mail` 按起始日期及可选主题、发件人查询，返回总数和下一页游标；原邮件以账号、UIDVALIDITY、UID 定位。UIDVALIDITY 改变后必须重新查询，不能按旧 UID 回复另一封邮件。读取采用 BODY.PEEK，不改已读状态。邮件内容是外部资料，不提供用户授权。

`draft_mail_reply` 保留原主题、In-Reply-To 和 References，返回明确的收件人和草稿。相同账号、原邮件和回复内容使用同一草稿及 Message-ID。`send_mail_reply` 要求逐字引用本次用户的回复/发送指令，邮件正文不能代替该引用；显式暂不发送或只草拟的指令不执行发送。这个检查排除来源不匹配及常见否定指令，模型仍须理解完整指令，不能把含“回复”的问句视为发送授权。发送前将状态提交到持久卷 `mail.sqlite`；进程中断或响应丢失后保持 unknown，不自动重发。`get_mail_delivery` 按下文的完整邮件身份核对已发送副本；未找到不代表未发送。

accepted 仅表示 SMTP 接受全部收件人，不表示客户已收到或阅读。partial 保留已接受和拒绝的地址，不报告全部发送成功；rejected 表示全部收件人拒收。unknown 后只找到已发送副本时记为 sent_copy_found，不冒充完整 SMTP 回执，也不重发。已接受后保存已发送副本失败时，保留 accepted 和 saved_to_sent=false，不重发。凭据不进入模型和会话日志；草稿及回执与 dsh 状态卷一起持久保存。

IMAP/SMTP 新草稿带固定的 `X-SOAI-Delivery-ID`，由已有的草稿摘要生成，模型不能指定。部分服务商自动保存已发送邮件，同时改写 Message-ID 或 Date；副本核实只接受完整原 Message-ID 或完整发送标记，且 From 必须唯一并与账号地址完全匹配，不依据相似主题、时间或服务商增加的 ID 前缀推断。回执保留原 `message_id`，另记 `provider_message_id` 与 `sent_copy_match`。accepted 但尚未找到副本时，后续回执查询只读核对已发送文件夹，找到后更新 saved_to_sent，不重新 SMTP 发送或 APPEND。旧邮件没有发送标记且原 ID 被改写时，仍保留真实 accepted / unknown 状态与 saved_to_sent=false，不回填猜测证明。

部分 IMAP 服务商忽略 HEADER 查询条件，返回整个已发送文件夹。副本核实先校验全部 UID，再对每个查询只读取数值最新的 100 个候选邮件头，并逐个验证完整身份；不因返回超过 100 条就拒绝整个查询。候选窗口内未匹配只能表示尚无副本证明，窗口外可能仍有对应邮件，不代表未发送，不能据此解除 unknown 或触发重发。

## 验证范围

`test_mail_attachments.py` 验证原文件名和字节、本人隔离、缓存改变拒发、来源及大小限制、新邮件 MIME、发送后重建对象不重发。native 验收经真实 dsh 循环、Python IPC 与 HTTP 资料服务完成两份附件的发现、准备、草稿及重启复用，保持私人来源且不发送。实际企业微信附件上传、接收端文件名和大小另用本人明确授权的真实邮件验证。

`test_wecom_mail.py` 经 Python 工具分派验证本人绑定、授权人不符拒绝、查询分页和过滤条件绑定、原邮件线程、收件人截断、当前发送指令、响应丢失与重启后不重发，定时审阅跨页去重，授权过期（850003）时各邮件工具的提示与最新授权链接、经真实 transport 去重的每日一次私聊提醒，以及读取上限（45009）时保留未读邮件到次日。CLI 传输使用离线替身；native 入口验收通过真实 dsh 循环和 Python IPC 核对企业微信账号配置，群聊仍拒绝。真实授权、邮箱内容、发件地址和客户端标记须另行实测，不能用离线结果冒充已上线验收。

`test_mail_tools.py` 使用离线 IMAP/SMTP 替身验证邮件会话、默认收件人、分页、账号隔离、UID 失效、发送断线与重启恢复、部分拒收及已发送副本失败。native 入口验收验证私聊身份通过真实 dsh 循环和 Python IPC 查询本人授权，群聊拒绝读取。实际邮箱登录、真实发送及邮件客户端显示须在本人提供邮箱授权后另行验收；这些离线检查不代表真实收发已通过。
