-- 客户 Forecast(预订单):某产品某月的预测需求量。物料需求表 /erp/delivery/forecast 用它。
-- 交给仓库负责人在 Supabase 执行;代码在表没建时会提示,不会 500。
--
-- 口径:
--   status = 预测     计入物料需求(同产品同月份的真实订单先抵掉它)
--          = 已转正式 已变成订单表里的真订单,需求由订单带,不再计入(否则订单交完后会重新冒出来)
--          = 取消     不计入
--   同一客户 + 同一产品 + 同一月份只保留一条「预测」:粘贴导入按这个键覆盖(客户新一版顶掉旧版)。
--   月份 YYYY-MM;数量是成品数量(按 BOM 展开到物料由后端算)。
create table if not exists forecast_order (
  id            uuid primary key default gen_random_uuid(),
  product_name  text,                               -- 产品名(= BOM 绑定 / 订单表「产品」)
  part_no       text,                               -- 智子料号
  customer      text,
  month         text not null check (month ~ '^\d{4}-(0[1-9]|1[0-2])$'),
  qty           numeric not null check (qty >= 0),
  status        text not null default '预测' check (status in ('预测', '已转正式', '取消')),
  note          text,
  created_by    text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

-- 只让后端(service_role)读写;浏览器拿 anon key 直连读不到客户预测
alter table public.forecast_order enable row level security;
revoke all on public.forecast_order from anon, authenticated;
grant select, insert, update, delete on public.forecast_order to service_role;

create index if not exists idx_forecast_order_month on forecast_order(month);
create index if not exists idx_forecast_order_product on forecast_order(product_name);

-- 防并发重复:同客户同产品同月份只能有一条「预测」(customer 为空按空串算)
create unique index if not exists forecast_order_active_uidx
  on forecast_order (product_name, month, coalesce(customer, ''))
  where status = '预测';
