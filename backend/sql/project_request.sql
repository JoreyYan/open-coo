-- 立项申请:研发提需求 → 立项审批人决定开不开
-- 批准时由后端自动发产品料号、建 product_project、把需求文档归档进 tech_doc。
--
-- 为什么单独一张表、不直接用 product_project:
--   order_stage_gate 一旦看到该 product_name 在 product_project 里且 stage≠量产,
--   就会拦下 10 万以上的订单。未批准的申请绝不能让料号提前进入项目表。
--
-- 由仓库负责人在 Supabase 执行,不要由脚本自动跑。

create table if not exists project_request (
  id                 uuid primary key default gen_random_uuid(),
  req_no             text not null unique,            -- PR-YYYYMMDD-NNN
  product_name       text not null,                   -- 拟用产品名(要与日后飞书建档一致)
  part_no            text,                            -- 批准时发号;审批人可手填覆盖
  part_prefix        text,                            -- ZZ / ZL / ZF / ZY
  part_type          text,                            -- T / L / H / ZC
  customer_part_no   text,
  applicant          text not null,                   -- 申请人邮箱
  applicant_name     text,
  owner              text,                            -- 拟定项目负责人
  reason             text,                            -- 需求说明
  req_doc_mode       text,                            -- auto / link / file
  req_doc_url        text,                            -- 需求文档(自动建的飞书文档 / 手贴的链接 / 上传件)
  req_doc_token      text,                            -- 飞书文档 token,便于二次续写
  req_files          jsonb default '[]'::jsonb,       -- 上传的需求文件清单 [{name,url,size}]
  status             text not null default '待审',     -- 待审 / 已批准 / 已驳回 / 已撤销
  reviewer           text,
  review_note        text,
  reviewed_at        timestamptz,
  project_id         uuid,                            -- 批准后建的 product_project.id
  feishu_product_name text,                           -- 飞书实际建档的产品名(对账用,见 sync-feishu)
  created_at         timestamptz not null default now()
);

create index if not exists project_request_status_idx on project_request (status);
create index if not exists project_request_name_idx   on project_request (product_name);

-- 发号防重:同一料号不能发两次。发号还要扫飞书产品表(见 _next_part_no),
-- 这里只挡住 ERP 内部的重复。
create unique index if not exists project_request_part_no_uidx
  on project_request (part_no) where part_no is not null;
