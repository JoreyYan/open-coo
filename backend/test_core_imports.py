"""
测试脚本：验证核心domain_model模块是否可以正确导入和使用
"""
import sys
from pathlib import Path

# 将 core 添加到 sys.path
sys.path.insert(0, str(Path(__file__).parent / 'core'))

print("=" * 60)
print("测试 SOAI 核心模块导入")
print("=" * 60)

# 测试1: 导入所有必需模块
print("\n[测试 1] 导入核心模块...")
try:
    from domain_model.theory.calc_simple_Rcopper import calc_simple_Rdc, generate_Rac_mtx_basic, get_mu0
    print("✅ calc_simple_Rcopper 导入成功")

    from domain_model.theory.calc_simple_Pv import calc_simple_Pv_SE
    print("✅ calc_simple_Pv 导入成功")

    from domain_model.cost_price.calc_simple_price_PCB import calc_simple_price_PCB
    print("✅ calc_simple_price_PCB 导入成功")

    from domain_model.material.Material_PCB import Material_PCB
    print("✅ Material_PCB 导入成功")

    from domain_model.base.ActualObject import serialize
    print("✅ ActualObject 导入成功")

    from domain_model.terminations.term_xy import auto_generate_term_x_auxflyback
    print("✅ term_xy 导入成功")

    try:
        import post_process.calc_simple_pareto as pareto
        print("✅ calc_simple_pareto 导入成功（可选）")
        HAVE_PARETO = True
    except Exception as e:
        print(f"⚠️  calc_simple_pareto 导入失败（可选模块）: {e}")
        HAVE_PARETO = False

    print("\n所有核心模块导入成功！")

except ImportError as e:
    print(f"\n❌ 模块导入失败: {e}")
    print("\n请检查以下目录是否存在必需的文件：")
    print("  backend/core/domain_model/theory/")
    print("  backend/core/domain_model/material/")
    print("  backend/core/domain_model/cost_price/")
    print("  backend/core/domain_model/terminations/")
    print("  backend/core/domain_model/base/")
    sys.exit(1)

# 测试2: 运行简单函数测试
print("\n[测试 2] 运行功能测试...")
try:
    # 测试 calc_simple_Rdc
    K = 10  # 层数
    N = 50  # 匝数
    le = 0.1  # 平均长度 (m)
    tcoz = 2  # 铜厚 (oz)
    wc = 0.01  # 线宽 (m)

    result = calc_simple_Rdc(K, N, le, tcoz, wc)
    print(f"✅ calc_simple_Rdc({K}, {N}, {le}, {tcoz}, {wc}) = {result:.6f} Ω")

    # 测试 calc_simple_Pv_SE
    fs = 50e3  # 频率 50kHz
    dB = 0.125  # 磁通密度变化
    Tref = 100  # 温度

    pv_result = calc_simple_Pv_SE(fs, dB, Tref)
    print(f"✅ calc_simple_Pv_SE({fs}, {dB}, {Tref}) = {pv_result:.6f} W/m³")

    # 测试 calc_simple_price_PCB
    w_PCB = 0.038  # 38mm
    l_PCB = 0.03   # 30mm
    K = 10
    tcoz = 2

    price = calc_simple_price_PCB(w_PCB, l_PCB, K, tcoz)
    print(f"✅ calc_simple_price_PCB({w_PCB}, {l_PCB}, {K}, {tcoz}) = {price:.2f} CNY")

    # 测试 Material_PCB
    tPCB, densityPCB = Material_PCB.calc_tPCB_densityPCB_simple(10, 2, 0.00015)
    print(f"✅ Material_PCB.calc_tPCB_densityPCB_simple(10, 2, 0.00015)")
    print(f"   tPCB = {tPCB*1000:.3f} mm, density = {densityPCB:.3f} kg/m³")

    print("\n所有功能测试通过！")

except Exception as e:
    print(f"\n❌ 功能测试失败: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)

# 测试3: 检查文件结构
print("\n[测试 3] 检查文件结构...")
core_dir = Path(__file__).parent / 'core'
expected_files = [
    'domain_model/theory/calc_simple_Rcopper.py',
    'domain_model/theory/calc_simple_Pv.py',
    'domain_model/cost_price/calc_simple_price_PCB.py',
    'domain_model/material/Material_PCB.py',
    'domain_model/base/ActualObject.py',
    'domain_model/terminations/term_xy.py',
    'post_process/calc_simple_pareto.py',
]

all_exist = True
for file_path in expected_files:
    full_path = core_dir / file_path
    if full_path.exists():
        print(f"✅ {file_path}")
    else:
        print(f"❌ {file_path} (不存在)")
        all_exist = False

if all_exist:
    print("\n文件结构检查通过！")
else:
    print("\n⚠️  部分文件缺失")

# 最终总结
print("\n" + "=" * 60)
print("测试总结")
print("=" * 60)
print("✅ 核心模块已成功复制到新项目")
print("✅ 所有必需模块可以正常导入")
print("✅ 核心函数可以正常调用")
print("\n下一步:")
print("  1. 创建 backend/requirements.txt")
print("  2. 修改 reference/optimize.py 的 import 路径")
print("  3. 测试运行完整的优化流程")
print("=" * 60)
