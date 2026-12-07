# 一个公司 COO

一家小型硬件制造公司每天在用的 **ERP + AI COO 助手**，代码完整开源。

它不是一个演示项目：订单、采购、仓库、品质、产线测试、研发项目、财务对账都在这套系统里流转，
助手"大飞"（David Zhang）在飞书群和 ERP 侧边栏里接活、派工、催办、查数据、写单据。
开源的是**代码**，不含这家公司的任何业务数据。

> English: An open-source ERP plus an AI "COO" assistant, extracted from a small hardware manufacturer's
> production system. Code only, no company data. Documentation is in Chinese.

## 里面有什么

| 目录 | 是什么 |
|---|---|
| `backend/` | ERP 后端（Python / Flask）。订单交付、物料规划、采购与供应商门户、委外、仓库、品质（IQC、异常单、巡检、全检）、产线测试数据、研发项目、财务对账、权限 |
| `frontend/soai-frontend/` | ERP 前端（Next.js）。`/erp/*` 内部系统，`/supplier/*` 供应商门户，`/t/*` 成品扫码页 |
| `coo/` + `dsh/` | AI COO 助手。飞书机器人 + ERP 侧边栏两个入口、一个大脑；每人独立会话，按 ERP 角色授权；例行晨报、催办、群消息台账、长期事项跟进、ERP 读写 |
| `tools/feishu_schema/` | 在你自己的飞书多维表格里建出 ERP 用的表 |
| `tools/soai_erp_mcp.py` | 把 ERP 接口暴露成 MCP 工具，给 Claude Code 等客户端用 |
| `backend/sql/` | Supabase（Postgres）建表 SQL，执行顺序见 `backend/sql/ORDER.txt` |

## 几个设计选择

- **事实归 ERP，判断归助手。** 助手不直连业务表、不自己算口径：查数、写单都走 ERP 的接口，
  ERP 用确定的规则回答。助手写 ERP 走"准备 → 执行 → 回执"三步，网络不明时只读回执，不重放。
- **一个服务、每人一个会话。** 身份由 ERP 下发，助手按角色放行；定时任务用系统身份，永远不碰金额档。
- **后端默认要身份。** 所有接口经过 `backend/auth_gate.py` 总闸：没在公开名单里的接口必须带登录令牌、
  服务密钥或工位凭据。公开版默认是拦截档（`enforce`）。
- **数据一半在 Supabase，一半在飞书多维表格。** 这是这家公司的真实现状（正在逐步迁到 Supabase），
  所以部署需要一个飞书企业自建应用。

## 部署

需要：Supabase 项目、飞书企业自建应用、一个大模型 API（默认 DeepSeek），Railway 和 Vercel 账号。
建好这些之后一条命令部署：

```
python tools/deploy/deploy.py
```

它会建库、建飞书表、写配置、把后端和助手发到 Railway、前端发到 Vercel。详见 [DEPLOY.md](DEPLOY.md)
（也有手动分步的做法）。

这不是一键部署的产品。它是一家公司的真实系统，带着这家公司的业务流程——
适合拿来读、拿来改成你自己公司的样子。

## 许可证

[GNU AGPL-3.0](LICENSE)。可以用、可以改、可以商用；但如果你把改过的版本作为网络服务提供给别人用，
需要按 AGPL 公开你的改动。
