-- Owner-installed supplier consolidations. Original purchase and receipt rows are not rewritten.
begin;
create table if not exists public.po_replan (
 id uuid not null,
 version integer not null check(version>0),
 active boolean not null default true,
 source_label text not null,
 source_sha256 text not null check(source_sha256 ~ '^[0-9a-f]{64}$'),
 source_date date not null,
 supplier_rid text not null,
 supplier_name text not null,
 covered_orders jsonb not null check(jsonb_typeof(covered_orders)='array'),
 lines jsonb not null check(jsonb_typeof(lines)='array'),
 created_by text not null,
 created_at timestamptz not null default now(),
 superseded_at timestamptz,
 operation_id uuid not null unique,
 request_json jsonb not null,
 primary key(id,version)
);
create unique index if not exists po_replan_one_active on public.po_replan(id) where active;
alter table public.po_replan enable row level security;
revoke all on public.po_replan from public,anon,authenticated;
grant select,insert,update on public.po_replan to service_role;

create or replace function public.replace_po_replan(
 p_id uuid,p_expected_version integer,p_operation_id uuid,p_payload jsonb,p_actor text
) returns jsonb language plpgsql security definer set search_path=public as $$
declare
 prior public.po_replan;
 current_plan public.po_replan;
 saved public.po_replan;
 next_version integer;
 request_value jsonb;
begin
 if p_id is null or p_operation_id is null or nullif(trim(p_actor),'') is null
    or jsonb_typeof(p_payload) is distinct from 'object'
    or p_payload->>'id' is distinct from p_id::text
    or coalesce(p_payload->>'source_sha256','') !~ '^[0-9a-f]{64}$'
    or nullif(trim(p_payload->>'source_label'),'') is null
    or nullif(trim(p_payload->>'supplier_rid'),'') is null
    or nullif(trim(p_payload->>'supplier_name'),'') is null
    or jsonb_typeof(p_payload->'covered_orders') is distinct from 'array'
    or jsonb_typeof(p_payload->'lines') is distinct from 'array'
    or jsonb_array_length(p_payload->'covered_orders') not between 1 and 5000
    or jsonb_array_length(p_payload->'lines') not between 1 and 2000
    or (p_expected_version is not null and p_expected_version<=0) then
  raise exception using errcode='22023',message='采购重排参数不完整或无效';
 end if;
 if exists(select 1 from jsonb_array_elements(p_payload->'covered_orders') c
           where nullif(c->>'po_record_id','') is null or nullif(c->>'subitem_record_id','') is null
              or c->>'zb' !~ '^ZBR?-[0-9]{6}$'
              or jsonb_typeof(c->'baseline_received') is distinct from 'number'
              or (c->>'baseline_received')::numeric<0)
    or exists(select 1 from jsonb_array_elements(p_payload->'covered_orders') c
              group by c->>'po_record_id',c->>'subitem_record_id' having count(*)>1)
    or exists(select 1 from jsonb_array_elements(p_payload->'lines') l
              group by l->>'id' having count(*)>1)
    or exists(select 1 from jsonb_array_elements(p_payload->'lines') l
              group by l->>'source_row' having count(*)>1) then
  raise exception using errcode='22023',message='采购重排覆盖行无效或重复';
 end if;
 if exists(select 1 from jsonb_array_elements(p_payload->'lines') l
   where nullif(l->>'id','') is null or nullif(l->>'unit','') is null
      or (l->>'source_row')::integer<=0
      or jsonb_typeof(l->'qty') is distinct from 'number' or (l->>'qty')::numeric<=0
      or jsonb_typeof(l->'baseline_consumed_qty') is distinct from 'number'
      or (l->>'baseline_consumed_qty')::numeric not between 0 and (l->>'qty')::numeric
      or jsonb_typeof(l->'scheduled') is distinct from 'array'
      or jsonb_typeof(l->'kingdee_order_nos') is distinct from 'array'
      or jsonb_array_length(l->'kingdee_order_nos')>20
      or exists(select 1 from jsonb_array_elements(l->'kingdee_order_nos') n where jsonb_typeof(n)<>'string')
      or jsonb_array_length(l->'kingdee_order_nos')<>(
          select count(distinct n) from jsonb_array_elements_text(l->'kingdee_order_nos') n)
      or exists(select 1 from jsonb_array_elements_text(l->'kingdee_order_nos') n
                where n !~ '^CGDD-[0-9]{6}-[0-9]{6}$')
      or (select coalesce(sum((b->>'qty')::numeric),0) from jsonb_array_elements(l->'scheduled') b)>(l->>'qty')::numeric
      or exists(select 1 from jsonb_array_elements(l->'scheduled') b
                where jsonb_typeof(b->'qty') is distinct from 'number' or (b->>'qty')::numeric<=0
                   or b->>'precision' not in('day','month','undated')
                   or (b->>'precision'='undated' and b->'due_ms'<>'null'::jsonb)
                   or (b->'due_ms'<>'null'::jsonb and (jsonb_typeof(b->'due_ms')<>'number' or (b->>'due_ms')::numeric<0)))
      or not exists(select 1 from jsonb_array_elements(p_payload->'covered_orders') c
                    where c->>'subitem_record_id'=l->>'subitem_record_id' and c->>'zb'=l->>'zb'))
    or exists(select 1 from jsonb_array_elements(p_payload->'covered_orders') c
      where not exists(select 1 from jsonb_array_elements(p_payload->'lines') l
                       where l->>'subitem_record_id'=c->>'subitem_record_id' and l->>'zb'=c->>'zb')) then
  raise exception using errcode='22023',message='采购重排物料、数量或分批交期不一致';
 end if;
 request_value=jsonb_build_object('id',p_id,'expected_version',p_expected_version,'payload',p_payload,'actor',p_actor);
 perform pg_advisory_xact_lock(hashtextextended('po-replan-active',0));
 select * into prior from public.po_replan where operation_id=p_operation_id;
 if found then
  if prior.request_json is distinct from request_value then
   raise exception using errcode='40001',message='同一操作ID不能用于不同采购重排';
  end if;
  return to_jsonb(prior)-'request_json'||jsonb_build_object('reused',true);
 end if;
 select * into current_plan from public.po_replan where id=p_id and active for update;
 if (p_expected_version is null and found) or
    (p_expected_version is not null and (not found or current_plan.version<>p_expected_version)) then
  raise exception using errcode='40001',message='采购重排计划版本已变化，请刷新后重试';
 end if;
 if exists(select 1 from public.po_replan other,jsonb_array_elements(other.covered_orders) old,
                        jsonb_array_elements(p_payload->'covered_orders') incoming
           where other.active and other.id<>p_id
             and old->>'po_record_id'=incoming->>'po_record_id'
             and old->>'subitem_record_id'=incoming->>'subitem_record_id') then
  raise exception using errcode='40001',message='该旧采购物料行已被其他有效重排计划覆盖';
 end if;
 select coalesce(max(version),0)+1 into next_version from public.po_replan where id=p_id;
 update public.po_replan set active=false,superseded_at=now() where id=p_id and active;
 insert into public.po_replan(id,version,source_label,source_sha256,source_date,supplier_rid,supplier_name,
       covered_orders,lines,created_by,operation_id,request_json)
 values(p_id,next_version,p_payload->>'source_label',p_payload->>'source_sha256',(p_payload->>'source_date')::date,
        p_payload->>'supplier_rid',p_payload->>'supplier_name',p_payload->'covered_orders',p_payload->'lines',
        p_actor,p_operation_id,request_value) returning * into saved;
 return to_jsonb(saved)-'request_json'||jsonb_build_object('reused',false);
end;
$$;
revoke all on function public.replace_po_replan(uuid,integer,uuid,jsonb,text) from public,anon,authenticated;
grant execute on function public.replace_po_replan(uuid,integer,uuid,jsonb,text) to service_role;
notify pgrst,'reload schema';
commit;
