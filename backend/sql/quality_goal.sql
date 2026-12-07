-- 长期品质目标:一个目标 = 一个改进项目,开单即自动建飞书文档(同品质议题的路子)。
--
-- 为什么不做成飞书电子表格:目标的价值在于能和实测对比。现行规格在 product_specs,
-- σ/Cpk 产线已经在算,放进 ERP 才能自动回答"离目标还差多少";放表格就是一行死字。
--
-- stages 两段式(用户 2026-09-22 确认):近期目标带生效日,长期目标不带。
--   [{"phase":"近期","effective_date":"2026-10-01","target":"+2%/-3%"},
--    {"phase":"长期","target":"±1.5%"}]

create table if not exists quality_goal (
  id uuid primary key default gen_random_uuid(),
  goal_no text unique not null,            -- QG-20260922-001
  title text not null,                     -- 如:磁芯感值范围下压
  product_code text,                       -- 关联产品(空 = 公司级目标)
  test_item text,                          -- 对齐 product_specs 的测试项标签,如 Lx_2-3(uH) / 等效n
  baseline text,                           -- 立项时的现行规格,如 ±5%(留底,规格会变)
  stages jsonb default '[]'::jsonb,        -- 见上
  owner text, owner_name text,             -- 负责人
  status text default '进行中',             -- 进行中 / 已达成 / 已关闭
  doc_url text,                            -- 自动建的飞书文档
  doc_posted_at timestamptz,               -- 发群时间,非空即已发过(防重复发)
  opened_by text, opened_by_name text,     -- 开单人
  remark text,
  created_at timestamptz default now(),
  closed_at timestamptz
);

create index if not exists idx_quality_goal_product on quality_goal (product_code);
create index if not exists idx_quality_goal_status  on quality_goal (status);
