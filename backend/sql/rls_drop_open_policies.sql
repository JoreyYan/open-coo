-- 删掉生产库里"对所有人无条件放行"的行级权限策略(2026-12-07 查到)。
--
-- 为什么:rls_lock_open_tables.sql 给表开了行级权限,但下面这些表本来就开着行级权限,
-- 只是带着条件恒为 true 的策略(多是早年设计工具建的"Allow anonymous ..."),
-- 等于对拿着公开 anon key 的任何人放开读、写、改、删。其中有设计工具的对话记录、
-- 产线测试记录(test_records)、产品参数(product_specs)。
--
-- 删掉之后:anon / 登录用户都不能直接读写这些表;后端、助手用 service_role,不受影响。
-- 前端和工位软件都不直连这些表(已查过代码)。带条件的策略(只能写自己的记录)保留不动。
-- 只删策略,不改结构、不动数据。可以重复执行;表不存在(新部署)就跳过。

do $$
declare
  p record;
begin
  for p in select * from (values
    ('chat_messages', 'Allow anonymous delete'),
    ('chat_messages', 'Allow anonymous insert'),
    ('chat_messages', 'Allow anonymous read access'),
    ('chat_messages', 'Allow anonymous update'),
    ('chat_sessions', 'Allow anonymous delete'),
    ('chat_sessions', 'Allow anonymous insert'),
    ('chat_sessions', 'Allow anonymous read access'),
    ('chat_sessions', 'Allow anonymous update'),
    ('constraint_params', 'Allow anonymous delete'),
    ('constraint_params', 'Allow anonymous insert'),
    ('constraint_params', 'Allow anonymous read access'),
    ('constraint_params', 'Allow anonymous update'),
    ('design_candidates', 'Allow anonymous delete'),
    ('design_candidates', 'Allow anonymous insert'),
    ('design_candidates', 'Allow anonymous read access'),
    ('design_configs', 'Allow anonymous delete'),
    ('design_configs', 'Allow anonymous insert'),
    ('design_configs', 'Allow anonymous read access'),
    ('design_configs', 'Allow anonymous update'),
    ('design_constants', 'Allow anonymous delete'),
    ('design_constants', 'Allow anonymous insert'),
    ('design_constants', 'Allow anonymous read access'),
    ('design_constants', 'Allow anonymous update'),
    ('electrical_params', 'Allow anonymous delete'),
    ('electrical_params', 'Allow anonymous insert'),
    ('electrical_params', 'Allow anonymous read access'),
    ('electrical_params', 'Allow anonymous update'),
    ('optimization_results', 'Allow anonymous delete'),
    ('optimization_results', 'Allow anonymous insert'),
    ('optimization_results', 'Allow anonymous read access'),
    ('product_specs', 'anon_read'),
    ('profiles', 'profiles_select_all'),
    ('search_space_params', 'Allow anonymous delete'),
    ('search_space_params', 'Allow anonymous insert'),
    ('search_space_params', 'Allow anonymous read access'),
    ('search_space_params', 'Allow anonymous update'),
    ('test_records', 'anon_read'),
    ('user_feedback', 'Anyone can create feedback')
  ) as t(tbl, pol) loop
    if to_regclass('public.' || p.tbl) is not null then
      execute format('drop policy if exists %I on public.%I', p.pol, p.tbl);
    end if;
  end loop;
end $$;
