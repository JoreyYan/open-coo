-- ============================================================
-- 飞书 ERP 全量镜像(切换到 Supabase 的第 0 步)
-- 只镜像,不切读写:飞书仍是权威,现有代码一行不改读法。
-- 由 backend/feishu_mirror.py 定期整表复制;附件转存到私有桶 feishu-mirror。
-- 回退:drop 这三张表 + 删除 feishu-mirror 桶即可,不影响任何现有功能。
-- ============================================================

-- 每条飞书记录一行。fields 原样保存(关联字段保留 record_ids),一个字段都不丢。
create table if not exists public.feishu_mirror (
  table_id           text not null,                     -- 飞书表 id(tbl 开头的那串)
  record_id          text not null,                     -- 飞书记录 id(其他表关联用的就是它)
  table_name         text not null,                     -- 飞书表名,如 订单
  fields             jsonb not null default '{}'::jsonb, -- 飞书原样字段
  fields_text        jsonb not null default '{}'::jsonb, -- 每个字段压成可读文本(日期转北京时间),方便查询
  links              jsonb not null default '{}'::jsonb, -- 关联字段 → record_id 数组
  created_time       timestamptz,                       -- 飞书记录创建时间
  last_modified_time timestamptz,                       -- 飞书记录最后修改时间
  created_by         text,
  last_modified_by   text,
  content_hash       text not null,                     -- fields 的指纹,没变就不重写
  first_seen_at      timestamptz not null default now(),
  synced_at          timestamptz not null default now(),
  deleted_at         timestamptz,                       -- 飞书里已删除:行保留,打这个标记
  primary key (table_id, record_id)
);
create index if not exists feishu_mirror_table_name_idx on public.feishu_mirror(table_name);
create index if not exists feishu_mirror_fields_text_idx on public.feishu_mirror using gin (fields_text jsonb_path_ops);

-- 附件:每个飞书附件一行,文件本身在 feishu-mirror 桶里
create table if not exists public.feishu_mirror_file (
  file_token   text primary key,
  table_id     text not null,
  record_id    text not null,
  field_name   text not null,
  name         text,
  size         bigint,
  mime         text,
  storage_path text,          -- 桶内路径;为空 = 还没转存成功,下次运行会重试
  error        text,
  synced_at    timestamptz not null default now()
);
create index if not exists feishu_mirror_file_record_idx on public.feishu_mirror_file(table_id, record_id);

-- 每次镜像运行一行(按表的计数和错误在 summary 里)
create table if not exists public.feishu_mirror_run (
  id          bigserial primary key,
  started_at  timestamptz not null default now(),
  finished_at timestamptz,
  ok          boolean,
  trigger     text,
  summary     jsonb not null default '{}'::jsonb,
  error       text
);
create index if not exists feishu_mirror_run_started_idx on public.feishu_mirror_run(started_at desc);

-- 附件桶:私有(没有公开链接)
insert into storage.buckets (id, name, public)
values ('feishu-mirror', 'feishu-mirror', false)
on conflict (id) do nothing;

-- 镜像里有客户、价格、发票:只给后端(service_role)用,前端的 anon/authenticated 一律读不到
alter table public.feishu_mirror enable row level security;
alter table public.feishu_mirror_file enable row level security;
alter table public.feishu_mirror_run enable row level security;
revoke all on public.feishu_mirror, public.feishu_mirror_file, public.feishu_mirror_run from anon, authenticated;
grant select, insert, update on public.feishu_mirror, public.feishu_mirror_file, public.feishu_mirror_run to service_role;
grant usage, select on sequence public.feishu_mirror_run_id_seq to service_role;
notify pgrst, 'reload schema';
