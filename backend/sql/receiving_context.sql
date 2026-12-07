-- Owner executes in Supabase SQL Editor before deploying the receiving-to-IQC flow.
alter table public.iqc_inspection add column if not exists receiving_context jsonb;
comment on column public.iqc_inspection.receiving_context is 'Original warehouse receiving form; creates pending IQC without inventory';
create unique index if not exists iqc_receiving_batch_unique
on public.iqc_inspection ((receiving_context->>'batch_number'))
where receiving_context->>'source' = 'warehouse_receiving'
  and coalesce(receiving_context->>'batch_number', '') <> ''
  and status <> '已作废';
notify pgrst, 'reload schema';
