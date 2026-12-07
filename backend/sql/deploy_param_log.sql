-- 工位规格下发记录:每次下发 / 撤回记一行 —— 谁、什么时候、第几版、改了什么。
-- 飞书 _产品参数 表每次下发都整条覆盖,只留得住最后一版的更新人;2026-11-12 代工厂成品测试
-- 规格 v3 事后既查不到是谁改的,也查不到改了哪一项。
-- 代码(backend/deployment_config.py 的 _log_change)在这张表建好之前写不进去也不会阻断下发,
-- 只在后端日志里留一行;建好之后 /erp/deploy 页面能看到每份规格的下发历史。
create table if not exists public.deploy_param_log (
  id               bigserial primary key,
  deployment_id    text        not null,              -- 工位 ID,如 代工厂-专线-22kw成品测试
  product_code     text        not null,
  action           text        not null default 'deploy',   -- deploy 下发 / delete 撤回
  version          int,
  updated_by       text        not null,              -- 姓名(邮箱);内部脚本为它自报的名字
  updated_by_email text,
  summary          text,                              -- 给人看的一行:新增 Dcr_7-8;Lk_6-5 的 upper_limit 5.61 → 5.637
  changes          jsonb,                             -- {added, removed, changed:[{item, field, from, to}], other}
  config           jsonb,                             -- 下发后的完整配置
  created_at       timestamptz not null default now()
);
create index if not exists deploy_param_log_key
  on public.deploy_param_log (deployment_id, product_code, created_at desc);
-- 只给后端(service_role)读写:不开行级权限的话,拿前端公开的 anon key 就能读、能改这份记录。
-- 和库里其他后端专用表一样,开启后不加任何策略。
alter table public.deploy_param_log enable row level security;
