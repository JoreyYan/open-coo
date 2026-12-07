begin;

-- One lock per run. Upload retries replace a sequence in the same transaction as its totals.
create or replace function public.loadtest_write_samples(p_run_id uuid, p_rows jsonb)
returns integer language plpgsql security invoker set search_path = '' as $$
declare
    total integer;
    faults integer;
begin
    if jsonb_typeof(p_rows) is distinct from 'array' or jsonb_array_length(p_rows) not between 1 and 1000 then
        raise exception 'Expected 1 to 1000 samples';
    end if;
    perform 1 from public.loadtest_runs where id = p_run_id for update;
    if not found then raise exception 'Unknown load test run'; end if;
    insert into public.loadtest_samples as s (
        run_id, seq, ts, elapsed_s, cycle, stage, meter_input_v,
        meter_input_a, meter_input_w, meter_output_v, meter_output_a, meter_output_w,
        vbus_v, ibus_a, vbat_v, ibat_a, input_w,
        output_w, efficiency, ntc2_r_kohm, ntc2_temp_c, ntc1_raw,
        ntc2_fault
    )
    select p_run_id, r.seq, r.ts, r.elapsed_s, r.cycle, r.stage, r.meter_input_v,
        r.meter_input_a, r.meter_input_w, r.meter_output_v, r.meter_output_a, r.meter_output_w,
        r.vbus_v, r.ibus_a, r.vbat_v, r.ibat_a, r.input_w,
        r.output_w, r.efficiency, r.ntc2_r_kohm, r.ntc2_temp_c, r.ntc1_raw,
        r.ntc2_fault
    from jsonb_populate_recordset(null::public.loadtest_samples, p_rows) r
    on conflict (run_id, seq) do update set (
        ts, elapsed_s, cycle, stage, meter_input_v,
        meter_input_a, meter_input_w, meter_output_v, meter_output_a, meter_output_w,
        vbus_v, ibus_a, vbat_v, ibat_a, input_w,
        output_w, efficiency, ntc2_r_kohm, ntc2_temp_c, ntc1_raw,
        ntc2_fault
    ) = (
        excluded.ts, excluded.elapsed_s, excluded.cycle, excluded.stage, excluded.meter_input_v,
        excluded.meter_input_a, excluded.meter_input_w, excluded.meter_output_v, excluded.meter_output_a, excluded.meter_output_w,
        excluded.vbus_v, excluded.ibus_a, excluded.vbat_v, excluded.ibat_a, excluded.input_w,
        excluded.output_w, excluded.efficiency, excluded.ntc2_r_kohm, excluded.ntc2_temp_c, excluded.ntc1_raw,
        excluded.ntc2_fault
    ) where (
        s.ts, s.elapsed_s, s.cycle, s.stage, s.meter_input_v,
        s.meter_input_a, s.meter_input_w, s.meter_output_v, s.meter_output_a, s.meter_output_w,
        s.vbus_v, s.ibus_a, s.vbat_v, s.ibat_a, s.input_w,
        s.output_w, s.efficiency, s.ntc2_r_kohm, s.ntc2_temp_c, s.ntc1_raw,
        s.ntc2_fault
    ) is distinct from (
        excluded.ts, excluded.elapsed_s, excluded.cycle, excluded.stage, excluded.meter_input_v,
        excluded.meter_input_a, excluded.meter_input_w, excluded.meter_output_v, excluded.meter_output_a, excluded.meter_output_w,
        excluded.vbus_v, excluded.ibus_a, excluded.vbat_v, excluded.ibat_a, excluded.input_w,
        excluded.output_w, excluded.efficiency, excluded.ntc2_r_kohm, excluded.ntc2_temp_c, excluded.ntc1_raw,
        excluded.ntc2_fault
    );

    -- These counts use the run/sequence and partial fault indexes, including for legacy runs.
    select count(*) into total from public.loadtest_samples where run_id = p_run_id;
    select count(*) into faults from public.loadtest_samples where run_id = p_run_id and ntc2_fault is not null;
    update public.loadtest_runs set sample_count = total, ntc_fault_count = faults
        where id = p_run_id and (sample_count, ntc_fault_count) is distinct from (total, faults);
    return total;
end;
$$;

-- Re-reading the same Feishu records must not generate a new row version on every poll.
create or replace function public.sync_feishu_test_batch(p_rows jsonb)
returns integer language plpgsql security invoker set search_path = '' as $$
declare
    changed integer;
begin
    if jsonb_typeof(p_rows) is distinct from 'array' or jsonb_array_length(p_rows) not between 1 and 200 then
        raise exception 'Expected 1 to 200 test records';
    end if;
    insert into public.test_records as t (feishu_record_id,
        feishu_table_id, timestamp, product_code, serial_code, record_number,
        core_number, company, line, station, overall,
        items
    )
    select r.feishu_record_id, r.feishu_table_id, r.timestamp, r.product_code, r.serial_code, r.record_number,
        r.core_number, r.company, r.line, r.station, r.overall,
        r.items
    from jsonb_populate_recordset(null::public.test_records, p_rows) r
    where not exists (
        select 1 from public.test_records old where old.feishu_record_id = r.feishu_record_id
          and (old.feishu_table_id, old.timestamp, old.product_code, old.serial_code,
               old.record_number, old.core_number, old.company, old.line, old.station, old.overall, old.items)
              is not distinct from
              (r.feishu_table_id, r.timestamp, r.product_code, r.serial_code,
               r.record_number, r.core_number, r.company, r.line, r.station, r.overall, r.items)
    )
    on conflict (feishu_record_id) do update set (
        feishu_table_id, timestamp, product_code, serial_code, record_number,
        core_number, company, line, station, overall,
        items
    ) = (
        excluded.feishu_table_id, excluded.timestamp, excluded.product_code, excluded.serial_code, excluded.record_number,
        excluded.core_number, excluded.company, excluded.line, excluded.station, excluded.overall,
        excluded.items
    ) where (
        t.feishu_table_id, t.timestamp, t.product_code, t.serial_code, t.record_number,
        t.core_number, t.company, t.line, t.station, t.overall,
        t.items
    ) is distinct from (
        excluded.feishu_table_id, excluded.timestamp, excluded.product_code, excluded.serial_code, excluded.record_number,
        excluded.core_number, excluded.company, excluded.line, excluded.station, excluded.overall,
        excluded.items
    );
    get diagnostics changed = row_count;
    return changed;
end;
$$;

-- Historical decisions use the identifier across products. Scope the lookup before
-- calculating a result, while retaining the production views' PASS and warning semantics.
create or replace function public.production_label_page(p_product text, p_after text, p_size integer)
returns table(identifier text, outcomes jsonb)
language sql stable security invoker set search_path = '' as $$
    with ids as materialized (
        select distinct t.identifier from public.test_records t
        where t.product_code = p_product and t.is_valid and t.identifier > coalesce(p_after, '')
        order by t.identifier limit greatest(1, least(p_size, 500))
    )
    select i.identifier,
        (case when p.product_code = p_product then jsonb_build_array(jsonb_build_object(
            'priority', 1, 'serial_code', p.serial_code, 'record_number', p.record_number, 'items', p.items))
         else '[]'::jsonb end)
        || coalesce(w.outcomes, '[]'::jsonb)
        || (case when f.product_code = p_product then jsonb_build_array(jsonb_build_object(
            'priority', 3, 'serial_code', f.serial_code, 'record_number', f.record_number, 'items', f.items))
         else '[]'::jsonb end)
    from ids i
    left join lateral (
        select q.identifier, q.product_code, q.serial_code, q.record_number, q.items
        from public.qualified_products q where q.identifier = i.identifier limit 1
    ) p on true
    left join lateral (
        select jsonb_agg(jsonb_build_object('priority', 2, 'serial_code', v.serial_code,
            'record_number', v.record_number, 'items', v.last_pass_items)) as outcomes
        from public.warning_products v
        where p.identifier is not null and v.identifier = i.identifier and v.product_code = p_product
    ) w on true
    left join lateral (
        select t.product_code, t.serial_code, t.record_number, t.items from public.test_records t
        where p.identifier is null and t.identifier = i.identifier and t.is_valid
        order by t.timestamp desc limit 1
    ) f on true
    order by i.identifier;
$$;

revoke all on function public.loadtest_write_samples(uuid, jsonb),
    public.sync_feishu_test_batch(jsonb), public.production_label_page(text, text, integer)
    from public, anon, authenticated;
grant execute on function public.loadtest_write_samples(uuid, jsonb),
    public.sync_feishu_test_batch(jsonb), public.production_label_page(text, text, integer)
    to service_role;

notify pgrst, 'reload schema';
commit;
