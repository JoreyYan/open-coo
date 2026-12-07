begin;
create table if not exists public.po_header_change (
 id uuid primary key, source text not null check(source in ('erp','legacy')), po_key text not null,
 snapshot jsonb not null, buyer text not null, ship_addr text not null, actor text not null, reason text not null,
 status text not null check(status in ('pending','applied','failed')), created_at timestamptz not null default now()
);
create unique index if not exists po_header_pending on public.po_header_change(source,po_key) where status='pending';
alter table public.po_header_change enable row level security;
revoke all on public.po_header_change from public,anon,authenticated;
grant select,insert,update on public.po_header_change to service_role;
create or replace function public.apply_po_header_change(p_id uuid,p_source text,p_po text,p_snapshot jsonb,p_buyer text,p_addr text,p_actor text,p_reason text)
returns jsonb language plpgsql security definer set search_path=public as $$
declare op public.po_header_change; h public.erp_po;
begin
 perform pg_advisory_xact_lock(hashtextextended('po-price:'||p_source||':'||p_po,0));
 select * into op from public.po_header_change where id=p_id;
 if found then
  if (op.source,op.po_key,op.buyer,op.ship_addr,op.actor,op.reason) is distinct from (p_source,p_po,p_buyer,p_addr,p_actor,p_reason) then raise exception '重复请求内容不一致'; end if;
  return to_jsonb(op);
 end if;
 if p_buyer not in ('<COMPANY_LEGAL_NAME>','<COMPANY_PO_ENTITY>') or coalesce(trim(p_addr),'')='' or coalesce(trim(p_actor),'')='' or coalesce(trim(p_reason),'')='' then raise exception '请完整填写采购主体、地址及原因'; end if;
 if exists(select 1 from public.po_header_change where source=p_source and po_key=p_po and status='pending') or exists(select 1 from public.po_price_change where source=p_source and po_key=p_po and status='pending') then raise exception '该订单有待核对修改，请先核对'; end if;
 if p_source='erp' then
  select * into h from public.erp_po where id=p_po::uuid for update;
  if not found or coalesce(h.cancelled,false) then raise exception '订单不存在或已取消'; end if;
  if to_jsonb(h) is distinct from p_snapshot->'header' then raise exception '订单已变化，请重新打开'; end if;
  update public.erp_po set buyer=p_buyer,ship_addr=p_addr,pdf_url=null,updated_at=now() where id=h.id;
 end if;
 insert into public.po_header_change(id,source,po_key,snapshot,buyer,ship_addr,actor,reason,status)
 values(p_id,p_source,p_po,p_snapshot,p_buyer,p_addr,p_actor,p_reason,case when p_source='erp' then 'applied' else 'pending' end) returning * into op;
 return to_jsonb(op);
end; $$;
revoke all on function public.apply_po_header_change(uuid,text,text,jsonb,text,text,text,text) from public,anon,authenticated;
grant execute on function public.apply_po_header_change(uuid,text,text,jsonb,text,text,text,text) to service_role;
notify pgrst,'reload schema';
commit;
