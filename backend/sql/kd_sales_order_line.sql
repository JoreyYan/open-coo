-- 金蝶销售订单行 ↔ SOAI 订单行 的对应关系(backend/kingdee_so_sync.py)。
-- 由仓库负责人在 Supabase 执行;可重复执行。只建新表、给几个成品补金蝶料号,不改其他数据。
-- 回退:drop table public.kd_sales_order_line;(同步开关 KINGDEE_SO_SYNC 关掉即停)

create table if not exists public.kd_sales_order_line (
  entry_id              text primary key,          -- 金蝶销售订单行 id
  billno                text not null,             -- XSDD-…
  seq                   int,
  customer_po           text,                      -- 销售订单备注里的客户订单号
  kingdee_code          text,
  qty                   numeric,
  price_tax             numeric,                   -- 含税单价
  biz_date              date,
  soai_order_record_id  text,                      -- 对上的 / 新建的 SOAI 订单行
  synced_at             timestamptz not null default now()
);
create index if not exists kd_sales_order_line_order_idx on public.kd_sales_order_line (soai_order_record_id);
create index if not exists kd_sales_order_line_po_idx on public.kd_sales_order_line (customer_po);

alter table public.kd_sales_order_line enable row level security;
revoke all on public.kd_sales_order_line from anon, authenticated;
grant select, insert, update, delete on public.kd_sales_order_line to service_role;

-- 再给几个在出货的成品补金蝶料号(md_product.kingdee_code 由 md_product_kingdee_code.sql 建)。
-- 依据:金蝶正式环境物料主档,以及金蝶销售订单里这些客户订单号实际用的料号(2026-12-09 只读核对)。
update public.md_product set kingdee_code = '50020001' where part_no = 'ZZ-T250006A' and kingdee_code is null;  -- 辅源变压器(四端口)
update public.md_product set kingdee_code = '50020002' where part_no = 'ZZ-T260032A' and kingdee_code is null;  -- 乐马4000V PD 5端口辅源变压器
update public.md_product set kingdee_code = '50030004' where part_no = 'ZF-L260026A' and kingdee_code is null;  -- 乐马60kW PFC正向耦合电感
update public.md_product set kingdee_code = '50030003' where part_no = 'ZY-L260027A' and kingdee_code is null;  -- 三相共模电感(54KW / 60KW 两条建档同料号)
update public.md_product set kingdee_code = '50010003' where part_no = 'ZZ-H260029A' and kingdee_code is null;  -- 4kvPD 高压电源半成品

notify pgrst, 'reload schema';
