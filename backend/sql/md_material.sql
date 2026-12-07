-- ============================================================
-- 新料号(基础物料清单 8 位料号)+ 新料号 ↔ ZB 对照
-- 2026-10-29 起:新料号为主(界面、对外单据先显示它),ZB 为辅(系统内部照旧用 ZB 串 BOM/采购/库存/资料)。
-- 两套号是多对多:一个 ZB 可对应多个新号(新号按宽度/组分/厂牌拆得更细),一个新号也可对应多个 ZB
-- (如 67KW 变压器两家代工厂各一个 ZB)。所以不在子件上加列,用对照表。
--
-- 由业主在 Supabase SQL Editor 执行;可重复执行。只建新表,不改任何已有表和数据。
-- 首批数据:python backend/scripts/import_material_codes.py(默认只预览,--apply 才写)。
-- 回退:drop table md_material_zb, md_material;没有别的代码依赖它们(读不到表时界面照旧显示 ZB)。
-- ============================================================

-- ---------- 新料号主档 ----------
create table if not exists public.md_material (
  code         text primary key check (code ~ '^[0-9]{8}$'),   -- 8 位,前 2 位大类(10 磁芯 11 PCB 12 线材 …… 50 成品)
  name         text not null,              -- 品名
  description  text,                       -- 描述(规格、厂牌、项目,原表怎么写就怎么存)
  unit         text,                       -- 单位 PCS / KG / M ……
  project      text,                       -- 项目名称 22KW / CMCDMC / HVCMC / 67KW
  attr         text,                       -- 物料属性 外购 / 委外 / 自制
  maker        text,                       -- 厂商
  legacy_name  text,                       -- 原表「智子目前料号」(写的是 ERP 子件名称,留作对照依据)
  note         text,                       -- 备注(对照时要人确认的地方也写这里)
  disabled     boolean not null default false,   -- 停用:新单不再用,历史照常显示
  disabled_at  timestamptz,
  disabled_by  text,
  source       text not null default 'erp',      -- base-list-2026-10(首批清单导入)/ erp(页面上新建)
  created_at   timestamptz not null default now(),
  created_by   text,
  updated_at   timestamptz not null default now(),
  updated_by   text
);

-- ---------- 新料号 ↔ ZB 对照(多对多,一行一对) ----------
create table if not exists public.md_material_zb (
  id             bigserial primary key,
  material_code  text not null references public.md_material(code) on update cascade,
  zb_code        text not null check (zb_code ~ '^ZBR?-[0-9]{6}$'),   -- 量产子件 ZB-000001 或研发子件 ZBR-000001
  confidence     text not null default '确定' check (confidence in ('确定', '较可能')),   -- 较可能 = 待人核对
  note           text,                     -- 对照依据 / 要注意的差异
  created_at     timestamptz not null default now(),
  created_by     text,
  confirmed_at   timestamptz,              -- 有人在页面上点了「核对无误」
  confirmed_by   text,
  unique (material_code, zb_code)
);
create index if not exists md_material_zb_zb_idx on public.md_material_zb (zb_code);

-- 更新时间(md_touch 在 md_master.sql 里建过;这里再建一次以防单独执行本文件)
create or replace function public.md_touch() returns trigger language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end $$;
drop trigger if exists md_material_touch on public.md_material;
create trigger md_material_touch before update on public.md_material for each row execute function public.md_touch();

-- ---------- 权限:只给后端(service_role) ----------
alter table public.md_material enable row level security;
alter table public.md_material_zb enable row level security;
revoke all on public.md_material, public.md_material_zb from anon, authenticated;
grant select, insert, update, delete on public.md_material, public.md_material_zb to service_role;
grant usage, select on sequence public.md_material_zb_id_seq to service_role;
notify pgrst, 'reload schema';
