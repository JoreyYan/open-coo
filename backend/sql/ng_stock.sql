-- 不良品库存(NG Stock)
-- 刻意独立于飞书「仓库表」:MRP/物料规划/交付就绪度全部读飞书在库数量,
-- 不良品不在那张表里 → 天然不参与运算(靠数据隔离,不靠到处加过滤条件)。

-- 不良仓位:和良品库位(stock_location 的 A-1-1)分开命名,一眼可辨
create table if not exists ng_location (
  code        text primary key,              -- NG-A-1
  name        text,                          -- 不良品暂存区 A区1位
  active      boolean not null default true,
  note        text,
  created_at  timestamptz not null default now()
);

-- 不良品出入库流水(库存=流水累计,不存快照,避免对不上)
create table if not exists ng_stock_txn (
  id             uuid primary key default gen_random_uuid(),
  txn_no         text unique not null,       -- NGI-20260831-001(入) / NGO-20260831-001(出)
  direction      text not null check (direction in ('in','out')),
  txn_date       date not null default current_date,

  material_key   text not null,              -- 飞书物料 record_id 优先,没有才用物料名
  material_name  text not null,
  zb_code        text,                       -- 子件编码,与 MRP 口径对齐
  qty            numeric not null check (qty > 0),
  location       text not null references ng_location(code),

  source         text,                       -- 入:IQC判退/产线不良/客户退货/委外返回/盘点发现/其他
  disposal       text,                       -- 出:退供应商/报废/返工转良品/让步接收转良品/其他

  ref_type       text,                       -- iqc / asn / outbound / manual
  ref_no         text,                       -- 对应单号(如 IQC-20260828-001)
  good_batch_record_id text,                 -- 若这批不良来自良品仓某批次(需良品仓同步出库)

  supplier       text,
  customer       text,
  defect_code    text,
  defect_desc    text,
  unit_price     numeric,
  operator       text,
  note           text,

  revoked        boolean not null default false,
  revoke_note    text,
  created_at     timestamptz not null default now()
);

create index if not exists idx_ng_txn_mat  on ng_stock_txn (material_key);
create index if not exists idx_ng_txn_date on ng_stock_txn (txn_date desc);
create index if not exists idx_ng_txn_loc  on ng_stock_txn (location);
create index if not exists idx_ng_txn_ref  on ng_stock_txn (ref_type, ref_no);

-- 一个来源单据只入一次不良仓(防重复入库);出库不受限
create unique index if not exists uq_ng_in_ref
  on ng_stock_txn (ref_type, ref_no)
  where direction = 'in' and revoked = false and ref_type is not null and ref_no is not null;

-- 先建一个默认不良仓位,不然第一次入库无处可放
insert into ng_location (code, name) values ('NG-A-1', '不良品暂存区')
  on conflict (code) do nothing;
