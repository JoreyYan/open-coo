-- 回款登记与确认。
-- 起因:财务中心现在只有「应收」没有「实收」——客户什么时候把钱打过来、打了多少,
-- 系统里一笔都没有,所以账龄只是按开票日加账期推算,不是真账。
--
-- 设计:一张 INVOICE 可以有多笔回款(分批回款很常见),所以这里一行 = 一次回款确认,
-- 不是一行一张发票。是否结清由「累计回款 vs 应收金额」推出来,不另存状态字段——
-- 状态存字段就会有和明细对不上的一天。
--
-- 部分回款必须写原因:少回的钱要么是扣款、要么是质量索赔、要么是对方现金紧张,
-- 这三种后续动作完全不同,不记原因等于没记。

create table if not exists ar_receipt (
  id             uuid primary key default gen_random_uuid(),
  invoice_no     text        not null,              -- 关联出货单 INVOICE 号
  customer       text,                              -- 客户(记录时快照,便于按客户查)
  due_amount     numeric,                           -- 该 INVOICE 应收金额(登记时快照)
  amount         numeric     not null,              -- 本次实收金额
  received_date  date        not null,              -- 实际到账日期
  settle_kind    text        not null,              -- 全额 / 部分
  reason         text,                              -- 部分回款的原因(部分时必填)
  method         text,                              -- 电汇 / 承兑 / 支票 / 其他
  note           text,
  confirmed_by   text        not null,              -- 财务确认人(邮箱)
  confirmed_at   timestamptz not null default now(),
  created_at     timestamptz not null default now()
);

create index if not exists idx_ar_receipt_invoice  on ar_receipt (invoice_no);
create index if not exists idx_ar_receipt_customer on ar_receipt (customer);
create index if not exists idx_ar_receipt_date     on ar_receipt (received_date);
