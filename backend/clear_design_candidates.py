"""清空 design_candidates 表

这个表之前存储了大量的非 Pareto 点，现在改为只存储 Pareto 最优点。
清空旧数据，从头开始。
"""
import sys
from pathlib import Path

backend_path = Path(__file__).parent
if str(backend_path) not in sys.path:
    sys.path.insert(0, str(backend_path))

from infrastructure.supabase_client import SupabaseManager


def clear_design_candidates():
    """清空 design_candidates 表"""
    print("=" * 80)
    print("🗑️  清空 design_candidates 表")
    print("=" * 80)

    manager = SupabaseManager()

    # 先查询当前有多少条记录
    try:
        response = manager.client.table('design_candidates').select('id', count='exact').execute()
        count_before = response.count if hasattr(response, 'count') else len(response.data)
        print(f"\n📊 当前记录数: {count_before}")
    except Exception as e:
        print(f"\n⚠️  无法查询记录数: {e}")
        count_before = "未知"

    # 确认删除
    print(f"\n⚠️  警告：即将删除 design_candidates 表中的所有记录！")
    print(f"   这个操作不可逆，请确认。")

    confirm = input("\n是否继续? (输入 'yes' 确认): ")

    if confirm.lower() != 'yes':
        print("\n❌ 操作已取消")
        return

    # 执行删除
    print("\n🗑️  正在删除（这可能需要几分钟，取决于数据量）...")

    try:
        deleted_total = manager.truncate_design_candidates()

        print(f"\n✅ 删除成功！")
        print(f"   删除前: {count_before} 条记录")
        print(f"   删除后: 0 条记录")
        print(f"   总共删除: {deleted_total} 条")

    except Exception as e:
        print(f"\n❌ 删除失败: {e}")
        import traceback
        traceback.print_exc()
        return

    # 验证
    try:
        response = manager.client.table('design_candidates').select('id', count='exact').execute()
        count_after = response.count if hasattr(response, 'count') else len(response.data)
        print(f"\n✅ 验证: 当前记录数 = {count_after}")
    except Exception as e:
        print(f"\n⚠️  无法验证: {e}")

    print("\n" + "=" * 80)
    print("🎉 清空完成！")
    print("=" * 80)
    print("\n以后运行优化时，只会存储 Pareto 最优点到这个表。")


if __name__ == '__main__':
    clear_design_candidates()
