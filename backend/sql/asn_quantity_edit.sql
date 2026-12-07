-- Owner executes after asn_reservation.sql, before deploying quantity editing.
begin;
alter table public.supplier_asn add column if not exists quantity_revision integer not null default 0;
alter table public.supplier_asn add column if not exists quantity_history jsonb not null default '[]'::jsonb;

create or replace function public.edit_supplier_asn_quantity(
  p_id uuid, p_supplier text, p_po text, p_line integer, p_code text,
  p_ordered numeric, p_received numeric, p_stock_by_asn jsonb,
  p_revision integer, p_patch jsonb, p_actor text, p_reason text
) returns jsonb language plpgsql security definer set search_path=public as $$
declare
  a public.supplier_asn; cap jsonb; total numeric; v_boxes integer;
  ppb integer; ppp numeric; tail numeric; available numeric;
begin
  -- Same lock as new declarations: editing cannot oversubscribe a purchase line.
  perform pg_advisory_xact_lock(hashtextextended('asn-po:' || p_po,0));
  select * into a from public.supplier_asn where id=p_id for update;
  if not found then raise exception '到货申报不存在'; end if;
  if a.supplier_record_id is distinct from p_supplier or a.po_record_id is distinct from p_po
     or a.material_code is distinct from p_code or (a.po_line_no is not null and a.po_line_no <> p_line) then
    raise exception '申报关联已变化，请刷新重试';
  end if;
  if a.quantity_revision is distinct from p_revision then raise exception '数量已被修改，请刷新后重新编辑'; end if;
  if a.status not in ('已申报','已发货') or coalesce(a.kind,'')='返修回货'
     or exists(select 1 from public.iqc_inspection where asn_id=p_id)
     or coalesce((p_stock_by_asn->>a.asn_no)::numeric,0)>0 then
    raise exception '已收货、转检验或入库的申报不能直接修改数量';
  end if;
  if coalesce(trim(p_actor),'')='' or coalesce(trim(p_reason),'')='' then raise exception '请填写修改原因'; end if;
  total := (p_patch->>'total_pcs')::numeric;
  v_boxes := (p_patch->>'boxes')::integer;
  ppb := (p_patch->>'packs_per_box')::integer;
  ppp := (p_patch->>'pcs_per_pack')::numeric;
  tail := total-(v_boxes-1)::numeric*ppb*ppp;
  if total is null or v_boxes is null or ppb is null or ppp is null or total<=0
     or total>1000000000 or v_boxes<=0 or v_boxes>1000000000 or ppb<=0 or ppb>1000000000
     or ppp<=0 or ppp>1000000000 or tail<=0 or tail>ppb::numeric*ppp then
    raise exception '装箱数量无效';
  end if;
  -- This row has no IQC/receipts, so its entire old quantity is a reservation.
  cap := public.reserve_supplier_asn(p_po,p_line,p_code,p_ordered,p_received,p_stock_by_asn,null);
  available := greatest(p_ordered-p_received-((cap->>'reserved')::numeric-a.total_pcs),0);
  if total>available then
    raise exception '修改后数量超过可申报余量（本单最多 %）',available;
  end if;
  update public.supplier_asn set total_pcs=total,boxes=v_boxes,packs_per_box=ppb,pcs_per_pack=ppp,
    last_box_pcs=tail,po_line_no=p_line,quantity_revision=quantity_revision+1,
    quantity_history=quantity_history || jsonb_build_array(jsonb_build_object(
      'by',p_actor,'at',now(),'reason',p_reason,
      'before',jsonb_build_object('total_pcs',a.total_pcs,'boxes',a.boxes,'packs_per_box',a.packs_per_box,'pcs_per_pack',a.pcs_per_pack),
      'after',p_patch)) where id=p_id;
  return jsonb_build_object('id',p_id,'total_pcs',total,'quantity_revision',p_revision+1);
end;
$$;
revoke all on function public.edit_supplier_asn_quantity(uuid,text,text,integer,text,numeric,numeric,jsonb,integer,jsonb,text,text) from public,anon,authenticated;
grant execute on function public.edit_supplier_asn_quantity(uuid,text,text,integer,text,numeric,numeric,jsonb,integer,jsonb,text,text) to service_role;

-- Serialize the first IQC insert with edits, rejecting stale inspection snapshots.
create or replace function public.guard_iqc_asn_quantity() returns trigger
language plpgsql set search_path=public as $$
declare a public.supplier_asn;
begin
  if new.asn_id is null then return new; end if;
  select * into a from public.supplier_asn where id=new.asn_id for update;
  if not found then raise exception '到货申报不存在'; end if;
  if not exists(select 1 from public.iqc_inspection where asn_id=new.asn_id) then
    if a.status not in ('已申报','已发货') or new.qty is distinct from a.total_pcs then
      raise exception '到货申报状态或数量已改变，请刷新后重新转IQC';
    end if;
  end if;
  return new;
end;
$$;
drop trigger if exists guard_iqc_asn_quantity on public.iqc_inspection;
create trigger guard_iqc_asn_quantity before insert on public.iqc_inspection
for each row execute function public.guard_iqc_asn_quantity();
notify pgrst,'reload schema';
commit;
