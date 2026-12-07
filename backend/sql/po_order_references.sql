-- Owner execution required. This file is not run by application startup.
-- Existing legacy record IDs, receipt totals and unchanged item IDs are retained.
begin;

-- Confirmed external references are independent of our immutable PO numbers.
create or replace function public.valid_po_kingdee_order_nos(p_numbers text[])
returns boolean language sql immutable set search_path=public as $$
 select p_numbers is not null and coalesce(array_ndims(p_numbers),1)=1
   and cardinality(p_numbers)<=20
   and not exists(select 1 from unnest(p_numbers) n where n is null or n !~ '^CGDD-[0-9]{6}-[0-9]{6}$')
   and cardinality(p_numbers)=(select count(distinct n) from unnest(p_numbers) n);
$$;
alter table public.purchase_order add column if not exists kingdee_order_nos text[] not null default '{}';
alter table public.erp_po add column if not exists kingdee_order_nos text[] not null default '{}';
do $$ begin
 if not exists(select 1 from pg_constraint where conrelid='public.purchase_order'::regclass
               and conname='purchase_order_kingdee_order_nos_valid') then
  alter table public.purchase_order add constraint purchase_order_kingdee_order_nos_valid
   check(public.valid_po_kingdee_order_nos(kingdee_order_nos));
 end if;
 if not exists(select 1 from pg_constraint where conrelid='public.erp_po'::regclass
               and conname='erp_po_kingdee_order_nos_valid') then
  alter table public.erp_po add constraint erp_po_kingdee_order_nos_valid
   check(public.valid_po_kingdee_order_nos(kingdee_order_nos));
 end if;
 if not exists(select 1 from public.erp_table where table_id='<PURCHASE_TABLE_ID>') then
  raise exception '采购字段定义尚未迁移，不能安装金蝶订单号';
 end if;
 if exists(select 1 from public.erp_table t,jsonb_array_elements(t.fields) f
           where t.table_id='<PURCHASE_TABLE_ID>' and f->>'field_name'='金蝶订单号'
             and (f->>'type')::integer<>1) then
  raise exception '金蝶订单号已有字段类型不匹配';
 end if;
 if exists(select 1 from public.erp_table t,jsonb_array_elements(t.fields) f
           where t.table_id='<PURCHASE_TABLE_ID>' and f->>'field_id'='erp_kingdee_order_nos'
             and f->>'field_name'<>'金蝶订单号') or
    (select count(*) from public.erp_table t,jsonb_array_elements(t.fields) f
     where t.table_id='<PURCHASE_TABLE_ID>' and f->>'field_name'='金蝶订单号')>1 then
  raise exception '金蝶订单号字段标识重复或冲突';
 end if;
 update public.erp_table t set fields=t.fields||jsonb_build_array(jsonb_build_object(
  'field_id','erp_kingdee_order_nos','field_name','金蝶订单号','type',1,'is_primary',false))
 where t.table_id='<PURCHASE_TABLE_ID>' and not exists(
  select 1 from jsonb_array_elements(t.fields) f where f->>'field_name'='金蝶订单号');
end $$;

create table if not exists public.purchase_order_change (
 id uuid primary key,
 record_id text not null,
 po_id uuid not null references public.purchase_order(id),
 input_patch jsonb not null,
 raw_before jsonb not null,
 raw_after jsonb not null,
 header_before jsonb not null,
 header_after jsonb not null,
 items_before jsonb not null,
 items_after jsonb not null,
 actor text not null,
 via text not null,
 created_at timestamptz not null default now()
);
create index if not exists purchase_order_change_record_idx
 on public.purchase_order_change(record_id, created_at desc);
alter table public.purchase_order_change enable row level security;
revoke all on public.purchase_order_change from public, anon, authenticated;
grant select, insert on public.purchase_order_change to service_role;

create or replace function public.apply_purchase_history_change(
 p_id uuid, p_record text, p_expected jsonb, p_patch jsonb, p_raw jsonb,
 p_header jsonb, p_items jsonb, p_actor text, p_via text
) returns jsonb language plpgsql security definer set search_path=public as $$
declare
 previous public.purchase_order_change;
 current_order public.purchase_order;
 saved_order public.purchase_order;
 before_items jsonb;
 after_items jsonb;
 item jsonb;
 line integer;
begin
 if p_id is null or p_record is null or p_record !~ '^rec[A-Za-z0-9]+$'
    or jsonb_typeof(p_expected) is distinct from 'object'
    or jsonb_typeof(p_patch) is distinct from 'object' or p_patch='{}'::jsonb
    or jsonb_typeof(p_raw) is distinct from 'object'
    or jsonb_typeof(p_header) is distinct from 'object'
    or jsonb_typeof(p_items) is distinct from 'array'
    or jsonb_array_length(p_items)=0
    or p_raw is distinct from (p_expected || p_patch) then
   raise exception '历史采购修订参数无效';
 end if;
 perform pg_advisory_xact_lock(hashtextextended('purchase-history:' || p_record, 0));
 select * into previous from public.purchase_order_change where id=p_id;
 if found then
   if previous.record_id is distinct from p_record or previous.input_patch is distinct from p_patch
      or previous.actor is distinct from coalesce(p_actor,'')
      or previous.via is distinct from coalesce(p_via,'') then
     raise exception '同一操作 ID 不能用于不同的采购修订';
   end if;
   return jsonb_build_object('id',p_record,'record_id',p_record,'fields',previous.raw_after,
                             'operation_id',p_id,'reused',true);
 end if;
 if exists(select 1 from public.erp_record where table_id='<PURCHASE_TABLE_ID>'
           and record_id=p_record and deleted_at is not null) then
   raise exception '历史采购单已移除，不能恢复或修订';
 end if;
 if not exists(select 1 from public.erp_record where table_id='<PURCHASE_TABLE_ID>'
               and record_id=p_record and deleted_at is null) then
   raise exception '历史采购活跃清单尚未完整迁移，不能仅凭旧 raw 修订';
 end if;
 select * into current_order from public.purchase_order
 where feishu_record_id=p_record for update;
 if not found then raise exception '历史采购单不存在'; end if;
 if current_order.raw is distinct from p_expected then
   raise exception '采购单已被其他操作修改，请刷新后重新核对';
 end if;
 if exists(select 1 from public.purchase_order_item where po_id=current_order.id
           group by line_no having count(*)>1) then
   raise exception '采购明细项次不唯一，不能自动修订';
 end if;
 if exists(select 1 from jsonb_array_elements(p_items) x
           where jsonb_typeof(x) is distinct from 'object' or (x->>'line_no')::integer<=0)
    or (select count(*) from jsonb_array_elements(p_items)) <>
       (select count(distinct (x->>'line_no')::integer) from jsonb_array_elements(p_items) x) then
   raise exception '采购修订明细项次无效或重复';
 end if;
 perform 1 from public.purchase_order_item where po_id=current_order.id for update;
 select coalesce(jsonb_agg(to_jsonb(i) order by i.line_no,i.id),'[]'::jsonb)
 into before_items from public.purchase_order_item i where i.po_id=current_order.id;

 update public.purchase_order set
   raw=p_raw,
   kingdee_order_nos=case when p_header ? 'kingdee_order_nos'
     then array(select jsonb_array_elements_text(p_header->'kingdee_order_nos'))
     else current_order.kingdee_order_nos end,
   order_no=p_header->>'order_no', supplier=p_header->>'supplier', purpose=p_header->>'purpose',
   arrival_status=p_header->>'arrival_status', payment_status=p_header->>'payment_status',
   cancelled=coalesce((p_header->>'cancelled')::boolean,false), remark=p_header->>'remark',
   order_date_ms=(p_header->>'order_date_ms')::bigint, synced_at=now()
 where id=current_order.id returning * into saved_order;

 for item in select value from jsonb_array_elements(p_items) loop
   line=(item->>'line_no')::integer;
   update public.purchase_order_item set
     item_name=item->>'item_name', subitem_record_id=item->>'subitem_record_id',
     zb_code=item->>'zb_code', model_spec=item->>'model_spec', qty=(item->>'qty')::numeric,
     unit=item->>'unit', unit_price=(item->>'unit_price')::numeric,
     amount=(item->>'amount')::numeric, synced_at=now()
   where po_id=current_order.id and line_no=line;
   if not found then
     insert into public.purchase_order_item(po_id,line_no,item_name,subitem_record_id,zb_code,
                                          model_spec,qty,unit,unit_price,amount,synced_at)
     values(current_order.id,line,item->>'item_name',item->>'subitem_record_id',item->>'zb_code',
            item->>'model_spec',(item->>'qty')::numeric,item->>'unit',
            (item->>'unit_price')::numeric,(item->>'amount')::numeric,now());
   end if;
 end loop;
 delete from public.purchase_order_item where po_id=current_order.id
 and line_no not in (select (x->>'line_no')::integer from jsonb_array_elements(p_items) x);
 select coalesce(jsonb_agg(to_jsonb(i) order by i.line_no,i.id),'[]'::jsonb)
 into after_items from public.purchase_order_item i where i.po_id=current_order.id;
 insert into public.purchase_order_change(id,record_id,po_id,input_patch,raw_before,raw_after,
                                          header_before,header_after,items_before,items_after,actor,via)
 values(p_id,p_record,current_order.id,p_patch,current_order.raw,p_raw,to_jsonb(current_order),
        to_jsonb(saved_order),before_items,after_items,coalesce(p_actor,''),coalesce(p_via,''));
 return jsonb_build_object('id',p_record,'record_id',p_record,'fields',p_raw,
                          'operation_id',p_id,'reused',false);
end;
$$;
revoke all on function public.apply_purchase_history_change(uuid,text,jsonb,jsonb,jsonb,jsonb,jsonb,text,text)
 from public,anon,authenticated;
grant execute on function public.apply_purchase_history_change(uuid,text,jsonb,jsonb,jsonb,jsonb,jsonb,text,text)
 to service_role;
notify pgrst,'reload schema';
commit;
