-- Owner-reviewed migration only. Do not execute during code preparation.
-- Installs one atomic CAS commit for ERP rows and their reverse links.
begin;

create table if not exists public.erp_record_operation (
  operation_id uuid primary key,
  request_hash text not null,
  result jsonb,
  created_at timestamptz not null default now()
);
alter table public.erp_record_operation enable row level security;
revoke all on public.erp_record_operation from public, anon, authenticated;
grant select, insert, update on public.erp_record_operation to service_role;

create or replace function public.erp_apply_record_batch(p_operation_id uuid, p_changes jsonb)
returns jsonb language plpgsql set search_path = public, pg_temp as $$
declare
  c jsonb;
  old_row public.erp_record%rowtype;
  operation public.erp_record_operation%rowtype;
  output jsonb;
  wanted_hash text := md5(p_changes::text);
begin
  if jsonb_typeof(p_changes) is distinct from 'array' then
    raise exception 'ERP changes must be an array' using errcode = '22023';
  end if;
  -- A no-write capability probe lets the application fail before allocating IDs.
  if jsonb_array_length(p_changes) = 0 then
    return jsonb_build_object('applied', 0, 'records', '[]'::jsonb);
  end if;
  if (select count(*) from jsonb_array_elements(p_changes)) <>
     (select count(distinct (value->>'table_id', value->>'record_id')) from jsonb_array_elements(p_changes)) then
    raise exception 'Duplicate ERP record identity' using errcode = '22023';
  end if;
  insert into public.erp_record_operation(operation_id, request_hash)
    values (p_operation_id, wanted_hash) on conflict do nothing;
  select * into operation from public.erp_record_operation where operation_id = p_operation_id for update;
  if operation.request_hash <> wanted_hash then
    raise exception 'ERP operation id reused with another payload' using errcode = '22023';
  end if;
  if operation.result is not null then
    return operation.result;
  end if;

  -- Lock existing rows in a stable order, validate the whole batch, then write.
  for c in select value from jsonb_array_elements(p_changes)
           order by value->>'table_id', value->>'record_id'
  loop
    if not exists(select 1 from public.erp_table where table_id = c->>'table_id' and local) then
      raise exception 'ERP table is not locally writable' using errcode = '22023';
    end if;
    if jsonb_typeof(c->'row'->'fields') is distinct from 'object' or not (c ? 'expected_version') then
      raise exception 'ERP fields must be an object' using errcode = '22023';
    end if;
    select * into old_row from public.erp_record
      where table_id = c->>'table_id' and record_id = c->>'record_id' for update;
    if c->'expected_version' = 'null'::jsonb then
      if found then
        raise exception 'ERP new record already exists' using errcode = '40001';
      end if;
    else
      if not found or old_row.deleted_at is not null or
         old_row.last_modified_time <> (c->>'expected_version')::bigint then
        raise exception 'ERP record version conflict' using errcode = '40001';
      end if;
      if (c->'row'->>'last_modified_time')::bigint <= old_row.last_modified_time then
        raise exception 'ERP version must increase' using errcode = '22023';
      end if;
    end if;
  end loop;

  for c in select value from jsonb_array_elements(p_changes)
  loop
    if c->'expected_version' = 'null'::jsonb then
      insert into public.erp_record(table_id, record_id, fields, created_time, last_modified_time,
                                    created_by, last_modified_by, pos, deleted_at)
      values (c->>'table_id', c->>'record_id', c->'row'->'fields',
              (c->'row'->>'created_time')::bigint, (c->'row'->>'last_modified_time')::bigint,
              c->'row'->'created_by', c->'row'->'last_modified_by',
              (c->'row'->>'pos')::bigint, (c->'row'->>'deleted_at')::timestamptz);
    else
      update public.erp_record set fields = c->'row'->'fields',
        last_modified_time = (c->'row'->>'last_modified_time')::bigint,
        last_modified_by = c->'row'->'last_modified_by',
        deleted_at = (c->'row'->>'deleted_at')::timestamptz
      where table_id = c->>'table_id' and record_id = c->>'record_id';
    end if;
  end loop;
  select jsonb_build_object('applied', jsonb_array_length(p_changes), 'records', jsonb_agg(to_jsonb(r)))
    into output from public.erp_record r join jsonb_array_elements(p_changes) as incoming(change)
      on r.table_id = incoming.change->>'table_id' and r.record_id = incoming.change->>'record_id';
  update public.erp_record_operation set result = output where operation_id = p_operation_id;
  return output;
end;
$$;
revoke all on function public.erp_apply_record_batch(uuid, jsonb) from public, anon, authenticated;
grant execute on function public.erp_apply_record_batch(uuid, jsonb) to service_role;
notify pgrst, 'reload schema';
commit;
