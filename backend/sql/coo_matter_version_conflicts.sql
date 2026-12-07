-- Upgrade only the three application preconditions, retaining the installed function bodies and ACLs.
-- PostgREST retries SQLSTATE 40001 internally. An old ERP version needs a fresh business decision.
do $migration$
declare
  target record;
  definition text;
  old_raise text;
  new_raise text;
begin
  for target in select * from (values
    ('public.coo_matter_save_plan(text,jsonb,bigint,text,jsonb,uuid)', 'Matter plan or task changed'),
    ('public.coo_matter_append_event(text,jsonb,jsonb,uuid,boolean)', 'Observation does not match current task and plan object'),
    ('public.coo_matter_verify(text,jsonb,bigint,text,jsonb,uuid,boolean)', 'Verification plan or task changed')
  ) as guards(signature, message)
  loop
    definition := pg_get_functiondef(target.signature::regprocedure);
    old_raise := format('raise exception %L using errcode=%L;', target.message, '40001');
    new_raise := format('raise exception %L using errcode=%L;', target.message, 'PT409');
    if cardinality(string_to_array(definition, old_raise)) = 2 and strpos(definition, new_raise) = 0 then
      execute replace(definition, old_raise, new_raise);
    elsif strpos(definition, old_raise) > 0 or cardinality(string_to_array(definition, new_raise)) <> 2 then
      raise exception 'Unexpected matter version guard in %', target.signature;
    end if;
  end loop;
end
$migration$;
