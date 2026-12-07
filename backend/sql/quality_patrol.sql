-- 数据巡航(quality_patrol):每天自动把产线测试数据过一遍——各站良率、两站偏置、边缘件、
-- 出厂端末次 FAIL 放行、重测次数、真实漂移件——生成一份巡航报告,品质人员每天签核核对。
-- 来源:2026-09-04 品质议题 QI-20260905-001(代工厂磁芯检 26 颗不合格追溯)。
create table if not exists quality_patrol (
  id            uuid primary key default gen_random_uuid(),
  patrol_date   date not null,                    -- 巡航覆盖的日期(北京时间自然日)
  scope         text not null default 'all',      -- 覆盖范围(all=全部产品/工位)
  metrics       jsonb not null default '{}',      -- 按产品/工位的统计
  findings      jsonb not null default '[]',      -- [{level: info|warn|alert, text, ref}]
  alert_count   integer not null default 0,
  warn_count    integer not null default 0,
  status        text not null default '待签核',    -- 待签核 / 已签核
  signed_by     text,
  signed_at     timestamptz,
  sign_note     text,
  generated_by  text,                             -- scheduler / manual:<who>
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  unique (patrol_date, scope)
);
create index if not exists idx_patrol_status on quality_patrol (status);
create index if not exists idx_patrol_date on quality_patrol (patrol_date desc);

notify pgrst, 'reload schema';
