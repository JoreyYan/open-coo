-- 在 Supabase SQL Editor 执行。仅新增独立 BOM 副本表，不修改原 BOM、库存或工单。
create table if not exists public.bom_library (
  id uuid primary key,
  source_key text not null unique,
  product_name text not null,
  product_record_id text,
  part_no text,
  source_revision text,
  positions jsonb not null default '[]'::jsonb check (jsonb_typeof(positions) = 'array'),
  warnings jsonb not null default '[]'::jsonb check (jsonb_typeof(warnings) = 'array'),
  source_snapshot jsonb not null default '{}'::jsonb,
  audit jsonb not null default '[]'::jsonb check (jsonb_typeof(audit) = 'array'),
  revision integer not null default 1 check (revision > 0),
  imported_by text not null,
  imported_at timestamptz not null default now(),
  updated_by text not null,
  updated_at timestamptz not null default now()
);
alter table public.bom_library enable row level security;
revoke all on public.bom_library from anon, authenticated;
grant select, insert, update on public.bom_library to service_role;
notify pgrst, 'reload schema';
