-- AI 之间的跨人问询:甲让他的 soai 去问乙一个问题,乙回答,甲收到答复。
--
-- 为什么不复用 harness_task(逐条核实过,不是凭感觉):
--   1. 那张表绑在主群广播上:harness_api.MAIN_CHAT_ID,post_daily/post_evening 都是
--      "chat_id or MAIN_CHAT_ID" —— 私密提问会被发进全公司群。
--   2. 收件人看不到问题正文:渲染只取 t['title'](harness_api 的 _line),detail 不渲染,
--      ai_note 只在"AI 建议"段出现。"把答案写回 ai_note"这条路是死的。
--   3. 污染催办:每早 _bump_reminded 给所有 open 任务 +1,渲染成"已提醒 N 次" ——
--      一个问询会被当成逾期工作反复点名。
--   4. list_tasks 返回全部 open 任务、不过滤 owner、无鉴权 —— 越权。
--   核心判据:那张表的生命周期绑在"广播 + 每日催办"上。对任务是特性,对私密问询是事故。
--   语义不同,表不共用。
--
-- 送达渠道(三条都做):
--   侧边栏(未答角标 + 收件箱) / 飞书私聊(发起时立即发一次,晚间再提醒一次) /
--   派工催办稿里只加**条数**一行,问题正文不发群。
--
-- 与 ERP 同一个 Supabase。由仓库负责人在 Supabase 执行,不要由脚本自动跑。

create table if not exists ai_inquiry (
  id          bigserial primary key,
  thread_no   text not null unique,          -- Q-YYYYMMDD-NNN,给人念的单号
  from_email  text not null,                 -- 发起人(已鉴权身份,不存匿名)
  from_name   text,
  to_email    text not null,                 -- 收件人
  to_name     text,
  question    text not null,
  answer      text,
  status      text not null default 'open',  -- open / answered / closed / declined
  context_ref text,                          -- 依据:单号/料号/议题号
  context_json jsonb not null default '{}'::jsonb,
  from_session_id   uuid,                    -- 在哪条 ERP 助手会话里问的(便于回看)
  answer_session_id uuid,
  from_surface text,                         -- 发起入口:erp / feishu
  answered_at timestamptz,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);

-- 收件箱:按"我的 + 状态 + 时间"取;发件箱:按"我发的 + 时间"取。这两条是仅有的两条热查询。
create index if not exists idx_ai_inquiry_inbox  on ai_inquiry (to_email, status, created_at desc);
create index if not exists idx_ai_inquiry_outbox on ai_inquiry (from_email, created_at desc);

notify pgrst, 'reload schema';

-- 注意(pg 里没有 on update 触发器就靠代码写):
--   coo 的 store.inquiry_answer 会显式写 answered_at,updated_at 由这里兜底即可。
-- 归属校验**不在数据库里做**:服务端用的是 service_role,RLS 在本项目完全被绕过
-- (infrastructure/supabase_client.py)。所以"这是不是我的问询"一律写在 Flask/coo 的查询条件里,
-- 别指望策略兜底。
