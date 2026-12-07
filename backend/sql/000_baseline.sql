-- 建表基线:代码用到、但 backend/sql 里没有单独建表语句的表(早年在 Supabase 后台直接建的)。
-- 由生产库的表结构只读导出生成(只有结构,没有任何数据)。
--
-- 新部署的执行顺序:
--   1. 本文件(000_baseline.sql)
--   2. backend/sql 下其余 .sql 文件,按文件名顺序
--   3. zz_baseline_views.sql(视图,依赖上面建的表)
--
-- 所有表都开了行级权限(row level security)、没有任何策略:浏览器拿着公开的 anon key
-- 读写不了这些表;后端用 service_role 密钥,不受影响。
-- 别的 sql 文件会自己加的约束和索引,这里不重复建。

create sequence if not exists public.bom_position_id_seq;
create sequence if not exists public.bom_position_subitem_id_seq;
create sequence if not exists public.loadtest_diagnostics_id_seq;
create sequence if not exists public.loadtest_events_id_seq;
create sequence if not exists public.loadtest_samples_id_seq;
create sequence if not exists public.subcontract_opening_id_seq;

create table if not exists public.ai_daily_report (
  report_date date not null,
  content text,
  created_at timestamp with time zone default now(),
  constraint ai_daily_report_pkey PRIMARY KEY (report_date)
);
alter table public.ai_daily_report enable row level security;

create table if not exists public.ai_prompt_modules (
  id uuid default gen_random_uuid() not null,
  category text not null,
  title text not null,
  content text not null,
  priority integer default 100 not null,
  is_active boolean default true,
  version text default '1.0.0'::text,
  dependencies jsonb,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  description text,
  constraint ai_prompt_modules_pkey PRIMARY KEY (id)
);
create index if not exists idx_ai_prompts_category on public.ai_prompt_modules USING btree (category);
create index if not exists idx_ai_prompts_priority on public.ai_prompt_modules USING btree (priority);
create index if not exists idx_ai_prompts_active on public.ai_prompt_modules USING btree (is_active);
alter table public.ai_prompt_modules enable row level security;

create table if not exists public.bom_position (
  id bigint default nextval('bom_position_id_seq'::regclass) not null,
  product_name text not null,
  product_feishu_id text,
  position_name text not null,
  position_code text,
  category text,
  unit_qty numeric default 1,
  sort_order integer default 0,
  created_at timestamp with time zone default now(),
  substitution_type text default 'interchangeable'::text,
  self_procured boolean default true,
  loss_rate numeric default 0,
  constraint bom_position_pkey PRIMARY KEY (id)
);
create index if not exists idx_bompos_product on public.bom_position USING btree (product_name);
alter table public.bom_position enable row level security;

create table if not exists public.bom_position_subitem (
  id bigint default nextval('bom_position_subitem_id_seq'::regclass) not null,
  position_id bigint,
  subitem_code text not null,
  subitem_name text,
  created_at timestamp with time zone default now(),
  version text,
  is_active boolean default true,
  approval_status text default '未送审'::text,
  approval_no text,
  approval_date date,
  approval_url text,
  constraint bom_position_subitem_pkey PRIMARY KEY (id),
  constraint bom_position_subitem_position_id_fkey FOREIGN KEY (position_id) REFERENCES bom_position(id) ON DELETE CASCADE
);
create index if not exists idx_bomsub_pos on public.bom_position_subitem USING btree (position_id);
alter table public.bom_position_subitem enable row level security;

create table if not exists public.chat_sessions (
  id uuid default gen_random_uuid() not null,
  session_id text not null,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  metadata jsonb default '{}'::jsonb,
  user_id uuid,
  title text default '新对话'::text not null,
  is_active boolean default true not null,
  kind text default 'ai'::text not null,
  constraint chat_sessions_pkey PRIMARY KEY (id),
  constraint chat_sessions_session_id_key UNIQUE (session_id),
  constraint chat_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);
create index if not exists idx_chat_sessions_session_id on public.chat_sessions USING btree (session_id);
create index if not exists idx_chat_sessions_created_at on public.chat_sessions USING btree (created_at);
create index if not exists idx_chat_sessions_user_id on public.chat_sessions USING btree (user_id);
create index if not exists idx_chat_sessions_updated_at on public.chat_sessions USING btree (updated_at DESC);
alter table public.chat_sessions enable row level security;

create table if not exists public.design_configs (
  id uuid default gen_random_uuid() not null,
  name text not null,
  description text,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  created_by text,
  is_active boolean default true,
  terminal_mode character varying(20) default 'auto'::character varying,
  constraint design_configs_pkey PRIMARY KEY (id),
  constraint design_configs_name_key UNIQUE (name),
  constraint valid_terminal_mode CHECK (((terminal_mode)::text = ANY ((ARRAY['auto'::character varying, 'advanced'::character varying])::text[])))
);
create index if not exists idx_design_configs_name on public.design_configs USING btree (name);
create index if not exists idx_design_configs_active on public.design_configs USING btree (is_active);
alter table public.design_configs enable row level security;

create table if not exists public.constraint_params (
  id uuid default gen_random_uuid() not null,
  config_id uuid,
  wtot_max_mm double precision default 38 not null,
  htot_max_mm double precision default 28 not null,
  ltot_max_mm double precision default 30 not null,
  tpcb_max_mm double precision default 5.5 not null,
  vsemi_p_max double precision default 1000,
  vsemi_s_max double precision default 1000,
  created_at timestamp with time zone default now(),
  constraint constraint_params_pkey PRIMARY KEY (id),
  constraint constraint_params_config_id_key UNIQUE (config_id),
  constraint constraint_params_config_id_fkey FOREIGN KEY (config_id) REFERENCES design_configs(id) ON DELETE CASCADE
);
alter table public.constraint_params enable row level security;

create table if not exists public.core_materials (
  id uuid default gen_random_uuid() not null,
  material_name text not null,
  manufacturer text,
  alpha double precision not null,
  beta double precision not null,
  k double precision not null,
  ct0 double precision not null,
  ct1 double precision not null,
  ct2 double precision default 0,
  ct3 double precision default 0,
  saturation_flux_density double precision,
  curie_temperature double precision,
  initial_permeability double precision,
  is_default boolean default false,
  is_active boolean default true,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  description text,
  constraint core_materials_pkey PRIMARY KEY (id),
  constraint core_materials_material_name_key UNIQUE (material_name)
);
create index if not exists idx_core_materials_is_default on public.core_materials USING btree (is_default);
create index if not exists idx_core_materials_is_active on public.core_materials USING btree (is_active);
alter table public.core_materials enable row level security;

create table if not exists public.optimization_results (
  id uuid default gen_random_uuid() not null,
  config_id uuid,
  run_timestamp timestamp with time zone default now(),
  total_designs integer not null,
  pareto_designs integer not null,
  execution_time_sec double precision not null,
  best_loss_design jsonb,
  best_price_design jsonb,
  cache_stats jsonb,
  pareto_stats jsonb,
  created_at timestamp with time zone default now(),
  constraint optimization_results_pkey PRIMARY KEY (id),
  constraint optimization_results_config_id_fkey FOREIGN KEY (config_id) REFERENCES design_configs(id) ON DELETE CASCADE
);
create index if not exists idx_optimization_results_config on public.optimization_results USING btree (config_id);
create index if not exists idx_optimization_results_timestamp on public.optimization_results USING btree (run_timestamp);
alter table public.optimization_results enable row level security;

create table if not exists public.design_candidates (
  id uuid default gen_random_uuid() not null,
  result_id uuid,
  is_pareto boolean default false,
  ptot double precision not null,
  price double precision not null,
  design_data jsonb not null,
  created_at timestamp with time zone default now(),
  constraint design_candidates_pkey PRIMARY KEY (id),
  constraint design_candidates_result_id_fkey FOREIGN KEY (result_id) REFERENCES optimization_results(id) ON DELETE CASCADE
);
create index if not exists idx_design_candidates_result on public.design_candidates USING btree (result_id);
create index if not exists idx_design_candidates_pareto on public.design_candidates USING btree (is_pareto);
create index if not exists idx_design_candidates_ptot on public.design_candidates USING btree (ptot);
create index if not exists idx_design_candidates_price on public.design_candidates USING btree (price);
alter table public.design_candidates enable row level security;

create table if not exists public.design_constants (
  id uuid default gen_random_uuid() not null,
  config_id uuid,
  lam double precision default 1.0,
  tfr4_mm double precision default 0.15,
  err double precision default 0.012,
  un_mm double precision default 0.05,
  eff double precision default 0.85,
  sedge_mm double precision default 0.6,
  score_mm double precision default 0.1,
  d_pad_mm double precision default 1.6,
  d_vias_mm double precision default 0.6,
  fr double precision default 2.197,
  ffe double precision default 1.6,
  tref double precision default 100,
  dl_creepage_mm double precision default 5.0,
  created_at timestamp with time zone default now(),
  jterm_max double precision default 10000000,
  dunit_mm double precision default 2.54,
  spacing_3000v_units integer default 4,
  spacing_1500v_units integer default 2,
  core_material_id uuid,
  constraint design_constants_pkey PRIMARY KEY (id),
  constraint design_constants_config_id_key UNIQUE (config_id),
  constraint design_constants_config_id_fkey FOREIGN KEY (config_id) REFERENCES design_configs(id) ON DELETE CASCADE,
  constraint design_constants_core_material_id_fkey FOREIGN KEY (core_material_id) REFERENCES core_materials(id)
);
alter table public.design_constants enable row level security;

create table if not exists public.design_favorites (
  id uuid default uuid_generate_v4() not null,
  user_id uuid not null,
  design_data jsonb not null,
  result_id uuid,
  notes text,
  created_at timestamp with time zone default CURRENT_TIMESTAMP,
  constraint design_favorites_pkey PRIMARY KEY (id),
  constraint design_favorites_result_id_fkey FOREIGN KEY (result_id) REFERENCES optimization_results(id) ON DELETE SET NULL,
  constraint design_favorites_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);
create index if not exists idx_design_favorites_user_id on public.design_favorites USING btree (user_id);
create index if not exists idx_design_favorites_created_at on public.design_favorites USING btree (created_at DESC);
create unique index if not exists design_favorites_user_id_design_id_key on public.design_favorites USING btree (user_id, ((design_data ->> 'id'::text))) WHERE ((design_data ->> 'id'::text) IS NOT NULL);
alter table public.design_favorites enable row level security;

create table if not exists public.electrical_params (
  id uuid default gen_random_uuid() not null,
  config_id uuid,
  tplg text default 'normal_flyback'::text,
  fs_khz double precision not null,
  nn_fb double precision not null,
  lm_uh double precision not null,
  nwdg_out integer not null,
  vout_fb double precision not null,
  vout_other double precision[] default '{}'::double precision[] not null,
  pout_fb double precision not null,
  pout_other double precision[] default '{}'::double precision[] not null,
  vin_min double precision not null,
  vin_max double precision not null,
  created_at timestamp with time zone default now(),
  np integer,
  ns integer,
  constraint electrical_params_pkey PRIMARY KEY (id),
  constraint electrical_params_config_id_key UNIQUE (config_id),
  constraint electrical_params_config_id_fkey FOREIGN KEY (config_id) REFERENCES design_configs(id) ON DELETE CASCADE
);
alter table public.electrical_params enable row level security;

create table if not exists public.frontend_defaults (
  id uuid default gen_random_uuid() not null,
  vin_min double precision default 200,
  vin_max double precision default 800,
  fs_khz double precision default 50,
  vout_fb double precision default 24,
  pout_fb double precision default 43,
  vout_other jsonb default '[]'::jsonb,
  pout_other jsonb default '[]'::jsonb,
  lm_uh double precision default 1000,
  wtot_max_mm double precision default 38,
  htot_max_mm double precision default 28,
  ltot_max_mm double precision default 30,
  eff double precision default 0.85,
  updated_at timestamp with time zone default now(),
  updated_by text default 'system'::text,
  description text default '前端表单默认值配置'::text,
  vsemi_p_max numeric default '10000000000'::numeric,
  vsemi_s_max numeric default '10000000000'::numeric,
  constraint frontend_defaults_pkey PRIMARY KEY (id)
);
alter table public.frontend_defaults enable row level security;

create table if not exists public.pricing_strategies (
  id uuid default gen_random_uuid() not null,
  name text not null,
  description text,
  base_cost numeric(10,2) not null,
  min_price numeric(10,2) not null,
  tiers jsonb not null,
  strategy_type text default 'fixed_tiers'::text,
  applicable_to text[],
  created_by uuid,
  is_active boolean default true,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  constraint pricing_strategies_pkey PRIMARY KEY (id),
  constraint pricing_strategies_created_by_fkey FOREIGN KEY (created_by) REFERENCES auth.users(id)
);
create index if not exists idx_pricing_strategies_active on public.pricing_strategies USING btree (is_active);
create index if not exists idx_pricing_strategies_type on public.pricing_strategies USING btree (strategy_type);
create index if not exists idx_pricing_strategies_created_by on public.pricing_strategies USING btree (created_by);
alter table public.pricing_strategies enable row level security;

create table if not exists public.group_orders (
  id uuid default gen_random_uuid() not null,
  design_id uuid not null,
  creator_id uuid not null,
  pricing_strategy_id uuid not null,
  target_participants integer not null,
  min_participants integer default 1,
  max_participants integer,
  current_participants integer default 0,
  current_price_per_unit numeric(10,2),
  current_total_revenue numeric(10,2),
  current_profit numeric(10,2),
  status text default 'active'::text not null,
  expires_at timestamp with time zone,
  created_at timestamp with time zone default now(),
  completed_at timestamp with time zone,
  cancelled_at timestamp with time zone,
  title text,
  description text,
  notes text,
  constraint group_orders_pkey PRIMARY KEY (id),
  constraint group_orders_status_check CHECK ((status = ANY (ARRAY['active'::text, 'completed'::text, 'cancelled'::text]))),
  constraint group_orders_creator_id_fkey FOREIGN KEY (creator_id) REFERENCES auth.users(id),
  constraint group_orders_design_id_fkey FOREIGN KEY (design_id) REFERENCES design_candidates(id) ON DELETE CASCADE,
  constraint group_orders_pricing_strategy_id_fkey FOREIGN KEY (pricing_strategy_id) REFERENCES pricing_strategies(id)
);
create index if not exists idx_group_orders_status on public.group_orders USING btree (status);
create index if not exists idx_group_orders_design on public.group_orders USING btree (design_id);
create index if not exists idx_group_orders_creator on public.group_orders USING btree (creator_id);
create index if not exists idx_group_orders_active on public.group_orders USING btree (status, created_at) WHERE (status = 'active'::text);
create index if not exists idx_group_orders_pricing_strategy on public.group_orders USING btree (pricing_strategy_id);
alter table public.group_orders enable row level security;

create table if not exists public.group_order_participants (
  id uuid default gen_random_uuid() not null,
  group_order_id uuid not null,
  user_id uuid not null,
  price_at_join numeric(10,2) not null,
  quantity integer default 1,
  payment_status text default 'pending'::text,
  payment_amount numeric(10,2),
  paid_at timestamp with time zone,
  joined_at timestamp with time zone default now(),
  contact_info jsonb,
  constraint group_order_participants_pkey PRIMARY KEY (id),
  constraint group_order_participants_group_order_id_user_id_key UNIQUE (group_order_id, user_id),
  constraint group_order_participants_payment_status_check CHECK ((payment_status = ANY (ARRAY['pending'::text, 'paid'::text, 'refunded'::text]))),
  constraint group_order_participants_group_order_id_fkey FOREIGN KEY (group_order_id) REFERENCES group_orders(id) ON DELETE CASCADE,
  constraint group_order_participants_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id)
);
create index if not exists idx_participants_group_order on public.group_order_participants USING btree (group_order_id);
create index if not exists idx_participants_user on public.group_order_participants USING btree (user_id);
create index if not exists idx_participants_payment on public.group_order_participants USING btree (payment_status);
create index if not exists idx_participants_joined_at on public.group_order_participants USING btree (joined_at DESC);
alter table public.group_order_participants enable row level security;

create table if not exists public.inv_movement (
  id uuid default gen_random_uuid() not null,
  src_key text not null,
  direction text not null,
  qty numeric default 0 not null,
  happened_at timestamp with time zone,
  kind text,
  material text,
  material_code text,
  material_record_id text,
  batch_code text,
  batch_record_id text,
  order_no text,
  outbound_no text,
  counterparty text,
  unit_price numeric,
  status text default '有效'::text not null,
  remark text,
  source text default 'feishu-sync'::text,
  synced_at timestamp with time zone default now(),
  constraint inv_movement_pkey PRIMARY KEY (id),
  constraint inv_movement_src_key_key UNIQUE (src_key),
  constraint inv_movement_direction_check CHECK ((direction = ANY (ARRAY['in'::text, 'out'::text])))
);
create index if not exists idx_invmov_mat on public.inv_movement USING btree (material_record_id);
create index if not exists idx_invmov_batch on public.inv_movement USING btree (batch_record_id);
create index if not exists idx_invmov_dir on public.inv_movement USING btree (direction, status);
alter table public.inv_movement enable row level security;

create table if not exists public.inv_stock (
  batch_record_id text not null,
  batch_code text,
  material text,
  material_code text,
  material_record_id text,
  order_no text,
  counterparty text,
  received_at timestamp with time zone,
  unit_price numeric,
  feishu_qty_in numeric,
  feishu_qty_out numeric,
  feishu_qty_stock numeric,
  ledger_qty_in numeric,
  ledger_qty_out numeric,
  ledger_qty_stock numeric,
  in_sync boolean,
  revoked boolean default false,
  location text,
  remark text,
  updated_at timestamp with time zone default now(),
  constraint inv_stock_pkey PRIMARY KEY (batch_record_id)
);
create index if not exists idx_invstock_mat on public.inv_stock USING btree (material_record_id);
alter table public.inv_stock enable row level security;

create table if not exists public.inv_sync_log (
  id uuid default gen_random_uuid() not null,
  ran_at timestamp with time zone default now(),
  n_in integer,
  n_out integer,
  mismatches integer,
  detail jsonb default '[]'::jsonb,
  note text,
  constraint inv_sync_log_pkey PRIMARY KEY (id)
);
alter table public.inv_sync_log enable row level security;

create table if not exists public.iqc_inspection (
  id uuid default gen_random_uuid() not null,
  asn_id uuid,
  asn_no text,
  po_no text,
  po_record_id text,
  supplier_name text,
  material text,
  material_code text,
  qty numeric,
  accepted_qty numeric,
  rejected_qty numeric,
  result text,
  note text,
  checks jsonb default '[]'::jsonb,
  files jsonb default '[]'::jsonb,
  inspector text,
  status text default '待检'::text,
  issue_no text,
  created_at timestamp with time zone default now(),
  completed_at timestamp with time zone,
  standard_version text,
  sampling jsonb default '{}'::jsonb,
  photos jsonb default '[]'::jsonb,
  inbounded_qty numeric default 0,
  iqc_no text,
  spec_refs text[] default '{}'::text[],
  receiving_context jsonb,
  inspection_kind text default 'iqc'::text not null,
  claim_info jsonb,
  serial_numbers jsonb default '[]'::jsonb not null,
  full_revision bigint default 0 not null,
  constraint iqc_inspection_pkey PRIMARY KEY (id)
);
create index if not exists idx_iqc_status on public.iqc_inspection USING btree (status);
alter table public.iqc_inspection enable row level security;

create table if not exists public.iqc_requirement (
  id uuid default gen_random_uuid() not null,
  scope_type text not null,
  scope_key text not null,
  items jsonb default '[]'::jsonb,
  updated_at timestamp with time zone default now(),
  constraint iqc_requirement_pkey PRIMARY KEY (id),
  constraint iqc_requirement_scope_type_scope_key_key UNIQUE (scope_type, scope_key)
);
alter table public.iqc_requirement enable row level security;

create table if not exists public.iqc_standard (
  id uuid default gen_random_uuid() not null,
  scope_type text not null,
  scope_key text not null,
  scope_name text,
  doc_url text,
  sheet_url text,
  sheet_token text,
  sheet_id text,
  version text,
  header jsonb default '{}'::jsonb,
  items jsonb default '[]'::jsonb,
  synced_at timestamp with time zone,
  updated_at timestamp with time zone default now(),
  spec_refs text[] default '{}'::text[],
  constraint iqc_standard_pkey PRIMARY KEY (id),
  constraint iqc_standard_scope_type_scope_key_key UNIQUE (scope_type, scope_key)
);
create index if not exists idx_iqc_standard_spec_refs on public.iqc_standard USING gin (spec_refs);
alter table public.iqc_standard enable row level security;

create table if not exists public.loadtest_diagnostics (
  id bigint default nextval('loadtest_diagnostics_id_seq'::regclass) not null,
  created_at timestamp with time zone default now(),
  software text,
  version text,
  deployment_id text,
  company text,
  line text,
  station text,
  log_counts jsonb,
  log_text text,
  upload_status jsonb,
  settings jsonb,
  calibration_id text,
  ports jsonb,
  constraint loadtest_diagnostics_pkey PRIMARY KEY (id)
);
create index if not exists idx_lt_diag_time on public.loadtest_diagnostics USING btree (created_at DESC);
alter table public.loadtest_diagnostics enable row level security;

create table if not exists public.loadtest_runs (
  id uuid default gen_random_uuid() not null,
  run_key text not null,
  product_code text not null,
  core_number text,
  company text,
  line text,
  station text,
  deployment_id text,
  started_at timestamp with time zone not null,
  ended_at timestamp with time zone,
  status text default 'running'::text,
  failure text,
  cycles integer,
  minutes numeric,
  voltage numeric,
  current numeric,
  config jsonb,
  summary jsonb,
  calibration_id text,
  ntc2_profile_id text,
  sample_count integer default 0,
  event_count integer default 0,
  app_version text,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  ntc_fault_count integer default 0,
  constraint loadtest_runs_pkey PRIMARY KEY (id),
  constraint loadtest_runs_run_key_key UNIQUE (run_key)
);
create index if not exists idx_lt_runs_product on public.loadtest_runs USING btree (product_code);
create index if not exists idx_lt_runs_core on public.loadtest_runs USING btree (core_number);
create index if not exists idx_lt_runs_started on public.loadtest_runs USING btree (started_at DESC);
create index if not exists idx_lt_runs_station on public.loadtest_runs USING btree (company, line, station);
alter table public.loadtest_runs enable row level security;

create table if not exists public.loadtest_events (
  id bigint default nextval('loadtest_events_id_seq'::regclass) not null,
  run_id uuid not null,
  seq integer not null,
  ts timestamp with time zone not null,
  cycle integer,
  phase text,
  message text,
  constraint loadtest_events_pkey PRIMARY KEY (id),
  constraint loadtest_events_run_id_seq_key UNIQUE (run_id, seq),
  constraint loadtest_events_run_id_fkey FOREIGN KEY (run_id) REFERENCES loadtest_runs(id) ON DELETE CASCADE
);
create index if not exists idx_lt_events_run on public.loadtest_events USING btree (run_id, ts);
alter table public.loadtest_events enable row level security;

create table if not exists public.loadtest_samples (
  id bigint default nextval('loadtest_samples_id_seq'::regclass) not null,
  run_id uuid not null,
  seq integer not null,
  ts timestamp with time zone not null,
  elapsed_s numeric,
  cycle integer,
  stage text,
  meter_input_v numeric,
  meter_input_a numeric,
  meter_input_w numeric,
  meter_output_v numeric,
  meter_output_a numeric,
  meter_output_w numeric,
  vbus_v numeric,
  ibus_a numeric,
  vbat_v numeric,
  ibat_a numeric,
  input_w numeric,
  output_w numeric,
  efficiency numeric,
  ntc2_r_kohm numeric,
  ntc2_temp_c numeric,
  ntc1_raw numeric,
  ntc2_fault text,
  constraint loadtest_samples_pkey PRIMARY KEY (id),
  constraint loadtest_samples_run_id_seq_key UNIQUE (run_id, seq),
  constraint loadtest_samples_run_id_fkey FOREIGN KEY (run_id) REFERENCES loadtest_runs(id) ON DELETE CASCADE
);
create index if not exists idx_lt_samples_run on public.loadtest_samples USING btree (run_id, seq);
create index if not exists idx_lt_samples_fault on public.loadtest_samples USING btree (run_id) WHERE (ntc2_fault IS NOT NULL);
alter table public.loadtest_samples enable row level security;

create table if not exists public.n_calc_records (
  id uuid default gen_random_uuid() not null,
  serial_no text not null,
  stage text not null,
  stage_label text not null,
  lp numeric not null,
  ls numeric not null,
  lk numeric not null,
  n numeric not null,
  created_at timestamp with time zone default now() not null,
  constraint n_calc_records_pkey PRIMARY KEY (id)
);
create index if not exists idx_n_calc_serial on public.n_calc_records USING btree (serial_no);
create index if not exists idx_n_calc_created on public.n_calc_records USING btree (created_at DESC);
alter table public.n_calc_records enable row level security;

create table if not exists public.po_delivery_batch (
  id uuid default gen_random_uuid() not null,
  exec_record_id text not null,
  order_no text not null,
  item_desc text,
  supplier text,
  seq integer default 1 not null,
  plan_date date not null,
  plan_qty numeric default 0 not null,
  received_qty numeric default 0 not null,
  received_date date,
  note text,
  source text default '解析'::text,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  constraint po_delivery_batch_pkey PRIMARY KEY (id)
);
create index if not exists idx_pdb_order on public.po_delivery_batch USING btree (order_no);
create index if not exists idx_pdb_date on public.po_delivery_batch USING btree (plan_date);
alter table public.po_delivery_batch enable row level security;

create table if not exists public.po_draft (
  id uuid default gen_random_uuid() not null,
  status text default '草稿'::text,
  item_desc text,
  supplier_rid text,
  supplier_name text,
  qty numeric,
  unit text,
  price numeric,
  requester text,
  service_project text,
  purpose text default '批量'::text,
  buyer text,
  tax_rate text,
  amount_incl_tax text,
  currency text,
  ship_addr text,
  receiver text,
  remark text,
  approval_comment text,
  approved_by text,
  approved_at timestamp with time zone,
  feishu_record_id text,
  order_no text,
  created_by text,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  required_date date,
  project_id uuid,
  rd_code text,
  source text,
  zb_code text,
  constraint po_draft_pkey PRIMARY KEY (id)
);
create index if not exists idx_podraft_status on public.po_draft USING btree (status);
alter table public.po_draft enable row level security;

create table if not exists public.product_approval (
  id uuid default gen_random_uuid() not null,
  product_name text not null,
  rev text,
  status text default '已承认'::text,
  doc_url text,
  note text,
  approved_at date,
  created_at timestamp with time zone default now(),
  constraint product_approval_pkey PRIMARY KEY (id)
);
create index if not exists idx_papproval_product on public.product_approval USING btree (product_name);
alter table public.product_approval enable row level security;

create table if not exists public.product_project (
  id uuid default gen_random_uuid() not null,
  product_name text not null,
  part_no text,
  stage text default '立项研发'::text,
  owner text,
  stage_history jsonb default '[]'::jsonb,
  created_at timestamp with time zone default now(),
  customer_part_no text,
  constraint product_project_pkey PRIMARY KEY (id),
  constraint product_project_product_name_key UNIQUE (product_name)
);
alter table public.product_project enable row level security;

create table if not exists public.product_specs (
  product_code text not null,
  product_name text,
  test_items jsonb,
  eq_n_vars jsonb,
  enable_eq_n boolean default false,
  require_record_number boolean default false,
  require_core_number boolean default false,
  raw_config jsonb,
  updated_at timestamp with time zone default now(),
  deployment_id text not null,
  constraint product_specs_pkey PRIMARY KEY (deployment_id, product_code)
);
alter table public.product_specs enable row level security;

create table if not exists public.purchase_order (
  id uuid default gen_random_uuid() not null,
  feishu_record_id text not null,
  order_no text,
  supplier text,
  purpose text,
  arrival_status text,
  payment_status text,
  cancelled boolean default false,
  remark text,
  order_date_ms bigint,
  received_total numeric default 0,
  raw jsonb,
  synced_at timestamp with time zone default now(),
  kingdee_order_nos text[] default '{}'::text[] not null,
  constraint purchase_order_pkey PRIMARY KEY (id),
  constraint purchase_order_feishu_record_id_key UNIQUE (feishu_record_id)
);
create index if not exists idx_po_no on public.purchase_order USING btree (order_no);
create index if not exists idx_po_cancel on public.purchase_order USING btree (cancelled);
alter table public.purchase_order enable row level security;

create table if not exists public.purchase_order_item (
  id uuid default gen_random_uuid() not null,
  po_id uuid,
  line_no integer,
  item_name text,
  subitem_record_id text,
  zb_code text,
  model_spec text,
  qty numeric,
  unit text,
  unit_price numeric,
  amount numeric,
  synced_at timestamp with time zone default now(),
  constraint purchase_order_item_pkey PRIMARY KEY (id),
  constraint purchase_order_item_po_id_fkey FOREIGN KEY (po_id) REFERENCES purchase_order(id) ON DELETE CASCADE
);
create index if not exists idx_poi_po on public.purchase_order_item USING btree (po_id);
create index if not exists idx_poi_zb on public.purchase_order_item USING btree (zb_code);
alter table public.purchase_order_item enable row level security;

create table if not exists public.quality_issue (
  id uuid default gen_random_uuid() not null,
  issue_no text,
  source text default 'IQC'::text,
  asn_no text,
  po_no text,
  supplier_name text,
  material text,
  material_code text,
  severity text,
  description text,
  qty_involved numeric,
  status text default '开启'::text,
  handler text,
  resolution text,
  created_at timestamp with time zone default now(),
  closed_at timestamp with time zone,
  files jsonb default '[]'::jsonb,
  doc_url text,
  opened_by text,
  opened_by_name text,
  doc_posted_at timestamp with time zone,
  closed_by text,
  closed_by_name text,
  product_code text,
  constraint quality_issue_pkey PRIMARY KEY (id),
  constraint quality_issue_issue_no_key UNIQUE (issue_no)
);
alter table public.quality_issue enable row level security;

create table if not exists public.role_member (
  id uuid default gen_random_uuid() not null,
  role text not null,
  email text not null,
  added_by text,
  created_at timestamp with time zone default now(),
  constraint role_member_pkey PRIMARY KEY (id),
  constraint role_member_role_email_key UNIQUE (role, email)
);
create index if not exists idx_rolemember_role on public.role_member USING btree (role);
alter table public.role_member enable row level security;

create table if not exists public.search_space_params (
  id uuid default gen_random_uuid() not null,
  config_id uuid,
  bmax_vec double precision[] default '{0.25}'::double precision[] not null,
  w0_min_mm double precision not null,
  w0_max_mm double precision not null,
  w0_step_mm double precision not null,
  w2_min_mm double precision not null,
  w2_max_mm double precision not null,
  w2_step_mm double precision not null,
  tcoz_vec integer[] default '{1,2,3}'::integer[] not null,
  lm_vec_uh double precision[] default '{1000}'::double precision[] not null,
  nn_vec double precision[] default '{4.81}'::double precision[] not null,
  ns_min integer default 1 not null,
  ns_max integer default 20 not null,
  kused_min integer default 4 not null,
  kused_max integer default 20 not null,
  kused_step integer default 2 not null,
  kp_ratio_min double precision default 0.3 not null,
  kp_ratio_max double precision default 0.7 not null,
  group_num_p integer default 1,
  created_at timestamp with time zone default now(),
  core_material text,
  lam_vec double precision[],
  npcb_vec integer[],
  constraint search_space_params_pkey PRIMARY KEY (id),
  constraint search_space_params_config_id_key UNIQUE (config_id),
  constraint search_space_params_config_id_fkey FOREIGN KEY (config_id) REFERENCES design_configs(id) ON DELETE CASCADE
);
alter table public.search_space_params enable row level security;

create table if not exists public.session_designs (
  id uuid default gen_random_uuid() not null,
  chat_session_id uuid not null,
  result_id uuid not null,
  created_at timestamp with time zone default now() not null,
  constraint session_designs_pkey PRIMARY KEY (id),
  constraint session_designs_unique UNIQUE (chat_session_id, result_id),
  constraint session_designs_result_id_fkey FOREIGN KEY (result_id) REFERENCES optimization_results(id) ON DELETE CASCADE
);
create index if not exists idx_session_designs_chat_session on public.session_designs USING btree (chat_session_id);
create index if not exists idx_session_designs_result on public.session_designs USING btree (result_id);
alter table public.session_designs enable row level security;

create table if not exists public.session_messages (
  id uuid default gen_random_uuid() not null,
  chat_session_id uuid,
  role text not null,
  content text,
  message_type text default 'text'::text not null,
  card_data jsonb,
  created_at timestamp with time zone default now() not null,
  constraint session_messages_pkey PRIMARY KEY (id),
  constraint session_messages_session_order UNIQUE (chat_session_id, created_at),
  constraint session_messages_message_type_check CHECK ((message_type = ANY (ARRAY['text'::text, 'card'::text]))),
  constraint session_messages_role_check CHECK ((role = ANY (ARRAY['user'::text, 'assistant'::text]))),
  constraint session_messages_chat_session_id_fkey FOREIGN KEY (chat_session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
);
create index if not exists idx_session_messages_session_id on public.session_messages USING btree (chat_session_id);
create index if not exists idx_session_messages_created_at on public.session_messages USING btree (created_at);
alter table public.session_messages enable row level security;

create table if not exists public.stock_location (
  id uuid default gen_random_uuid() not null,
  material_key text not null,
  location text not null,
  qty numeric default 0,
  updated_at timestamp with time zone default now(),
  constraint stock_location_pkey PRIMARY KEY (id),
  constraint stock_location_material_key_location_key UNIQUE (material_key, location)
);
create index if not exists idx_stockloc_key on public.stock_location USING btree (material_key);
alter table public.stock_location enable row level security;

create table if not exists public.subcontract_opening (
  id bigint default nextval('subcontract_opening_id_seq'::regclass) not null,
  supplier text not null,
  subitem_code text not null,
  subitem_name text,
  qty numeric default 0 not null,
  as_of_date date not null,
  wip_qty numeric,
  stock_qty numeric,
  note text,
  created_at timestamp with time zone default now(),
  constraint subcontract_opening_pkey PRIMARY KEY (id),
  constraint subcontract_opening_supplier_subitem_code_as_of_date_key UNIQUE (supplier, subitem_code, as_of_date)
);
alter table public.subcontract_opening enable row level security;

create table if not exists public.subitem_application (
  id uuid default gen_random_uuid() not null,
  name text not null,
  category text,
  maker text,
  maker_part_no text,
  industry_name text,
  ul_cert_no text,
  other_cert_no text,
  applicant text,
  note text,
  status text default '待审'::text,
  reviewer text,
  review_note text,
  reviewed_at timestamp with time zone,
  zb_code text,
  files jsonb default '[]'::jsonb,
  created_at timestamp with time zone default now(),
  apply_type text default '量产'::text,
  constraint subitem_application_pkey PRIMARY KEY (id)
);
create index if not exists idx_subapp_status on public.subitem_application USING btree (status);
alter table public.subitem_application enable row level security;

create table if not exists public.subitem_profile (
  id uuid default gen_random_uuid() not null,
  zb_code text not null,
  category text,
  maker text,
  maker_part_no text,
  industry_name text,
  ul_cert_no text,
  other_cert_no text,
  created_at timestamp with time zone default now(),
  grade text default '量产'::text,
  constraint subitem_profile_pkey PRIMARY KEY (id),
  constraint subitem_profile_zb_code_key UNIQUE (zb_code)
);
alter table public.subitem_profile enable row level security;

create table if not exists public.supplier_accounts (
  id uuid default gen_random_uuid() not null,
  username text not null,
  password_hash text not null,
  supplier_record_id text not null,
  supplier_name text not null,
  active boolean default true,
  created_at timestamp with time zone default now(),
  roles text[] default '{orders,finance}'::text[],
  constraint supplier_accounts_pkey PRIMARY KEY (id),
  constraint supplier_accounts_username_key UNIQUE (username)
);
alter table public.supplier_accounts enable row level security;

create table if not exists public.supplier_asn (
  id uuid default gen_random_uuid() not null,
  asn_no text not null,
  supplier_record_id text not null,
  supplier_name text not null,
  po_record_id text,
  po_no text,
  material text,
  material_code text,
  total_pcs numeric not null,
  boxes integer not null,
  packs_per_box integer not null,
  pcs_per_pack numeric not null,
  last_box_pcs numeric,
  status text default '已申报'::text,
  tracking_no text,
  remark text,
  created_at timestamp with time zone default now(),
  shipped_at timestamp with time zone,
  received_at timestamp with time zone,
  report_url text,
  accepted_qty numeric,
  rejected_qty numeric,
  iqc_result text,
  iqc_note text,
  issue_no text,
  kind text default '采购发货'::text not null,
  return_id uuid,
  return_no text,
  po_line_no integer,
  quantity_revision integer default 0 not null,
  quantity_history jsonb default '[]'::jsonb not null,
  transport_type text default 'express'::text not null,
  transport_note text default ''::text not null,
  constraint supplier_asn_pkey PRIMARY KEY (id),
  constraint supplier_asn_asn_no_key UNIQUE (asn_no)
);
create index if not exists idx_asn_supplier on public.supplier_asn USING btree (supplier_record_id);
create index if not exists idx_asn_status on public.supplier_asn USING btree (status);
alter table public.supplier_asn enable row level security;

create table if not exists public.supplier_contact (
  id uuid default gen_random_uuid() not null,
  supplier_record_id text not null,
  name text not null,
  phone text,
  email text,
  role text,
  is_default boolean default false,
  created_at timestamp with time zone default now(),
  constraint supplier_contact_pkey PRIMARY KEY (id)
);
create index if not exists idx_supcontact_sup on public.supplier_contact USING btree (supplier_record_id);
alter table public.supplier_contact enable row level security;

create table if not exists public.supplier_profile (
  feishu_record_id text not null,
  name text,
  code text,
  category text,
  payment_method text,
  monthly_days integer,
  contact text,
  phone text,
  email text,
  synced_at timestamp with time zone default now(),
  constraint supplier_profile_pkey PRIMARY KEY (feishu_record_id)
);
create index if not exists idx_supplier_name on public.supplier_profile USING btree (name);
alter table public.supplier_profile enable row level security;

create table if not exists public.supplier_receipt_confirm (
  id uuid default gen_random_uuid() not null,
  out_detail_record_id text not null,
  supplier_record_id text,
  confirmed_qty numeric,
  confirmed_by text,
  confirmed_at timestamp with time zone default now(),
  note text,
  constraint supplier_receipt_confirm_pkey PRIMARY KEY (id),
  constraint supplier_receipt_confirm_out_detail_record_id_key UNIQUE (out_detail_record_id)
);
alter table public.supplier_receipt_confirm enable row level security;

create table if not exists public.system_parameters (
  id uuid default gen_random_uuid() not null,
  jterm_max double precision default '10000000'::numeric,
  dunit_mm double precision default 2.54,
  spacing_3000v_units integer default 4,
  spacing_1500v_units integer default 2,
  tfr4_mm double precision default 0.15,
  err double precision default 0.012,
  un_mm double precision default 0.05,
  sedge_mm double precision default 0.6,
  score_mm double precision default 0.1,
  d_pad_mm double precision default 1.6,
  d_vias_mm double precision default 0.6,
  fr double precision default 2.197,
  ffe double precision default 1.6,
  tref double precision default 100,
  dl_creepage_mm double precision default 5.0,
  updated_at timestamp with time zone default now(),
  updated_by text default 'system'::text,
  description text default '系统参数配置 - 后端算法使用'::text,
  dterm_mm double precision default 0.64,
  e0_min double precision,
  default_bmax_vec jsonb default '[0.25]'::jsonb,
  default_w0_min_mm double precision default 19,
  default_w0_max_mm double precision default 38,
  default_w0_step_mm double precision default '-1'::integer,
  default_w2_min_mm double precision default 0,
  default_w2_max_mm double precision default 16.6,
  default_w2_step_mm double precision default '-1'::integer,
  default_tcoz_vec jsonb default '[1, 2, 3]'::jsonb,
  default_ns_min integer default 1,
  default_ns_max integer default 19,
  default_kused_min integer default 4,
  default_kused_max integer default 20,
  default_kused_step integer default 2,
  default_kp_ratio_min double precision default 0.3,
  default_kp_ratio_max double precision default 0.7,
  default_group_num_p integer default 1,
  default_lam_vec double precision[] default '{0.5}'::double precision[],
  default_npcb_vec integer[] default '{1}'::integer[],
  constraint system_parameters_pkey PRIMARY KEY (id)
);
alter table public.system_parameters enable row level security;

create table if not exists public.tech_doc (
  id uuid default gen_random_uuid() not null,
  owner_type text not null,
  owner_key text not null,
  doc_type text not null,
  title text,
  rev text,
  file_url text,
  link_url text,
  status text default '有效'::text,
  report_date date,
  uploaded_by text,
  note text,
  created_at timestamp with time zone default now(),
  constraint tech_doc_pkey PRIMARY KEY (id)
);
create index if not exists idx_techdoc_owner on public.tech_doc USING btree (owner_type, owner_key);
alter table public.tech_doc enable row level security;

create table if not exists public.terminal_config_templates (
  id uuid default gen_random_uuid() not null,
  name character varying(255) not null,
  description text,
  user_id uuid,
  package_name character varying(100),
  config_data jsonb not null,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  constraint terminal_config_templates_pkey PRIMARY KEY (id),
  constraint terminal_config_templates_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);
create index if not exists idx_terminal_templates_user_id on public.terminal_config_templates USING btree (user_id);
create index if not exists idx_terminal_templates_package on public.terminal_config_templates USING btree (package_name);
create index if not exists idx_terminal_templates_created on public.terminal_config_templates USING btree (created_at DESC);
alter table public.terminal_config_templates enable row level security;

create table if not exists public.terminal_packages (
  id uuid default uuid_generate_v4() not null,
  name character varying(100) not null,
  manufacturer character varying(100),
  description text,
  is_standard boolean default true,
  total_pins integer not null,
  pin1_location character varying(20) default 'bottom_left'::character varying,
  layout_type character varying(20) default 'dual_inline'::character varying,
  length_mm double precision,
  width_mm double precision,
  height_mm double precision,
  pin_positions jsonb not null,
  creepage_distance_mm double precision default 5.0,
  voltage_rating integer default 4000,
  created_by uuid,
  created_at timestamp without time zone default now(),
  updated_at timestamp without time zone default now(),
  is_public boolean default true,
  tags text[],
  aliases text[],
  constraint terminal_packages_pkey PRIMARY KEY (id),
  constraint terminal_packages_name_key UNIQUE (name),
  constraint positive_pins CHECK ((total_pins > 0)),
  constraint valid_layout_type CHECK (((layout_type)::text = ANY ((ARRAY['dual_inline'::character varying, 'single_row'::character varying, 'circular'::character varying])::text[]))),
  constraint valid_pin1_location CHECK (((pin1_location)::text = ANY ((ARRAY['bottom_left'::character varying, 'top_left'::character varying, 'bottom_right'::character varying, 'top_right'::character varying])::text[])))
);
create index if not exists idx_packages_name on public.terminal_packages USING btree (name);
create index if not exists idx_packages_pins on public.terminal_packages USING btree (total_pins);
create index if not exists idx_packages_tags on public.terminal_packages USING gin (tags);
create index if not exists idx_packages_public on public.terminal_packages USING btree (is_public, is_standard);
alter table public.terminal_packages enable row level security;

create table if not exists public.terminal_layouts (
  id uuid default uuid_generate_v4() not null,
  config_id uuid not null,
  mode character varying(20) default 'auto'::character varying not null,
  package_id uuid,
  package_name character varying(100),
  pin1_location character varying(20) default 'bottom_left'::character varying,
  spacing_overrides jsonb default '{}'::jsonb,
  winding_assignment jsonb default '{}'::jsonb,
  ai_parsed boolean default false,
  source_images text[],
  ai_confidence double precision,
  ai_analysis jsonb,
  safety_checked boolean default false,
  safety_violations jsonb default '[]'::jsonb,
  customized boolean default false,
  notes text,
  created_at timestamp without time zone default now(),
  updated_at timestamp without time zone default now(),
  constraint terminal_layouts_pkey PRIMARY KEY (id),
  constraint unique_config_layout UNIQUE (config_id),
  constraint valid_confidence CHECK (((ai_confidence IS NULL) OR ((ai_confidence >= (0)::double precision) AND (ai_confidence <= (100)::double precision)))),
  constraint valid_mode CHECK (((mode)::text = ANY ((ARRAY['auto'::character varying, 'advanced'::character varying])::text[]))),
  constraint valid_pin1_location_layout CHECK (((pin1_location)::text = ANY ((ARRAY['bottom_left'::character varying, 'top_left'::character varying, 'bottom_right'::character varying, 'top_right'::character varying])::text[]))),
  constraint terminal_layouts_config_id_fkey FOREIGN KEY (config_id) REFERENCES design_configs(id) ON DELETE CASCADE,
  constraint terminal_layouts_package_id_fkey FOREIGN KEY (package_id) REFERENCES terminal_packages(id)
);
create index if not exists idx_layouts_config on public.terminal_layouts USING btree (config_id);
create index if not exists idx_layouts_package on public.terminal_layouts USING btree (package_id);
create index if not exists idx_layouts_mode on public.terminal_layouts USING btree (mode);
create index if not exists idx_layouts_ai_parsed on public.terminal_layouts USING btree (ai_parsed);
alter table public.terminal_layouts enable row level security;

create table if not exists public.test_records (
  id uuid default gen_random_uuid() not null,
  feishu_record_id text not null,
  feishu_table_id text not null,
  timestamp timestamp with time zone not null,
  product_code text not null,
  serial_code text,
  record_number text,
  core_number text,
  overall text not null,
  items jsonb,
  inserted_at timestamp with time zone default now(),
  identifier text default COALESCE(NULLIF(serial_code, ''::text), NULLIF(record_number, ''::text), NULLIF(core_number, ''::text)),
  is_core_inspection boolean default ((length(product_code) - length(replace(product_code, '-'::text, ''::text))) >= 2),
  is_valid boolean default 
CASE
    WHEN ((length(product_code) - length(replace(product_code, '-'::text, ''::text))) >= 2) THEN (COALESCE(NULLIF(serial_code, ''::text), NULLIF(record_number, ''::text), NULLIF(core_number, ''::text)) IS NOT NULL)
    ELSE (COALESCE(NULLIF(serial_code, ''::text), NULLIF(record_number, ''::text)) IS NOT NULL)
END,
  deployment_id text,
  company text,
  line text,
  station text,
  constraint test_records_pkey PRIMARY KEY (id),
  constraint test_records_feishu_record_id_key UNIQUE (feishu_record_id),
  constraint test_records_overall_check CHECK ((overall = ANY (ARRAY['PASS'::text, 'FAIL'::text])))
);
create index if not exists idx_records_identifier on public.test_records USING btree (identifier, "timestamp" DESC);
create index if not exists idx_records_product on public.test_records USING btree (product_code, "timestamp" DESC);
create index if not exists idx_records_valid on public.test_records USING btree (is_valid);
create index if not exists idx_records_company on public.test_records USING btree (company, line, station);
alter table public.test_records enable row level security;

create table if not exists public.user_feedback (
  id uuid default gen_random_uuid() not null,
  user_id uuid,
  user_email text,
  session_id text not null,
  chat_session_id uuid,
  feedback_text text not null,
  feedback_type text default 'general'::text,
  page_url text,
  user_agent text,
  status text default 'pending'::text,
  priority text default 'medium'::text,
  admin_notes text,
  resolved_by uuid,
  resolved_at timestamp with time zone,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  constraint user_feedback_pkey PRIMARY KEY (id),
  constraint user_feedback_chat_session_id_fkey FOREIGN KEY (chat_session_id) REFERENCES chat_sessions(id) ON DELETE SET NULL,
  constraint user_feedback_resolved_by_fkey FOREIGN KEY (resolved_by) REFERENCES auth.users(id) ON DELETE SET NULL,
  constraint user_feedback_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE SET NULL
);
create index if not exists idx_user_feedback_user_id on public.user_feedback USING btree (user_id);
create index if not exists idx_user_feedback_session_id on public.user_feedback USING btree (session_id);
create index if not exists idx_user_feedback_status on public.user_feedback USING btree (status);
create index if not exists idx_user_feedback_created_at on public.user_feedback USING btree (created_at DESC);
alter table public.user_feedback enable row level security;

create table if not exists public.user_profile (
  email text not null,
  name text,
  updated_at timestamp with time zone default now(),
  constraint user_profile_pkey PRIMARY KEY (email)
);
alter table public.user_profile enable row level security;

create table if not exists public.user_profiles (
  id uuid not null,
  display_name text,
  company text,
  department text,
  preferences jsonb default '{}'::jsonb,
  total_optimizations integer default 0,
  total_designs_saved integer default 0,
  created_at timestamp with time zone default now(),
  updated_at timestamp with time zone default now(),
  phone_number text,
  constraint user_profiles_pkey PRIMARY KEY (id),
  constraint user_profiles_id_fkey FOREIGN KEY (id) REFERENCES auth.users(id) ON DELETE CASCADE
);
create index if not exists idx_user_profiles_id on public.user_profiles USING btree (id);
create index if not exists idx_user_profiles_phone on public.user_profiles USING btree (phone_number);
alter table public.user_profiles enable row level security;

create table if not exists public.user_usage_limits (
  id uuid default uuid_generate_v4() not null,
  user_id uuid,
  session_id text,
  chat_count integer default 0,
  design_count integer default 0,
  created_at timestamp with time zone default CURRENT_TIMESTAMP,
  updated_at timestamp with time zone default CURRENT_TIMESTAMP,
  constraint user_usage_limits_pkey PRIMARY KEY (id),
  constraint user_or_session_required CHECK ((((user_id IS NOT NULL) AND (session_id IS NULL)) OR ((user_id IS NULL) AND (session_id IS NOT NULL)))),
  constraint user_usage_limits_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);
create unique index if not exists idx_user_usage_limits_user_id on public.user_usage_limits USING btree (user_id) WHERE (user_id IS NOT NULL);
create unique index if not exists idx_user_usage_limits_session_id on public.user_usage_limits USING btree (session_id) WHERE (session_id IS NOT NULL);
alter table public.user_usage_limits enable row level security;

