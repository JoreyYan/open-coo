-- 研发物料采购(全 Supabase,不写飞书)
-- 项目(product_project) → 研发子件(rd_subitem, ZBR 序列, 提交即批准)
-- → 请购(po_draft) → 批准落 ERP 自建采购单(erp_po/erp_po_item)
-- 在 Supabase SQL Editor 里整段执行,可重复执行。

-- 1. 研发子件:不进飞书子件建档,自己一套 ZBR 编号
create table if not exists rd_subitem (
  id uuid primary key default gen_random_uuid(),
  code text unique not null,              -- ZBR-000001
  name text not null,                     -- 子件名称
  spec text,                              -- 规格/型号说明
  maker text,                             -- 厂牌
  maker_part_no text,                     -- 原厂料号
  category text,                          -- 分类(沿用子件分类,可空)
  project_id uuid,                        -- 归属项目 product_project.id
  project_part_no text,                   -- 冗余:项目料号(项目删了还能看出出处)
  project_name text,
  first_buy_qty numeric,                  -- 首次购买数量(建档时就下的那笔)
  status text default '已批准',            -- 研发子件提交即批准,保留字段以便将来加流程
  note text,
  created_by text,
  created_at timestamptz default now(),
  approved_at timestamptz default now()
);
create index if not exists idx_rd_subitem_project on rd_subitem(project_id);

-- 2. ERP 自建采购单:单号自己发,不写飞书采购表
--    读方(采购看板等)通过 rd_purchase_api.erp_virtual_pos() 伪装成飞书记录形态看到它
create table if not exists erp_po (
  id uuid primary key default gen_random_uuid(),
  order_no text unique not null,          -- 与飞书采购单同一号段,永不复用
  source text default 'rd',               -- rd=研发物料采购
  draft_id uuid,                          -- 来源请购草稿 po_draft.id
  project_id uuid,
  project_part_no text,
  supplier_name text,                     -- 研发件下单时常常还没定供应商,采购补
  supplier_rid text,
  buyer text,                             -- 采购主体
  purpose text default '研发样品',
  service_project text,                   -- 服务项目=项目名
  ship_addr text,
  receiver text,
  requester text,
  tax_rate text,
  currency text default 'CNY',
  remark text,
  due_ms bigint,                          -- 交期(采购看板可改)
  delivery_progress text,                 -- 交期进展(采购看板可填)
  arrival_status text default '未到货',
  received_qty numeric default 0,
  cancelled boolean default false,
  pdf_url text,
  created_by text,
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);
create index if not exists idx_erp_po_project on erp_po(project_id);
create index if not exists idx_erp_po_draft on erp_po(draft_id);

create table if not exists erp_po_item (
  id uuid primary key default gen_random_uuid(),
  po_id uuid references erp_po(id) on delete cascade,
  line_no int default 1,
  item_name text,
  rd_code text,                           -- ZBR-xxxxxx
  zb_code text,                           -- 将来转量产后回填
  qty numeric,
  unit text,
  unit_price numeric,
  amount numeric,
  model_spec text
);
create index if not exists idx_erp_po_item_po on erp_po_item(po_id);

-- 3. 请购草稿挂上项目/研发子件,项目页才能按料号把请购记录列出来
alter table po_draft add column if not exists project_id uuid;
alter table po_draft add column if not exists rd_code text;
alter table po_draft add column if not exists source text;   -- rd=研发物料采购
create index if not exists idx_po_draft_project on po_draft(project_id);
