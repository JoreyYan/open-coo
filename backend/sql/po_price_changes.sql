-- Owner executes before enabling purchase price changes.
begin;
create table if not exists public.po_price_change (
  id uuid primary key,
  source text not null check(source in ('erp','legacy')),
  po_key text not null,
  line_no integer not null check(line_no>0),
  new_price numeric not null check(new_price>=0 and new_price<=1000000000000),
  snapshot jsonb not null,
  actor text not null,
  reason text not null,
  status text not null check(status in ('pending','applied','failed')),
  error text,
  created_at timestamptz not null default now(),
  finished_at timestamptz
);
create unique index if not exists po_price_change_pending on public.po_price_change(source,po_key) where status='pending';
alter table public.po_price_change enable row level security;
revoke all on public.po_price_change from anon,authenticated;
grant select,insert,update on public.po_price_change to service_role;

create or replace function public.apply_po_price_change(
 p_id uuid,p_source text,p_po text,p_line integer,p_price numeric,p_snapshot jsonb,p_actor text,p_reason text
) returns jsonb language plpgsql security definer set search_path=public as $$
declare
 old public.po_price_change; h public.erp_po; items jsonb; item public.erp_po_item; rate numeric;
begin
 perform pg_advisory_xact_lock(hashtextextended('po-price:'||p_source||':'||p_po,0));
 select * into old from public.po_price_change where id=p_id;
 if found then
   if old.source<>p_source or old.po_key<>p_po or old.line_no<>p_line or old.new_price<>p_price
      or old.actor<>p_actor or old.reason<>p_reason then raise exception '重复请求内容不一致'; end if;
   return to_jsonb(old);
 end if;
 if p_source not in ('erp','legacy') or p_price is null or p_price<0 or p_price>1000000000000
    or round(p_price,6)<>p_price or coalesce(trim(p_actor),'')='' or coalesce(trim(p_reason),'')='' then
   raise exception '改价参数不正确';
 end if;
 if exists(select 1 from public.po_price_change where source=p_source and po_key=p_po and status='pending') then
   raise exception '该采购单有待核对的改价，请先在修改记录中核对结果';
 end if;
 if p_source='erp' then
   select * into h from public.erp_po where id=p_po::uuid for update;
   if not found or coalesce(h.cancelled,false) then raise exception '采购单不存在或已取消'; end if;
   perform 1 from public.erp_po_item where po_id=h.id order by line_no,id for update;
   select jsonb_agg(to_jsonb(t) order by t.line_no,t.id) into items from public.erp_po_item t where po_id=h.id;
   if to_jsonb(h) is distinct from p_snapshot->'header' or items is distinct from p_snapshot->'lines' then
     raise exception '订单已被修改，请刷新后重新改价';
   end if;
   if (select count(*) from public.erp_po_item where po_id=h.id and line_no=p_line)<>1 then
     raise exception '物料行不唯一，请先核对';
   end if;
   select * into item from public.erp_po_item where po_id=h.id and line_no=p_line;
   if item.qty is null or item.qty<=0 then raise exception '订单数量不正确'; end if;
   rate:=coalesce(nullif(replace(trim(h.tax_rate),'%',''),''),'0')::numeric;
   if position('%' in coalesce(h.tax_rate,''))>0 then rate:=rate/100; end if;
   if rate<0 or rate>1 then raise exception '税率不明确，请先核对'; end if;
   update public.erp_po_item set unit_price=p_price,amount=round(item.qty*p_price*(1+rate),2) where id=item.id;
   update public.erp_po set pdf_url=null,updated_at=now() where id=h.id;
 end if;
 insert into public.po_price_change(id,source,po_key,line_no,new_price,snapshot,actor,reason,status,finished_at)
 values(p_id,p_source,p_po,p_line,p_price,p_snapshot,p_actor,p_reason,
        case when p_source='erp' then 'applied' else 'pending' end,
        case when p_source='erp' then now() else null end) returning * into old;
 return to_jsonb(old);
end;
$$;
revoke all on function public.apply_po_price_change(uuid,text,text,integer,numeric,jsonb,text,text) from public,anon,authenticated;
grant execute on function public.apply_po_price_change(uuid,text,text,integer,numeric,jsonb,text,text) to service_role;
notify pgrst,'reload schema';
commit;
