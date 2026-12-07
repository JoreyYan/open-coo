-- Reviewed migration: shared IQC standards and inventory handoff, separate full-inspection workflow.
begin;
alter table public.iqc_inspection add column if not exists inspection_kind text not null default 'iqc';
alter table public.iqc_inspection add column if not exists claim_info jsonb;
alter table public.iqc_inspection add column if not exists serial_numbers jsonb not null default '[]'::jsonb;
alter table public.iqc_inspection add column if not exists full_revision bigint not null default 0;
alter table public.iqc_inspection add column if not exists receiving_context jsonb;
alter table public.iqc_inspection add column if not exists inbounded_qty numeric;
create index if not exists iqc_full_list on public.iqc_inspection(inspection_kind,created_at desc);
create sequence if not exists public.full_inspection_number;
create table if not exists public.full_inspection_operation (
  operation_id uuid primary key, request jsonb not null, result jsonb,
  inspection_id uuid, actor text not null, before_record jsonb,
  created_at timestamptz not null default clock_timestamp()
);
alter table public.full_inspection_operation enable row level security;
revoke all on public.full_inspection_operation from anon,authenticated;
grant all on public.full_inspection_operation to service_role;

create or replace function public.guard_asn_inspection_route() returns trigger
language plpgsql set search_path=public,pg_temp as $$
begin
  if new.inspection_kind not in ('iqc','full') then raise exception 'Invalid inspection kind' using errcode='22023'; end if;
  if new.asn_id is not null then
    perform 1 from supplier_asn where id=new.asn_id for update;
    if not found then raise exception 'ASN not found' using errcode='P0002'; end if;
    if exists(select 1 from iqc_inspection where asn_id=new.asn_id and id<>new.id
              and inspection_kind<>new.inspection_kind) then
      raise exception 'ASN already assigned to another inspection route' using errcode='40001';
    end if;
  end if;
  return new;
end $$;
drop trigger if exists guard_asn_inspection_route on public.iqc_inspection;
create trigger guard_asn_inspection_route before insert or update of asn_id,inspection_kind
  on public.iqc_inspection for each row execute function public.guard_asn_inspection_route();

create or replace function public.apply_full_inspection(
  p_operation_id uuid,p_actor text,p_id uuid,p_revision bigint,p_action text,p_request jsonb,p_values jsonb
) returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare op full_inspection_operation%rowtype; r iqc_inspection%rowtype; a supplier_asn%rowtype;
  body jsonb; output jsonb; codes jsonb; issue text; s iqc_standard%rowtype;
begin
  if nullif(btrim(p_actor),'') is null or p_request is null or p_values is null or
    octet_length(p_values::text)>32000000 or p_action not in ('create','claim','save','standard','complete') then
    raise exception 'Invalid full inspection operation' using errcode='22023';
  end if;
  body:=jsonb_build_object('actor',p_actor,'id',p_id,'revision',p_revision,'action',p_action,'request',p_request);
  insert into full_inspection_operation(operation_id,request,actor) values(p_operation_id,body,p_actor) on conflict do nothing;
  select * into op from full_inspection_operation where operation_id=p_operation_id for update;
  if op.request is distinct from body then raise exception 'Operation id reused' using errcode='22023'; end if;
  if op.result is not null then return op.result; end if;
  select * into s from iqc_standard where id=(p_values->'standard_guard'->>'id')::uuid for share;
  if not found or jsonb_build_object('id',s.id,'version',s.version,'items',s.items,'spec_refs',s.spec_refs)
    is distinct from p_values->'standard_guard' then
    raise exception 'Released standard changed' using errcode='40001';
  end if;
  if p_action='create' then
    select * into a from supplier_asn where id=(p_values->>'asn_id')::uuid for update;
    if not found then raise exception 'ASN not found' using errcode='P0002'; end if;
    if s.scope_type<>'material' or s.scope_key<>a.material_code then
      raise exception 'Standard does not belong to source material' using errcode='22023'; end if;
    select * into r from iqc_inspection where asn_id=a.id order by created_at limit 1;
    if found then
      if r.inspection_kind<>'full' then raise exception 'ASN already assigned to IQC' using errcode='40001'; end if;
    else
      if a.status not in ('已申报','已发货') or a.total_pcs<=0 or a.total_pcs<>trunc(a.total_pcs)
        or a.total_pcs>10000 then raise exception 'ASN is not available for full inspection' using errcode='40001'; end if;
      if nullif(a.report_url,'') is null then raise exception 'Supplier report is required' using errcode='22023'; end if;
      if jsonb_typeof(p_values->'checks')<>'array' or jsonb_array_length(p_values->'checks')=0 then
        raise exception 'Released standard is required' using errcode='22023'; end if;
      insert into iqc_inspection(id,asn_id,asn_no,po_no,po_record_id,supplier_name,material,material_code,qty,
          iqc_no,inspection_kind,status,checks,sampling,standard_version,spec_refs)
        values(p_id,a.id,a.asn_no,a.po_no,a.po_record_id,a.supplier_name,a.material,a.material_code,a.total_pcs,
          'FQC-'||to_char(clock_timestamp() at time zone 'Asia/Shanghai','YYYYMMDD')||'-'||lpad(nextval('full_inspection_number')::text,6,'0'),
          'full','全检待领取',p_values->'checks',p_values->'sampling',p_values->>'standard_version',
          array(select jsonb_array_elements_text(coalesce(p_values->'spec_refs','[]'::jsonb)))) returning * into r;
      update supplier_asn set status='待全检' where id=a.id;
    end if;
  else
    select * into r from iqc_inspection where id=p_id for update;
    if not found or r.inspection_kind<>'full' then raise exception 'Full inspection not found' using errcode='P0002'; end if;
    if s.scope_type<>'material' or s.scope_key<>r.material_code then
      raise exception 'Standard does not belong to source material' using errcode='22023'; end if;
    if r.full_revision<>p_revision then raise exception 'Inspection changed' using errcode='40001'; end if;
    update full_inspection_operation set before_record=to_jsonb(r) where operation_id=p_operation_id;
    if p_action='claim' then
      if r.status<>'全检待领取' or (p_values->>'quantity')::numeric<>r.qty then
        raise exception 'Verify received quantity before starting' using errcode='40001'; end if;
      update iqc_inspection set status='全检中',claim_info=jsonb_build_object('actor',p_actor,'quantity',r.qty,
        'claimed_at',clock_timestamp()),full_revision=full_revision+1 where id=r.id returning * into r;
    elsif p_action in ('save','standard') then
      if (p_action='save' and r.status<>'全检中') or
         (p_action='standard' and r.status not in ('全检待领取','全检中')) then
        raise exception 'Inspection is not editable' using errcode='40001'; end if;
      codes:=p_values->'serial_numbers';
      if jsonb_typeof(codes)<>'array' or jsonb_array_length(codes)>r.qty or
        exists(select 1 from jsonb_array_elements(codes) c where jsonb_typeof(c)<>'string' or c#>>'{}' !~ '^[A-Za-z0-9._-]{1,64}$') or
        (select count(*) from jsonb_array_elements(codes))<>(select count(distinct c) from jsonb_array_elements(codes) c)
      then raise exception 'Invalid or duplicate serials' using errcode='22023'; end if;
      if jsonb_typeof(p_values->'checks')<>'array' or jsonb_array_length(p_values->'checks')=0 then
        raise exception 'Inspection checks are required' using errcode='22023'; end if;
      update iqc_inspection set checks=p_values->'checks',serial_numbers=codes,
        standard_version=case when p_action='standard' then p_values->>'standard_version' else standard_version end,
        sampling=case when p_action='standard' then p_values->'sampling' else sampling end,
        spec_refs=case when p_action='standard' then array(select jsonb_array_elements_text(coalesce(p_values->'spec_refs','[]'::jsonb))) else spec_refs end,
        full_revision=full_revision+1 where id=r.id returning * into r;
    else
      if r.status<>'全检中' or jsonb_array_length(r.serial_numbers)<>r.qty or
        (p_values->>'accepted_qty')::numeric+(p_values->>'rejected_qty')::numeric<>r.qty then
        raise exception 'Full inspection is incomplete' using errcode='40001'; end if;
      issue:=null;
      if (p_values->>'rejected_qty')::numeric>0 then
        issue:=p_values->>'issue_no';
        if nullif(issue,'') is null then raise exception 'Quality issue number is required' using errcode='22023'; end if;
        insert into quality_issue(issue_no,source,asn_no,po_no,supplier_name,material,material_code,
          severity,description,qty_involved,status,handler)
        values(issue,'产线全检',r.asn_no,r.po_no,r.supplier_name,r.material,r.material_code,'部分不合格',
          '全检报告 '||r.iqc_no||'；不合格产品序列号：'||coalesce(p_values->>'rejected_serials',''),
          (p_values->>'rejected_qty')::numeric,'开启',p_values->>'quality_owner');
      end if;
      update iqc_inspection set status='已完成',accepted_qty=(p_values->>'accepted_qty')::numeric,
        rejected_qty=(p_values->>'rejected_qty')::numeric,result=case when (p_values->>'rejected_qty')::numeric=0 then '完全合格'
          when (p_values->>'accepted_qty')::numeric=0 then '不合格' else '部分不合格' end,
        inspector=p_actor,completed_at=clock_timestamp(),issue_no=issue,full_revision=full_revision+1
        where id=r.id returning * into r;
      update supplier_asn set accepted_qty=r.accepted_qty,rejected_qty=r.rejected_qty,iqc_result=r.result,
        iqc_note='产线全检 '||r.iqc_no,issue_no=r.issue_no,status=case when r.accepted_qty>0 then '待入库' else '拒收' end
        where id=r.asn_id;
    end if;
  end if;
  output:=jsonb_build_object('success',true,'inspection',to_jsonb(r));
  update full_inspection_operation set result=output,inspection_id=r.id where operation_id=p_operation_id;
  return output;
end $$;
revoke all on function public.apply_full_inspection(uuid,text,uuid,bigint,text,jsonb,jsonb) from public,anon,authenticated;
grant execute on function public.apply_full_inspection(uuid,text,uuid,bigint,text,jsonb,jsonb) to service_role;

-- The warehouse writer calls this only after its stock transaction returns a verified success.
create or replace function public.complete_full_inspection_receipt(
  p_id uuid,p_request_id uuid,p_actor text,p_qty numeric,p_response jsonb
) returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare r iqc_inspection%rowtype; op full_inspection_operation%rowtype; body jsonb; done numeric; output jsonb;
begin
  if nullif(btrim(p_actor),'') is null or p_qty is null or p_qty<=0 or p_response->>'success' is distinct from 'true' then
    raise exception 'Verified stock receipt is required' using errcode='22023'; end if;
  body:=jsonb_build_object('action','inbound','id',p_id,'actor',p_actor,'quantity',p_qty,'response',p_response);
  insert into full_inspection_operation(operation_id,request,actor) values(p_request_id,body,p_actor) on conflict do nothing;
  select * into op from full_inspection_operation where operation_id=p_request_id for update;
  if op.request is distinct from body then raise exception 'Receipt id reused' using errcode='22023'; end if;
  if op.result is not null then return op.result; end if;
  select * into r from iqc_inspection where id=p_id for update;
  if not found or r.inspection_kind<>'full' or r.status<>'入库处理中' or
    r.receiving_context->'inbound_attempt'->>'request_id' is distinct from p_request_id::text or
    (r.receiving_context->'inbound_attempt'->>'qty')::numeric is distinct from p_qty then
    raise exception 'Original locked stock operation not found' using errcode='40001'; end if;
  done:=coalesce(r.inbounded_qty,0)+p_qty;
  if done>r.accepted_qty then raise exception 'Stock quantity exceeds accepted quantity' using errcode='22023'; end if;
  update full_inspection_operation set before_record=to_jsonb(r) where operation_id=p_request_id;
  update iqc_inspection set inbounded_qty=done,
    status=case when done>=accepted_qty then '已入库' else '已完成' end,
    receiving_context=receiving_context||jsonb_build_object('last_receipt',jsonb_build_object('request_id',p_request_id,'response',p_response)),
    full_revision=full_revision+1 where id=p_id returning * into r;
  if r.status='已入库' then
    update supplier_asn set status='已收货',received_at=clock_timestamp() where id=r.asn_id;
  end if;
  output:=jsonb_build_object('success',true,'response',p_response);
  update full_inspection_operation set result=output,inspection_id=p_id where operation_id=p_request_id;
  return output;
end $$;
revoke all on function public.complete_full_inspection_receipt(uuid,uuid,text,numeric,jsonb) from public,anon,authenticated;
grant execute on function public.complete_full_inspection_receipt(uuid,uuid,text,numeric,jsonb) to service_role;
commit;
notify pgrst, 'reload schema';
