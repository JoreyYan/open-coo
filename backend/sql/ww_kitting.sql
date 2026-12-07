-- 由仓库负责人在 Supabase SQL Editor 执行；不修改既有工单或库存。
create table if not exists public.ww_kitting (
  ww_order_id uuid primary key references public.ww_order(id),
  plan jsonb not null default '[]'::jsonb check (jsonb_typeof(plan) = 'array'),
  revision integer not null default 1 check (revision > 0),
  confirmation jsonb,
  issue_lock uuid,
  updated_by text not null,
  updated_at timestamptz not null default now()
);
alter table public.ww_kitting enable row level security;
revoke all on public.ww_kitting from anon, authenticated;
grant select, insert, update on public.ww_kitting to service_role;
