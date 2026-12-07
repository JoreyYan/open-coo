-- 采购下单页(ERP 直接建单,替代飞书「采购表→表单」收集表)所需字段。
--
-- 背景:PO_TARGET 切到 supabase 后,新单不再写飞书采购表,但飞书那张收集表
-- 是采购员「直接新增一条采购单」的入口(不走请购审批),切换时没有对应实现,
-- 这条路就断了。现在在 ERP 里补回来。
--
-- 另外发现:PDF 渲染器(generate_po_pdf)会读 供应商代码/供应商电话/联系人/
-- 付款方式/采购员/型号规格/额外描述/工程费/治具费/测试架费/地址或货带商,
-- 而 _po_fields() 一个都没喂 —— 已出的自建单 PDF 这些格子都是空的。
-- 其中代码/电话/联系人/付款方式从 supplier_profile 带出(110 家已同步,
-- code 69/110、phone 73/110、contact 75/110、payment_method 107/110 有值),
-- 型号规格用 erp_po_item.model_spec(本来就有,只是没喂),采购员用 created_by。
-- 下面这些是确实没有存处、必须加列的。

-- 抬头:下单时从供应商档案带出并留痕(供应商资料日后变了,这张单仍是当时的值)
alter table erp_po add column if not exists supplier_code   text;
alter table erp_po add column if not exists supplier_phone  text;
alter table erp_po add column if not exists contact_person  text;   -- 供应商联系人
alter table erp_po add column if not exists payment_method  text;   -- 款到发货/货到付款/预付款/月结
alter table erp_po add column if not exists payment_status  text default '待开单';
alter table erp_po add column if not exists freight_addr    text;   -- 地址或货带商

-- 费用项:开模/治具/测试架这类采购会填,PDF 上单列显示
alter table erp_po add column if not exists eng_fee          numeric;   -- 工程费
alter table erp_po add column if not exists fixture_fee      numeric;   -- 治具费
alter table erp_po add column if not exists test_fixture_fee numeric;   -- 测试架费

-- 行上:额外描述(采购细节,PDF 按行逗号拆开显示)
alter table erp_po_item add column if not exists extra_desc text;
