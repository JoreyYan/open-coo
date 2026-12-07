-- 延时任务:「@ 他一下,2 小时后来给我拉一下今天的测试数据」。
--
-- 为什么落表,而不是只把 job 塞进 APScheduler 内存:
--   Railway 每次重新部署都会换容器,内存里的定时任务随之消失 —— 而"2 小时后"正好跨过
--   部署窗口。表里的行重启后还在,接着跑;还能查、能取消、能看到跑没跑成。
--
-- 为什么 action 存的是**动作名**而不是要执行的代码:
--   到点执行一段模型给的代码等于把 prompt injection 升级成 RCE。
--   白名单在 coo/agent.py 的 SCHEDULE_ACTIONS,只有只读事实动作。
--
-- 与 ERP 同一个 Supabase。由仓库负责人在 Supabase 执行,不要由脚本自动跑。

create table if not exists ai_schedule (
  id          bigserial primary key,
  owner_email text not null,                 -- 谁让干的:结果发回给他
  owner_name  text,
  surface     text,                          -- 从哪个入口发起的:erp(回会话) / feishu(回私聊)
  chat_id     text,                          -- surface=feishu 时的群,填了就往群回
  session_id  text,                          -- surface=erp 时的会话,结果写回那条会话
  action      text not null,                 -- loadtest_overview / daily_facts / quality_issues / planning_summary
  args        jsonb not null default '{}'::jsonb,
  label       text,                          -- 对发起人的一句话说明
  run_at      timestamptz not null,
  status      text not null default 'pending', -- pending / running / done / failed / cancelled
  result      text,
  created_at  timestamptz not null default now(),
  finished_at timestamptz
);

-- 每分钟的 tick 只查这一条:到点且还是 pending 的,按时间先后领。
create index if not exists idx_ai_schedule_due on ai_schedule (status, run_at) where status = 'pending';
create index if not exists idx_ai_schedule_owner on ai_schedule (owner_email, run_at desc);

notify pgrst, 'reload schema';

-- 领任务的方式:先 update status='pending' → 'running' 再执行(见 store.schedule_due)。
-- 两个 tick 重叠、或旧容器还没退,都靠这一步 CAS 防重;不要改成"先查出来再执行"。
