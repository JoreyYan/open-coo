<p align="center">
  <img src=".github/assets/social-preview.png" alt="open-coo" width="820">
</p>

<p align="center">
  <b>Let AI run the company. Everyone reports to it.</b><br>
  Feishu (Lark) + an AI COO + an ERP. Together they give the AI more than 90% of the company's context,<br>
  and it runs the day: it reviews everything in progress, calls meetings, settles things in group chats,<br>
  writes engineering documents, watches the production line and fixes its own ERP.<br>
  <b>And it upgrades itself: 20 changes of its own shipped in one week, rolled back automatically when they break.</b><br><br>
  Open-sourced by a YC China ’23 company in a niche manufacturing vertical, which now runs on it every day.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue"></a>
  <a href="https://github.com/JoreyYan/open-coo/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/JoreyYan/open-coo/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776ab">
  <img alt="Next.js" src="https://img.shields.io/badge/Next.js-15-black">
  <a href="https://open-coo-demo.vercel.app"><img alt="Live demo" src="https://img.shields.io/badge/live%20demo-open-brightgreen"></a>
</p>

<p align="center">
  <b><a href="https://open-coo-demo.vercel.app">▶ Live demo</a></b> · <a href="#it-upgrades-itself">It upgrades itself</a> · <a href="https://open-coo-demo.vercel.app/feishu?lang=en">Watch it run the company</a> · <a href="https://open-coo-demo.vercel.app/feishu?scene=ops&lang=en">Watching the line</a> · <a href="https://open-coo-demo.vercel.app/feishu?scene=day&lang=en">Everyone's day</a>
</p>

<p align="center">
  📖 <b><a href="https://github.com/JoreyYan/dsh-durable-work/blob/main/docs/ai-coo-100-days.md">The story: our COO is an AI, and now it upgrades itself</a></b>
</p>

<p align="center">
  English · <a href="README.zh-CN.md">中文</a>
</p>

---

## It upgrades itself

It changes its own code, ships the change, and takes it back if it breaks. Nobody has to lift a finger.

One day, 11 December 2026 (Beijing time): it found that it was rejecting emails as "not matching the original" over nothing but line breaks, which had kept about ten matters from being closed.

| Time | What it did |
|---|---|
| **17:10** | Found the cause, fixed the code in an isolated sandbox, passed the safety gates, opened a pull request, and announced it in the upgrade group. |
| **17:10–17:15** | Waited five minutes. Any colleague can stop it with one word. |
| **17:15** | Nobody objected. It merged the change and released itself as a new version. |
| **Afterwards** | A health check. If that fails, it rolls itself back. |

Upgrades start when a colleague points out a mistake, when it looks back on a conversation that went badly, or when it finds a blind spot in the ERP.

From 5 to 11 December it shipped **20 changes** this way: 12 to itself, 7 to the ERP and 1 to both. Four early ones failed the health check and were rolled back within 7–8 minutes. Since the release process was fixed on 10 December, all seven have passed.

What makes this safe is the fence: it cannot touch sign-in and permissions, secrets, or its own upgrade and release code. [The full list is below](#it-watches-the-line-and-fixes-its-own-erp). The code is in [`dsh/erp_evolver.py`](dsh/erp_evolver.py) and [`dsh/runtime/self-reflection.mjs`](dsh/runtime/self-reflection.mjs).

## It runs the company

<p align="center">
  <img src=".github/assets/feishu-run-en.gif" alt="The AI COO's hourly review finds a stuck item, it books a meeting, discusses in the group, files the minutes as ERP tasks, drafts a DFMEA and briefs the boss, who decides in one line" width="900">
</p>

The AI COO, "大飞 / David Zhang", sits in the company's Feishu (Lark) groups, meetings and DMs, and in a sidebar of the ERP. People report to it. A normal day:

| Time | What it does |
|---|---|
| **10:00** | Its **hourly review** goes through every open item in the company. One purchase order has waited 4 working days and 3 rounds of chasing went nowhere, so it changes tactics. |
| **10:02** | It **books a meeting**: checks everyone's free/busy, puts a Feishu video meeting on the calendar with the buyer, the planner, the R&D lead and the boss, and posts the three decisions it needs plus the briefing material. |
| **10:15** | **Group discussion**: the buyer says the supplier "will fix the press on Friday". It logs that against the order, quoting the reply, and notes that a spoken promise is not a delivery date. |
| **14:00** | It **joins the meeting**, transcribes it and checks claims against the ERP as they are made. |
| **14:32** | **Minutes become work**: every decision is filed as an ERP task with an owner and a due date, and it reads back the receipts. It will chase them when they are due. |
| **15:10** | An engineer asks it for a **DFMEA**. It pulls the product's full dossier from the ERP, which says plainly that there is no test data yet, drafts 28 failure modes, marks every borrowed score as borrowed, and attaches the draft to the R&D gate. |
| **17:30** | It **briefs the boss**: 11 things it pushed today on its own, 3 that need a decision. |
| **17:41** | The boss answers in one line. It carries out each decision and files the receipts. |

The rules for the hourly review are in [`dsh/skills/coo-review`](dsh/skills/coo-review/SKILL.md); meetings in [`dsh/meetings.py`](dsh/meetings.py) and [`dsh/meeting_bot.py`](dsh/meeting_bot.py); the DFMEA dossier is `/api/erp/ai/dossier`. The picture is a mock-up with made-up data, its messages translated from Chinese; [watch it play](https://open-coo-demo.vercel.app/feishu?lang=en).

### Why it can: 90% of the company's context

| Source | What the AI gets |
|---|---|
| Feishu groups | every group's messages, indexed into a ledger; it answers where it is asked and follows up on its own questions |
| Meetings | it books them, joins them, transcribes them and writes the minutes |
| Docs, sheets, bitables | it reads them whole and writes new ones |
| Reports from people | colleagues report to it in chat; engineers report from their own AI coding tools through the ERP's MCP server |
| Business mailbox | it reads incoming mail and drafts replies |
| ERP | orders, delivery plans, purchasing, stock, quality, production tests, R&D, finance |

## It watches the line, and fixes its own ERP

<p align="center">
  <img src=".github/assets/feishu-ops-en.gif" alt="A production alert in the company group, then the AI proposes an ERP change, posts it for 5 minutes, merges it, health-checks it and re-alerts with the new rule" width="900">
</p>

A stream scanner (`dsh/ops_stream.py`) watches test stations, burn-in, partial discharge, inbound inspection and stock movements for things that should not happen. When something new shows up, the AI COO checks the raw records, then alerts the owner with serial numbers and peak values.

If the alert shows the ERP itself has a blind spot, **it writes the fix**, and ships it [the way it upgrades itself](#it-upgrades-itself): five quiet minutes after announcing it, with a health check and an automatic rollback. Any colleague can reply to the notice with "pause", "cancel" or a change request to stop it.

This is not hypothetical. In one such change (the right-hand panel above shows its real diff) it noticed that most of a day's test failures had negative or open-circuit readings, flagged them as a probable test-fixture problem instead of bad product, and shipped the rule. The quality engineer went to the line and confirmed: the test fixture was faulty.

The fence it works inside, in `dsh/erp_evolver.py`:

- it can edit the ERP (`backend/`, `frontend/`, `docs/`, `tools/`) and its own tools and skills (`coo/`, `dsh/`); a change to its own code goes out as a new release of the assistant;
- off limits: authentication and roles, identity and policy, deployment and site configs, its own upgrade, transport and release code, the gateway and code-execution runtime, and the open-source and deploy tooling;
- no `DROP`, `TRUNCATE`, unscoped `DELETE`, or write calls to the accounting system (Kingdee);
- no secret files; Python and JavaScript must compile;
- it only runs when the company has switched its autonomy on.

It can also register small "live watchers" of its own: read-only probes that cannot open network connections, spawn processes or read environment variables.

[Watch this scene play](https://open-coo-demo.vercel.app/feishu?scene=ops&lang=en) (made-up data).

## Everyone's day: dispatch, reports, issues

<p align="center">
  <img src=".github/assets/feishu-day-en.gif" alt="A day of the AI COO in Feishu: morning dispatch, progress replies, a quality issue opened from a group photo, the evening follow-up" width="900">
</p>

What the same day looks like from each person's side:

| Time | What it does |
|---|---|
| **08:30** | DMs **each person** the work that is theirs today: open POs to chase, quality issues to close, and its own suggestions waiting for a yes. Nobody is called out in a group. |
| **09:12** | A buyer replies *"the supplier will ship 1,500 m on 12/18, the rest on 12/22"*. It records the progress on the matter, quoting the reply, recomputes which shipment is now covered, and leaves the ERP due date alone until there is a written confirmation. |
| **09:13** | *"采纳 T-20261209-2"* ("adopt T-…"): its suggestion becomes a real ERP task with an owner and a due date, and it reads back the receipt. |
| **10:40** | Someone posts a photo of a failed unit in the quality group and @-mentions it. It opens a quality issue right there with the photo and the words as evidence, links it to an earlier issue on the same core batch, and DMs the owner. |
| **10:52** | The owner says "stop using that batch". It tells the subcontractor and files the delivery receipt under the issue. |
| **17:30** | Before the end of the day it DMs only what is overdue or due today, and asks for an update, not a new date. |

The message formats come from the real templates in [`coo/remind.py`](coo/remind.py) and [`coo/agent.py`](coo/agent.py). The picture is a mock-up with made-up data; [watch it play here](https://open-coo-demo.vercel.app/feishu?scene=day&lang=en).

It does not make up numbers. **Facts come from the ERP, judgement comes from the model.** When it wants to change something in the ERP it prepares the write, a human confirms, and it reads back a receipt.

## Try it

**Online:** <https://open-coo-demo.vercel.app>. No sign-in. Everything is made-up data for a fictional company.

**On your machine, in two minutes** (no database, no Feishu, no LLM key, no accounts):

```bash
git clone https://github.com/JoreyYan/open-coo.git
cd open-coo
node demo/start.mjs        # Node 18+; first run installs the frontend (~2 min)
```

Open <http://localhost:3000> (no sign-in), then click **大飞** in the bottom-right corner and ask *"22kW 这个月还能发多少台？卡在哪？"* ("How many 22kW units can we still ship this month, and what's blocking it?"). More in [`demo/`](demo/).

## What's inside

| | |
|---|---|
| ![Daily dashboard with an AI-written morning report](.github/assets/dashboard.png) | ![Asking the AI COO in the ERP sidebar](.github/assets/chat.gif) |
| **Daily dashboard.** Yield by product, overdue orders and shipments, plus a morning report the AI writes from the same numbers. | **The AI COO in the ERP.** Same brain and memory as in Feishu. Tool calls are shown under every answer. |
| ![Matter ledger: each commitment with owner, completion conditions and evidence](.github/assets/coo-matters.png) | ![Weekly meeting host: agenda, live notes and action items](.github/assets/coo-meeting.png) |
| **Matter ledger.** Long-running commitments with an owner, completion conditions and the evidence that closes them. | **Weekly meeting host.** Builds the agenda from open matters, listens, checks claims against the ERP, files the action items. |
| ![Delivery plan with batches, overdue lines and shortages](.github/assets/delivery.png) | ![Burn-in test run: temperature curve against a 30-day reference band](.github/assets/loadtest.png) |
| **Delivery planning.** Customer orders split into batches, with what is late and what is short. | **Production test data.** Hi-pot, burn-in and partial-discharge results per serial number, with alerts. |
| ![Quality issues opened from IQC, the line and customer complaints](.github/assets/quality-issues.png) | ![R&D progress: projects, blockers, drawings and test reports](.github/assets/rd-progress.png) |
| **Quality.** IQC, line defects, customer complaints and burn-in failures in one list, many of them opened by the AI from chat. | **R&D progress.** Projects, blockers and the gate documents (drawings, approvals, DFMEA, test reports). |

The ERP covers orders and delivery, MRP, purchasing with a supplier portal, subcontracting with serial-number batches, warehouse in/out, quality (IQC, issues, patrols, full inspection), production test stations, R&D, finance reconciliation and invoices: about 530 API routes and 78 pages.

## How the AI COO works

```mermaid
flowchart LR
  subgraph People
    FS["Feishu / Lark<br/>DMs · group @ · meetings"]
    WEB["ERP web app<br/>sidebar chat"]
  end
  subgraph COO["AI COO (coo/ + dsh/)"]
    RT["dsh runtime<br/>one session per person<br/>durable jobs · leases · receipts"]
    TL["~70 tools<br/>planning · stock · quality · tests<br/>docs · mail · tasks · meetings"]
  end
  subgraph ERP["ERP (backend/ + frontend/)"]
    API["Flask API<br/>default-deny auth gate"]
    PG[("Supabase Postgres<br/>RLS on every table")]
    BT[("Feishu Bitable")]
  end
  LLM["DeepSeek<br/>(OpenAI-compatible)"]
  FS --> RT
  WEB --> API --> RT
  RT <--> LLM
  RT --> TL
  TL -- "read: erp_get" --> API
  TL -- "write: prepare → execute → receipt" --> API
  API --> PG
  API --> BT
  RT -- "private DMs, reminders" --> FS
```

Rules it follows, each one written into the code (the stories behind them are in [docs/lessons.md](docs/lessons.md)):

1. **Facts belong to the ERP.** The model never queries business tables or computes metrics itself. It calls ERP endpoints that answer with deterministic rules.
2. **Writes are prepare → execute → receipt.** One operation ID takes effect once. If the network fails, it reads the receipt instead of retrying.
3. **"Done" needs evidence.** A completion claim must quote the source report word for word, and code checks the quote exists. An empty list or a network error never counts as done.
4. **Nudges are private, alarms are public.** It answers where it is asked. Dispatching, chasing and reminders go to DMs; nobody is called out in a group. Only production alerts and ERP upgrade notices go to the company group, because they need many eyes.
5. **Identity comes from the entry point.** The model cannot choose who it is acting for or where the reply goes. Scheduled jobs run as a system identity that cannot see money.
6. **Work survives restarts.** Messages are committed before they are acknowledged; jobs hold leases; side effects have receipts so nothing is sent twice.

## Deploy your own

You need a Supabase project, a Feishu custom app, a DeepSeek API key, and Railway and Vercel accounts. Then:

```bash
python tools/deploy/deploy.py
```

It creates the tables, the Feishu bitables, writes the configs, and deploys the backend and the assistant to Railway and the frontend to Vercel. See [DEPLOY.md](DEPLOY.md) for the manual steps.

> The deploy script is new and has only been tested against mocks. If it breaks on your accounts, please [open an issue](https://github.com/JoreyYan/open-coo/issues). That is the most useful thing you can do for this project right now.

## Honest limitations

- **The UI and docs are in Chinese.** This README is the only English page so far. Translations are very welcome.
- **The chat side is Feishu-only.** Slack, DingTalk and WeCom adapters do not exist yet.
- **Half the data still lives in Feishu Bitable.** That is the real migration state of the company; new features go to Postgres.
- **The business rules are a magnetics manufacturer's** (hi-pot, burn-in, partial discharge, IQC). Read it as a working reference you can bend to your company, not a generic ERP product.

## Repository map

| Path | What it is |
|---|---|
| `backend/` | ERP API (Python / Flask), one `*_api.py` blueprint per module; `auth_gate.py` guards every route |
| `backend/sql/` | Postgres schema; run in the order of `backend/sql/ORDER.txt` |
| `frontend/soai-frontend/` | ERP web app (Next.js): `/erp/*` internal, `/supplier/*` supplier portal, `/t/*` product QR pages |
| `coo/` | The AI COO's tools and business functions (Python) |
| `dsh/` | Its runtime: sessions, durable jobs, Feishu entry, skills (Node + Python) |
| `tools/soai_erp_mcp.py` | Exposes the ERP as MCP tools for Claude Code and other MCP clients |
| `tools/feishu_schema/` | Creates the Feishu bitables the ERP expects |
| `tools/deploy/` | The one-command deploy |
| `demo/` | Mock backend and fixtures for the no-account demo |

## Contributing

Good first contributions: translate a page to English, add demo fixtures for a page that is still empty, write a Slack adapter, run the deploy on fresh accounts and report what broke. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[GNU AGPL-3.0](LICENSE). You can use, modify and sell it. If you run a modified version as a network service for others, you must publish your changes under the same license.
