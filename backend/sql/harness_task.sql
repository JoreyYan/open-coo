-- 工作提示 harness 的任务表:人派的 / 群里 @soai 派的 / AI 建议的任务都记这里。
-- 规则型任务(逾期采购单、IQC 待检…)每天从数据现算,不落表——它们的"状态"就是数据本身。
create table if not exists harness_task (
  id               uuid primary key default gen_random_uuid(),
  task_no          text unique not null,            -- T-20260903-001
  title            text not null,
  detail           text,
  dept             text,                            -- purchase / quality / rd / other
  owner            text,                            -- 负责人姓名(与飞书群成员同名,发群时据此 @)
  source           text not null default 'manual',  -- manual / chat / ai / issue
  ref              text,                            -- 关联单号(议题号/采购单号/供应商名…)
  ref_url          text,
  priority         int  not null default 2,         -- 1 急 / 2 常规 / 3 低
  due_date         date,
  status           text not null default 'open',    -- proposed(AI 建议,待采纳) / open / done / dropped
  created_by       text,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  done_at          timestamptz,
  done_note        text,
  last_reminded_at timestamptz,
  remind_count     int  not null default 0,
  ai_note          text                             -- AI 建议的理由
);
create index if not exists idx_harness_task_status on harness_task (status);
create index if not exists idx_harness_task_owner  on harness_task (owner);

-- 群消息/事件处理记录(去重 + 追溯)
create table if not exists harness_event_log (
  id          uuid primary key default gen_random_uuid(),
  event_id    text unique,
  chat_id     text,
  sender      text,
  text        text,
  action      text,                                 -- task_add / task_done / adopt / drop / list / help / ignored
  result      text,
  created_at  timestamptz not null default now()
);

notify pgrst, 'reload schema';
