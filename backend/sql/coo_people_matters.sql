-- Owner-reviewed migration; prepare and rehearse locally, never execute as deployment startup.
begin;

do $$ begin
  if to_regclass('public.coo_open_item') is null then
    raise exception 'Install the existing coo_open_item schema before people/matters';
  end if;
end $$;

create table if not exists public.coo_party (
  id uuid primary key default gen_random_uuid(),
  kind text not null check (kind in ('employee','customer','supplier','organization','service')),
  external_key text not null, display_name text not null, active boolean not null default true,
  source jsonb not null, profile jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(), updated_at timestamptz not null default now(),
  unique(kind,external_key)
);
create table if not exists public.coo_party_identity (
  id uuid primary key default gen_random_uuid(), party_id uuid not null references public.coo_party(id),
  channel text not null check(channel in ('erp','feishu','wecom','email')),
  namespace text not null, external_id text not null, verified_at timestamptz not null, source jsonb not null,
  unique(channel,namespace,external_id)
);
create table if not exists public.coo_matter (
  task_no text primary key references public.harness_task(task_no),
  revision bigint not null default 0 check(revision>=0), task_epoch bigint not null default 0 check(task_epoch>=0),
  evidence_revision bigint not null default 0 check(evidence_revision>=0),
  plan jsonb not null default '{}'::jsonb, last_checked_at timestamptz,
  created_at timestamptz not null default now(), updated_at timestamptz not null default now()
);
create table if not exists public.coo_matter_event (
  id uuid primary key default gen_random_uuid(), task_no text not null references public.coo_matter(task_no),
  operation_id uuid not null unique, schema_version integer not null check(schema_version=1),
  kind text not null, occurred_at timestamptz, recorded_at timestamptz not null default clock_timestamp(),
  actor jsonb not null, source jsonb not null, payload jsonb not null,
  plan_revision bigint not null, task_epoch bigint not null
);
create unique index if not exists coo_matter_event_source on public.coo_matter_event
  (task_no,kind,(source->>'channel'),(source->>'source_id'));
create index if not exists coo_matter_event_page on public.coo_matter_event(task_no,recorded_at,id);
create table if not exists public.coo_matter_verification (
  id uuid primary key default gen_random_uuid(), task_no text not null references public.coo_matter(task_no),
  operation_id uuid not null unique, plan_revision bigint not null, task_epoch bigint not null,
  task_fingerprint text not null, result_task_epoch bigint not null, result_task_fingerprint text not null,
  evidence_fingerprint text not null,
  results jsonb not null, all_met boolean not null, closed boolean not null, summary text not null,
  actor jsonb not null, recorded_at timestamptz not null default clock_timestamp()
);
create index if not exists coo_matter_verification_latest on public.coo_matter_verification(task_no,recorded_at desc,id);
create table if not exists public.coo_matter_operation (
  operation_id uuid primary key, request jsonb not null, result jsonb,
  recorded_at timestamptz not null default clock_timestamp()
);

-- Only the reviewed RPCs mutate these tables, including for service_role.
do $$ declare t text; begin
  foreach t in array array['coo_party','coo_party_identity','coo_matter','coo_matter_event','coo_matter_verification','coo_matter_operation'] loop
    execute format('alter table public.%I enable row level security',t);
    execute format('revoke all on public.%I from public, anon, authenticated, service_role',t);
    execute format('grant select on public.%I to service_role',t);
  end loop;
end $$;

create or replace function public.coo_matter_immutable() returns trigger language plpgsql as $$
begin raise exception 'Matter evidence is append-only' using errcode='22023'; end $$;
drop trigger if exists coo_matter_event_immutable on public.coo_matter_event;
create trigger coo_matter_event_immutable before update or delete on public.coo_matter_event
  for each row execute function public.coo_matter_immutable();
drop trigger if exists coo_matter_verification_immutable on public.coo_matter_verification;
create trigger coo_matter_verification_immutable before update or delete on public.coo_matter_verification
  for each row execute function public.coo_matter_immutable();

create or replace function public.coo_matter_keys(v jsonb, allowed text[], required text[] default '{}')
returns void language plpgsql set search_path=public,pg_temp as $$
begin
  if jsonb_typeof(v) is distinct from 'object' or exists(select 1 from jsonb_object_keys(v) k where not(k=any(allowed)))
     or exists(select 1 from unnest(required) k where not(v ? k)) then
    raise exception 'Invalid matter object fields' using errcode='22023';
  end if;
end $$;
create or replace function public.coo_matter_text(v jsonb, max_length integer default 2000)
returns void language plpgsql set search_path=public,pg_temp as $$
begin
  if jsonb_typeof(v) is distinct from 'string' or length(trim(v#>>'{}'))=0 or length(v#>>'{}')>max_length then
    raise exception 'Invalid matter text' using errcode='22023';
  end if;
end $$;
create or replace function public.coo_matter_time(v jsonb) returns timestamptz language plpgsql
set search_path=public,pg_temp as $$
begin
  perform coo_matter_text(v,80);
  if (v#>>'{}') !~ '(Z|[+-][0-9]{2}:[0-9]{2})$' then
    raise exception 'Timestamp requires timezone' using errcode='22023';
  end if;
  return (v#>>'{}')::timestamptz;
end $$;
create or replace function public.coo_matter_path(v jsonb) returns void language plpgsql
set search_path=public,pg_temp as $$
begin
  if jsonb_typeof(v) is distinct from 'string' or length(v#>>'{}')>500
     or ((v#>>'{}')<>'' and left(v#>>'{}',1)<>'/') or (v#>>'{}') ~ '~([^01]|$)' then
    raise exception 'Field path requires JSON Pointer' using errcode='22023';
  end if;
end $$;
create or replace function public.coo_matter_validate_actor(v jsonb) returns void language plpgsql
set search_path=public,pg_temp as $$
begin
  perform coo_matter_keys(v,array['principal_id','name','email','party_id'],array['principal_id']);
  perform coo_matter_text(v->'principal_id',200);
  if v ? 'name' then perform coo_matter_text(v->'name',200); end if;
  if v ? 'email' then perform coo_matter_text(v->'email',200); end if;
  if v ? 'party_id' and not exists(select 1 from coo_party where id=(v->>'party_id')::uuid and active) then
    raise exception 'Actor party is not active' using errcode='22023';
  end if;
end $$;
create or replace function public.coo_matter_validate_source(v jsonb) returns void language plpgsql
set search_path=public,pg_temp as $$
declare k text;
begin
  perform coo_matter_keys(v,array['channel','source_id','uri','chat_id','actor_id'],array['channel','source_id']);
  if (v->>'channel') is null or (v->>'channel') not in ('erp','feishu','wecom','email','inquiry','system') then
    raise exception 'Invalid evidence channel' using errcode='22023';
  end if;
  perform coo_matter_text(v->'source_id',1000);
  foreach k in array array['uri','chat_id','actor_id'] loop
    if v ? k then perform coo_matter_text(v->k,case when k='uri' then 2000 else 300 end); end if;
  end loop;
end $$;

create or replace function public.coo_matter_task_fingerprint(t jsonb, epoch bigint) returns text
language sql immutable set search_path=public,pg_temp as $$
  select encode(sha256(convert_to(((t-array['updated_at','last_reminded_at','remind_count'])::text || ':' || epoch::text),'UTF8')),'hex')
$$;
create or replace function public.coo_matter_task_changed() returns trigger language plpgsql security definer
set search_path=public,pg_temp as $$
begin
  if (to_jsonb(old)-array['updated_at','last_reminded_at','remind_count']) is distinct from
     (to_jsonb(new)-array['updated_at','last_reminded_at','remind_count']) then
    update coo_matter set task_epoch=task_epoch+1,updated_at=clock_timestamp() where task_no=new.task_no;
  end if;
  return new;
end $$;
drop trigger if exists coo_matter_task_epoch on public.harness_task;
create trigger coo_matter_task_epoch after update on public.harness_task
  for each row execute function public.coo_matter_task_changed();

create or replace function public.coo_matter_operation_begin(op uuid, body jsonb) returns jsonb
language plpgsql set search_path=public,pg_temp as $$
declare r coo_matter_operation%rowtype;
begin
  if op is null or octet_length(body::text)>240000 then raise exception 'Invalid operation' using errcode='22023'; end if;
  insert into coo_matter_operation(operation_id,request) values(op,body) on conflict do nothing;
  select * into r from coo_matter_operation where operation_id=op for update;
  if r.request is distinct from body then raise exception 'Operation id reused with different content' using errcode='22023'; end if;
  return r.result;
end $$;
create or replace function public.coo_matter_replay(v jsonb) returns jsonb language plpgsql
set search_path=public,pg_temp as $$
declare t harness_task%rowtype; m coo_matter%rowtype; f text;
begin
  if v ? 'task_no' then
    select * into t from harness_task where task_no=v->>'task_no';
    select * into m from coo_matter where task_no=t.task_no;
    f:=coo_matter_task_fingerprint(to_jsonb(t),m.task_epoch);
    return v||jsonb_build_object('replayed',true,'current_task',to_jsonb(t),'current_task_fingerprint',f,
      'current',f=v->>'task_fingerprint' and m.revision=(v->>'revision')::bigint);
  end if;
  return v||jsonb_build_object('replayed',true);
end $$;

create or replace function public.coo_matter_validate_plan(v jsonb, task text) returns void
language plpgsql set search_path=public,pg_temp as $$
declare o jsonb; c jsonb; ch jsonb; r jsonb; a text; raw_task harness_task%rowtype;
begin
  perform coo_matter_keys(v,array['schema_version','goal','scope','objects','criteria','roles','dependencies','commitments'],
    array['schema_version','goal','scope','objects','criteria','roles','dependencies','commitments']);
  if v->>'schema_version' is distinct from '1' then raise exception 'Unsupported plan version' using errcode='22023'; end if;
  perform coo_matter_text(v->'goal',4000); perform coo_matter_text(v->'scope',8000);
  foreach a in array array['objects','criteria','roles','dependencies','commitments'] loop
    if jsonb_typeof(v->a) is distinct from 'array' or jsonb_array_length(v->a)>100 then
      raise exception 'Invalid plan array' using errcode='22023';
    end if;
  end loop;
  if jsonb_array_length(v->'criteria')=0 then raise exception 'Empty completion plan' using errcode='22023'; end if;
  foreach a in array array['objects','criteria','commitments'] loop
    if (select count(*) from jsonb_array_elements(v->a)) <>
       (select count(distinct value->>'id') from jsonb_array_elements(v->a)) then
      raise exception 'Duplicate plan id' using errcode='22023';
    end if;
  end loop;
  select * into raw_task from harness_task where task_no=task;
  for o in select value from jsonb_array_elements(v->'objects') loop
    perform coo_matter_keys(o,array['id','kind','label','locator'],array['id','kind','label','locator']);
    perform coo_matter_text(o->'id',100); perform coo_matter_text(o->'label',500); perform coo_matter_text(o->'kind',30);
    if (o->>'kind') not in ('erp','task','feishu','record') or jsonb_typeof(o->'locator') is distinct from 'object' or o->'locator'='{}'::jsonb then
      raise exception 'Invalid plan locator' using errcode='22023';
    end if;
  end loop;
  for c in select value from jsonb_array_elements(v->'criteria') loop
    perform coo_matter_keys(c,array['id','description','scope_quote','object_id','select','checks'],
      array['id','description','scope_quote','object_id','checks']);
    perform coo_matter_text(c->'id',100); perform coo_matter_text(c->'description',2000); perform coo_matter_text(c->'scope_quote',2000);
    if strpos(concat_ws(E'\n',raw_task.title,raw_task.detail,raw_task.ref),c->>'scope_quote')=0 then
      raise exception 'Criterion scope quote is not in the original task' using errcode='22023';
    end if;
    if not exists(select 1 from jsonb_array_elements(v->'objects') x where x->>'id'=c->>'object_id') then
      raise exception 'Unknown criterion object' using errcode='22023';
    end if;
    if c ? 'select' then
      perform coo_matter_keys(c->'select',array['path','match'],array['path','match']);
      perform coo_matter_path(c->'select'->'path');
      if jsonb_typeof(c->'select'->'match') is distinct from 'object' or c->'select'->'match'='{}'::jsonb then
        raise exception 'Invalid object selection' using errcode='22023';
      end if;
    end if;
    if jsonb_typeof(c->'checks') is distinct from 'array' or jsonb_array_length(c->'checks') not between 1 and 100 then
      raise exception 'Concrete checks required' using errcode='22023';
    end if;
    for ch in select value from jsonb_array_elements(c->'checks') loop
      perform coo_matter_keys(ch,array['path','operator','expected'],array['path','operator']); perform coo_matter_path(ch->'path');
      if ch->>'operator' not in ('eq','gte','lte','exists','in') or ch->>'operator' is null
         or (ch->>'operator'<>'exists' and not(ch ? 'expected'))
         or (ch->>'operator' in ('gte','lte') and jsonb_typeof(ch->'expected') is distinct from 'number')
         or (ch->>'operator'='in' and jsonb_typeof(ch->'expected') is distinct from 'array') then
        raise exception 'Invalid criterion comparison' using errcode='22023';
      end if;
    end loop;
  end loop;
  if (select count(*) from jsonb_array_elements(v->'roles')) <>
     (select count(distinct (value->>'party_id',value->>'role')) from jsonb_array_elements(v->'roles')) then
    raise exception 'Duplicate role' using errcode='22023';
  end if;
  for r in select value from jsonb_array_elements(v->'roles') loop
    perform coo_matter_keys(r,array['party_id','role'],array['party_id','role']);
    if r->>'role' not in ('owner','requester','participant','reviewer','supplier','customer') or r->>'role' is null
       or not exists(select 1 from coo_party where id=(r->>'party_id')::uuid and active) then
      raise exception 'Invalid role party' using errcode='22023';
    end if;
  end loop;
  if (select count(*) from jsonb_array_elements(v->'dependencies')) <>
     (select count(distinct value) from jsonb_array_elements(v->'dependencies')) then
    raise exception 'Duplicate dependency' using errcode='22023';
  end if;
  for r in select value from jsonb_array_elements(v->'dependencies') loop
    if jsonb_typeof(r) is distinct from 'string' or r#>>'{}'=task
       or not exists(select 1 from harness_task where task_no=r#>>'{}') then
      raise exception 'Invalid task dependency' using errcode='22023';
    end if;
  end loop;
  for r in select value from jsonb_array_elements(v->'commitments') loop
    perform coo_matter_keys(r,array['id','party_id','description','due_at','source_event_id','state'],
      array['id','party_id','description','source_event_id','state']);
    perform coo_matter_text(r->'id',100); perform coo_matter_text(r->'description',2000);
    if r->>'state' not in ('open','fulfilled','cancelled') or r->>'state' is null
       or not exists(select 1 from coo_party where id=(r->>'party_id')::uuid and active)
       or not exists(select 1 from coo_matter_event where id=(r->>'source_event_id')::uuid and task_no=task) then
      raise exception 'Invalid sourced commitment' using errcode='22023';
    end if;
    if r ? 'due_at' and r->'due_at'<>'null'::jsonb then perform coo_matter_time(r->'due_at'); end if;
  end loop;
end $$;

create or replace function public.coo_matter_view(p_task_no text,p_event_offset integer,p_event_limit integer)
returns jsonb language plpgsql set search_path=public,pg_temp as $$
declare t harness_task%rowtype; m coo_matter%rowtype; f text; ev jsonb; parties jsonb; ver jsonb; total bigint;
begin
  select * into t from harness_task where task_no=p_task_no;
  select * into m from coo_matter where task_no=p_task_no;
  if not found then
    m.task_no:=p_task_no; m.revision:=0; m.task_epoch:=0; m.evidence_revision:=0; m.plan:='{}'::jsonb;
  end if;
  f:=coo_matter_task_fingerprint(to_jsonb(t),m.task_epoch);
  select count(*) into total from coo_matter_event where task_no=p_task_no;
  select coalesce(jsonb_agg(to_jsonb(page) order by page.recorded_at,page.id),'[]'::jsonb) into ev from
    (select * from coo_matter_event where task_no=p_task_no order by recorded_at,id offset p_event_offset limit p_event_limit) page;
  select coalesce(jsonb_agg(to_jsonb(p)||jsonb_build_object('identities',
    (select coalesce(jsonb_agg(to_jsonb(i) order by i.channel,i.namespace,i.external_id),'[]'::jsonb) from coo_party_identity i where i.party_id=p.id))),'[]'::jsonb)
    into parties from coo_party p where p.id in
      (select (x->>'party_id')::uuid from jsonb_array_elements(coalesce(m.plan->'roles','[]'::jsonb)) x
       union select (x->>'party_id')::uuid from jsonb_array_elements(coalesce(m.plan->'commitments','[]'::jsonb)) x);
  select to_jsonb(v)||jsonb_build_object('current',v.plan_revision=m.revision and v.result_task_epoch=m.task_epoch and v.result_task_fingerprint=f)
    into ver from coo_matter_verification v where v.task_no=p_task_no order by v.recorded_at desc,v.id desc limit 1;
  return jsonb_build_object('success',true,'task',to_jsonb(t),'matter',to_jsonb(m),'task_fingerprint',f,
    'events',ev,'event_total',total,'next_event_offset',case when p_event_offset+jsonb_array_length(ev)<total then p_event_offset+jsonb_array_length(ev) else null end,
    'parties',parties,'latest_verification',ver);
end $$;

create or replace function public.coo_matter_context(p_task_no text,p_event_offset integer default 0,p_event_limit integer default 50)
returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
begin
  if p_event_offset is null or p_event_offset<0 or p_event_limit is null or p_event_limit not between 1 and 200 then
    raise exception 'Invalid event page' using errcode='22023';
  end if;
  perform 1 from harness_task where task_no=p_task_no;
  if not found then raise exception 'Original ERP task not found' using errcode='P0002'; end if;
  return coo_matter_view(p_task_no,p_event_offset,p_event_limit);
end $$;

create or replace function public.coo_matter_summaries(p_task_nos jsonb,p_initialize boolean default true) returns jsonb
language plpgsql security definer set search_path=public,pg_temp as $$
declare n text; result jsonb:='[]'::jsonb;
begin
  if p_initialize is null or jsonb_typeof(p_task_nos) is distinct from 'array' or jsonb_array_length(p_task_nos)>500 or
     (select count(*) from jsonb_array_elements(p_task_nos))<>(select count(distinct value) from jsonb_array_elements(p_task_nos)) then
    raise exception 'Invalid task batch' using errcode='22023';
  end if;
  for n in select value#>>'{}' from jsonb_array_elements(p_task_nos) order by value#>>'{}' loop
    if n !~ '^T-[0-9]{8}-[0-9]+$' then raise exception 'Invalid task number' using errcode='22023'; end if;
    if p_initialize then
      perform 1 from harness_task where task_no=n for update;
      if not found then raise exception 'Original ERP task not found' using errcode='P0002'; end if;
      insert into coo_matter(task_no) values(n) on conflict do nothing;
    else
      perform coo_matter_context(n,0,1);
    end if;
    result:=result||jsonb_build_array((coo_matter_view(n,0,1)-array['events','parties','event_total','next_event_offset','success'])||jsonb_build_object('task_no',n));
  end loop;
  return jsonb_build_object('success',true,'items',result);
end $$;

create or replace function public.coo_matter_save_plan(p_task_no text,p_plan jsonb,p_expected_revision bigint,
  p_expected_task_fingerprint text,p_actor jsonb,p_operation_id uuid) returns jsonb
language plpgsql security definer set search_path=public,pg_temp as $$
declare t harness_task%rowtype; m coo_matter%rowtype; output jsonb; previous jsonb; f text;
begin
  perform coo_matter_validate_actor(p_actor);
  previous:=coo_matter_operation_begin(p_operation_id,jsonb_build_object('op','plan','task_no',p_task_no,'plan',p_plan,
    'revision',p_expected_revision,'fingerprint',p_expected_task_fingerprint,'actor',p_actor));
  if previous is not null then return coo_matter_replay(previous); end if;
  select * into t from harness_task where task_no=p_task_no for update;
  if not found then raise exception 'Original task not found' using errcode='P0002'; end if;
  insert into coo_matter(task_no) values(p_task_no) on conflict do nothing;
  select * into m from coo_matter where task_no=p_task_no for update;
  f:=coo_matter_task_fingerprint(to_jsonb(t),m.task_epoch);
  if m.revision is distinct from p_expected_revision or f is distinct from p_expected_task_fingerprint then
    raise exception 'Matter plan or task changed' using errcode='PT409';
  end if;
  perform coo_matter_validate_plan(p_plan,p_task_no);
  if m.plan is distinct from p_plan then
    if t.status not in ('open','proposed') and not(t.status='done' and m.revision=0) then
      raise exception 'Reopen task before changing its plan' using errcode='22023';
    end if;
    update coo_matter set plan=p_plan,revision=revision+1,updated_at=clock_timestamp() where task_no=p_task_no returning * into m;
  end if;
  insert into coo_matter_event(task_no,operation_id,schema_version,kind,actor,source,payload,plan_revision,task_epoch)
    values(p_task_no,p_operation_id,1,'plan_saved',p_actor,jsonb_build_object('channel','system','source_id',p_operation_id),
      jsonb_build_object('revision',m.revision,'plan',p_plan),m.revision,m.task_epoch);
  output:=jsonb_build_object('success',true,'task_no',p_task_no,'revision',m.revision,'task_fingerprint',f,'matter',to_jsonb(m));
  update coo_matter_operation set result=output where operation_id=p_operation_id;
  return output;
end $$;

create or replace function public.coo_matter_append_event(p_task_no text,p_event jsonb,p_actor jsonb,p_operation_id uuid,p_trusted boolean default false)
returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare t harness_task%rowtype; m coo_matter%rowtype; previous jsonb; output jsonb; e coo_matter_event%rowtype; at timestamptz; f text;
begin
  perform coo_matter_validate_actor(p_actor);
  perform coo_matter_keys(p_event,array['schema_version','kind','occurred_at','source','payload'],array['schema_version','kind','occurred_at','source','payload']);
  perform coo_matter_validate_source(p_event->'source');
  perform coo_matter_text(p_event->'kind',64);
  if p_event->>'schema_version' is distinct from '1' or p_event->>'kind' !~ '^[a-z][a-z0-9_]{0,63}$'
    or p_event->>'kind' in ('verification','plan_saved') or p_trusted is null
    or ((p_event->>'kind'='trusted_observation') is distinct from p_trusted)
    or jsonb_typeof(p_event->'payload') is distinct from 'object' then
    raise exception 'Invalid or reserved event kind' using errcode='22023';
  end if;
  if p_event->'occurred_at'<>'null'::jsonb then at:=coo_matter_time(p_event->'occurred_at'); end if;
  previous:=coo_matter_operation_begin(p_operation_id,jsonb_build_object('op','event','task_no',p_task_no,'event',p_event,'actor',p_actor,'trusted',p_trusted));
  if previous is not null then return coo_matter_replay(previous); end if;
  select * into t from harness_task where task_no=p_task_no for update;
  if not found then raise exception 'Original task not found' using errcode='P0002'; end if;
  insert into coo_matter(task_no) values(p_task_no) on conflict do nothing;
  select * into m from coo_matter where task_no=p_task_no for update;
  f:=coo_matter_task_fingerprint(to_jsonb(t),m.task_epoch);
  if p_trusted then
    perform coo_matter_keys(p_event->'payload',array['object_id','task_fingerprint','observation'],array['object_id','task_fingerprint','observation']);
    if p_event->'payload'->>'task_fingerprint' is distinct from f or not exists
      (select 1 from jsonb_array_elements(coalesce(m.plan->'objects','[]'::jsonb)) x where x->>'id'=p_event->'payload'->>'object_id') then
      raise exception 'Observation does not match current task and plan object' using errcode='PT409';
    end if;
  end if;
  select * into e from coo_matter_event where task_no=p_task_no and kind=p_event->>'kind'
    and source->>'channel'=p_event->'source'->>'channel' and source->>'source_id'=p_event->'source'->>'source_id';
  if found then
    if e.source is distinct from p_event->'source' or e.payload is distinct from p_event->'payload' or
       e.occurred_at is distinct from at or e.actor is distinct from p_actor then
      raise exception 'Source event reused with different content' using errcode='22023';
    end if;
  else
    insert into coo_matter_event(task_no,operation_id,schema_version,kind,occurred_at,actor,source,payload,plan_revision,task_epoch)
      values(p_task_no,p_operation_id,1,p_event->>'kind',at,p_actor,p_event->'source',p_event->'payload',m.revision,m.task_epoch) returning * into e;
    if not p_trusted then
      update coo_matter set evidence_revision=evidence_revision+1,updated_at=clock_timestamp() where task_no=p_task_no returning * into m;
    end if;
  end if;
  output:=jsonb_build_object('success',true,'task_no',p_task_no,'revision',m.revision,'task_fingerprint',f,'event',to_jsonb(e));
  update coo_matter_operation set result=output where operation_id=p_operation_id;
  return output;
end $$;

-- Only the trusted server verifier calls this RPC; ordinary message tools cannot attest results.
create or replace function public.coo_matter_verify(p_task_no text,p_verification jsonb,p_expected_revision bigint,
  p_expected_task_fingerprint text,p_actor jsonb,p_operation_id uuid,p_close boolean default false) returns jsonb
language plpgsql security definer set search_path=public,pg_temp as $$
declare t harness_task%rowtype; m coo_matter%rowtype; previous jsonb; output jsonb; f text; after_f text;
  r jsonb; c jsonb; refs jsonb; e coo_matter_event%rowtype; v coo_matter_verification%rowtype; matched boolean; all_met boolean:=true; did_close boolean:=false;
  legacy public.coo_open_item%rowtype; legacy_closed_count integer:=0;
begin
  perform coo_matter_validate_actor(p_actor);
  perform coo_matter_keys(p_verification,array['schema_version','task_epoch','results','summary','evidence_fingerprint'],array['schema_version','task_epoch','results','summary','evidence_fingerprint']);
  perform coo_matter_text(p_verification->'summary',4000);
  if p_verification->>'schema_version' is distinct from '1' or p_verification->>'task_epoch' !~ '^[0-9]+$'
     or (p_verification->>'evidence_fingerprint') is null or p_verification->>'evidence_fingerprint' !~ '^[a-f0-9]{64}$'
     or jsonb_typeof(p_verification->'results') is distinct from 'array' or p_close is null then
    raise exception 'Invalid verification' using errcode='22023';
  end if;
  previous:=coo_matter_operation_begin(p_operation_id,jsonb_build_object('op','verify','task_no',p_task_no,'verification',p_verification,
    'revision',p_expected_revision,'fingerprint',p_expected_task_fingerprint,'actor',p_actor,'close',p_close));
  if previous is not null then return coo_matter_replay(previous); end if;
  select * into t from harness_task where task_no=p_task_no for update;
  if not found then raise exception 'Original task not found' using errcode='P0002'; end if;
  insert into coo_matter(task_no) values(p_task_no) on conflict do nothing;
  select * into m from coo_matter where task_no=p_task_no for update;
  f:=coo_matter_task_fingerprint(to_jsonb(t),m.task_epoch);
  if m.revision is distinct from p_expected_revision or f is distinct from p_expected_task_fingerprint or
     m.task_epoch is distinct from (p_verification->>'task_epoch')::bigint then
    raise exception 'Verification plan or task changed' using errcode='PT409';
  end if;
  if m.revision=0 or jsonb_array_length(coalesce(m.plan->'criteria','[]'::jsonb))=0 then
    raise exception 'No completion criteria' using errcode='22023';
  end if;
  if (select count(*) from jsonb_array_elements(p_verification->'results')) <>
       (select count(*) from jsonb_array_elements(m.plan->'criteria')) or
     (select count(*) from jsonb_array_elements(p_verification->'results')) <>
       (select count(distinct value->>'criterion_id') from jsonb_array_elements(p_verification->'results')) then
    raise exception 'Verification must cover every criterion exactly once' using errcode='22023';
  end if;
  for r in select value from jsonb_array_elements(p_verification->'results') loop
    perform coo_matter_keys(r,array['criterion_id','result','source_event_ids','note'],array['criterion_id','result','source_event_ids','note']);
    perform coo_matter_text(r->'note',2000);
    select value into c from jsonb_array_elements(m.plan->'criteria') where value->>'id'=r->>'criterion_id';
    if c is null or r->>'result' not in ('met','not_met','unknown') or r->>'result' is null
       or jsonb_typeof(r->'source_event_ids') is distinct from 'array' or jsonb_array_length(r->'source_event_ids')>100 then
      raise exception 'Invalid criterion output' using errcode='22023';
    end if;
    if (select count(*) from jsonb_array_elements(r->'source_event_ids')) <>
       (select count(distinct value) from jsonb_array_elements(r->'source_event_ids')) then
      raise exception 'Duplicate verification evidence' using errcode='22023';
    end if;
    matched:=false;
    for refs in select value from jsonb_array_elements(r->'source_event_ids') loop
      select * into e from coo_matter_event where id=(refs#>>'{}')::uuid and task_no=p_task_no;
      if not found then raise exception 'Evidence event does not belong to this matter' using errcode='22023'; end if;
      if e.kind='trusted_observation' and e.plan_revision=m.revision and e.task_epoch=m.task_epoch
         and e.payload->>'task_fingerprint'=f and e.payload->>'object_id'=c->>'object_id' then matched:=true; end if;
    end loop;
    if r->>'result'='met' and not matched then raise exception 'Met criterion lacks current trusted observation' using errcode='22023'; end if;
    all_met:=all_met and r->>'result'='met';
  end loop;
  if p_close and all_met then
    if t.status in ('open','proposed') then
      update harness_task set status='done',done_at=clock_timestamp(),done_note=left(p_verification->>'summary',500),updated_at=clock_timestamp()
        where task_no=p_task_no returning * into t;
      did_close:=true;
    elsif t.status='done' then did_close:=true;
    else raise exception 'A dropped task cannot be completed' using errcode='22023'; end if;
  end if;
  update coo_matter set last_checked_at=clock_timestamp() where task_no=p_task_no;
  select task_epoch into m.task_epoch from coo_matter where task_no=p_task_no;
  after_f:=coo_matter_task_fingerprint(to_jsonb(t),m.task_epoch);
  insert into coo_matter_verification(task_no,operation_id,plan_revision,task_epoch,task_fingerprint,result_task_epoch,result_task_fingerprint,
    evidence_fingerprint,results,all_met,closed,summary,actor)
    values(p_task_no,p_operation_id,m.revision,(p_verification->>'task_epoch')::bigint,f,m.task_epoch,after_f,p_verification->>'evidence_fingerprint',p_verification->'results',all_met,did_close,p_verification->>'summary',p_actor)
    returning * into v;
  if did_close then
    for legacy in select * from coo_open_item where ref=p_task_no and state in ('open','promised','waiting') order by id for update loop
      if jsonb_typeof(legacy.history) is distinct from 'array' then
        raise exception 'Legacy follow-up history is malformed' using errcode='22023';
      end if;
      update coo_open_item set state='closed',next_nudge_at=null,closed_at=v.recorded_at,
        close_reason='业务完成条件已核验（verification '||v.id::text||'）',updated_at=v.recorded_at,
        history=history||jsonb_build_array(jsonb_build_object('at',v.recorded_at,'kind','matter_verified_close',
          'by',p_actor->>'principal_id','verification_id',v.id,'ref',p_task_no)) where id=legacy.id;
      legacy_closed_count:=legacy_closed_count+1;
    end loop;
  end if;
  insert into coo_matter_event(task_no,operation_id,schema_version,kind,actor,source,payload,plan_revision,task_epoch)
    values(p_task_no,p_operation_id,1,'verification',p_actor,jsonb_build_object('channel','system','source_id',p_operation_id),
      jsonb_build_object('verification_id',v.id,'all_met',all_met,'closed',did_close,'legacy_closed_count',legacy_closed_count),m.revision,m.task_epoch);
  output:=jsonb_build_object('success',true,'task_no',p_task_no,'revision',m.revision,'task_fingerprint',after_f,'task',to_jsonb(t),'verification',to_jsonb(v),'legacy_closed_count',legacy_closed_count);
  update coo_matter_operation set result=output where operation_id=p_operation_id;
  return output;
end $$;

create or replace function public.coo_matter_upsert_party(p_party jsonb,p_identities jsonb,p_actor jsonb,p_operation_id uuid)
returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare previous jsonb; output jsonb; p coo_party%rowtype; i jsonb; linked coo_party_identity%rowtype; s jsonb; new_profile jsonb;
begin
  perform coo_matter_validate_actor(p_actor);
  perform coo_matter_keys(p_party,array['id','kind','external_key','display_name','active','source','profile'],array['kind','external_key','display_name','source']);
  if p_party->>'kind' not in ('employee','customer','supplier','organization','service') or p_party->>'kind' is null
     or (p_party ? 'active' and jsonb_typeof(p_party->'active') is distinct from 'boolean') then
    raise exception 'Invalid party' using errcode='22023';
  end if;
  perform coo_matter_text(p_party->'external_key',300); perform coo_matter_text(p_party->'display_name',300);
  s:=p_party->'source'; perform coo_matter_keys(s,array['system','record_id','verified_at'],array['system','record_id','verified_at']);
  if s->>'system' not in ('directory','md_customer','md_supplier','service') or s->>'system' is null then
    raise exception 'Party requires trusted master source' using errcode='22023';
  end if;
  perform coo_matter_text(s->'record_id',300); perform coo_matter_time(s->'verified_at');
  new_profile:=coalesce(p_party->'profile','{}'::jsonb);
  perform coo_matter_keys(new_profile,array['roles','job_title','responsibilities','organization_id']);
  if new_profile ? 'roles' then
    if jsonb_typeof(new_profile->'roles') is distinct from 'array' or jsonb_array_length(new_profile->'roles')>100 or
       (select count(*) from jsonb_array_elements(new_profile->'roles'))<>(select count(distinct value) from jsonb_array_elements(new_profile->'roles')) then
      raise exception 'Invalid profile roles' using errcode='22023';
    end if;
    for i in select value from jsonb_array_elements(new_profile->'roles') loop perform coo_matter_text(i,100); end loop;
  end if;
  if new_profile ? 'job_title' then perform coo_matter_text(new_profile->'job_title',300); end if;
  if new_profile ? 'responsibilities' then perform coo_matter_text(new_profile->'responsibilities',8000); end if;
  if new_profile ? 'organization_id' and not exists(select 1 from coo_party where id=(new_profile->>'organization_id')::uuid and kind in ('organization','customer','supplier')) then
    raise exception 'Unknown organization party' using errcode='22023';
  end if;
  if jsonb_typeof(p_identities) is distinct from 'array' or jsonb_array_length(p_identities)>100 or
    (select count(*) from jsonb_array_elements(p_identities)) <>
    (select count(distinct (value->>'channel',value->>'namespace',value->>'external_id')) from jsonb_array_elements(p_identities)) then
    raise exception 'Invalid identity collection' using errcode='22023';
  end if;
  previous:=coo_matter_operation_begin(p_operation_id,jsonb_build_object('op','party','party',p_party,'identities',p_identities,'actor',p_actor));
  if previous is not null then return coo_matter_replay(previous); end if;
  select * into p from coo_party where kind=p_party->>'kind' and external_key=p_party->>'external_key' for update;
  if found then
    if p_party ? 'id' and p.id<>(p_party->>'id')::uuid then raise exception 'Party id conflict' using errcode='22023'; end if;
    update coo_party set display_name=p_party->>'display_name',active=case when p_party ? 'active' then (p_party->>'active')::boolean else p.active end,
      source=s,profile=p.profile||new_profile,updated_at=clock_timestamp()
      where id=p.id returning * into p;
  else
    insert into coo_party(id,kind,external_key,display_name,active,source,profile)
      values(coalesce((p_party->>'id')::uuid,gen_random_uuid()),p_party->>'kind',p_party->>'external_key',p_party->>'display_name',coalesce((p_party->>'active')::boolean,true),s,new_profile) returning * into p;
  end if;
  for i in select value from jsonb_array_elements(p_identities) order by value->>'channel',value->>'namespace',value->>'external_id' loop
    perform coo_matter_keys(i,array['channel','namespace','external_id','verified_at','source'],array['channel','namespace','external_id','verified_at','source']);
    if i->>'channel' not in ('erp','feishu','wecom','email') or i->>'channel' is null then raise exception 'Invalid identity channel' using errcode='22023'; end if;
    perform coo_matter_text(i->'namespace',300); perform coo_matter_text(i->'external_id',500); perform coo_matter_time(i->'verified_at');
    perform coo_matter_keys(i->'source',array['system','record_id'],array['system','record_id']);
    if i->'source'->>'system' not in ('directory','md_customer','md_supplier','service') or i->'source'->>'system' is null then
      raise exception 'Identity requires trusted master source' using errcode='22023'; end if;
    perform coo_matter_text(i->'source'->'record_id',300);
    select * into linked from coo_party_identity where channel=i->>'channel' and namespace=i->>'namespace' and external_id=i->>'external_id' for update;
    if found then
      if linked.party_id<>p.id then raise exception 'Channel identity already belongs to another party' using errcode='22023'; end if;
      update coo_party_identity set verified_at=coo_matter_time(i->'verified_at'),source=i->'source' where id=linked.id;
    else
      insert into coo_party_identity(party_id,channel,namespace,external_id,verified_at,source)
        values(p.id,i->>'channel',i->>'namespace',i->>'external_id',coo_matter_time(i->'verified_at'),i->'source');
    end if;
  end loop;
  output:=jsonb_build_object('success',true,'party',to_jsonb(p),'identities',
    (select coalesce(jsonb_agg(to_jsonb(x) order by channel,namespace,external_id),'[]'::jsonb) from coo_party_identity x where party_id=p.id));
  update coo_matter_operation set result=output where operation_id=p_operation_id;
  return output;
end $$;

-- Helpers are not public RPCs; only the reviewed outer functions can reach them.
do $$ declare f record; begin
  for f in select p.oid::regprocedure sig,p.proname from pg_proc p join pg_namespace n on n.oid=p.pronamespace
    where n.nspname='public' and p.proname like 'coo_matter_%' loop
    execute format('revoke all on function %s from public, anon, authenticated, service_role',f.sig);
    if f.proname in ('coo_matter_context','coo_matter_summaries','coo_matter_save_plan','coo_matter_append_event','coo_matter_verify','coo_matter_upsert_party') then
      execute format('grant execute on function %s to service_role',f.sig);
    end if;
  end loop;
end $$;
notify pgrst, 'reload schema';
commit;
