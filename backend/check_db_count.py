"""检查 Supabase 中的记录数"""
import sys
from pathlib import Path

backend_path = Path(__file__).parent
sys.path.insert(0, str(backend_path))

from infrastructure.supabase_client import SupabaseManager

def check_counts():
    manager = SupabaseManager()

    # 查询最近的优化结果
    print("=" * 80)
    print("查询最近的优化结果...")
    print("=" * 80)

    try:
        # 查询所有配置
        configs = manager.list_configs()
        print(f"\n找到 {len(configs)} 个配置")

        for config in configs[:5]:  # 只显示最近5个
            print(f"\n配置: {config['name']}")
            print(f"  ID: {config['id']}")

            # 查询该配置的优化结果
            results = manager.get_optimization_results(config['id'], limit=1)
            if results:
                result = results[0]
                print(f"  最近优化结果:")
                print(f"    - 总设计数: {result.get('total_designs', 'N/A')}")
                print(f"    - Pareto数: {result.get('pareto_designs', 'N/A')}")
                print(f"    - 时间: {result.get('run_timestamp', 'N/A')}")

                # 查询 design_candidates 表中该结果的记录数
                result_id = result['id']
                count_result = manager.client.table('design_candidates')\
                    .select('id', count='exact')\
                    .eq('result_id', result_id)\
                    .limit(1)\
                    .execute()

                count = count_result.count if hasattr(count_result, 'count') else 0
                print(f"    - design_candidates 表中记录数: {count}")

    except Exception as e:
        print(f"错误: {e}")
        import traceback
        traceback.print_exc()

if __name__ == '__main__':
    check_counts()
