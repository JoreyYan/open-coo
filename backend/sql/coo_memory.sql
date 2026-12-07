-- AI COO 服务(coo/)的记忆:人交代的偏好与规则、决策、已处理标记、每天发过的稿。
-- 与 ERP 同一个 Supabase;任务本身在 harness_task(见 harness_task.sql),这里只放 COO 自己的"脑子"。
create table if not exists coo_memory (
  id          uuid primary key default gen_random_uuid(),
  kind        text not null,            -- note / decision / seen / plan
  text        text not null,
  meta        jsonb not null default '{}',
  created_at  timestamptz not null default now()
);
create index if not exists idx_coo_memory_kind on coo_memory (kind, created_at desc);

notify pgrst, 'reload schema';
