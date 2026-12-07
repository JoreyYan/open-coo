-- 委外生成单:绑定一张客户订单,拆成若干张委外单。
-- 一张委外单 = 一批成品条码 = 一个代次(号码第 3、4 位的两个字母)。
-- 号码 9 位 = 年 2 + 代次 2 + 流水 4 + Damm 校验 1,规则见「明码编号规范」。
--
-- 防「同一个号被用两遍」靠这张表的两条约束:
--   unique(year, gen)          一个代次只能发给一张委外单,并发开单也撞不出重号
--   unique(request_key, line_no) 同一次提交重复到达(连点/网络重发)只落一次
-- 作废只改 status,不删行:代次只增不减,作废的代次永不再发。
create table if not exists ww_order (
  id               uuid primary key default gen_random_uuid(),
  ww_no            text unique not null,          -- 委外单号,形如 WW-26AA(与代次一一对应)
  order_record_id  text not null,                 -- 飞书订单表 record_id
  order_no         text,                          -- 订单号码(冗余:订单改了/删了仍看得出出处)
  customer         text,
  product          text,
  part_no          text,
  year             text not null,                 -- 两位年份,如 26
  gen              text not null,                 -- 代次两字母,取自 ACFHKLRTWY
  seq_start        int  not null default 1,
  qty              int  not null check (qty between 1 and 9999),
  url_prefix       text not null default '<PUBLIC_SITE_URL>/t/',  -- 开单时定死,保证重下字节一致
  status           text not null default '有效',   -- 有效 / 作废
  note             text,
  request_key      text,
  line_no          int,
  created_by       text,
  created_at       timestamptz default now(),
  unique (year, gen),
  unique (request_key, line_no)
);
create index if not exists idx_ww_order_order on ww_order(order_record_id);
