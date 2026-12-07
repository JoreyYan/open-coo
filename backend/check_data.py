from infrastructure.supabase_client import SupabaseManager

manager = SupabaseManager()
configs = manager.list_configs()
print(f'现有配置数量: {len(configs)}')
for cfg in configs:
    print(f'  - {cfg["name"]}')
