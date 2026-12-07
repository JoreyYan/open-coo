# 部署

三个服务 + 两处数据：

```
浏览器 ──► 前端 (Next.js) ──/api/*──► ERP 后端 (Flask) ──► Supabase(Postgres + 登录)
                                         │      ▲         └─► 飞书多维表格(一部分业务表)
                                COO_BASE │      │ ERP_BASE
                                         ▼      │
飞书群 / 私聊 ───事件订阅────────────► AI COO 助手 (coo + dsh) ──► 大模型 API
```

- 前端只和后端说话（`/api/*` 由 Next.js 转发），浏览器不直连数据库。
- 后端和助手之间用同一个 `COO_KEY` 互相认证；身份由后端下发，助手不直连角色表。
- 作者的部署：后端和助手各一个 Railway 服务，前端在 Vercel。别的能跑 Docker 的地方也行。

**所有密钥只放在部署平台的环境变量里，不要写进任何文件、不要提交。**

## 一键部署（Railway + Vercel）

先在网页上建好三样东西（没有接口能代建）：Supabase 项目、飞书企业自建应用（权限见下面第 1 节）、
Railway 和 Vercel 账号。然后：

```
npm i -g @railway/cli vercel          # 装两个命令行,各自 login 一次
railway login
vercel login
pip install -r tools/deploy/requirements.txt
cp tools/deploy/deploy.example.json deploy.json     # 填项目名、Supabase 地址、管理员邮箱、公司名
python tools/deploy/deploy.py --plan                # 先看要做什么
python tools/deploy/deploy.py                       # 真做
```

脚本依次：按 `backend/sql/ORDER.txt` 建库（含文件存储桶）→ 新建两个飞书多维表格并建好表、分享给管理员 →
建 Railway 项目、后端和助手两个服务、助手的持久卷、两个网址 → 前端发到 Vercel →
写三份配置文件 → 设好两个服务的环境变量（`COO_KEY` 自动生成）→ 发后端和助手。

密钥（Supabase 连接串和两个 key、飞书 App ID/Secret/Verification Token、DeepSeek key）从环境变量读，
没设的会在终端里问，输入不显示；只经标准输入交给命令行，不写进任何文件。

可以重复跑：做过的步骤记在 `.deploy/state.json`（只有项目号和网址），建库按文件记在数据库的
`public._deploy_sql` 表里，执行过的跳过。中途失败，修好后重跑会接着来。

跑完还剩三件只能在网页上做的事，脚本最后会打印出具体地址：飞书事件订阅地址、Supabase 登录的 Site URL、
用管理员邮箱注册。

> 一键脚本和建库顺序都有测试（假命令行、假数据库、假飞书），但还没有拿一套全新的 Supabase、飞书、
> Railway、Vercel 账号从头真跑过。遇到问题看报错停在哪一步，下面的分步说明是同样的事手动做一遍。

---

下面是手动分步做的方法，和一键脚本做的事一样。

## 1. 准备

| 要什么 | 用来干什么 |
|---|---|
| 一个 Supabase 项目 | 数据库 + 登录。要 Project URL、`anon` key、`service_role` key |
| 一个飞书企业自建应用 | ERP 一部分表在飞书多维表格里；助手是飞书机器人。要 App ID、App Secret、事件订阅的 Verification Token |
| 一个大模型 API key | 默认 DeepSeek（`DEEPSEEK_API_KEY`）。图片识别、会议等功能另用 Gemini / Claude，不配就不可用 |

飞书应用至少要开这些权限（代码里用到的，不保证全）：多维表格读写（`bitable`）、
接收群聊 @ 和私聊消息、发消息（`im:message`）、读群成员（`im:chat.members:read`）、
读通讯录（`contact:contact.base:readonly`、`contact:department.organize:readonly`）、读云文档（`drive:drive:readonly`）。
缺了哪个，飞书接口会返回带权限名的错误，照着补。

## 2. 建数据库

在 Supabase 的 SQL 编辑器里，按 `backend/sql/ORDER.txt` 从上到下逐个执行 `backend/sql/` 下的文件。

- **不要按文件名顺序执行**：有的文件用到的表在排在它后面的文件里才建。
- `000_baseline.sql` 最先：早年直接在后台建的表，从原系统的表结构导出（只有结构，没有数据）。
- `zz_baseline_views.sql` 最后：视图。
- 所有表都开了行级权限、没有策略：浏览器拿着公开的 `anon` key 读写不了任何表；后端用 `service_role`，不受影响。
  以后自己加表也要开，不然 `anon` key 能直接读写那张表。

> 这套顺序是按"每个文件用到哪些表"检查排出来的，还没有在一个全新的空库上整套跑过。
> 哪个文件报错，看报错里缺的是哪张表、哪个函数，先执行建它的那个文件。

## 3. 建飞书表

```
python tools/feishu_schema/init_tables.py --erp-app <ERP 多维表格的 app_token> --test-app <工位多维表格的 app_token>
```

先在飞书里建两个空的多维表格，把你的应用加成可编辑的协作者。上面这条只打印计划；
确认后加 `--apply` 真建，再加 `--write-config` 把表号写进 `backend/site_config.json`。
飞书接口建不了的字段（查找引用、按钮、公式）脚本最后会列出来，要在飞书里手动改。

## 4. 填配置

两份配置文件，**放的是你公司的设置，不是密钥**：

- `backend/site_config.json`：飞书表号、公司名、邮箱域名、默认负责人、`ADMIN_USERS`（管理员邮箱，逗号分隔）、
  `ALLOWED_ORIGINS`（前端域名）等。每一项的含义见 `backend/site_config.py` 和用到它的代码。
  表号没填全后端起不来（主数据模块要求各表号互不相同）。
- `frontend/soai-frontend/site_config.json`：站点标题、公司简称、`API_BASE_URL`（后端地址）等。

助手另有 `coo/site_config.json`（从 `coo/site_config.example.json` 复制）。

## 5. 后端

用仓库根目录的 `Dockerfile` 构建（`python backend/api.py`，监听 `PORT`）。

| 环境变量 | 必填 | 说明 |
|---|---|---|
| `SUPABASE_URL`、`SUPABASE_SERVICE_ROLE_KEY`、`SUPABASE_ANON_KEY` | 是 | |
| `FEISHU_APP_ID`、`FEISHU_APP_SECRET` | 是 | |
| `COO_KEY` | 是 | 和助手共用的服务密钥，自己生成一串长随机数 |
| `COO_BASE` | 用助手就填 | 助手服务的地址 |
| `PO_TARGET` | 建议 `supabase` | 采购单落 Supabase。不设时默认写飞书采购表 |
| `DEEPSEEK_API_KEY` | 用 AI 功能就填 | |
| `AUTH_GATE` | 否 | 后端总闸：`enforce`（默认，拦截）/ `log`（只记录）/ `off` |
| `PRODUCTION_INGEST_TOKEN`、`LOADTEST_INGEST_TOKEN`、`PDTEST_INGEST_TOKEN` | 有产线工位就填 | 工位软件上报用的凭据 |

完整的变量名单：`grep -rhoE "getenv\('[A-Z_]+'" backend | sort -u`。不设的都有默认值，大多是功能开关。

调试模式只在设了 `FLASK_DEBUG=1` 时打开，线上不要设。

## 6. AI COO 助手

用 `coo/Dockerfile` 构建（从仓库根目录构建；启动 `python /app/dsh/production.py`）。
**必须挂一个持久卷到 `/data`**：会话、待发消息、工作台账都在里面。单副本运行。

必填：`DEEPSEEK_API_KEY`、`COO_KEY`（和后端同一个）、`ERP_BASE`（后端地址）、
`FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_VERIFICATION_TOKEN`、`SUPABASE_URL`、`SUPABASE_SERVICE_ROLE_KEY`。

飞书应用的事件订阅地址填 `<助手地址>/feishu/event`，订阅"接收消息"事件。

开关、邮箱接入、写 ERP 的授权、例行工作的时间，见 `dsh/DEPLOYMENT.md`、`dsh/MAIL.md`、`coo/README.md`。
写 ERP 默认关闭：两边都设 `SOAI_ERP_WRITE=on` 才开。

## 7. 前端

Next.js 项目在 `frontend/soai-frontend`（Vercel 上把 Root Directory 设成它）。

| 环境变量 | 说明 |
|---|---|
| `NEXT_PUBLIC_API_URL` | 后端地址；`/api/*` 会转发过去 |
| `NEXT_PUBLIC_SUPABASE_URL`、`NEXT_PUBLIC_SUPABASE_ANON_KEY` | 登录用 |

把你自己的 logo 放到 `frontend/soai-frontend/public/logo.png` 和 `public/favicon.svg`（公开版不带原公司的）。
打开根地址会跳到 `/erp`，没登录会被送去 `/login`。

## 8. 第一个管理员

在 `/register` 注册一个账号，邮箱要写在 `backend/site_config.json` 的 `ADMIN_USERS` 里，
登录后就是管理员；在「设置 → 权限管理」里给其他人分角色。
（`ADMIN_USERS` 只在角色表 `role_member` 里还没有任何管理员时生效；权限管理里加过管理员之后，以角色表为准。）

## 安全

- 后端每个接口都过 `backend/auth_gate.py`：不在公开名单里的接口必须带登录令牌、服务密钥或工位凭据，
  默认直接拦截。上线前可以先设 `AUTH_GATE=log` 看日志里 `would-block` 的记录，确认没有误拦再改回 `enforce`。
- 产线工位接口：服务器上配了某种工位令牌，对应接口就开始真查；没配时只有 `enforce` 档才关。
- `service_role` key 绕过所有行级权限，只能放在后端和助手的环境变量里，绝不能给前端。
