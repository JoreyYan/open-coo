-- 品质议题:闭单人留痕。
-- opened_by 上线后能看出「谁开的」,但关单仍然只留了时间不留人——
-- 一张单谁拍板关的、凭什么关的,事后查不出来,这正是闭环最该有据可查的一环。

alter table quality_issue add column if not exists closed_by      text;  -- 闭单人(邮箱)
alter table quality_issue add column if not exists closed_by_name text;  -- 闭单人显示名

create index if not exists idx_quality_issue_closed_by on quality_issue (closed_by);
