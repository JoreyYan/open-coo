-- Owner-reviewed migration. No application startup executes this file.
-- IQC evidence travels in the RPC body, avoiding REST filter URL size limits.
begin;

create or replace function public.iqc_update_if_unchanged(
  p_id uuid, p_expected jsonb, p_changes jsonb
)
returns setof public.iqc_inspection
language plpgsql security invoker set search_path = public, pg_temp as $$
declare
  old_row public.iqc_inspection%rowtype;
  new_row public.iqc_inspection%rowtype;
  allowed_fields constant text[] := array[
    'status', 'checks', 'standard_version', 'sampling', 'spec_refs', 'qty',
    'material_code', 'result', 'inspector', 'completed_at', 'accepted_qty',
    'rejected_qty', 'photos', 'files', 'issue_no', 'note'
  ];
begin
  if p_id is null
     or jsonb_typeof(p_expected) is distinct from 'object'
     or jsonb_typeof(p_changes) is distinct from 'object' then
    raise exception 'IQC update requires an id and JSON objects' using errcode = '22023';
  end if;
  if not (p_expected ?& array['status', 'checks']) or p_changes = '{}'::jsonb then
    raise exception 'IQC update requires expected status and checks and a nonempty patch' using errcode = '22023';
  end if;
  if exists(select 1 from jsonb_object_keys(p_expected) as fields(key)
            where not (key = any(allowed_fields)))
     or exists(select 1 from jsonb_object_keys(p_changes) as fields(key)
               where not (key = any(allowed_fields))) then
    raise exception 'IQC update contains an unsupported field' using errcode = '22023';
  end if;

  select * into old_row from public.iqc_inspection where id = p_id for update;
  if not found then
    return;
  end if;
  if exists(select 1 from jsonb_each(p_expected) as expected(key, value)
            where (to_jsonb(old_row) -> expected.key) is distinct from expected.value) then
    return;
  end if;

  new_row := jsonb_populate_record(old_row, p_changes);
  return query
    update public.iqc_inspection set
      status = new_row.status,
      checks = new_row.checks,
      standard_version = new_row.standard_version,
      sampling = new_row.sampling,
      spec_refs = new_row.spec_refs,
      qty = new_row.qty,
      material_code = new_row.material_code,
      result = new_row.result,
      inspector = new_row.inspector,
      completed_at = new_row.completed_at,
      accepted_qty = new_row.accepted_qty,
      rejected_qty = new_row.rejected_qty,
      photos = new_row.photos,
      files = new_row.files,
      issue_no = new_row.issue_no,
      note = new_row.note
    where id = p_id
    returning *;
end;
$$;

revoke all on function public.iqc_update_if_unchanged(uuid, jsonb, jsonb) from public, anon, authenticated;
grant execute on function public.iqc_update_if_unchanged(uuid, jsonb, jsonb) to service_role;
notify pgrst, 'reload schema';
commit;
