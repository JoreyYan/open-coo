-- PD TEST: one atomic, immutable document per instrument test; independent of loadtest/FQC.
begin;
create table if not exists public.pdtest_runs (
  run_id text primary key check (run_id ~ '^[a-f0-9]{32}$'),
  digest text not null check (digest ~ '^[a-f0-9]{64}$'),
  serial text not null,
  product_code text,
  company text,
  line text,
  station text,
  deployment_id text,
  started_at timestamptz not null,
  ended_at timestamptz,
  status text not null check (status in ('complete','stopped','error','stop_unknown','interrupted')),
  judgment text not null check (judgment in ('PASS','FAIL','UNKNOWN')),
  method integer not null check (method between 1 and 5),
  pd_max_pc double precision,
  sample_count integer not null check (sample_count between 0 and 20000),
  demo boolean not null default false,
  document jsonb not null,
  ingested_at timestamptz not null default now(),
  check (jsonb_typeof(document->'samples') = 'array'),
  check (jsonb_array_length(document->'samples') = sample_count)
);
create index if not exists pdtest_runs_time_idx on public.pdtest_runs(demo, started_at desc);
create index if not exists pdtest_runs_serial_idx on public.pdtest_runs(serial, started_at desc);
alter table public.pdtest_runs enable row level security;
revoke all on public.pdtest_runs from anon, authenticated;
grant select, insert on public.pdtest_runs to service_role;
notify pgrst, 'reload schema';
commit;
