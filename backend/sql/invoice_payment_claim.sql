-- Owner executes before deploying payment invoice reissues. Original ERP rows are read-only.
begin;
create sequence if not exists public.invoice_payment_claim_seq;
create table if not exists public.invoice_payment_claim (
 id uuid primary key,
 request_hash text not null,
 claim_no text not null unique,
 source_id text not null,
 source_invoice_no text not null,
 issue_date date not null,
 original_amount numeric(24,2) not null,
 amount numeric(24,2) not null,
 adjustment numeric(24,2) not null,
 status text not null default 'active' check(status in ('active','superseded','cancelled')),
 snapshot jsonb not null,
 lines jsonb not null check(jsonb_typeof(lines)='array'),
 reason text not null,
 created_by text not null,
 created_at timestamptz not null default now(),
 cancelled_by text, cancelled_at timestamptz, cancel_reason text
);
create unique index if not exists invoice_payment_claim_active on public.invoice_payment_claim(source_id) where status='active';
alter table public.invoice_payment_claim enable row level security;
revoke all on public.invoice_payment_claim from public,anon,authenticated;
grant select,insert,update on public.invoice_payment_claim to service_role;
revoke all on sequence public.invoice_payment_claim_seq from public,anon,authenticated;
grant usage,select on sequence public.invoice_payment_claim_seq to service_role;

create or replace function public.issue_invoice_payment_claim(p_request jsonb)
returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare old public.invoice_payment_claim; c jsonb; source public.erp_record; v_no text;
 v_source text:=p_request->>'source_id'; v_hash text:=md5(p_request::text); v_total numeric;
begin
 -- Same source is serialized, including cancelling or superseding its claim.
 perform pg_advisory_xact_lock(hashtextextended('invoice-payment-claim:'||v_source,0));
 select * into old from public.invoice_payment_claim where id=(p_request->>'id')::uuid;
 if found then
   if old.request_hash<>v_hash then raise exception '请求编号已用于其他内容，请重新载入'; end if;
   return to_jsonb(old);
 end if;
 -- Serialize against the existing receipt INSERT endpoint, without changing that ledger.
 lock table public.ar_receipt in share row exclusive mode;
 if coalesce(p_request->>'created_by','')='' or length(coalesce(p_request->>'reason','')) not between 1 and 500 then
   raise exception '请填写操作人及重开原因';
 end if;
 if jsonb_array_length(p_request->'snapshot'->'versions')<2 then raise exception '原单快照不完整'; end if;
 for c in select value from jsonb_array_elements(p_request->'snapshot'->'versions')
          order by value->>'table_id',value->>'record_id' loop
   select * into source from public.erp_record where table_id=c->>'table_id' and record_id=c->>'record_id' for update;
   if not found or source.deleted_at is not null or source.last_modified_time<>(c->>'version')::bigint then
     raise exception '原单已变化，请重新载入' using errcode='40001';
   end if;
 end loop;
 select * into source from public.erp_record where table_id=p_request->>'master_table' and record_id=v_source;
 if not found or source.deleted_at is not null or coalesce(source.fields->>'备注','') like '%[已撤销]%' then
   raise exception '原INV不存在或已撤销';
 end if;
 v_no:=source.fields->>'INVOICE号';
 if v_no is distinct from p_request->>'source_invoice_no' then raise exception '原INV号已变化'; end if;
 if exists(select 1 from public.erp_record r where r.table_id=p_request->>'detail_table'
   and r.deleted_at is null and r.fields->'关联出货单' ? v_source
   and coalesce(r.fields->>'备注','') not like '%[已撤销]%'
   and not exists(select 1 from jsonb_array_elements(p_request->'snapshot'->'versions') v
     where v->>'table_id'=r.table_id and v->>'record_id'=r.record_id)) then
   raise exception '原INV增加了明细，请重新载入';
 end if;
 if exists(select 1 from public.ar_receipt where amount>0 and
     (invoice_no=v_no or invoice_no in (select claim_no from public.invoice_payment_claim where source_id=v_source))) then
   raise exception '已有收款记录，不能重开；请先由财务核对';
 end if;
 select sum((value->>'amount')::numeric) into v_total from jsonb_array_elements(p_request->'lines');
 if v_total is null or v_total<0 or v_total<>(p_request->>'amount')::numeric or
    (p_request->>'adjustment')::numeric<>v_total-(p_request->>'original_amount')::numeric then
   raise exception '请款金额校验失败';
 end if;
 update public.invoice_payment_claim set status='superseded' where source_id=v_source and status='active';
 insert into public.invoice_payment_claim(id,request_hash,claim_no,source_id,source_invoice_no,issue_date,
  original_amount,amount,adjustment,snapshot,lines,reason,created_by)
 values((p_request->>'id')::uuid,v_hash,'INV-C-'||to_char((p_request->>'issue_date')::date,'YYYYMMDD')||'-'||nextval('public.invoice_payment_claim_seq'),
  v_source,v_no,(p_request->>'issue_date')::date,(p_request->>'original_amount')::numeric,v_total,
  (p_request->>'adjustment')::numeric,p_request->'snapshot',p_request->'lines',p_request->>'reason',p_request->>'created_by')
 returning * into old;
 return to_jsonb(old);
end;
$$;
create or replace function public.receive_invoice_payment_claim(p_request jsonb)
returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare c public.invoice_payment_claim; r public.ar_receipt; wanted jsonb; paid numeric;
 v_source text; v_amount numeric:=(p_request->'row'->>'amount')::numeric;
begin
 select source_id into v_source from public.invoice_payment_claim where id=(p_request->>'claim_id')::uuid;
 if not found then raise exception '请款单不存在'; end if;
 perform pg_advisory_xact_lock(hashtextextended('invoice-payment-claim:'||v_source,0));
 lock table public.ar_receipt in share row exclusive mode;
 select * into c from public.invoice_payment_claim where id=(p_request->>'claim_id')::uuid for update;
 if c.status<>'active' then raise exception '请款单已变化，请重新载入后确认回款'; end if;
 wanted:=(p_request->'row')||jsonb_build_object('invoice_no',c.source_invoice_no,'due_amount',c.amount,'customer',c.snapshot->>'customer');
 select * into r from public.ar_receipt where id=(wanted->>'id')::uuid;
 if found then
   if not (to_jsonb(r) @> wanted) then raise exception '回款请求编号重复且内容不一致'; end if;
   return to_jsonb(r);
 end if;
 if v_amount is null or v_amount<=0 or v_amount::text in ('NaN','Infinity','-Infinity') then raise exception '回款金额无效'; end if;
 select coalesce(sum(amount),0) into paid from public.ar_receipt where invoice_no=c.source_invoice_no;
 if v_amount>c.amount-paid then raise exception '回款超过该请款单剩余应收，请核对'; end if;
 if coalesce(wanted->>'confirmed_by','')='' then raise exception '缺少财务确认人'; end if;
 insert into public.ar_receipt(id,invoice_no,customer,due_amount,amount,received_date,settle_kind,reason,method,note,confirmed_by)
 values((wanted->>'id')::uuid,c.source_invoice_no,wanted->>'customer',c.amount,v_amount,(wanted->>'received_date')::date,
   wanted->>'settle_kind',wanted->>'reason',wanted->>'method',wanted->>'note',wanted->>'confirmed_by') returning * into r;
 return to_jsonb(r);
end;
$$;

-- A live replacement freezes its source snapshots, including old shipment quantities.
create or replace function public.guard_invoice_payment_claim_source()
returns trigger language plpgsql security definer set search_path=public,pg_temp as $$
declare link text;
begin
 if TG_OP='UPDATE' then
   if new.fields is not distinct from old.fields and new.deleted_at is not distinct from old.deleted_at then return new; end if;
 end if;
 -- Use the issue RPC's same lock before checking an association, including a new detail INSERT.
 -- A concurrent addition either finishes first (snapshot check fails) or sees the active claim.
 for link in select distinct value from (
   select jsonb_array_elements_text(case when TG_OP<>'DELETE' and jsonb_typeof(new.fields->'关联出货单')='array' then new.fields->'关联出货单' else '[]'::jsonb end) value
   union select jsonb_array_elements_text(case when TG_OP<>'INSERT' and jsonb_typeof(old.fields->'关联出货单')='array' then old.fields->'关联出货单' else '[]'::jsonb end)
   union select case when TG_OP='DELETE' then old.record_id else new.record_id end
 ) refs order by value loop
   perform pg_advisory_xact_lock(hashtextextended('invoice-payment-claim:'||link,0));
 end loop;
 if TG_OP in ('INSERT','UPDATE') and exists(
   select 1 from public.invoice_payment_claim c where c.status='active'
   and new.fields->'关联出货单' ? c.source_id
   and exists(select 1 from jsonb_array_elements(c.snapshot->'versions') v
     where v->>'table_id'=new.table_id and v->>'record_id'<>c.source_id)) then
   raise exception '原INV已有有效重开请款单，不能增加或修改其出货明细';
 end if;
 if TG_OP='INSERT' then return new; end if;
 if exists(select 1 from public.invoice_payment_claim c, jsonb_array_elements(c.snapshot->'versions') v
   where c.status='active' and v->>'table_id'=old.table_id and v->>'record_id'=old.record_id) then
   raise exception '原INV已有有效重开请款单，请先核对并撤销请款单再修改原单';
 end if;
 if TG_OP='DELETE' then return old; end if;
 return new;
end;
$$;
drop trigger if exists guard_invoice_payment_claim_source on public.erp_record;
create trigger guard_invoice_payment_claim_source before insert or update or delete on public.erp_record
for each row execute function public.guard_invoice_payment_claim_source();

-- Protect even a legacy receipt request that started before a reissue was committed.
create or replace function public.guard_invoice_payment_claim_receipt()
returns trigger language plpgsql security definer set search_path=public,pg_temp as $$
declare c public.invoice_payment_claim; paid numeric;
begin
 select * into c from public.invoice_payment_claim where status='active'
   and (source_invoice_no=new.invoice_no or claim_no=new.invoice_no) for update;
 if not found then
   if new.invoice_no like 'INV-C-%' then raise exception '请款单不存在或已失效'; end if;
   return new;
 end if;
 new.invoice_no:=c.source_invoice_no;
 new.due_amount:=c.amount;
 select coalesce(sum(amount),0) into paid from public.ar_receipt where invoice_no=c.source_invoice_no;
 if new.amount is null or new.amount<=0 or new.amount::text in ('NaN','Infinity','-Infinity') or new.amount>c.amount-paid then
   raise exception '回款超过当前请款单剩余应收或金额无效';
 end if;
 if new.settle_kind='全额' and new.amount<>c.amount-paid then raise exception '全额回款须等于剩余应收'; end if;
 return new;
end;
$$;
drop trigger if exists guard_invoice_payment_claim_receipt on public.ar_receipt;
create trigger guard_invoice_payment_claim_receipt before insert on public.ar_receipt
for each row execute function public.guard_invoice_payment_claim_receipt();

create or replace function public.cancel_invoice_payment_claim(p_request jsonb)
returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare c public.invoice_payment_claim; v_source text;
begin
 select source_id into v_source from public.invoice_payment_claim where id=(p_request->>'id')::uuid;
 if not found then raise exception '请款单不存在'; end if;
 perform pg_advisory_xact_lock(hashtextextended('invoice-payment-claim:'||v_source,0));
 lock table public.ar_receipt in share row exclusive mode;
 select * into c from public.invoice_payment_claim where id=(p_request->>'id')::uuid for update;
 if c.status='cancelled' then return to_jsonb(c); end if;
 if c.status<>'active' then raise exception '历史版本不能撤销'; end if;
 if exists(select 1 from public.ar_receipt where amount>0 and
   (invoice_no=c.source_invoice_no or invoice_no in (select claim_no from public.invoice_payment_claim where source_id=v_source))) then
   raise exception '已有回款记录，不能撤销请款单';
 end if;
 if coalesce(p_request->>'by','')='' or length(coalesce(p_request->>'reason','')) not between 1 and 500 then
   raise exception '请填写撤销人及原因';
 end if;
 update public.invoice_payment_claim set status='cancelled',cancelled_by=p_request->>'by',cancelled_at=now(),cancel_reason=p_request->>'reason'
 where id=c.id returning * into c;
 return to_jsonb(c);
end;
$$;
revoke all on function public.issue_invoice_payment_claim(jsonb) from public,anon,authenticated;
revoke all on function public.cancel_invoice_payment_claim(jsonb) from public,anon,authenticated;
grant execute on function public.issue_invoice_payment_claim(jsonb) to service_role;
grant execute on function public.cancel_invoice_payment_claim(jsonb) to service_role;
revoke all on function public.receive_invoice_payment_claim(jsonb) from public,anon,authenticated;
revoke all on function public.guard_invoice_payment_claim_source() from public,anon,authenticated;
revoke all on function public.guard_invoice_payment_claim_receipt() from public,anon,authenticated;
grant execute on function public.receive_invoice_payment_claim(jsonb) to service_role;
notify pgrst,'reload schema';
commit;
