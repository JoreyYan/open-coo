-- 品质议题挂产品(成品料号)。
--
-- 起因:议题本来没有产品字段,只有 material_code(设计上存 ZB 子件码)和 material(品名)。
-- 但开单弹窗那两个框都能自由输入,于是有人把成品料号直接填进了 ZB 框——
-- 实测 30 条议题里 material_code 有 7 条是成品料号、13 条是 ZB、9 条空。
-- 结果就是产品信息其实在库里,却混在子件字段里,项目/产品维度聚合不出来。
--
-- 改成:单独一列 product_code 存**成品料号**(product_project.part_no,如 ZZ-H2500011)。
-- 子件议题经 BOM 唯一反查产品时也回填(实测只能覆盖一半,反查不到的留空,不硬猜)。

alter table quality_issue add column if not exists product_code text;   -- 成品料号 = 项目标识

create index if not exists idx_quality_issue_product on quality_issue (product_code);
