-- 委外退回预告(subcontract_return)
-- 代工厂把我方发的料退回来,和发货申报一样先「申报」:数量/箱数/退回日期/不良现象/去向。
-- 我方在「到货预告」页或「不良品库存·待入不良仓」接收时才写不良仓流水
-- (ng_stock_txn, source=委外返回, ref_no=退回单号),委外对账在那一刻按退回日期扣结存。
-- 退回的料永远只进不良仓,不碰飞书仓库表,所以 MRP/实时库存/交付计划天然看不到它。

create table if not exists subcontract_return (
  id                    uuid primary key default gen_random_uuid(),
  return_no             text unique not null,            -- RTN-20260903-001
  supplier_record_id    text,                            -- 门户账号绑定的供应商 record_id
  supplier_name         text,                            -- 门户账号显示名
  supplier_text         text,                            -- 出库主表「供应商」文本,委外对账按它归集
  out_detail_record_id  text,                            -- 对应哪笔发料(出库明细 record_id);历史补录可空
  out_no                text,
  material              text,
  material_key          text,
  zb_code               text,
  declared_qty          numeric not null check (declared_qty > 0),
  boxes                 integer,
  return_date           date not null,                   -- 料离开代工厂的日期,委外结存按这天扣
  reason                text not null,                   -- 不良现象
  note                  text,
  tracking_no           text,
  return_to             text not null default '智子',    -- 智子 / 直退原厂名(如 某某磁材股份有限公司)
  status                text not null default '已申报',  -- 已申报 / 已入不良仓 / 已取消
  received_qty          numeric,
  received_at           timestamptz,
  ng_txn_no             text,                            -- 接收时写的不良入库单号
  ng_out_txn_no         text,                            -- 直退原厂时同步写的「退供应商」出库单号
  ng_location           text,
  cancel_note           text,
  created_at            timestamptz not null default now()
);

create index if not exists idx_sc_return_status on subcontract_return (status);
create index if not exists idx_sc_return_detail on subcontract_return (out_detail_record_id);
create index if not exists idx_sc_return_sup    on subcontract_return (supplier_record_id);

-- 本公司的历史补录见 subcontract_return_backfill_20260903.sql(不随开源导出)。

notify pgrst, 'reload schema';
