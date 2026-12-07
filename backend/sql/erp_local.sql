-- 出货链 8 张表存进 Supabase(停用飞书多维表 · W2-2):照飞书原样存,开关 ERP_TABLES_WRITE。
-- 由业主在 Supabase SQL Editor 执行;可重复执行。只新建表、函数和一个私有桶,不碰已有表和数据。
-- 不设 ERP_TABLES_WRITE 时程序不读不写这些表。

-- ---------- 1) 表结构:飞书 fields 接口原样(字段类型、单选选项、公式、查找引用、自动编号规则) ----------
-- 8 张本地表 + 查找引用 / 关联显示文字要用的外部表(主数据 6 张、采购表)都存一份
create table if not exists public.erp_table (
  table_id    text primary key,
  name        text not null,
  local       boolean not null default false,   -- true = 这张表的记录存在 erp_record
  fields      jsonb not null,
  updated_at  timestamptz not null default now()
);

-- ---------- 2) 记录:一条飞书记录一行 ----------
-- fields 是"存储格式":写得进的字段照飞书读出格式存(数字也是字符串,日期是毫秒);关联只存 record_id 数组;
-- 自动编号存值;公式和查找引用不存,读的时候现算(见 backend/erp_local_model.py)
create table if not exists public.erp_record (
  table_id            text not null,
  record_id           text not null,             -- 种子来的沿用飞书 record_id;新建的是 recL + 12 位
  fields              jsonb not null default '{}'::jsonb,
  created_time        bigint not null,           -- 毫秒,和飞书一样
  last_modified_time  bigint not null,
  created_by          jsonb,
  last_modified_by    jsonb,
  pos                 bigint not null default 0, -- 列表顺序(飞书视图顺序;新建排最后)
  deleted_at          timestamptz,               -- 删除只打标记
  primary key (table_id, record_id)
);
create index if not exists erp_record_live_idx on public.erp_record (table_id, pos) where deleted_at is null;

-- ---------- 3) 自动编号:INV 明细「明细编号」、仓库「库存编码」、报价「报价单号」 ----------
create table if not exists public.erp_seq (
  table_id    text not null,
  field_name  text not null,
  last_value  bigint not null,
  primary key (table_id, field_name)
);
create or replace function public.erp_next_seq(p_table text, p_field text)
returns bigint language sql as $$
  insert into public.erp_seq as s (table_id, field_name, last_value) values (p_table, p_field, 1)
  on conflict (table_id, field_name) do update set last_value = s.last_value + 1
  returning last_value;
$$;

-- ---------- 4) 附件:file_token → 名称、大小、类型、我们存的那份 ----------
create table if not exists public.erp_file (
  file_token    text primary key,
  name          text,
  size          bigint,
  mime          text,
  bucket        text,          -- erp-files(新上传的)/ feishu-mirror(镜像已转存的老附件)
  storage_path  text,          -- 空 = 只在飞书
  created_at    timestamptz not null default now()
);
insert into storage.buckets (id, name, public) values ('erp-files', 'erp-files', false)
on conflict (id) do nothing;

-- ---------- 5) 只给后端(service_role)用 ----------
alter table public.erp_table  enable row level security;
alter table public.erp_record enable row level security;
alter table public.erp_seq    enable row level security;
alter table public.erp_file   enable row level security;
revoke all on public.erp_table, public.erp_record, public.erp_seq, public.erp_file from anon, authenticated;
grant select, insert, update on public.erp_table, public.erp_record, public.erp_seq, public.erp_file to service_role;
revoke all on function public.erp_next_seq(text, text) from public, anon, authenticated;
grant execute on function public.erp_next_seq(text, text) to service_role;
