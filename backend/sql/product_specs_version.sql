-- product_specs 加 version 列:ERP 下发规格时镜像写入这张表,一直带着 version 字段,
-- 但表里没有这一列,整行写入报错,所以镜像从来没写进去过(2026-10-23 查出)。
-- 代码已改为"缺列就去掉该字段重试",不跑这条也能写;跑了之后能看到每条规格是第几版。
alter table public.product_specs add column if not exists version int;
