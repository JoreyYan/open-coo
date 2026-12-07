"""检查数据库当前结构"""
from infrastructure.supabase_client import SupabaseManager

def check_db_structure():
    manager = SupabaseManager()

    print("=" * 80)
    print("检查 electrical_params 表结构")
    print("=" * 80)
    try:
        result = manager.client.table('electrical_params').select('*').limit(1).execute()
        if result.data:
            print("现有列:", list(result.data[0].keys()))
        else:
            print("表为空，查询列失败")
    except Exception as e:
        print(f"错误: {e}")

    print("\n" + "=" * 80)
    print("检查 search_space_params 表结构")
    print("=" * 80)
    try:
        result = manager.client.table('search_space_params').select('*').limit(1).execute()
        if result.data:
            print("现有列:", list(result.data[0].keys()))
        else:
            print("表为空，查询列失败")
    except Exception as e:
        print(f"错误: {e}")

    print("\n" + "=" * 80)
    print("检查 complete_design_configs 视图结构")
    print("=" * 80)
    try:
        result = manager.client.table('complete_design_configs').select('*').limit(1).execute()
        if result.data:
            print("现有列:", list(result.data[0].keys()))
            print("\n示例数据:")
            for key, value in result.data[0].items():
                if isinstance(value, dict):
                    print(f"  {key}: {{{', '.join(value.keys())}}}")
                else:
                    print(f"  {key}: {value}")
        else:
            print("视图为空")
    except Exception as e:
        print(f"错误: {e}")

if __name__ == '__main__':
    check_db_structure()
