-- 群消息台账:机器人所在的群里读到的全部消息,只追加、不改正文。
-- AI 的"历史记忆"架在这张表上——@soai 说"看一下历史消息"时读它,6h 轮询按 feishu_poll 的水位增量往里写。
--
-- 为什么不复用 harness_event_log:
--   那张表只记"被 @ 且被处理"的事件(所以现在 0 行),
--   这张表记"读到的全部消息"——绝大多数消息没人 @ 它,但恰恰是它们构成上下文。
--
-- 为什么不复用一个 agent 的会话日志(如 dsh 的 append-only session log):
--   会话日志是"单机、单操作者、回放用",这张表是"团队共享、按群/按时间/按关键词查"。
--   形态像,用途不是一个东西。
--
-- 与 ERP 同一个 Supabase。由仓库负责人在 Supabase 执行,不要由脚本自动跑。

create table if not exists feishu_msg (
  id           bigserial primary key,
  message_id   text not null unique,        -- 幂等键:同一条消息重复拉不会写两遍
  chat_id      text not null,
  chat_name    text,
  sender_id    text,                        -- open_id
  sender_name  text,
  sender_type  text,                        -- user / app
  msg_type     text,                        -- text / post / file / image / media / ...
  text         text,                        -- 归一化正文:纯文本、富文本、文件名都拍平到这里
  urls         jsonb not null default '[]'::jsonb,   -- 正文里出现的链接
  files        jsonb not null default '[]'::jsonb,   -- [{file_name,file_key,message_id}]
  mentions     jsonb not null default '[]'::jsonb,
  msg_time     timestamptz not null,        -- 飞书消息时间
  raw          jsonb,                       -- 原始 body,排查用
  ai_state     text not null default 'new', -- new / done / skipped —— AI 层处理到哪
  ai_note      text,                        -- AI 判定结果(如挂到了哪条议题)
  created_at   timestamptz not null default now()
);

create index if not exists idx_feishu_msg_chat_time on feishu_msg (chat_id, msg_time desc);
create index if not exists idx_feishu_msg_time      on feishu_msg (msg_time desc);
create index if not exists idx_feishu_msg_new       on feishu_msg (ai_state) where ai_state = 'new';
create index if not exists idx_feishu_msg_files     on feishu_msg using gin (files jsonb_path_ops);

-- 轮询水位:每个群拉到哪儿了。
-- 放这里而不是 coo_memory:coo_memory 是"脑子"(规则/偏好/决定),这个是"水表"。
create table if not exists feishu_poll (
  chat_id       text primary key,
  chat_name     text,
  last_msg_time timestamptz,                -- 水位:下次从这里接着拉
  last_poll_at  timestamptz,
  last_ok       boolean,
  last_error    text,
  msg_count     bigint not null default 0
);

notify pgrst, 'reload schema';

-- 中文全文检索:默认的 to_tsvector('simple', …) 对中文没有分词,索引等于没用。
-- 真要在前端按关键词搜正文时,再单独执行下面两行(用 pg_trgm 走 ILIKE '%词%'):
--   create extension if not exists pg_trgm;
--   create index if not exists idx_feishu_msg_text_trgm on feishu_msg using gin (text gin_trgm_ops);
