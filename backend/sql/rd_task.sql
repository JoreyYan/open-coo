-- 研发任务派发与跟踪
-- 任务不手工录入,由三个已有的机器可读来源自动生成:
--   ① 项目门禁缺项 (product_project 的 gates,实时计算)
--   ② DFMEA 的「建议措施 + 责任人 + 状态Open」行
--   ③ 会议纪要的「待办 @人」
-- 所以每条任务都带 source + source_ref,能反查它从哪来、为什么存在。

create table if not exists rd_task (
  id            uuid primary key default gen_random_uuid(),
  task_no       text unique not null,          -- T-20260901-001

  title         text not null,
  detail        text,

  -- 来源:任务不是拍脑袋派的,必须能追回出处
  source        text not null,                 -- gate / dfmea / meeting / manual
  source_ref    text,                          -- 门禁项名 / DFMEA编号 / 会议纪要doc_token
  source_url    text,

  -- 归属
  product_name  text,                          -- 关联料号/产品(可空:公司级任务)
  part_no       text,
  assignee      text,                          -- 姓名或邮箱
  assignee_role text,                          -- R&D / 工艺 / 品质 / 采购 / 结构

  -- 跟踪
  status        text not null default '待办'
                check (status in ('待办','进行中','待验证','已完成','已取消','已阻塞')),
  priority      text not null default '中'
                check (priority in ('紧急','高','中','低')),
  due_date      date,
  blocked_by    text,                          -- 阻塞原因(如"等9503L膨胀系数测试结果")

  -- 完成
  result        text,                          -- 做了什么
  evidence_url  text,                          -- 证据:上传的报告/文档链接
  closed_at     timestamptz,
  closed_by     text,

  created_by    text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

create index if not exists idx_rd_task_assignee on rd_task (assignee, status);
create index if not exists idx_rd_task_product  on rd_task (product_name);
create index if not exists idx_rd_task_source   on rd_task (source, source_ref);
create index if not exists idx_rd_task_due      on rd_task (due_date);

-- 同一来源同一条目只生成一次任务(门禁/DFMEA 会被反复扫描,不能每次都重建)
create unique index if not exists uq_rd_task_source
  on rd_task (source, source_ref, coalesce(product_name, ''))
  where source <> 'manual' and status <> '已取消';


-- 关键节点与试验/仿真结论登记
-- 报告文件本身进技术文档中心;这里只登记**结论**,让它可被检索、可被汇总、
-- 可被 DFMEA 引用。避免"报告传了但没人知道结论是什么"。
create table if not exists rd_finding (
  id            uuid primary key default gen_random_uuid(),
  finding_no    text unique not null,          -- F-20260901-001

  product_name  text,
  part_no       text,
  kind          text not null,                 -- 试验 / 仿真 / 计算 / 制样 / 现场观察
  title         text not null,

  -- 结论三要素:测了什么、结果是什么、意味着什么
  what_tested   text not null,                 -- 对象与条件
  result        text not null,                 -- 数值结果
  conclusion    text not null,                 -- 结论与影响

  verdict       text check (verdict in ('通过','不通过','需复验','仅供参考')),
  is_key        boolean not null default false,-- 是否关键节点(汇总时优先)

  -- 关联
  dfmea_refs    text[],                        -- 对应的 DFMEA 编号,如 {L1,L2}
  spec_refs     text[],                        -- 对应的规范条款,如 {SOAI-QS-001 §8.1}
  task_id       uuid references rd_task(id),   -- 由哪条任务产出

  report_url    text,                          -- 报告原件(技术文档中心或飞书)
  performed_by  text,
  performed_at  date,

  created_by    text,
  created_at    timestamptz not null default now()
);

create index if not exists idx_rd_finding_product on rd_finding (product_name);
create index if not exists idx_rd_finding_key     on rd_finding (is_key, created_at desc);
create index if not exists idx_rd_finding_kind    on rd_finding (kind);
