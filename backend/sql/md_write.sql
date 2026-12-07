-- 主数据写入(停用飞书多维表 · W1 · PR-A):停用标记、修改记录、待同步到飞书
-- 由业主在 Supabase SQL Editor 执行;可重复执行。只加列、加表、放宽一个约束,不改已有数据。

-- ---------- 1) 停用标记:只在正式表,不写飞书(历史单据还链着这些记录) ----------
-- active   = 这条记录还在(飞书里删了的由同步标 false)
-- disabled = ERP 里停用了:新单选不到,旧单照常显示
alter table public.md_customer         add column if not exists disabled boolean not null default false,
                                       add column if not exists disabled_at timestamptz,
                                       add column if not exists disabled_by text;
alter table public.md_customer_address add column if not exists disabled boolean not null default false,
                                       add column if not exists disabled_at timestamptz,
                                       add column if not exists disabled_by text;
alter table public.md_seller           add column if not exists disabled boolean not null default false,
                                       add column if not exists disabled_at timestamptz,
                                       add column if not exists disabled_by text;
alter table public.md_supplier         add column if not exists disabled boolean not null default false,
                                       add column if not exists disabled_at timestamptz,
                                       add column if not exists disabled_by text;
alter table public.md_product          add column if not exists disabled boolean not null default false,
                                       add column if not exists disabled_at timestamptz,
                                       add column if not exists disabled_by text;
alter table public.md_subitem          add column if not exists disabled boolean not null default false,
                                       add column if not exists disabled_at timestamptz,
                                       add column if not exists disabled_by text;

-- ---------- 2) 付款方式加「预付款」:ERP 供应商页一直有这个选项 ----------
alter table public.md_supplier drop constraint if exists md_supplier_payment_method_check;
alter table public.md_supplier add constraint md_supplier_payment_method_check
  check (payment_method in ('款到发货', '货到付款', '预付款', '月结'));

-- ---------- 3) 修改记录:飞书冻结以后,谁改了什么只看这里 ----------
create table if not exists public.md_change_log (
  id          bigserial primary key,
  at          timestamptz not null default now(),
  table_name  text not null,                 -- 飞书表名:客户列表 / 客户收货地址 / 出货主体 / 供应商建档 / 产品型号 / 子件建档
  record_id   text not null,                 -- = 正式表 id = 飞书 record_id
  action      text not null check (action in ('create', 'update', 'disable', 'enable')),
  actor       text,                          -- 登录邮箱(旧入口没有登录信息时为空或传入的名字)
  via         text,                          -- 哪个入口:master-api / supplier-page / supplier-contact / invoice-address / subitem-review / subitem-rename
  authority   text,                          -- 写入时谁为准:feishu / md
  changes     jsonb not null default '{}'::jsonb,   -- {列名: [旧值, 新值]}
  note        text
);
create index if not exists md_change_log_record on public.md_change_log (table_name, record_id, at desc);
create index if not exists md_change_log_at on public.md_change_log (at desc);

-- ---------- 4) 待同步到飞书:正式表为准(MASTER_AUTHORITY=md)以后用,每条记录一行 ----------
-- 写正式表后把这条记下;推送时拿正式表和飞书副本逐字段比,只改不一样的字段,成功后填 done_at。
create table if not exists public.md_outbox (
  table_name  text not null,
  record_id   text not null,
  queued_at   timestamptz not null default now(),
  attempts    integer not null default 0,
  last_try_at timestamptz,
  last_error  text,
  done_at     timestamptz,
  primary key (table_name, record_id)
);
create index if not exists md_outbox_pending on public.md_outbox (queued_at) where done_at is null;

-- ---------- 权限:只给后端(service_role) ----------
alter table public.md_change_log enable row level security;
alter table public.md_outbox enable row level security;
revoke all on public.md_change_log, public.md_outbox from anon, authenticated;
grant select, insert, update on public.md_change_log, public.md_outbox to service_role;
grant usage, select on sequence public.md_change_log_id_seq to service_role;
notify pgrst, 'reload schema';
