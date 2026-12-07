-- Owner executes in Supabase before deploying logistics tracking.
begin;
create table if not exists public.asn_logistics (
 asn_id uuid primary key references public.supplier_asn(id),
 carrier text not null, tracking_no text not null, phone text not null default '',
 revision integer not null default 1, updated_by text not null,
 updated_at timestamptz not null default now(), audit jsonb not null default '[]'
);
create table if not exists public.asn_logistics_cache (
 key text primary key, attempted_at timestamptz, checked_at timestamptz,
 claim uuid, result jsonb, error text
);
alter table public.asn_logistics enable row level security;
alter table public.asn_logistics_cache enable row level security;
revoke all on public.asn_logistics,public.asn_logistics_cache from public,anon,authenticated;
grant select,insert,update on public.asn_logistics,public.asn_logistics_cache to service_role;

create or replace function public.save_asn_logistics(
 p_asn uuid,p_sid text,p_carrier text,p_number text,p_phone text,p_revision integer,p_ship boolean
) returns jsonb language plpgsql security definer set search_path=public as $$
declare a public.supplier_asn; l public.asn_logistics;
begin
 select * into a from public.supplier_asn where id=p_asn for update;
 if not found or a.supplier_record_id is distinct from p_sid then raise exception '到货预告不存在或无权操作'; end if;
 if a.status not in ('已申报','已发货') then raise exception '当前状态不能修改物流信息'; end if;
 if p_carrier is null or p_carrier !~ '^[a-z0-9_]{2,40}$' or p_number is null or p_number !~ '^[A-Za-z0-9-]{4,32}$'
    or p_phone is null or (p_phone<>'' and p_phone !~ '^[0-9+-]{4,20}$') then raise exception '物流信息格式不正确'; end if;
 if p_carrier in ('shunfeng','shunfengkuaiyun','zhongtong') and p_phone='' then raise exception '该快递公司需要收寄件电话验证'; end if;
 select * into l from public.asn_logistics where asn_id=p_asn;
 if coalesce(l.revision,0) is distinct from p_revision then raise exception '物流信息已变化，请重新打开'; end if;
 if p_ship and a.status<>'已申报' then raise exception '该预告已发货，请刷新确认'; end if;
 insert into public.asn_logistics(asn_id,carrier,tracking_no,phone,updated_by,audit)
 values(p_asn,p_carrier,p_number,p_phone,p_sid,jsonb_build_array(jsonb_build_object('at',now(),'by',p_sid,'carrier',p_carrier,'tracking_no',p_number)))
 on conflict(asn_id) do update set carrier=p_carrier,tracking_no=p_number,phone=p_phone,
 revision=asn_logistics.revision+1,updated_by=p_sid,updated_at=now(),
 audit=asn_logistics.audit||jsonb_build_array(jsonb_build_object('at',now(),'by',p_sid,'carrier',p_carrier,'tracking_no',p_number));
 update public.supplier_asn set tracking_no=p_number,
 status=case when p_ship then '已发货' else status end,
 shipped_at=case when p_ship then now() else shipped_at end where id=p_asn;
 select * into l from public.asn_logistics where asn_id=p_asn;
 return to_jsonb(l)-'audit';
end;
$$;

-- Persistent per-waybill 30-minute cooldown, including failures; survives restarts.
create or replace function public.claim_asn_logistics(p_asn uuid,p_claim uuid)
returns jsonb language plpgsql security definer set search_path=public as $$
declare l public.asn_logistics; c public.asn_logistics_cache; k text; global_time timestamptz;
begin
 select * into l from public.asn_logistics where asn_id=p_asn;
 if not found then raise exception '请供应商先填写快递公司和单号'; end if;
 if exists(select 1 from public.supplier_asn where id=p_asn and status='已取消') then raise exception '该到货预告已取消'; end if;
 k:=l.carrier||':'||upper(l.tracking_no);
 perform pg_advisory_xact_lock(hashtextextended('kuaidi100-query',0));
 select * into c from public.asn_logistics_cache where key=k;
 if c.attempted_at>now()-interval '30 minutes' then
   return jsonb_build_object('claimed',false,'cache',to_jsonb(c)-'claim','shipment',to_jsonb(l)-'audit'-'phone');
 end if;
 select attempted_at into global_time from public.asn_logistics_cache where key='__global__';
 if global_time>now()-interval '1 second' then raise exception '其他物流正在查询，请稍后再试'; end if;
 insert into public.asn_logistics_cache(key,attempted_at) values('__global__',now())
 on conflict(key) do update set attempted_at=excluded.attempted_at;
 insert into public.asn_logistics_cache(key,attempted_at,claim,error) values(k,now(),p_claim,'查询处理中；若未返回结果，请在下次可查询时间重试')
 on conflict(key) do update set attempted_at=excluded.attempted_at,claim=p_claim,error=excluded.error
 returning * into c;
 return jsonb_build_object('claimed',true,'cache',to_jsonb(c),'shipment',to_jsonb(l)-'audit');
end;
$$;
revoke all on function public.save_asn_logistics(uuid,text,text,text,text,integer,boolean) from public,anon,authenticated;
revoke all on function public.claim_asn_logistics(uuid,uuid) from public,anon,authenticated;
grant execute on function public.save_asn_logistics(uuid,text,text,text,text,integer,boolean) to service_role;
grant execute on function public.claim_asn_logistics(uuid,uuid) to service_role;
notify pgrst,'reload schema';
commit;
