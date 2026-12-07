-- 品质议题:开单人留痕 + 固定格式飞书文档。
-- 起因:议题是改进的唯一载体,但表里只有 handler(处理人),没有「谁开的单」;
-- 处理过程也全靠人自己想起来去建文档、去群里说一声,建了也各写各的格式,没法横向比。
--
-- 改成:开单即写 opened_by,即按固定模板建飞书文档,即发品质群。
-- doc_url 已有(存文档链接),这里补开单人和发群留痕,避免重复发。

alter table quality_issue add column if not exists opened_by      text;        -- 开单人(邮箱)
alter table quality_issue add column if not exists opened_by_name text;        -- 开单人显示名
alter table quality_issue add column if not exists doc_posted_at  timestamptz; -- 文档发群时间,非空即已发过

create index if not exists idx_quality_issue_opened_by on quality_issue (opened_by);
