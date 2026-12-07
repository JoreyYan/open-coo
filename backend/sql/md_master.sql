-- ============================================================
-- 主数据正式表(停用飞书多维表 · W1)
-- 客户 / 收货地址 / 出货主体 / 供应商 / 产品型号 / 子件 —— 以后以这里为准。
--
-- 主键 id:现有记录 = 飞书 record_id(飞书上的订单/发票、Supabase 的库存流水/供应商账号/BOM
--          都按这个 id 引用主数据,沿用后一条关联都不断)。过渡期(W2 出货链切完之前)ERP 新建
--          主数据时仍会在飞书留一份,id 也用那份的 record_id;飞书表全部停用后改用 md_ 开头的新 id。
-- 本文件只建表,不导数据;导入用 backend/scripts/import_md_from_mirror.py(从 feishu_mirror 读)。
-- 回退:drop 这些表和函数即可,不影响任何现有功能(现在没有代码读写它们)。
-- ============================================================

-- 更新时间自动维护
create or replace function public.md_touch() returns trigger language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end $$;

-- ---------- 客户 ----------
create table if not exists public.md_customer (
  id               text primary key,
  code             text unique,               -- 客户代码 CUS-001(原飞书自动编号)
  short_name       text,                      -- 简称
  full_name        text,                      -- 全称
  name_en          text,                      -- 客户_英文名
  remark           text,
  active           boolean not null default true,
  feishu_record_id text unique,
  source           text not null default 'erp',   -- feishu-import / erp
  created_at       timestamptz not null default now(),
  created_by       text,
  updated_at       timestamptz not null default now(),
  updated_by       text
);

-- ---------- 客户收货地址 ----------
create table if not exists public.md_customer_address (
  id               text primary key,
  customer_id      text references public.md_customer(id),   -- 客户(飞书里有 1 条没挂客户,允许为空)
  alias            text,                      -- 地址别名
  consignee        text,                      -- 收货人
  phone            text,                      -- 收货电话
  address_en       text,                      -- 收货地址_英文
  address_cn       text,                      -- 收货地址_中文
  is_default       boolean not null default false,  -- 是否默认
  remark           text,
  active           boolean not null default true,
  feishu_record_id text unique,
  source           text not null default 'erp',
  created_at       timestamptz not null default now(),
  created_by       text,
  updated_at       timestamptz not null default now(),
  updated_by       text
);
create index if not exists md_customer_address_customer_idx on public.md_customer_address(customer_id);

-- ---------- 出货主体(我方开票/出货的公司) ----------
create table if not exists public.md_seller (
  id               text primary key,
  short_name       text,                      -- 主体简称
  name_cn          text,                      -- 公司名_中文
  name_en          text,                      -- 公司名_英文
  address_cn       text,                      -- 地址_中文
  address_en       text,                      -- 地址_英文
  phone            text,
  email            text,
  tax_no           text,                      -- 税号
  contact          text,                      -- 联系人
  remark           text,
  active           boolean not null default true,
  feishu_record_id text unique,
  source           text not null default 'erp',
  created_at       timestamptz not null default now(),
  created_by       text,
  updated_at       timestamptz not null default now(),
  updated_by       text
);

-- ---------- 供应商类别 → 类别代码(原飞书公式「类别代码」的对照,原样搬过来) ----------
create table if not exists public.md_supplier_category (
  name text primary key,
  code text unique
);
insert into public.md_supplier_category (name, code) values
  ('变压器加工', '0001'), ('PCB', '0002'), ('磁芯', '0003'), ('陶瓷', '0004'), ('铜柱端子', '0005'),
  ('排针端子', '0006'), ('铝制品', '0007'), ('螺丝螺母', '0008'), ('胶', '0009'), ('导热垫', '0010'),
  ('电子元器件（电阻，电容）', '0011'), ('绝缘材料（套管，绝缘纸，绝缘薄膜）', '0012'), ('线材', '0013'),
  ('连接器', '0014'), ('电源模块', '0015'), ('电子线套装', '0016')
on conflict (name) do nothing;
-- 注:飞书里「铝制品」这个选项已改名为「金属（铝制品、锡条）」,公式没跟着改,这类供应商现在没有类别代码。

-- ---------- 供应商 ----------
create table if not exists public.md_supplier (
  id               text primary key,
  code             text,                      -- 供应商代码(69/119 有值,无重复)
  name             text,                      -- 供应商厂家(有 4 组重名、9 条为空,暂不加唯一约束)
  full_name        text,                      -- 供应商厂家名称
  category         text,                      -- 供应商类别
  category_code    text,                      -- 类别代码(按 md_supplier_category 对照;导入时取飞书算好的值)
  business_scope   text,                      -- 主营业务范围
  payment_method   text check (payment_method in ('款到发货', '货到付款', '月结')),
  monthly_days     integer,                   -- 月结天数(付款方式=月结时)
  contact          text,                      -- 默认联系人(多个联系人在 supplier_contact)
  phone            text,
  email            text,
  supply_tags      text[] not null default '{}',   -- 飞书「关联」:供应的物料标签
  remark           text,
  active           boolean not null default true,
  feishu_record_id text unique,
  source           text not null default 'erp',
  created_at       timestamptz not null default now(),
  created_by       text,
  updated_at       timestamptz not null default now(),
  updated_by       text
);
create unique index if not exists md_supplier_code_uq on public.md_supplier(code) where code is not null and code <> '';
create index if not exists md_supplier_name_idx on public.md_supplier(name);

-- ---------- 产品型号 ----------
create table if not exists public.md_product (
  id                       text primary key,
  part_no                  text,              -- 产品料号(= 手动料号 或 自动料号;现有 2 组重复,暂不加唯一约束)
  auto_part_no             text,              -- 自动料号(原飞书公式)
  manual_part_no           text,              -- 手动料号
  serial_no                integer unique,    -- 流水号(原飞书自动编号,4 位)
  major_version            text,              -- 重大版本号(原飞书公式)
  parasitic_part_no        text,              -- 寄生料号
  parasitic_use_count      numeric,           -- 寄生料号使用次数
  exclude_parasitic_serial numeric,           -- 排除寄生流水号
  name                     text,              -- 产品名称
  form                     text,              -- 产品形态
  winding                  text,              -- 绕线方式
  status                   text,              -- 状态
  remark                   text,              -- 说明
  customer_ids             text[] not null default '{}',   -- 客户(有 1 个产品挂了 2 个客户)
  customer_part_no         text,              -- 客户料号
  customs_name             text,              -- 报关品名
  name_en                  text,              -- 商品名称_英文
  hs_code                  text,              -- HS编码
  material                 text,              -- 材质
  net_kg                   numeric,           -- 单件净重_KG
  gross_kg                 numeric,           -- 单件毛重_KG
  approval_doc             text,              -- 承认书
  usage                    text,              -- 用途
  component_tags           text[] not null default '{}',   -- 飞书「关联 1」:组成物料标签
  register_date            date,              -- 创建时间(人工填的建档日期,自动料号的年份取它)
  active                   boolean not null default true,
  feishu_record_id         text unique,
  source                   text not null default 'erp',
  created_at               timestamptz not null default now(),
  created_by               text,
  updated_at               timestamptz not null default now(),
  updated_by               text
);
create index if not exists md_product_part_no_idx on public.md_product(part_no);
create index if not exists md_product_customers_idx on public.md_product using gin (customer_ids);

-- ---------- 子件 ----------
create table if not exists public.md_subitem (
  id                 text primary key,
  zb_code            text not null unique,    -- 物料编号 ZB-000001(原飞书自动编号,子件唯一 key)
  name               text,                    -- 产品名称
  category           text,                    -- 类型
  product_supplier   text,                    -- 飞书「产品供应商」(实际存的是成品料号,原样保留)
  self_procured      text,                    -- 是否自采
  maker_part_no      text,                    -- 生产厂家料号
  maker_ids          text[] not null default '{}',   -- 生产厂商list → md_supplier.id
  product_ids        text[] not null default '{}',   -- 关联产品 → md_product.id
  product_tags       text[] not null default '{}',   -- 飞书「从属产品  67kw」多选
  parent_id          text,                    -- 父记录 → md_subitem.id
  process_note       text,                    -- 工艺说明
  lead_weeks         numeric,                 -- 备料周期(周)
  foundry_part_no    text,                    -- 代工厂流转料号
  temp_flame_grade   text,                    -- 温度|阻燃等级
  ul_file_no         text,                    -- UL FILE NO
  approval_doc       text,                    -- 承认书
  legacy_stock_qty   numeric,                 -- 飞书里手填的「在库数量」,只存档;库存以 inv_stock 为准
  active             boolean not null default true,
  feishu_record_id   text unique,
  source             text not null default 'erp',
  created_at         timestamptz not null default now(),
  created_by         text,
  updated_at         timestamptz not null default now(),
  updated_by         text
);
create index if not exists md_subitem_products_idx on public.md_subitem using gin (product_ids);
create index if not exists md_subitem_makers_idx on public.md_subitem using gin (maker_ids);

-- 更新时间触发器
do $$
declare t text;
begin
  foreach t in array array['md_customer', 'md_customer_address', 'md_seller', 'md_supplier', 'md_product', 'md_subitem'] loop
    execute format('drop trigger if exists %I_touch on public.%I', t, t);
    execute format('create trigger %I_touch before update on public.%I for each row execute function public.md_touch()', t, t);
  end loop;
end $$;

-- ---------- 编号(替代飞书自动编号;切写之前没人调用) ----------
create sequence if not exists public.md_customer_code_seq;   -- CUS-001
create sequence if not exists public.md_product_serial_seq;  -- 流水号 0001
create sequence if not exists public.md_zb_seq;              -- ZB-000001

-- 导入后把三个序列推到现有最大值之后(导入脚本会调;重复调用无害)
create or replace function public.md_sync_sequences() returns jsonb language plpgsql security definer set search_path = public as $$
declare c bigint; p bigint; z bigint;
begin
  select coalesce(max(nullif(regexp_replace(code, '\D', '', 'g'), '')::bigint), 0) into c from md_customer;
  select coalesce(max(serial_no), 0) into p from md_product;
  select coalesce(max(nullif(regexp_replace(zb_code, '\D', '', 'g'), '')::bigint), 0) into z from md_subitem;
  perform setval('md_customer_code_seq', greatest(c, 1), c > 0);
  perform setval('md_product_serial_seq', greatest(p, 1), p > 0);
  perform setval('md_zb_seq', greatest(z, 1), z > 0);
  return jsonb_build_object('customer_code_max', c, 'product_serial_max', p, 'zb_max', z);
end $$;

-- 发号:select md_next_code('zb') → 'ZB-000287';'customer' → 'CUS-012';'product_serial' → '0039'
create or replace function public.md_next_code(kind text) returns text language plpgsql security definer set search_path = public as $$
begin
  if kind = 'zb' then return 'ZB-' || lpad(nextval('md_zb_seq')::text, 6, '0'); end if;
  if kind = 'customer' then return 'CUS-' || lpad(nextval('md_customer_code_seq')::text, 3, '0'); end if;
  if kind = 'product_serial' then return lpad(nextval('md_product_serial_seq')::text, 4, '0'); end if;
  raise exception 'unknown kind %', kind;
end $$;

-- ---------- 权限:只给后端(service_role) ----------
alter table public.md_customer enable row level security;
alter table public.md_customer_address enable row level security;
alter table public.md_seller enable row level security;
alter table public.md_supplier_category enable row level security;
alter table public.md_supplier enable row level security;
alter table public.md_product enable row level security;
alter table public.md_subitem enable row level security;
revoke all on public.md_customer, public.md_customer_address, public.md_seller, public.md_supplier_category,
              public.md_supplier, public.md_product, public.md_subitem from anon, authenticated;
grant select, insert, update on public.md_customer, public.md_customer_address, public.md_seller,
              public.md_supplier_category, public.md_supplier, public.md_product, public.md_subitem to service_role;
revoke all on function public.md_sync_sequences(), public.md_next_code(text) from public, anon, authenticated;
grant execute on function public.md_sync_sequences(), public.md_next_code(text) to service_role;
grant usage, select on sequence public.md_customer_code_seq, public.md_product_serial_seq, public.md_zb_seq to service_role;
notify pgrst, 'reload schema';
