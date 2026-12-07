-- Owner executes in Supabase SQL Editor before deploying ASN reservations.
alter table public.supplier_asn add column if not exists po_line_no integer;
create index if not exists supplier_asn_po_reservation_idx on public.supplier_asn(po_record_id);

-- Released reservations must be acquired through a new, checked declaration.
create or replace function public.prevent_asn_reservation_reopen()
returns trigger language plpgsql set search_path=public as $$
begin
  if old.status in ('已取消','已作废') and new.status not in ('已取消','已作废') then
    raise exception '该预告已释放占用，请重新提交到货预告';
  end if;
  return new;
end;
$$;
drop trigger if exists prevent_asn_reservation_reopen on public.supplier_asn;
create trigger prevent_asn_reservation_reopen before update of status on public.supplier_asn
for each row execute function public.prevent_asn_reservation_reopen();

-- Source warehouse quantities are supplied only by the trusted backend, never the browser.
-- Keep historical ASN commitments until receipts can be attributed, failing conservatively.
create or replace function public.reserve_supplier_asn(
  p_po text, p_line integer, p_code text, p_ordered numeric,
  p_received numeric, p_stock_by_asn jsonb, p_row jsonb default null
) returns jsonb language plpgsql security definer set search_path = public as $$
declare
  a record; held numeric := 0; actual numeric; committed numeric;
  inspected_received numeric; rejected numeric; checks bigint; closed boolean;
  available numeric; existing public.supplier_asn; created public.supplier_asn;
  prefix text; next_no integer;
  receipt_pool numeric := coalesce((p_stock_by_asn->>'__iqc_receipt_pool')::numeric,0);
begin
  if p_ordered < 0 or p_received < 0 or p_line < 1 then
    raise exception '采购数量参数无效';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('asn-po:' || p_po, 0));
  if p_row is not null then
    select * into existing from public.supplier_asn where id = (p_row->>'id')::uuid;
    if found then
      if existing.supplier_record_id <> p_row->>'supplier_record_id'
         or existing.po_record_id <> p_po or existing.po_line_no <> p_line
         or existing.total_pcs <> (p_row->>'total_pcs')::numeric
         or existing.material_code is distinct from p_code
         or existing.boxes <> (p_row->>'boxes')::integer
         or existing.packs_per_box <> (p_row->>'packs_per_box')::integer
         or existing.pcs_per_pack <> (p_row->>'pcs_per_pack')::numeric then
        raise exception '重复请求的内容不一致';
      end if;
      if existing.status in ('已取消','已作废') then raise exception '该申报已取消，请重新打开申报窗口'; end if;
      return jsonb_build_object('id',existing.id,'asn_no',existing.asn_no);
    end if;
  end if;
  for a in select * from public.supplier_asn
    where po_record_id = p_po and coalesce(kind,'采购发货') <> '返修回货'
      and (po_line_no = p_line or (po_line_no is null and
        (coalesce(material_code,'') = coalesce(p_code,'') or coalesce(material_code,'') = '')))
  loop
    actual := greatest(coalesce((p_stock_by_asn->>a.asn_no)::numeric,0),0);
    select count(*), coalesce(sum(inbounded_qty),0),
      coalesce(sum(case when status in ('已完成','已入库') then rejected_qty else 0 end),0),
      coalesce(bool_and(status = '已入库' and inbounded_qty is not null),false)
      into checks, inspected_received, rejected, closed
      from public.iqc_inspection where asn_id=a.id and status <> '已作废';
    if receipt_pool > 0 then
      actual := least(receipt_pool,inspected_received);
      receipt_pool := receipt_pool-actual;
    end if;
    if a.status in ('已取消','已作废') then
      committed := greatest(actual,inspected_received);
    elsif checks > 0 and closed then
      committed := greatest(actual,inspected_received);
    else
      committed := greatest(actual,inspected_received,a.total_pcs-rejected,0);
    end if;
    held := held + greatest(committed-actual,0);
  end loop;
  available := greatest(p_ordered-p_received-held,0);
  if p_row is null then
    return jsonb_build_object('reserved',held,'available',available);
  end if;
  if (p_row->>'total_pcs')::numeric <= 0 or (p_row->>'total_pcs')::numeric > available then
    raise exception '申报数量超过可申报余量（当前可申报 %）',available;
  end if;
  -- A separate global lock prevents concurrent daily ASN numbers from colliding.
  perform pg_advisory_xact_lock(hashtextextended('asn-number',0));
  prefix := 'ASN-' || to_char(now() at time zone 'Asia/Shanghai','YYYYMMDD') || '-';
  select coalesce(max(substring(asn_no from '[0-9]+$')::integer),0)+1 into next_no
    from public.supplier_asn where asn_no like prefix || '%';
  insert into public.supplier_asn(id,asn_no,supplier_record_id,supplier_name,po_record_id,po_no,
    po_line_no,material,material_code,total_pcs,boxes,packs_per_box,pcs_per_pack,last_box_pcs,status,remark)
  values ((p_row->>'id')::uuid,prefix || lpad(next_no::text,greatest(3,length(next_no::text)),'0'),p_row->>'supplier_record_id',
    p_row->>'supplier_name',p_po,p_row->>'po_no',p_line,p_row->>'material',p_code,
    (p_row->>'total_pcs')::numeric,(p_row->>'boxes')::integer,(p_row->>'packs_per_box')::integer,
    (p_row->>'pcs_per_pack')::numeric,(p_row->>'last_box_pcs')::numeric,'已申报',p_row->>'remark')
    returning * into created;
  return jsonb_build_object('id',created.id,'asn_no',created.asn_no);
end;
$$;
revoke all on function public.reserve_supplier_asn(text,integer,text,numeric,numeric,jsonb,jsonb) from public,anon,authenticated;
grant execute on function public.reserve_supplier_asn(text,integer,text,numeric,numeric,jsonb,jsonb) to service_role;
notify pgrst,'reload schema';
