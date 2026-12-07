-- 研发子件(rd_subitem)对齐「子件承认申请」的字段。
-- 起因:研发采购弹窗只有 名称/规格/厂牌/原厂料号/数量/到料时间/备注,
-- 而子件承认申请页还有 分类、業界通稱、UL證書、其他證書 和一整组资料附件槽位,
-- 研发子件缺这些资料,后面转量产/送样/客户审厂时又得回头补。
--
-- 附件沿用 subitem_application 的做法:文件传 Supabase storage 桶,
-- 每个文件的 {doc_type, title, file_url, report_date?} 记进 files 这个 JSON 数组,
-- 不另建表(綠料报告日期就挂在对应文件条目的 report_date 上,所以不单独加列)。
--
-- category 列本来就有,只是前端一直没传,这次一并补上传值,不需要改表。
alter table rd_subitem add column if not exists industry_name text;
alter table rd_subitem add column if not exists ul_cert_no    text;
alter table rd_subitem add column if not exists other_cert_no text;
alter table rd_subitem add column if not exists files         jsonb default '[]'::jsonb;
