<p align="center">
  <img src=".github/assets/social-preview.png" alt="open-coo" width="820">
</p>

<p align="center">
  <b>一家真实工厂每天在用的 ERP + AI COO，代码完整开源。</b><br>
  不是演示项目，也不是模板：订单、采购、品质、产线测试、研发、对账，这家小型硬件制造公司每天都在这套代码上跑。
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue"></a>
  <a href="https://github.com/JoreyYan/open-coo/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/JoreyYan/open-coo/actions/workflows/ci.yml/badge.svg"></a>
  <a href="demo/"><img alt="演示" src="https://img.shields.io/badge/演示-不需要任何账号-brightgreen"></a>
</p>

<p align="center">
  <a href="README.md">English</a> · 中文
</p>

---

## 每天早上，它在飞书里给每个人派活

<p align="center">
  <img src=".github/assets/feishu-day.gif" alt="大飞在飞书里的一天：早上派工、回复记进展、群里看图开议题、收工前催办" width="900">
</p>

AI COO "大飞"（David Zhang）住在团队的飞书里。普通的一天：

| 时间 | 它做了什么 |
|---|---|
| **08:30** | 给**每个人**私聊一条"你名下的事"：要催的采购单、要关的品质议题、它自己提的建议等你一句话。不在群里点名。 |
| **09:12** | 采购回一句"立丰回了，12/18 先发 1500 米，剩下 12/22 到"。它引用原话记进事项，重算哪一波料够了；ERP 里的交期等书面确认再改。 |
| **09:13** | 回"采纳 T-20261209-2"，它的建议就变成 ERP 里的正式任务，有负责人、有截止日期，并读回回执。 |
| **10:40** | 代工厂在品质群里发了一张击穿件的照片，有人 @ 它。它就在群里开品质议题，照片和原话挂为证据，关联到同一批磁芯的旧议题，再私聊负责人。 |
| **10:52** | 负责人说"先停用这批"，它去通知代工厂，把发送回执记在议题下。 |
| **17:30** | 收工前只提逾期和今天到期的，请人同步进展，不逼人改日期。 |

消息格式取自代码里真实的模板（[`coo/remind.py`](coo/remind.py)、[`coo/agent.py`](coo/agent.py)）。图是仿制的聊天界面加虚构数据；运行 `node demo/server.mjs` 后打开 <http://127.0.0.1:6001/feishu> 可以看它自动播放。

它不编数字。**事实归 ERP，判断归助手。** 要改 ERP 里的东西，它先准备好操作，人点确认，再读回执。

## 两分钟试用

不需要数据库、飞书、大模型或任何账号。数据是一家虚构公司"示例磁电"的，全是编的。

```bash
git clone https://github.com/JoreyYan/open-coo.git
cd open-coo
node demo/start.mjs        # 需要 Node 18+;第一次会装前端依赖,约两分钟
```

打开 <http://localhost:3000>，随便输个邮箱和密码登录，点右下角 **大飞**，问它"22kW 这个月还能发多少台？卡在哪？"。详见 [`demo/`](demo/)。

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
4. **主动消息一律私聊。** 在哪儿问就在哪儿答；催办、派工、巡检结果只发私聊，不在群里点名。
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
