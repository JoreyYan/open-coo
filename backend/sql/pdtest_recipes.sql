begin;
create table if not exists public.pdtest_recipe_versions (
  recipe_id text not null check (recipe_id ~ '^[a-f0-9]{32}$'),
  revision integer not null check (revision between 1 and 999999),
  name text not null,
  product_code text not null default '',
  recipe jsonb not null,
  digest text not null check (digest ~ '^[a-f0-9]{64}$'),
  demo boolean not null default false,
  saved_at timestamptz not null default now(),
  primary key(recipe_id,revision)
);
create or replace view public.pdtest_recipes_latest with (security_invoker = true) as
  select distinct on (recipe_id) * from public.pdtest_recipe_versions order by recipe_id, revision desc;
create table if not exists public.pdtest_recipe_channels (
  channel_id text primary key check (channel_id ~ '^[a-f0-9]{32}$'),
  name text not null,
  key_hash text not null check (key_hash ~ '^[a-f0-9]{64}$'),
  demo boolean not null default false,
  revoked boolean not null default false,
  created_at timestamptz not null default now()
);
alter table public.pdtest_recipe_versions enable row level security;
alter table public.pdtest_recipe_channels enable row level security;
revoke all on public.pdtest_recipe_versions, public.pdtest_recipe_channels, public.pdtest_recipes_latest from anon, authenticated;
grant select, insert on public.pdtest_recipe_versions to service_role;
grant select on public.pdtest_recipes_latest to service_role;
grant select, insert, update on public.pdtest_recipe_channels to service_role;
notify pgrst, 'reload schema';
commit;
