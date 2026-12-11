<p align="center">
  <img src=".github/assets/social-preview.png" alt="open-coo" width="820">
</p>

<p align="center">
  <b>让 AI 接管公司，全员向 AI 汇报。</b><br>
  飞书 + AI COO + ERP，让 AI 掌握公司 90% 以上的上下文，由它来统筹每一天：<br>
  盘点所有在办的事、主动约会开会、在群里讨论拍板、做 DFMEA 这类专业活、盯产线、自己改 ERP。<br>
  <b>它还会自己给自己升级：一周上线了 20 个自己写的修改，改坏了自动退回。</b><br><br>
  我们是 YC 中国 23 届被投企业，做一个细分制造业赛道。这是公司现在每天在跑的系统，代码完整开源。
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue"></a>
  <a href="https://github.com/JoreyYan/open-coo/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/JoreyYan/open-coo/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://open-coo-demo.vercel.app"><img alt="在线演示" src="https://img.shields.io/badge/在线演示-打开-brightgreen"></a>
</p>

<p align="center">
  <b><a href="https://open-coo-demo.vercel.app">▶ 在线演示</a></b> · <a href="#它自己给自己升级">自己给自己升级</a> · <a href="https://open-coo-demo.vercel.app/feishu">看它统筹公司</a> · <a href="https://open-coo-demo.vercel.app/feishu?scene=ops">盯产线、自己改 ERP</a> · <a href="https://open-coo-demo.vercel.app/feishu?scene=day">每个人的一天</a>
</p>

<p align="center">
  📖 <b><a href="docs/ai-coo-3-months.md">张大飞接管了公司 3 个月：他是怎么一步步变好的</a></b>
</p>

<p align="center">
  <a href="README.md">English</a> · 中文
</p>

---

## 它自己给自己升级

它改自己的代码，自己发布，改坏了自己退回。全程不用人动手。

2026 年 12 月 11 日的一次：它发现自己核对邮件时，原文只要换行不一样就会判成"对不上"，害得十来件事一直结不了案。

| 时间 | 它做了什么 |
|---|---|
| **17:10** | 找到原因，在隔离沙盒里改好代码，过安全门禁，开 PR，发到升级群公示。 |
| **17:10–17:15** | 等 5 分钟。任何同事回一句"暂停"，它就停。 |
| **17:15** | 没人反对，自动合并，把自己更新成新版本。 |
| **上线后** | 健康检查。不通过，就自动退回旧版。 |

升级从哪来：同事指出它哪里不对；它聊完一轮自己复盘；巡检时发现 ERP 有盲区。

12 月 5 日到 11 日，它这样上线了 **20 个修改**：12 个改它自己，7 个改 ERP，1 个两边一起改。前期有 4 个健康检查没过，都在 7 到 8 分钟内自动退回；12 月 10 日修好发布流程以后，7 个全部通过。

敢放手，靠的是围栏：登录和权限、密钥、它自己的升级和发布代码，它都碰不到，[完整清单在下面](#它自己盯产线自己改-erp)。代码在 [`dsh/erp_evolver.py`](dsh/erp_evolver.py) 和 [`dsh/runtime/self-reflection.mjs`](dsh/runtime/self-reflection.mjs)。

## 它统筹整个公司

<p align="center">
  <img src=".github/assets/feishu-run.gif" alt="每小时盘点发现卡住的事，它主动约会、群里讨论、会议纪要落成 ERP 任务、出 DFMEA 初稿、给老板发简报，老板一句话拍板" width="900">
</p>

AI COO "大飞"（David Zhang）在公司的飞书群、会议、私聊和 ERP 侧边栏里，大家向它汇报。普通的一天：

| 时间 | 它做了什么 |
|---|---|
| **10:00** | **每小时统筹盘点**：把全公司在办的事过一遍。一张采购单等了 4 个工作日、催了 3 轮没进展，它换办法。 |
| **10:02** | **主动约会**：查大家的忙闲，在飞书日历上约视频会，拉上采购、计划、研发和老板，把要定的三件事和会前材料发到群里。 |
| **10:15** | **群里讨论**：采购说供应商"压机周五修好"。它引用原话记进这张单子，并指出口头说法不能当交期。 |
| **14:00** | **进会**：实时转写，边听边拿 ERP 核对会上说的数字。 |
| **14:32** | **纪要变成活**：每条决定落成 ERP 任务，有负责人、有截止日期，读回回执；到点它来追。 |
| **15:10** | 研发让它出 **DFMEA**：它从 ERP 拿这个产品的全量资料包（资料包直接写明"本品还没有测试数据"），出 28 个失效模式的初稿，借用的评分逐项标明是借用的，挂到研发门禁上。 |
| **17:30** | **给老板发简报**：今天自己拍板推进了 11 件事，3 件需要老板定。 |
| **17:41** | 老板一句话回复，它逐条去办，回执落账。 |

每小时盘点的规则在 [`dsh/skills/coo-review`](dsh/skills/coo-review/SKILL.md)，约会在 [`dsh/meetings.py`](dsh/meetings.py)，进会记纪要在 [`dsh/meeting_bot.py`](dsh/meeting_bot.py)，DFMEA 资料包是 `/api/erp/ai/dossier`。图是仿制的聊天界面加虚构数据；[在这里看它自动播放](https://open-coo-demo.vercel.app/feishu)。

### 它凭什么能接管：公司 90% 以上的上下文

| 来源 | AI 拿到什么 |
|---|---|
| 飞书群 | 各群的消息收进台账；在哪儿被问就在哪儿答，接着自己问过的话继续聊 |
| 会议 | 它约会、进会、转写、写纪要 |
| 飞书文档、表格、多维表格 | 整篇读取，也能新建和写入 |
| 每个人的汇报 | 同事在飞书里向它汇报；工程师在自己的 AI 编程工具里通过 ERP 的 MCP 接口汇报 |
| 业务邮箱 | 读来信，起草回复 |
| ERP | 订单、交付计划、采购、库存、品质、产线测试、研发、财务对账 |

## 它自己盯产线，自己改 ERP

<p align="center">
  <img src=".github/assets/feishu-ops.gif" alt="全员群里产线预警，然后它给 ERP 提改进、公示 5 分钟、合并、探活，再用新规则预警" width="900">
</p>

实时数据流（`dsh/ops_stream.py`）一直盯着测试工位、拉载、局放、来料检验和出入库里"不该发生的事"。发现新的异常，大飞先回头核对原始记录，再把序列号和峰值数据摆出来，@ 到负责人。

如果这次异常暴露出 ERP 自己有盲区，**它会自己写改进**：流程和[改它自己](#它自己给自己升级)一样，公示 5 分钟没人反对才上线，探活不过自动回滚。任何同事在 5 分钟内引用这条公示回一句"暂停""取消升级"或者修改意见，它就停下。

这不是设想。其中一次（上图右边是它真实提交的代码）：它发现当天 FQC 的不合格大多是负值、NTC 开路这种测量值，判断更像测试夹具接触不良而不是产品坏了，于是把这条判断写成巡航规则上线。品质工程师到现场一查：确实是测试治具异常。

它干活的围栏（`dsh/erp_evolver.py`）：

- 能改 ERP（`backend/`、`frontend/`、`docs/`、`tools/`）和它自己的工具、技能（`coo/`、`dsh/`）；改到它自己的代码时，作为助手的新版本发布；
- 不能碰：鉴权和角色权限、身份和策略、部署配置和公司配置、它自己的升级 / 发送 / 发版代码、网关和执行代码的运行时、开源导出和部署工具；
- 不能删表删列、清空数据，不能调金蝶的写接口；
- 不能碰密钥文件；Python 和 JavaScript 必须编译通过；
- 公司打开"自主授权"开关才会动。

它还能给自己挂"常驻探针"：只读的小检查，不能联网、不能起子进程、不能读环境变量。

[在这里看这一段自动播放](https://open-coo-demo.vercel.app/feishu?scene=ops)（虚构数据）。

## 每个人的一天：派活、汇报、开议题

<p align="center">
  <img src=".github/assets/feishu-day.gif" alt="大飞在飞书里的一天：早上派工、回复记进展、群里看图开议题、收工前催办" width="900">
</p>

同一天，从每个人的角度看：

| 时间 | 它做了什么 |
|---|---|
| **08:30** | 给**每个人**私聊一条"你名下的事"：要催的采购单、要关的品质议题、它自己提的建议等你一句话。不在群里点名。 |
| **09:12** | 采购回一句"立丰回了，12/18 先发 1500 米，剩下 12/22 到"。它引用原话记进事项，重算哪一波料够了；ERP 里的交期等书面确认再改。 |
| **09:13** | 回"采纳 T-20261209-2"，它的建议就变成 ERP 里的正式任务，有负责人、有截止日期，并读回回执。 |
| **10:40** | 代工厂在品质群里发了一张击穿件的照片，有人 @ 它。它就在群里开品质议题，照片和原话挂为证据，关联到同一批磁芯的旧议题，再私聊负责人。 |
| **10:52** | 负责人说"先停用这批"，它去通知代工厂，把发送回执记在议题下。 |
| **17:30** | 收工前只提逾期和今天到期的，请人同步进展，不逼人改日期。 |

消息格式取自代码里真实的模板（[`coo/remind.py`](coo/remind.py)、[`coo/agent.py`](coo/agent.py)）。图是仿制的聊天界面加虚构数据；[在这里看它自动播放](https://open-coo-demo.vercel.app/feishu?scene=day)。

它不编数字。**事实归 ERP，判断归助手。** 要改 ERP 里的东西，它先准备好操作，人点确认，再读回执。

## 试用

**在线：** <https://open-coo-demo.vercel.app>，打开就进，不用登录。数据是一家虚构公司"示例磁电"的，全是编的。（国内个别网络打不开 vercel.app 时，用下面的本机方式。）

**本机两分钟**（不需要数据库、飞书、大模型或任何账号）：

```bash
git clone https://github.com/JoreyYan/open-coo.git
cd open-coo
node demo/start.mjs        # 需要 Node 18+;第一次会装前端依赖,约两分钟
```

打开 <http://localhost:3000>（不用登录），点右下角 **大飞**，问它"22kW 这个月还能发多少台？卡在哪？"。详见 [`demo/`](demo/)。

## 里面有什么

| | |
|---|---|
| ![每日看板和 AI 日报](.github/assets/dashboard.png) | ![在 ERP 侧边栏问 AI COO](.github/assets/chat.gif) |
| **每日看板**：分产品良率、逾期、出货，加一份 AI 按同一套数字写的日报。 | **ERP 里的 AI COO**：和飞书里是同一个大脑、同一份记忆，每个回答下面列出它调了哪些工具。 |
| ![事项台账](.github/assets/coo-matters.png) | ![周会主持台](.github/assets/coo-meeting.png) |
| **事项台账**：一件长期的事，有负责人、完成条件，和能证明它完成的证据。 | **周会主持台**：从未结事项生成议程，边听边拿 ERP 核对，会后把行动项落账。 |
| ![交付计划](.github/assets/delivery.png) | ![拉载测试曲线](.github/assets/loadtest.png) |
| **交付计划**：客户订单拆成批次，哪批逾期、哪批缺料一眼看到。 | **产线测试数据**：耐压、拉载、局放按序列号追溯，温升曲线对比 30 天参考带。 |
| ![品质议题](.github/assets/quality-issues.png) | ![研发进度](.github/assets/rd-progress.png) |
| **品质**：来料、产线、客诉、拉载的问题在一张单子里，很多是 AI 从群聊里开的。 | **研发进度**：项目、卡点，和图纸、承认书、DFMEA、试验报告这些门禁资料。 |

ERP 覆盖订单交付、物料规划（MRP）、采购与供应商门户、委外与成品批次条码、仓库出入库、
品质（IQC、异常单、巡检、全检）、产线测试工位、研发、往来对账和发票：约 530 个接口、78 个页面。

## AI COO 怎么工作

```mermaid
flowchart LR
  subgraph 人
    FS["飞书<br/>私聊 · 群里 @ · 会议"]
    WEB["ERP 网页<br/>侧边栏对话"]
  end
  subgraph COO["AI COO(coo/ + dsh/)"]
    RT["dsh 运行时<br/>每人一个会话<br/>持久工作 · 租约 · 回执"]
    TL["约 70 个工具<br/>计划 · 库存 · 品质 · 测试<br/>文档 · 邮件 · 任务 · 会议"]
  end
  subgraph ERP["ERP(backend/ + frontend/)"]
    API["Flask 接口<br/>默认要身份的总闸"]
    PG[("Supabase Postgres<br/>每张表都开行级权限")]
    BT[("飞书多维表格")]
  end
  LLM["DeepSeek<br/>(OpenAI 兼容)"]
  FS --> RT
  WEB --> API --> RT
  RT <--> LLM
  RT --> TL
  TL -- "读:erp_get" --> API
  TL -- "写:准备 → 执行 → 回执" --> API
  API --> PG
  API --> BT
  RT -- "私聊、提醒" --> FS
```

几条写进代码里的规矩（背后的故事见 [docs/lessons.zh-CN.md](docs/lessons.zh-CN.md)）：

1. **事实归 ERP。** 模型不直接查业务表、不自己算口径，调 ERP 接口，由 ERP 用确定的规则回答。
2. **写操作分三步：准备 → 执行 → 回执。** 同一个操作编号只生效一次；网络不明时读回执，不重放。
3. **"做完了"要有证据。** 说完成必须逐字引用原始汇报，由程序核对引用确实存在；查回空列表或者网络出错都不算完成。
4. **催办私聊，警报公开。** 在哪儿问就在哪儿答；派工、催办、提醒只发私聊，不在群里点名。只有产线预警和 ERP 升级公示发全员群，因为需要大家都看见。
5. **身份由入口决定。** 模型不能指定"我在替谁办事"或"回给谁"；定时任务用系统身份，碰不到金额。
6. **工作扛得住重启。** 消息先落库再确认；工作持有租约；对外操作有回执，不会发两遍。

## 部署自己的

需要：Supabase 项目、飞书企业自建应用、DeepSeek API key、Railway 和 Vercel 账号。然后：

```bash
python tools/deploy/deploy.py
```

它会建库、建飞书表、写配置，把后端和助手发到 Railway、前端发到 Vercel。手动分步的做法见 [DEPLOY.md](DEPLOY.md)。

> 一键部署脚本是新写的，只在模拟环境里测过。在你的账号上出错的话，请[提个 issue](https://github.com/JoreyYan/open-coo/issues)——这是现在对这个项目最有用的帮助。

## 坦白说

- **界面和文档是中文的。** 目前只有 README 有英文版，欢迎翻译。
- **聊天入口只有飞书。** 还没有钉钉、企业微信、Slack 的适配。
- **数据一半还在飞书多维表格。** 这是这家公司真实的迁移进度，新功能都放 Postgres。
- **业务规则是一家磁性元件厂的**（耐压、拉载、局放、来料检验）。把它当成一份能跑的参考，改成你公司的样子，而不是一个通用 ERP 产品。

## 目录

| 路径 | 是什么 |
|---|---|
| `backend/` | ERP 后端（Python / Flask），每个模块一个 `*_api.py`；`auth_gate.py` 是总闸 |
| `backend/sql/` | Postgres 建表 SQL，按 `backend/sql/ORDER.txt` 的顺序执行 |
| `frontend/soai-frontend/` | ERP 前端（Next.js）：`/erp/*` 内部系统，`/supplier/*` 供应商门户，`/t/*` 成品扫码页 |
| `coo/` | AI COO 的工具和业务函数（Python） |
| `dsh/` | 它的运行时：会话、持久工作、飞书入口、技能（Node + Python） |
| `tools/soai_erp_mcp.py` | 把 ERP 接口暴露成 MCP 工具，给 Claude Code 等客户端用 |
| `tools/feishu_schema/` | 在你的飞书里建出 ERP 要用的多维表格 |
| `tools/deploy/` | 一键部署 |
| `demo/` | 免账号演示用的假后端和假数据 |

## 参与

适合上手的事：把某个页面翻成英文、给还空着的页面补演示数据、写一个钉钉或 Slack 适配、用新账号跑一遍部署并报告哪里坏了。见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可证

[GNU AGPL-3.0](LICENSE)。可以用、可以改、可以商用；但如果你把改过的版本作为网络服务提供给别人用，需要按同样的许可证公开你的改动。
