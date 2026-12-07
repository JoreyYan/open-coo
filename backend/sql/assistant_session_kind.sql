-- ERP 侧边栏「soai 助手」的会话归属。
--
-- 为什么加一列而不是新建 ai_session / ai_msg 两张表:
--   仓库里已经有 chat_sessions(id, session_id, user_id, title, updated_at) + session_messages,
--   还有 SessionService 一整套读写。/ai 页在用它们。新建一套等于把同一件事做两遍,
--   而且两边会各自演化(消息分页、标题重命名、卡片…)迟早对不上。
--
-- 为什么 kind 的默认值必须是 'ai' 而不是 'erp':
--   所有**已经存在**的行和历史代码路径都不带 kind。默认 'ai' 让它们原样归到 /ai,行为零变化。
--   侧边栏写入时显式写 'erp'。反过来默认 'erp' 会把 /ai 的设计会话和 ERP 助手搅在一起 ——
--   点开一条会话还能把"反激电源/损耗优化"的历史喂给 ERP 助手。
--
-- 为什么用真实列而不是塞 metadata jsonb:
--   仓库里两份 DDL(chat_schema.sql 与 chat_sessions_schema.sql)都叫 chat_sessions 但列不同,
--   线上到底是哪套没有把握,metadata 列不一定存在。真实列 + 缺列时明确降级更可控。
--
-- 与 ERP 同一个 Supabase。由仓库负责人在 Supabase 执行,不要由脚本自动跑。

alter table chat_sessions add column if not exists kind text not null default 'ai';

comment on column chat_sessions.kind is '会话归属面:ai=官网 /ai 设计助手(默认,含全部历史行),erp=ERP 侧边栏 soai 助手';

create index if not exists idx_chat_sessions_user_kind
  on chat_sessions (user_id, kind, updated_at desc);

notify pgrst, 'reload schema';

-- 读路径的降级方向(看清楚再改):
--   列不存在时**返回空列表 + migration_required**,绝不退回"不过滤"。
--   注意 _write_drop_missing 只覆盖写不覆盖读:INSERT 会被静默剥掉 kind(所以验证时要确认
--   返回行里真有 kind),而 SELECT .eq('kind','erp') 缺列时抛的是 PG 42703,不会静默。
