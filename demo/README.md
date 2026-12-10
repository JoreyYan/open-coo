# 演示模式 / Demo mode

不需要数据库、飞书、大模型或任何账号,两分钟在本机看到完整的 ERP 和 AI COO 界面。
数据是一家虚构公司"示例磁电"的,全是编的。

No database, no Feishu, no LLM key, no accounts. Everything you see is made-up data for a fictional company.

```bash
node demo/start.mjs
```

然后打开 <http://localhost:3000>,不用登录,直接进。需要 Node 18 以上(推荐 22)。
Then open <http://localhost:3000>. There is no sign-in. Node 18+ (22 recommended).

右下角的"大飞"按钮是 AI COO,可以问它:
Click "大飞" in the bottom-right corner and ask:

- 22kW 这个月还能发多少台？卡在哪？
- 这周良率怎么样？
- 哪些采购单交期有风险？
- 帮我准备周一例会

演示里的回答是写好的剧本(`chat_scripts.json`),真实部署里是模型调用 ERP 工具现查现答。
In the demo the answers are scripted; in a real deployment the model calls ERP tools live.

## 飞书视角 / In the team chat

演示后端起来以后打开 <http://127.0.0.1:6001/feishu>,三个场景自动播放(聊天界面是仿的,数据是虚构的):
- 默认:**统筹整个公司**:每小时盘点、主动约会、群里讨论、会议纪要落成 ERP 任务、出 DFMEA、给老板发简报;
- `?scene=ops`:**盯产线、自己改 ERP**:全员群预警、沙盒里写改进、公示 5 分钟后上线、探活;
- `?scene=day`:**每个人的一天**:早上私聊派活、回复记进展、群里看图开议题、收工前催办。

加 `?static=1` 一次看全部，加 `lang=en` 看英文版。消息格式照代码里真实的模板写。

Open <http://127.0.0.1:6001/feishu> to watch the AI COO run the company (default), watch the line and fix its own ERP (`?scene=ops`), or go through everyone's day (`?scene=day`). Add `lang=en` for the English version (e.g. `/feishu?scene=day&lang=en`).

## 在线版 / Online

<https://open-coo-demo.vercel.app>(前端)和 <https://open-coo-demo-api.vercel.app>(假后端)就是这个目录部署出来的。

想部署一份自己的:
1. 在 `demo/` 里 `vercel deploy --prod`(有 `vercel.json` 和 `api/index.mjs`,整个假后端是一个函数);
2. 把 `site_config.demo.json` 复制成 `frontend/soai-frontend/site_config.json`,`API_BASE_URL` 改成上一步的地址;
3. 在 `frontend/soai-frontend/` 里 `vercel deploy --prod --build-env NEXT_PUBLIC_API_URL=<上一步的地址>`。

## 它是怎么做的 / How it works

| 文件 | 作用 |
|---|---|
| `server.mjs` | 演示后端,只用 Node 自带模块。按 `fixtures/*.json` 回答接口,没有假数据的接口返回空结果,写操作一律"演示模式不保存" |
| `fixtures/*.json` | 假数据,键是 `"GET /api/..."`。日期按 2026-12-09 写,打开时自动平移到今天 |
| `fixtures/UNIVERSE.md` | 虚构公司的设定(产品、客户、供应商、人员),加假数据时照着写 |
| `chat_scripts.json` | 助手对话的剧本,按关键词挑一段,用和真后端一样的流式格式吐出来 |
| `site_config.demo.json` | 演示用的前端配置,`start.mjs` 只在前端配置还是空的时候才换上 |
| `start.mjs` | 一条命令:换配置、装依赖、起后端和前端 |
| `feishu.html` | 飞书视角的演示页,由 `server.mjs` 在 `/feishu` 提供 |

想让更多页面有数据:打开浏览器开发者工具看页面调了哪些 `/api/...`,照着返回结构往 `fixtures/` 里加一个键就行。欢迎 PR。
