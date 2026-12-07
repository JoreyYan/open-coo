-- Owner executes after po_price_changes.sql; no existing business prices are changed.
begin;
create or replace function public.apply_po_price_change_v2(
 p_id uuid,p_source text,p_po text,p_line integer,p_price numeric,p_snapshot jsonb,p_actor text,p_reason text
) returns jsonb language plpgsql security definer set search_path=public as $$
declare
 old public.po_price_change; h public.erp_po; items jsonb; item public.erp_po_item; rate numeric; entered numeric; basis text; old_rate numeric;
begin
 perform pg_advisory_xact_lock(hashtextextended('po-price:'||p_source||':'||p_po,0));
 select * into old from public.po_price_change where id=p_id;
 if found then
   if old.source<>p_source or old.po_key<>p_po or old.line_no<>p_line or old.new_price<>p_price
      or old.actor<>p_actor or old.reason<>p_reason or old.snapshot->'pricing' is distinct from p_snapshot->'pricing' then raise exception '重复请求内容不一致'; end if;
   return to_jsonb(old);
 end if;
 if p_source not in ('erp','legacy') or p_price is null or p_price<0 or p_price>1000000000000
    or round(p_price,12)<>p_price or coalesce(trim(p_actor),'')='' or coalesce(trim(p_reason),'')='' then
   raise exception '改价参数不正确';
 end if;
 if exists(select 1 from public.po_price_change where source=p_source and po_key=p_po and status='pending') then
   raise exception '该采购单有待核对的改价，请先在修改记录中核对结果';
 end if;
 basis:=p_snapshot->'pricing'->>'basis';
 entered:=(p_snapshot->'pricing'->>'input_price')::numeric;
 rate:=(p_snapshot->'pricing'->>'tax_rate')::numeric;
 if basis is null or basis not in ('net','gross') or entered is null or entered<0 or entered>1000000000000
    or round(entered,12)<>entered or rate is null or rate<0 or rate>1 then
   raise exception '价格类型或税率不正确';
 end if;
 if p_price is distinct from (case when basis='gross' then round(entered/(1+rate),12) else entered end) then
   raise exception '含税未税换算不一致';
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
   old_rate:=coalesce(nullif(replace(trim(h.tax_rate),'%',''),''),'0')::numeric;
   if position('%' in coalesce(h.tax_rate,''))>0 then old_rate:=old_rate/100; end if;
   if old_rate is distinct from rate then
     if exists(select 1 from public.erp_po_item where po_id=h.id and (qty is null or qty<0 or unit_price is null or unit_price<0) and id<>item.id) then
       raise exception '其他物料行数量或单价不完整，不能调整整单税率';
     end if;
     update public.erp_po_item set amount=round(qty*unit_price*(1+rate),2) where po_id=h.id and id<>item.id;
   end if;
   update public.erp_po_item set unit_price=p_price,
     amount=round(item.qty*(case when basis='gross' then entered else p_price*(1+rate) end),2) where id=item.id;
   update public.erp_po set tax_rate=rate::text,pdf_url=null,updated_at=now() where id=h.id;
 end if;
 insert into public.po_price_change(id,source,po_key,line_no,new_price,snapshot,actor,reason,status,finished_at)
 values(p_id,p_source,p_po,p_line,p_price,p_snapshot,p_actor,p_reason,
        case when p_source='erp' then 'applied' else 'pending' end,
        case when p_source='erp' then now() else null end) returning * into old;
 return to_jsonb(old);
end;
$$;
revoke all on function public.apply_po_price_change_v2(uuid,text,text,integer,numeric,jsonb,text,text) from public,anon,authenticated;
grant execute on function public.apply_po_price_change_v2(uuid,text,text,integer,numeric,jsonb,text,text) to service_role;
notify pgrst,'reload schema';
commit;
