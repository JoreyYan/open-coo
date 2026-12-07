-- SOAI 研发事件、个人插件令牌、项目查看范围、主管看板和 Realtime。
-- 前置：backend/database/create_product_project.sql 已创建 product_project。

begin;

create extension if not exists pgcrypto;
create schema if not exists private;

create table if not exists public.rd_member (
  id             uuid primary key default gen_random_uuid(),
  auth_user_id   uuid unique references auth.users(id) on delete set null,
  name           text not null unique,
  email          text,
  role           text not null default 'engineer',
  feishu_open_id text,
  task_table_url text,
  active         boolean not null default true,
  note           text,
  created_at     timestamptz not null default now()
);

alter table public.rd_member add column if not exists auth_user_id uuid references auth.users(id) on delete set null;
alter table public.rd_member add column if not exists email text;
alter table public.rd_member add column if not exists role text not null default 'engineer';
alter table public.rd_member add column if not exists active boolean not null default true;
alter table public.rd_member add column if not exists created_at timestamptz not null default now();

create unique index if not exists rd_member_auth_user_unique
  on public.rd_member (auth_user_id) where auth_user_id is not null;
create unique index if not exists rd_member_name_normalized_unique
  on public.rd_member (lower(btrim(name)));

-- 该关联只控制成员直接查看项目数据的范围，不限制个人令牌向当前项目上报。
create table if not exists public.rd_project_member (
  member_id uuid not null references public.rd_member(id) on delete cascade,
  project_id uuid not null references public.product_project(id) on delete cascade,
  role text not null default 'member' check (role in ('member', 'lead', 'viewer')),
  created_at timestamptz not null default now(),
  primary key (member_id, project_id)
);

create index if not exists rd_project_member_project_idx
  on public.rd_project_member (project_id, member_id);

create table if not exists public.rd_member_token (
  id uuid primary key default gen_random_uuid(),
  member_id uuid not null references public.rd_member(id) on delete cascade,
  token_hash text not null unique check (token_hash ~ '^[0-9a-f]{64}$'),
  label text not null default 'Codex 插件',
  expires_at timestamptz,
  revoked_at timestamptz,
  last_used_at timestamptz,
  created_by uuid references public.rd_member(id) on delete set null,
  created_at timestamptz not null default now()
);

create index if not exists rd_member_token_member_idx
  on public.rd_member_token (member_id, created_at desc);

create table if not exists public.rd_progress (
  id              uuid primary key default gen_random_uuid(),
  reported_at     timestamptz not null default now(),
  occurred_at     timestamptz not null default now(),
  client_event_id text,

  reporter        text not null,
  reporter_id     uuid references public.rd_member(id) on delete set null,
  reporter_role   text,
  project         text,
  project_id      uuid references public.product_project(id) on delete set null,
  part_no         text,

  summary         text not null,
  detail          text,
  event_detail    jsonb not null default '{}'::jsonb check (jsonb_typeof(event_detail) = 'object'),
  category        text,
  kind            text not null default 'progress' check (
                    kind in ('progress','experiment','decision','blocker','waiting','milestone')
                  ),
  status          text not null default '进行中' check (
                    status in ('进行中','已完成','已阻塞','等待','已取消')
                  ),
  blocked_by      text,
  next_step       text,

  artifacts       jsonb not null default '[]'::jsonb,
  dfmea_refs      text[],
  spec_refs       text[],
  task_refs       text[],
  source          text not null default 'codex',
  source_host     text,
  raw             jsonb
);

alter table public.rd_progress add column if not exists occurred_at timestamptz;
update public.rd_progress
set occurred_at = coalesce(reported_at, now())
where occurred_at is null;
alter table public.rd_progress alter column occurred_at set default now();
alter table public.rd_progress alter column occurred_at set not null;
alter table public.rd_progress add column if not exists client_event_id text;
alter table public.rd_progress add column if not exists reporter_id uuid references public.rd_member(id) on delete set null;
alter table public.rd_progress add column if not exists project_id uuid references public.product_project(id) on delete set null;
alter table public.rd_progress add column if not exists event_detail jsonb not null default '{}'::jsonb;
alter table public.rd_progress add column if not exists kind text not null default 'progress';

with candidate_project_matches as (
  select distinct r.id as progress_id, p.id as project_id
  from public.rd_progress r
  join public.product_project p on (
    (
      nullif(btrim(coalesce(r.project, '')), '') is not null
      and lower(btrim(r.project)) in (
        lower(btrim(coalesce(p.part_no, ''))),
        lower(btrim(p.product_name))
      )
    )
    or (
      nullif(btrim(coalesce(r.part_no, '')), '') is not null
      and lower(btrim(r.part_no)) = lower(btrim(coalesce(p.part_no, '')))
    )
  )
  where r.project_id is null
),
unique_project_matches as (
  select progress_id
  from candidate_project_matches
  group by progress_id
  having count(*) = 1
)
update public.rd_progress r
set project_id = candidate.project_id
from candidate_project_matches candidate
join unique_project_matches unique_match
  on unique_match.progress_id = candidate.progress_id
where r.id = candidate.progress_id;

alter table public.rd_progress drop constraint if exists rd_progress_status_check;
alter table public.rd_progress add constraint rd_progress_status_check
  check (status in ('进行中','已完成','已阻塞','等待','已取消'));

create unique index if not exists rd_progress_client_event_unique
  on public.rd_progress (client_event_id);
create index if not exists rd_progress_project_time_idx
  on public.rd_progress (project_id, occurred_at desc, reported_at desc);
create index if not exists rd_progress_reporter_time_idx
  on public.rd_progress (reporter_id, occurred_at desc);
create index if not exists rd_progress_recent_blocker_idx
  on public.rd_progress (project_id, occurred_at desc) where status = '已阻塞';

create table if not exists public.rd_artifact (
  id uuid primary key default gen_random_uuid(),
  project_id uuid not null references public.product_project(id) on delete cascade,
  progress_id uuid references public.rd_progress(id) on delete set null,
  uploaded_by uuid references public.rd_member(id) on delete set null,
  bucket_id text not null default 'rd-milestones',
  object_path text not null,
  original_name text not null,
  version_label text,
  size_bytes bigint check (size_bytes is null or size_bytes >= 0),
  sha256 text,
  state text not null default 'reserved' check (state in ('reserved', 'ready', 'failed')),
  created_at timestamptz not null default now(),
  ready_at timestamptz,
  unique (bucket_id, object_path)
);

create index if not exists rd_artifact_project_time_idx
  on public.rd_artifact (project_id, created_at desc);

create index if not exists rd_artifact_project_sha_idx
  on public.rd_artifact (project_id, sha256)
  where sha256 is not null;

create or replace function private.current_rd_member_id()
returns uuid
language sql
stable
security definer
set search_path = ''
as $$
  select m.id
  from public.rd_member m
  where m.auth_user_id = (select auth.uid()) and m.active
  limit 1;
$$;

create or replace function private.is_rd_manager()
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
    from public.rd_member m
    where m.auth_user_id = (select auth.uid())
      and m.active
      and lower(btrim(m.role)) in ('manager','admin','管理','主管','研发主管')
  );
$$;

create or replace function private.can_read_rd_project(requested_project uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select
    coalesce((select auth.jwt() ->> 'role') = 'service_role', false)
    or (select private.is_rd_manager())
    or exists (
      select 1
      from public.rd_project_member pm
      join public.rd_member m on m.id = pm.member_id
      where m.auth_user_id = (select auth.uid())
        and m.active
        and pm.project_id = requested_project
    );
$$;

revoke all on schema private from public;
grant usage on schema private to authenticated;
grant usage on schema private to service_role;
revoke all on function private.current_rd_member_id() from public;
revoke all on function private.is_rd_manager() from public;
revoke all on function private.can_read_rd_project(uuid) from public;
grant execute on function private.current_rd_member_id() to authenticated;
grant execute on function private.is_rd_manager() to authenticated;
grant execute on function private.can_read_rd_project(uuid) to authenticated;
grant execute on function private.current_rd_member_id() to service_role;
grant execute on function private.is_rd_manager() to service_role;
grant execute on function private.can_read_rd_project(uuid) to service_role;

alter table public.rd_member enable row level security;
alter table public.rd_project_member enable row level security;
alter table public.rd_member_token enable row level security;
alter table public.rd_progress enable row level security;
alter table public.rd_artifact enable row level security;

revoke all on public.rd_member from anon, authenticated;
revoke all on public.rd_project_member from anon, authenticated;
revoke all on public.rd_member_token from anon, authenticated;
revoke all on public.rd_progress from anon, authenticated;
revoke all on public.rd_artifact from anon, authenticated;
grant select on public.rd_member to authenticated;
grant select on public.rd_project_member to authenticated;
grant select (
  id, reported_at, occurred_at, reporter, reporter_id, reporter_role,
  project, project_id, part_no, summary, event_detail, category, kind,
  status, blocked_by, next_step, dfmea_refs, spec_refs, task_refs, source
) on public.rd_progress to authenticated;
grant select on public.rd_artifact to authenticated;

drop policy if exists rd_member_select on public.rd_member;
create policy rd_member_select on public.rd_member for select to authenticated
using (id = (select private.current_rd_member_id()) or (select private.is_rd_manager()));

drop policy if exists rd_project_member_select on public.rd_project_member;
create policy rd_project_member_select on public.rd_project_member for select to authenticated
using (
  member_id = (select private.current_rd_member_id())
  or (select private.is_rd_manager())
);

drop policy if exists rd_progress_select on public.rd_progress;
create policy rd_progress_select on public.rd_progress for select to authenticated
using (
  (select private.is_rd_manager())
  or (project_id is not null and (select private.can_read_rd_project(project_id)))
);

drop policy if exists rd_artifact_select on public.rd_artifact;
create policy rd_artifact_select on public.rd_artifact for select to authenticated
using ((select private.can_read_rd_project(project_id)));

create or replace view public.rd_project_overview
with (security_invoker = true)
as
select
  p.id as project_id,
  coalesce(nullif(p.part_no, ''), p.product_name) as project,
  p.product_name as project_name,
  p.stage,
  p.owner,
  latest.id as latest_event_id,
  latest.summary as latest_summary,
  latest.reporter as latest_reporter,
  latest.status as latest_status,
  latest.kind as latest_kind,
  latest.blocked_by as latest_blocked_by,
  latest.next_step as latest_next_step,
  latest.occurred_at as last_activity_at,
  counts.recent_blocker_event_count,
  counts.recent_waiting_event_count,
  counts.recent_event_count
from public.product_project p
left join lateral (
  select r.id, r.summary, r.reporter, r.status, r.kind,
         r.blocked_by, r.next_step, r.occurred_at
  from public.rd_progress r
  where r.project_id = p.id
  order by r.occurred_at desc, r.reported_at desc, r.id desc
  limit 1
) latest on true
left join lateral (
  select
    count(*) filter (
      where r.status = '已阻塞' and r.occurred_at >= now() - interval '7 days'
    ) as recent_blocker_event_count,
    count(*) filter (
      where r.status = '等待' and r.occurred_at >= now() - interval '7 days'
    ) as recent_waiting_event_count,
    count(*) as recent_event_count
  from public.rd_progress r
  where r.project_id = p.id and r.occurred_at >= now() - interval '30 days'
) counts on true
where p.stage is distinct from '停产'
  and (select private.can_read_rd_project(p.id));

grant select on public.rd_project_overview to authenticated;
grant select on public.rd_project_overview to service_role;

create or replace function public.broadcast_rd_progress()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  notification jsonb;
begin
  notification := jsonb_build_object(
    'event_id', new.id,
    'project_id', new.project_id,
    'kind', new.kind,
    'status', new.status,
    'occurred_at', new.occurred_at
  );
  begin
    perform realtime.send(notification, 'progress', 'rd:all', true);
    if new.project_id is not null then
      perform realtime.send(
        notification,
        'progress',
        'rd:project:' || new.project_id::text,
        true
      );
    end if;
  exception when others then
    raise warning 'rd_progress realtime broadcast failed: %', sqlerrm;
  end;
  return new;
end;
$$;

drop trigger if exists rd_progress_broadcast on public.rd_progress;
create trigger rd_progress_broadcast
after insert on public.rd_progress
for each row execute function public.broadcast_rd_progress();

drop policy if exists rd_progress_broadcast_select on realtime.messages;
create policy rd_progress_broadcast_select on realtime.messages
for select to authenticated
using (
  realtime.messages.extension = 'broadcast'
  and (
    ((select realtime.topic()) = 'rd:all' and (select private.is_rd_manager()))
    or (
      (select realtime.topic()) ~ '^rd:project:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      and (select private.can_read_rd_project(
        substring((select realtime.topic()) from 12)::uuid
      ))
    )
  )
);

insert into storage.buckets (id, name, public)
values ('rd-milestones', 'rd-milestones', false)
on conflict (id) do update set public = false;

drop policy if exists rd_milestone_download on storage.objects;
create policy rd_milestone_download on storage.objects
for select to authenticated
using (
  bucket_id = 'rd-milestones'
  and exists (
    select 1
    from public.rd_artifact a
    where a.bucket_id = storage.objects.bucket_id
      and a.object_path = storage.objects.name
      and a.state = 'ready'
      and (select private.can_read_rd_project(a.project_id))
  )
);

commit;
