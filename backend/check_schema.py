"""检查实际的数据库schema"""
import sys
from pathlib import Path

backend_path = Path(__file__).parent
sys.path.insert(0, str(backend_path))

from infrastructure.supabase_client import SupabaseManager

def check_schema():
    """检查表结构"""
    print("=" * 80)
    print("🔍 检查数据库表结构")
    print("=" * 80)

    try:
        manager = SupabaseManager()

        # 尝试查询 electrical_params 表的结构
        result = manager.client.table('electrical_params').select('*').limit(0).execute()

        print("\n✅ 表结构查询成功")
        print(f"\n数据: {result.data}")

        # 尝试插入一条测试记录看错误信息
        print("\n尝试插入测试记录...")
        test_config = manager.create_config('test_schema_check', 'test')

        try:
            test_data = {
                'config_id': test_config,
                'fs_khz': 50,  # 小写
                'nn_fb': 4.81,
                'lm_uh': 1000,  # 小写
                'nwdg_out': 5,
                'vout_fb': 24,
                'vout_other': [12, 12],
                'pout_fb': 43,
                'pout_other': [7.5, 7.5],
                'vin_min': 200,
                'vin_max': 800
            }

            result = manager.client.table('electrical_params').insert(test_data).execute()
            print("✅ 使用小写列名插入成功！")
            print(f"Result: {result.data}")

        except Exception as e:
            print(f"❌ 插入失败: {e}")

        # 清理
        manager.delete_config('test_schema_check')

    except Exception as e:
        print(f"\n❌ 错误: {e}")
        import traceback
        traceback.print_exc()

if __name__ == '__main__':
    check_schema()
