-- 视图:在 000_baseline.sql 和其余 sql 文件之后执行。
-- 由生产库的视图定义只读导出生成。security_invoker = true:按查询者的权限读底表,
-- 所以浏览器的 anon key 不能借视图绕过底表的行级权限;后端用 service_role,不受影响。

create or replace view public.complete_design_configs with (security_invoker = true) as
SELECT dc.id,
    dc.name,
    dc.description,
    dc.created_by,
    dc.created_at,
    dc.is_active,
    jsonb_build_object('tplg', ep.tplg, 'Lm_uH', ep.lm_uh, 'nn_fb', ep.nn_fb, 'fs_kHz', ep.fs_khz, 'Np', ep.np, 'Ns', ep.ns, 'Pout_fb', ep.pout_fb, 'Vin_max', ep.vin_max, 'Vin_min', ep.vin_min, 'Vout_fb', ep.vout_fb, 'Nwdg_out', ep.nwdg_out, 'Pout_other', ep.pout_other, 'Vout_other', ep.vout_other) AS electrical,
    jsonb_build_object('Ns_max', sp.ns_max, 'Ns_min', sp.ns_min, 'nn_vec', sp.nn_vec, 'Bmax_vec', sp.bmax_vec, 'coreMaterial', sp.core_material, 'tcoz_vec', sp.tcoz_vec, 'Kused_max', sp.kused_max, 'Kused_min', sp.kused_min, 'Lm_vec_uH', sp.lm_vec_uh, 'w0_max_mm', sp.w0_max_mm, 'w0_min_mm', sp.w0_min_mm, 'w2_max_mm', sp.w2_max_mm, 'w2_min_mm', sp.w2_min_mm, 'Kused_step', sp.kused_step, 'w0_step_mm', sp.w0_step_mm, 'w2_step_mm', sp.w2_step_mm, 'group_num_p', sp.group_num_p, 'Kp_ratio_max', sp.kp_ratio_max, 'Kp_ratio_min', sp.kp_ratio_min) AS search_space,
    jsonb_build_object('Vsemi_p_max', cp.vsemi_p_max, 'Vsemi_s_max', cp.vsemi_s_max, 'htot_max_mm', cp.htot_max_mm, 'ltot_max_mm', cp.ltot_max_mm, 'tPCB_max_mm', cp.tpcb_max_mm, 'wtot_max_mm', cp.wtot_max_mm) AS constraints,
    jsonb_build_object('Fr', dc2.fr, 'Eff', dc2.eff, 'Ffe', dc2.ffe, 'err', dc2.err, 'lam', dc2.lam, 'Tref', dc2.tref, 'un_mm', dc2.un_mm, 'tFR4_mm', dc2.tfr4_mm, 'd_pad_mm', dc2.d_pad_mm, 'dunit_mm', dc2.dunit_mm, 'sCore_mm', dc2.score_mm, 'sEdge_mm', dc2.sedge_mm, 'd_vias_mm', dc2.d_vias_mm, 'jterm_max', dc2.jterm_max, 'dl_creepage_mm', dc2.dl_creepage_mm, 'spacing_1500v_units', dc2.spacing_1500v_units, 'spacing_3000v_units', dc2.spacing_3000v_units) AS constants
   FROM design_configs dc
     LEFT JOIN electrical_params ep ON dc.id = ep.config_id
     LEFT JOIN search_space_params sp ON dc.id = sp.config_id
     LEFT JOIN constraint_params cp ON dc.id = cp.config_id
     LEFT JOIN design_constants dc2 ON dc.id = dc2.config_id;

create or replace view public.inv_batch_balance with (security_invoker = true) as
SELECT batch_record_id,
    max(batch_code) AS batch_code,
    max(material) AS material,
    max(material_code) AS material_code,
    max(material_record_id) AS material_record_id,
    sum(
        CASE
            WHEN direction = 'in'::text AND status = '有效'::text THEN qty
            ELSE 0::numeric
        END) AS qty_in,
    sum(
        CASE
            WHEN direction = 'out'::text AND status = '有效'::text THEN qty
            ELSE 0::numeric
        END) AS qty_out,
    sum(
        CASE
            WHEN status = '有效'::text THEN
            CASE
                WHEN direction = 'in'::text THEN qty
                ELSE - qty
            END
            ELSE 0::numeric
        END) AS qty_stock
   FROM inv_movement
  GROUP BY batch_record_id;

create or replace view public.invalid_records with (security_invoker = true) as
SELECT id,
    feishu_record_id,
    feishu_table_id,
    "timestamp",
    product_code,
    serial_code,
    record_number,
    core_number,
    overall,
    items,
    inserted_at,
    identifier,
    is_core_inspection,
    is_valid
   FROM test_records
  WHERE NOT is_valid
  ORDER BY "timestamp" DESC;

create or replace view public.pdtest_recipes_latest with (security_invoker = true) as
SELECT DISTINCT ON (recipe_id) recipe_id,
    revision,
    name,
    product_code,
    recipe,
    digest,
    demo,
    saved_at
   FROM pdtest_recipe_versions
  ORDER BY recipe_id, revision DESC;

create or replace view public.qualified_products with (security_invoker = true) as
SELECT DISTINCT ON (identifier) identifier,
    product_code,
    is_core_inspection,
    serial_code,
    record_number,
    core_number,
    "timestamp" AS qualified_at,
    items
   FROM test_records
  WHERE is_valid AND overall = 'PASS'::text
  ORDER BY identifier, "timestamp" DESC;

create or replace view public.rd_project_overview with (security_invoker = true) as
SELECT p.id AS project_id,
    COALESCE(NULLIF(p.part_no, ''::text), p.product_name) AS project,
    p.product_name AS project_name,
    p.stage,
    p.owner,
    latest.id AS latest_event_id,
    latest.summary AS latest_summary,
    latest.reporter AS latest_reporter,
    latest.status AS latest_status,
    latest.kind AS latest_kind,
    latest.blocked_by AS latest_blocked_by,
    latest.next_step AS latest_next_step,
    latest.occurred_at AS last_activity_at,
    counts.recent_blocker_event_count,
    counts.recent_waiting_event_count,
    counts.recent_event_count
   FROM product_project p
     LEFT JOIN LATERAL ( SELECT r.id,
            r.summary,
            r.reporter,
            r.status,
            r.kind,
            r.blocked_by,
            r.next_step,
            r.occurred_at
           FROM rd_progress r
          WHERE r.project_id = p.id
          ORDER BY r.occurred_at DESC, r.reported_at DESC, r.id DESC
         LIMIT 1) latest ON true
     LEFT JOIN LATERAL ( SELECT count(*) FILTER (WHERE r.status = '已阻塞'::text AND r.occurred_at >= (now() - '7 days'::interval)) AS recent_blocker_event_count,
            count(*) FILTER (WHERE r.status = '等待'::text AND r.occurred_at >= (now() - '7 days'::interval)) AS recent_waiting_event_count,
            count(*) AS recent_event_count
           FROM rd_progress r
          WHERE r.project_id = p.id AND r.occurred_at >= (now() - '30 days'::interval)) counts ON true
  WHERE p.stage IS DISTINCT FROM '停产'::text AND ( SELECT private.can_read_rd_project(p.id) AS can_read_rd_project);

create or replace view public.unqualified_products with (security_invoker = true) as
SELECT DISTINCT ON (identifier) identifier,
    product_code,
    is_core_inspection,
    serial_code,
    record_number,
    core_number,
    "timestamp" AS last_test_at,
    items
   FROM test_records
  WHERE is_valid AND NOT (identifier IN ( SELECT qualified_products.identifier
           FROM qualified_products))
  ORDER BY identifier, "timestamp" DESC;

create or replace view public.warning_products with (security_invoker = true) as
WITH stats AS (
         SELECT test_records.identifier,
            max(test_records."timestamp") AS last_test_ts,
            max(test_records."timestamp") FILTER (WHERE test_records.overall = 'PASS'::text) AS last_pass_ts,
            bool_or(test_records.overall = 'PASS'::text) AS has_pass
           FROM test_records
          WHERE test_records.is_valid
          GROUP BY test_records.identifier
        )
 SELECT s.identifier,
    r_last.product_code,
    r_last.is_core_inspection,
    r_last.serial_code,
    r_last.record_number,
    r_last.core_number,
    s.last_pass_ts,
    s.last_test_ts,
    r_pass.items AS last_pass_items,
    r_last.items AS last_test_items
   FROM stats s
     JOIN test_records r_last ON r_last.identifier = s.identifier AND r_last."timestamp" = s.last_test_ts
     JOIN test_records r_pass ON r_pass.identifier = s.identifier AND r_pass."timestamp" = s.last_pass_ts
  WHERE s.has_pass AND s.last_test_ts > s.last_pass_ts;

