-- 给生产库里还没开行级权限的 18 张表开上、把 13 个绕过行级权限的视图改成按查询者权限(2026-12-07 查到)。
--
-- 为什么:这些表没开行级权限,而 Supabase 默认给 anon 角色全部读写删权限。
-- anon key 本来就是公开的(在前端网页里),所以任何人拿着它就能直接读、改、删这些表,
-- 不经过后端、不需要登录。
--
-- 开了之后:没有任何策略 = anon / authenticated 读写不了;后端、助手用 service_role 密钥,
-- 不受行级权限限制,功能不变。前端没有直接读写这些表(只用了实时推送频道)。
--
-- 只开权限,不改结构、不动数据。可以重复执行。

alter table if exists public.ai_prompt_modules enable row level security;
alter table if exists public.core_materials enable row level security;
alter table if exists public.frontend_defaults enable row level security;
alter table if exists public.group_order_designs enable row level security;
alter table if exists public.group_order_participants enable row level security;
alter table if exists public.group_orders enable row level security;
alter table if exists public.loadtest_diagnostics enable row level security;
alter table if exists public.loadtest_events enable row level security;
alter table if exists public.loadtest_runs enable row level security;
alter table if exists public.loadtest_samples enable row level security;
alter table if exists public.n_calc_records enable row level security;
alter table if exists public.pricing_config enable row level security;
alter table if exists public.pricing_strategies enable row level security;
alter table if exists public.stock_location enable row level security;
alter table if exists public.system_parameters enable row level security;
alter table if exists public.terminal_layouts enable row level security;
alter table if exists public.terminal_packages enable row level security;
alter table if exists public.user_profile enable row level security;

-- 视图:Postgres 的视图默认按"建视图的人"的权限读底表,会绕过底表的行级权限,
-- 下面这些视图 anon 都能直接查(库存余额、对话记录、测试结果……)。
-- 改成 security_invoker = true:按查询者的权限读底表。后端用 service_role,照常能读。
alter view if exists public.complete_chat_sessions set (security_invoker = true);
alter view if exists public.complete_design_configs set (security_invoker = true);
alter view if exists public.group_order_stats set (security_invoker = true);
alter view if exists public.inv_batch_balance set (security_invoker = true);
alter view if exists public.inv_material_balance set (security_invoker = true);
alter view if exists public.invalid_records set (security_invoker = true);
alter view if exists public.qualified_products set (security_invoker = true);
alter view if exists public.shared_dashboard_stats set (security_invoker = true);
alter view if exists public.terminal_layouts_with_package set (security_invoker = true);
alter view if exists public.unqualified_products set (security_invoker = true);
alter view if exists public.v_active_core_materials set (security_invoker = true);
alter view if exists public.v_active_pricing_config set (security_invoker = true);
alter view if exists public.warning_products set (security_invoker = true);
