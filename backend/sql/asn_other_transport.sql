-- Owner executes in Supabase before deploying support for non-parcel transport.
begin;

alter table public.asn_logistics
  add column if not exists transport_type text not null default 'express',
  add column if not exists transport_note text not null default '';
alter table public.supplier_asn
  add column if not exists transport_type text not null default 'express',
  add column if not exists transport_note text not null default '';

create or replace function public.save_asn_logistics_v2(
 p_asn uuid,p_sid text,p_carrier text,p_number text,p_phone text,p_revision integer,p_ship boolean,
 p_transport_type text,p_transport_note text
) returns jsonb language plpgsql security definer set search_path=public as $$
declare a public.supplier_asn; l public.asn_logistics; v_note text;
begin
 v_note:=btrim(coalesce(p_transport_note,''));
 select * into a from public.supplier_asn where id=p_asn for update;
 if not found or a.supplier_record_id is distinct from p_sid then raise exception '到货预告不存在或无权操作'; end if;
 if a.status not in ('已申报','已发货') then raise exception '当前状态不能修改物流信息'; end if;
 if p_transport_type not in ('express','other') or length(v_note)>200 then raise exception '运输方式或说明格式不正确'; end if;
 if p_transport_type='express' then
   if p_carrier is null or p_carrier !~ '^[a-z0-9_]{2,40}$' or p_number is null or p_number !~ '^[A-Za-z0-9-]{4,32}$'
      or p_phone is null or (p_phone<>'' and p_phone !~ '^[0-9+-]{4,20}$') then raise exception '物流信息格式不正确'; end if;
   if p_carrier in ('shunfeng','shunfengkuaiyun','zhongtong') and p_phone='' then raise exception '该快递公司需要收寄件电话验证'; end if;
 else
   if v_note='' or p_carrier<>'other' or coalesce(p_number,'')<>'' or coalesce(p_phone,'')<>'' then raise exception '请填写其他物流或运输方式'; end if;
 end if;
 select * into l from public.asn_logistics where asn_id=p_asn;
 if coalesce(l.revision,0) is distinct from p_revision then raise exception '物流信息已变化，请重新打开'; end if;
 if p_ship and a.status<>'已申报' then raise exception '该预告已发货，请刷新确认'; end if;
 insert into public.asn_logistics(asn_id,carrier,tracking_no,phone,transport_type,transport_note,updated_by,audit)
 values(p_asn,p_carrier,coalesce(p_number,''),coalesce(p_phone,''),p_transport_type,v_note,p_sid,
   jsonb_build_array(jsonb_build_object('at',now(),'by',p_sid,'carrier',p_carrier,'tracking_no',coalesce(p_number,''),'transport_type',p_transport_type,'transport_note',v_note)))
 on conflict(asn_id) do update set carrier=excluded.carrier,tracking_no=excluded.tracking_no,phone=excluded.phone,
 transport_type=excluded.transport_type,transport_note=excluded.transport_note,
 revision=asn_logistics.revision+1,updated_by=p_sid,updated_at=now(),audit=asn_logistics.audit||excluded.audit;
 update public.supplier_asn set tracking_no=coalesce(p_number,''),transport_type=p_transport_type,transport_note=v_note,
   status=case when p_ship then '已发货' else status end,
   shipped_at=case when p_ship then now() else shipped_at end where id=p_asn;
 select * into l from public.asn_logistics where asn_id=p_asn;
 return to_jsonb(l)-'audit';
end;
$$;

revoke all on function public.save_asn_logistics_v2(uuid,text,text,text,text,integer,boolean,text,text) from public,anon,authenticated;
grant execute on function public.save_asn_logistics_v2(uuid,text,text,text,text,integer,boolean,text,text) to service_role;
notify pgrst,'reload schema';
commit;
