-- Owner-reviewed migration. No application startup executes this file.
-- Reuse md_change_log as the atomic audit and idempotency receipt.
begin;
alter table public.md_change_log add column if not exists operation_id uuid,
                                add column if not exists request jsonb,
                                add column if not exists result jsonb;
create unique index if not exists md_change_log_operation_uq
 on public.md_change_log(operation_id) where operation_id is not null;

-- A waiting transaction must still produce a new version after an earlier writer.
create or replace function public.md_touch() returns trigger language plpgsql as $$
begin
 new.updated_at := greatest(clock_timestamp(), old.updated_at + interval '1 microsecond');
 return new;
end;
$$;

create or replace function public.md_apply_change(
 p_operation_id uuid, p_name text, p_record text, p_action text,
 p_expected timestamptz, p_values jsonb, p_request jsonb,
 p_actor text, p_via text, p_note text
) returns jsonb language plpgsql security definer set search_path=public as $$
declare
 target text;
 old_value jsonb;
 new_value jsonb;
 saved jsonb;
 receipt public.md_change_log;
 requested jsonb;
 changes jsonb := '{}'::jsonb;
 changed_column text;
 duplicate_found boolean;
 reference record;
 ref_id text;
 prior_refs jsonb;
 next_refs jsonb;
 setters text;
 now_at timestamptz := clock_timestamp();
begin
 if p_action='probe' then return jsonb_build_object('ready',true); end if;
 target := case p_name
   when '客户列表' then 'md_customer' when '客户收货地址' then 'md_customer_address'
   when '出货主体' then 'md_seller' when '供应商建档' then 'md_supplier'
   when '产品型号' then 'md_product' when '子件建档' then 'md_subitem' else null end;
 if target is null or p_operation_id is null or coalesce(p_record,'')=''
    or p_action not in ('create','update','disable','enable')
    or jsonb_typeof(p_values) is distinct from 'object'
    or jsonb_typeof(p_request) is distinct from 'object' then
   raise exception '主数据事务参数无效' using errcode='22023';
 end if;
 if exists(select 1 from jsonb_object_keys(p_values) as x(key)
           where key in ('id','feishu_record_id','active','source','created_at','created_by','updated_at','updated_by')
              or not exists(select 1 from pg_attribute where attrelid=format('public.%I',target)::regclass
                            and attname=key and attnum>0 and not attisdropped)) then
   raise exception '主数据事务包含不可修改列' using errcode='22023';
 end if;
 if p_action in ('disable','enable') and
    (p_values is distinct from jsonb_build_object('disabled',p_action='disable')) then
   raise exception '停用操作只能改变停用状态' using errcode='22023';
 end if;
 if p_action in ('create','update') and p_values ?| array['disabled','disabled_at','disabled_by'] then
   raise exception '请使用独立停用操作' using errcode='22023';
 end if;
 requested := jsonb_build_object('name',p_name,'record_id',p_record,'action',p_action,
                                'intent',p_request,'actor',coalesce(p_actor,''),
                                'via',coalesce(p_via,''),'note',p_note);
 -- The six small master tables share a lock, also serializing create-name checks
 -- against native disable/update operations. Table names below are fixed above.
 perform pg_advisory_xact_lock(hashtextextended('md-native-write',0));
 select * into receipt from public.md_change_log where operation_id=p_operation_id;
 if found then
   if receipt.request is distinct from requested or receipt.result is null then
     raise exception '同一主数据操作 ID 不能用于不同请求' using errcode='22023';
   end if;
   return receipt.result || jsonb_build_object('reused',true);
 end if;
 execute format('select to_jsonb(t) from public.%I t where id=$1 for update',target)
   into old_value using p_record;
 if p_action='create' then
   if old_value is not null then raise exception '主数据 ID 已存在' using errcode='23505'; end if;
   if p_expected is not null then raise exception '新建不能带原版本' using errcode='22023'; end if;
   new_value := p_values || jsonb_build_object('id',p_record,'feishu_record_id',null,
                  'active',true,'source','erp','disabled',false,'disabled_at',null,'disabled_by',null,
                  'created_at',now_at,'created_by',nullif(p_actor,''),
                  'updated_at',now_at,'updated_by',nullif(p_actor,''));
 else
   if old_value is null or (old_value->>'active')::boolean is not true then
     raise exception '主数据记录不存在或已删除' using errcode='P0002';
   end if;
   if p_expected is null or (old_value->>'updated_at')::timestamptz is distinct from p_expected then
     raise exception '主数据已被其他操作修改，请刷新后重试' using errcode='40001';
   end if;
   new_value := old_value || p_values || jsonb_build_object('updated_by',nullif(p_actor,''));
   if p_action in ('disable','enable') and old_value->'disabled' is distinct from new_value->'disabled' then
     new_value := new_value || jsonb_build_object('disabled_at',case when p_action='disable' then now_at end,
                                                 'disabled_by',case when p_action='disable' then nullif(p_actor,'') end);
   end if;
 end if;
 -- Repeat the application-level uniqueness checks while holding the native lock.
 if target in ('md_customer','md_supplier','md_seller') then
   changed_column := case when target='md_supplier' then 'name' else 'short_name' end;
   if p_action='create' or old_value->changed_column is distinct from new_value->changed_column then
     execute format('select exists(select 1 from public.%I where active and id<>$1 and lower(btrim(%I))=lower(btrim($2)))',
                    target,changed_column) into duplicate_found using p_record,new_value->>changed_column;
     if duplicate_found then raise exception '主数据名称已存在' using errcode='23505'; end if;
   end if;
 end if;
 -- Only newly added references must still be usable; historical links remain valid
 -- when their target has since been disabled. All target tables are fixed here.
 if p_action in ('create','update') then
   for reference in select * from (values
      ('md_customer_address','customer_id','md_customer',false),
      ('md_product','customer_ids','md_customer',true),
      ('md_subitem','maker_ids','md_supplier',true),
      ('md_subitem','product_ids','md_product',true),
      ('md_subitem','parent_id','md_subitem',false)
   ) refs(owner,col,referent,multiple) where owner=target loop
     if p_action='create' or p_values ? reference.col then
       if reference.multiple then
         next_refs := coalesce(nullif(new_value->reference.col,'null'::jsonb),'[]'::jsonb);
         prior_refs := coalesce(nullif(old_value->reference.col,'null'::jsonb),'[]'::jsonb);
       else
         next_refs := case when new_value->>reference.col is null then '[]'::jsonb
                           else jsonb_build_array(new_value->>reference.col) end;
         prior_refs := case when old_value->>reference.col is null then '[]'::jsonb
                            else jsonb_build_array(old_value->>reference.col) end;
       end if;
       for ref_id in select jsonb_array_elements_text(next_refs) loop
         if prior_refs ? ref_id then continue; end if;
         if reference.col='parent_id' and ref_id=p_record then
           raise exception '父记录不能是自己' using errcode='22023';
         end if;
         execute format('select exists(select 1 from public.%I where id=$1 and active and not disabled)',reference.referent)
           into duplicate_found using ref_id;
         if not duplicate_found then
           raise exception '关联记录不存在或已停用: %',ref_id using errcode='22023';
         end if;
       end loop;
     end if;
   end loop;
 end if;
 if target='md_subitem' and p_action='update' and old_value->'name' is distinct from new_value->'name' then
   if exists(select 1 from public.md_subitem where active and id<>p_record and
             lower(btrim(name))=lower(btrim(new_value->>'name'))) then
     raise exception '子件名称已存在' using errcode='23505';
   end if;
 end if;
 if target='md_product' and
    ((p_action='create' and coalesce(new_value->>'manual_part_no',new_value->>'parasitic_part_no','')<>'')
      or (p_action='update' and old_value->'part_no' is distinct from new_value->'part_no')) then
   if exists(select 1 from public.md_product where active and id<>p_record and
             lower(btrim(part_no))=lower(btrim(new_value->>'part_no'))) then
     raise exception '产品料号已存在' using errcode='23505';
   end if;
 end if;
 if p_action='create' then
   execute format('insert into public.%I select (jsonb_populate_record(null::public.%I,$1)).* returning to_jsonb(%I)',
                  target,target,target) into saved using new_value;
 else
   select string_agg(format('%I=v.%I',attname,attname),',') into setters
   from pg_attribute where attrelid=format('public.%I',target)::regclass and attnum>0 and not attisdropped and attname<>'id';
   execute format('update public.%I t set %s from jsonb_populate_record(null::public.%I,$1) v where t.id=$2 returning to_jsonb(t)',
                  target,setters,target) into saved using new_value,p_record;
 end if;
 -- Reconciliation readers use this projection. Keep it in the same transaction
 -- so a slower prior request cannot overwrite a newer supplier contact profile.
 if target='md_supplier' and p_action in ('create','update') then
   insert into public.supplier_profile(feishu_record_id,name,code,category,payment_method,monthly_days,contact,phone,email,synced_at)
   values(p_record,coalesce(nullif(saved->>'name',''),saved->>'full_name'),saved->>'code',saved->>'category',
          saved->>'payment_method',(saved->>'monthly_days')::integer,saved->>'contact',saved->>'phone',saved->>'email',now_at)
   on conflict(feishu_record_id) do update set name=excluded.name,code=excluded.code,category=excluded.category,
     payment_method=excluded.payment_method,monthly_days=excluded.monthly_days,contact=excluded.contact,
     phone=excluded.phone,email=excluded.email,synced_at=excluded.synced_at;
   if p_action='create' and coalesce(saved->>'contact','')<>'' and
      not exists(select 1 from public.supplier_contact where supplier_record_id=p_record) then
     insert into public.supplier_contact(supplier_record_id,name,phone,email,is_default)
     values(p_record,saved->>'contact',saved->>'phone',saved->>'email',true);
   end if;
 end if;
 for changed_column in select jsonb_object_keys(p_values) loop
   if coalesce(old_value,'{}'::jsonb)->changed_column is distinct from saved->changed_column then
     changes := changes || jsonb_build_object(changed_column,jsonb_build_array(old_value->changed_column,saved->changed_column));
   end if;
 end loop;
 new_value := jsonb_build_object('id',p_record,'row',saved,'changed',changes,
                                 'operation_id',p_operation_id,'reused',false);
 insert into public.md_change_log(table_name,record_id,action,actor,via,authority,changes,note,operation_id,request,result)
 values(p_name,p_record,p_action,nullif(p_actor,''),nullif(p_via,''),'md',changes,p_note,
        p_operation_id,requested,new_value);
 return new_value;
end;
$$;
revoke all on function public.md_apply_change(uuid,text,text,text,timestamptz,jsonb,jsonb,text,text,text)
 from public,anon,authenticated;
grant execute on function public.md_apply_change(uuid,text,text,text,timestamptz,jsonb,jsonb,text,text,text)
 to service_role;
notify pgrst,'reload schema';
commit;
