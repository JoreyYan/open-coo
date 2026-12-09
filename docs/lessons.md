# An AI as COO: ten rules we learned in production

We let an AI run our company. Everyone reports to open-coo's AI COO, "大飞 / David Zhang": every hour it reviews everything in progress and pushes it, books meetings and files the decisions, settles things in group chats, drafts DFMEAs, watches the production line, briefs the boss and fixes its own ERP. Feishu (Lark) and the ERP give it more than 90% of the company's context.
Each rule below is enforced in code, and most of them were forced on us by something that went wrong.

[中文](lessons.zh-CN.md)

---

## 1. Facts belong to the ERP, judgement to the agent

The assistant **never reads business tables directly and never computes a metric itself**. Stock, shortages and yield all come from ERP endpoints that answer with deterministic rules.

Models are good at judging who to ask and what to do first. They are not good at computing the same number the same way every time.
Giving two different numbers to the same question costs more trust than saying "I don't know". So every number has one source, and the model only interprets it.

Code: `coo/erp.py` (read calls), `dsh/skills/erp-map/` (the data map the model reads)

## 2. Writes take three steps: prepare → execute → receipt

Every ERP write the assistant makes (placing a PO, changing a due date, opening an issue) goes through `erp_prepare_write` → `erp_execute_write` → `erp_get_write_receipt`.

- **Prepare** produces a plan and an input fingerprint. It changes no business data.
- **Execute** carries the same operation ID, and the ERP side is idempotent.
- On a timeout or an unknown result, it **reads the receipt and never replays**.

When a call "seems to have failed", a model will happily call the tool again, and you get two identical purchase orders. Now one operation ID takes effect exactly once.

Code: `coo/erp_write_tools.py`, `dsh/skills/erp-write/`

## 3. "Done" needs evidence

When the assistant says something is finished, it must **quote the original report word for word**, and code checks that the quote really exists.
Wording like "planned" or "to be confirmed" does not count as done. A second model approving the draft cannot skip this check.

Before a long-running matter is closed, the ERP is queried again: a quality issue must show its closed state and attachments, a task must show its done record.
**A network error or an empty list never means "done".**

Code: `coo/matter_verifier.py`

## 4. Tool errors must look like errors

On 2026-10-15 every ERP query the assistant made failed, for a whole day. HTTP header values must be latin-1, and we had put colleagues' Chinese names in `X-Actor-Name`.
`requests` raised `UnicodeEncodeError` before sending anything; the tool layer swallowed it into `{'error': ...}` and handed that to the model, which told users "this endpoint doesn't seem to work very well".
Scheduled jobs kept working the whole time, because their actor was called `soai`, pure ASCII.

Two lessons. Non-ASCII in identity headers is percent-encoded (`coo/identity._hdr`).
More importantly, **an infrastructure failure must never pass for a business answer**. It should be obvious that *we* are broken, not that "the data is hard to find".

## 5. Nudges are private, alarms are public

If someone asks in a group, it answers in the group. Its own routine work (dispatching, chasing, reminders, delayed results) goes to a private DM.
That restriction is enforced in the tool layer, the business functions and the final transport, including old configs and messages that were already queued for a group.

The exceptions are deliberate: a production alert and an ERP upgrade notice go to the company group, because they need many eyes and a chance to object. They state the facts and the next step, once.

An AI that calls people out by name in a group chat gets muted very quickly.

## 6. One session per person; identity comes from the entry point

A person's Feishu DMs, group @-mentions and the ERP sidebar share one persistent session, so the context carries over.
Identity and reply location are decided by the entry point. **No model parameter can say "I am acting for X" or "reply to Y".** Roles and permissions come from the ERP and are re-read before every tool call.

Scheduled jobs run as a system identity that cannot see anything involving money.

Code: `dsh/ARCHITECTURE.md`, section 身份与会话 (identity and sessions)

## 7. Work must survive restarts

A message is committed before it is acknowledged; one event produces one job; a job runs under a lease, and an expired worker cannot submit a result.
After a restart, a job that already has a complete answer reuses it, and an unfinished one continues in its original session with the same external operation IDs.

Outgoing side effects (messages, ERP writes) each have a receipt table, so a retry is recognised and nothing is sent twice.

Code: `dsh/runtime/`, `dsh/ARCHITECTURE.md`, section 持久工作 (durable work)

## 8. A long-running matter is an object, not a daily snapshot

"Get 恒拓 to confirm a delivery date" is not today's to-do. It is a thing that lasts weeks, with an owner, a promised date, a follow-up history and the evidence that closes it.
A matter's identity is owner + business document number; dates are not part of it. If neither the evidence nor the promises changed, the check is logged and no model call or message happens.

That is why the assistant does not repeat the same thing to you every morning.

Code: `coo/matter_*.py`, `/erp/coo/matters`

## 9. The backend denies by default

Before open-sourcing we put every route behind one gate: anything not on the public list needs a login token, a service key or a test-station credential (`backend/auth_gate.py`).
The open-source default is enforce mode. Every table has row-level security; views run with the caller's permissions.

Whatever an AI can call, a person can call too. Design any opening you make for the AI as if you were making it for the whole internet.

## 10. Let it change its own code, inside a fence

When an alert shows that the ERP has a blind spot, the assistant can write the fix itself (`dsh/erp_evolver.py`): it edits a copy in an isolated sandbox, the change must pass hard gates, it opens a pull request and posts it in the company group. After five quiet minutes it merges, waits for the deploy, probes the live ERP, and reverts on its own if the probe fails. Any colleague can reply "pause", "cancel" or ask for a change.

The gates are code, not instructions: editable paths are whitelisted; authentication, roles, identity, deployment configs, its own upgrade and release code, and the code-execution runtime cannot be touched; destructive SQL and accounting-system write calls are rejected; secret files are skipped; Python and JavaScript must compile. And it only runs when the company has switched autonomy on.

Between 5 December and the evening of 9 December 2026 it merged nine such changes: seven to the ERP, most of them new quality-patrol checks, and two to its own code. The first of those failed its health check and was rolled back automatically seven minutes later; the second went live. One of them taught the patrol to tell measurement glitches from bad product after a day of test failures with negative and open-circuit readings. On the line, the cause turned out to be a faulty test fixture.

The fence matters more than the cleverness. Small, reversible, visible changes are what make it acceptable for an AI to touch production at all.

---

To see how these rules are implemented, start with [`dsh/ARCHITECTURE.md`](../dsh/ARCHITECTURE.md) and [`coo/README.md`](../coo/README.md) (both in Chinese).
