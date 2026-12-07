-- 已批准子件改名的变更记录。
-- 起因:子件批准之后,ERP 里没有任何改名入口,想改只能有人直接去飞书「子件建档」
-- 双击改主字段——不经审批、不留痕、事后查不出是谁改的。
--
-- 规则:ZB 编码(飞书「物料编号」)永不变动,它才是唯一 key(采购单/BOM/库存都挂它);
-- 改名只动飞书「产品名称」和 subitem_application.name 两处显示名。
--
-- 这张表还有第二个用途:按名字反查 ZB 的地方(采购门禁 _po_subitem_gate)会把
-- old_name 也认回同一个 ZB,这样改名前开的历史单据不会突然匹配不上。
--
-- 没有这张表时改名接口会直接报错拒绝改名(宁可不改,也不能不留痕)。

create table if not exists subitem_rename_log (
  id                uuid primary key default gen_random_uuid(),
  zb_code           text        not null,
  old_name          text        not null,
  new_name          text        not null,
  reason            text        not null,
  changed_by        text        not null,
  changed_at        timestamptz not null default now(),
  feishu_record_id  text,
  application_id    text
);

create index if not exists idx_subitem_rename_zb  on subitem_rename_log (zb_code);
create index if not exists idx_subitem_rename_old on subitem_rename_log (lower(old_name));
