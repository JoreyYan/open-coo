-- 文件存储用到的桶(Supabase Storage)。新部署要先有这些桶,上传附件、技术文档、采购单 PDF 才不会报错。
--   tech-docs      公开:技术文档、采购单 PDF(代码用公开链接给人下载)
--   erp-files      私有:ERP 附件
--   feishu-mirror  私有:飞书附件的镜像
--   rd-milestones  私有:研发里程碑文件(用临时签名链接下载)
-- 已有同名的桶就跳过,不改它的设置。可以重复执行。

insert into storage.buckets (id, name, public) values
  ('tech-docs', 'tech-docs', true),
  ('erp-files', 'erp-files', false),
  ('feishu-mirror', 'feishu-mirror', false),
  ('rd-milestones', 'rd-milestones', false)
on conflict (id) do nothing;
