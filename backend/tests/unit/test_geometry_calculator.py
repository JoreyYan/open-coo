"""几何计算器单元测试

验证 GeometryCalculator 的各个功能是否正确。
"""
import pytest
import sys
from pathlib import Path

# 添加 backend 到路径
backend_path = Path(__file__).parent.parent.parent
sys.path.insert(0, str(backend_path))

from domain.calculators.geometry import GeometryCalculator


class TestGeometryCalculator:
    """GeometryCalculator 测试套件"""

    def setup_method(self):
        """每个测试前创建计算器实例"""
        self.calc = GeometryCalculator()

    def test_unit_function_round(self):
        """测试 unit 函数（round 模式）"""
        # 3.7 按 0.5 单位 round: 3.7/0.5=7.4 → round(7.4)=7 → 7*0.5=3.5
        result = self.calc.unit(3.7, 0.5, 'round')
        assert abs(result - 3.5) < 1e-9, f"Expected 3.5, got {result}"

        # 3.75 按 0.5 单位 round: 3.75/0.5=7.5 → round(7.5)=8 → 8*0.5=4.0
        result = self.calc.unit(3.75, 0.5, 'round')
        assert abs(result - 4.0) < 1e-9, f"Expected 4.0, got {result}"

        # 3.2 按 0.5 单位 round: 3.2/0.5=6.4 → round(6.4)=6 → 6*0.5=3.0
        result = self.calc.unit(3.2, 0.5, 'round')
        assert abs(result - 3.0) < 1e-9, f"Expected 3.0, got {result}"

        print("✅ unit(round) 测试通过")

    def test_unit_function_ceil(self):
        """测试 unit 函数（ceil 模式）"""
        # 3.1 按 0.5 单位 ceil → 3.5
        result = self.calc.unit(3.1, 0.5, 'ceil')
        assert abs(result - 3.5) < 1e-9, f"Expected 3.5, got {result}"

        # 3.0 按 0.5 单位 ceil → 3.0
        result = self.calc.unit(3.0, 0.5, 'ceil')
        assert abs(result - 3.0) < 1e-9, f"Expected 3.0, got {result}"

        print("✅ unit(ceil) 测试通过")

    def test_unit_function_floor(self):
        """测试 unit 函数（floor 模式）"""
        # 3.9 按 0.5 单位 floor → 3.5
        result = self.calc.unit(3.9, 0.5, 'floor')
        assert abs(result - 3.5) < 1e-9, f"Expected 3.5, got {result}"

        # 3.0 按 0.5 单位 floor → 3.0
        result = self.calc.unit(3.0, 0.5, 'floor')
        assert abs(result - 3.0) < 1e-9, f"Expected 3.0, got {result}"

        print("✅ unit(floor) 测试通过")

    def test_core_dimensions_calculation(self):
        """测试磁芯尺寸计算"""
        result = self.calc.calculate_core_dimensions(
            w0=38e-3,       # 38 mm
            w2=14e-3,       # 14 mm
            Ae=180e-6,      # 180 mm²
            un=0.5e-3,      # 0.5 mm 单位
            err=0.03        # 3% 公差
        )

        # 验证返回的字段
        assert 'w0' in result
        assert 'w1' in result
        assert 'w2' in result
        assert 'l0' in result
        assert 'ww_temp' in result
        assert 'dw' in result
        assert 'errors_wl' in result

        # 验证 l0 = Ae / w2（离散化后）
        expected_l0 = 180e-6 / 14e-3  # ≈ 12.86 mm
        # 离散化到 0.5mm → 13.0 mm 或 12.5 mm
        assert abs(result['l0'] * 1e3 - 13.0) < 0.6, f"l0 = {result['l0'] * 1e3} mm"

        # 验证 w1 = w2 + 2 * ww_temp
        ww_temp = (38e-3 - 2 * 14e-3) / 2
        expected_w1 = 14e-3 + 2 * ww_temp
        assert abs(result['w1'] - expected_w1) < 1e-6, f"w1 计算错误"

        # 验证 dw = w2 / 2
        assert abs(result['dw'] - 14e-3 / 2) < 1e-9, f"dw 计算错误"

        # 验证公差数组长度
        assert len(result['errors_wl']) == 4, "公差数组应有 4 个元素"

        print(f"✅ 磁芯尺寸: l0={result['l0']*1e3:.1f}mm, w1={result['w1']*1e3:.1f}mm")

    def test_winding_dimensions_calculation(self):
        """测试绕组尺寸计算"""
        # 先计算磁芯尺寸
        core_dims = self.calc.calculate_core_dimensions(
            w0=38e-3, w2=14e-3, Ae=180e-6, un=0.5e-3, err=0.03
        )

        # 计算绕组尺寸
        result = self.calc.calculate_winding_dimensions(
            w1=core_dims['w1'],
            w2=core_dims['w2'],
            l0=core_dims['l0'],
            errors_wl=core_dims['errors_wl'],
            ltot_max=60e-3,         # 60 mm
            sEdge=0.3e-3,           # 0.3 mm
            dl_term=1.5e-3,         # 1.5 mm
            dl_vias=0.5e-3,         # 0.5 mm
            dl_creepage=6.0e-3,     # 6 mm
            sCore=0.2e-3            # 0.2 mm
        )

        # 验证返回的字段
        assert 'ww_w' in result
        assert 'wc_w' in result
        assert 'wc_l' in result
        assert 'ww_l' in result
        assert 'le_wdg_w' in result
        assert 'le_wdg_l' in result

        # 验证宽方向铜宽 = 窗口 - 2 * 边缘间隙
        assert abs(result['wc_w'] - (result['ww_w'] - 2 * 0.3e-3)) < 1e-9

        # 验证绕组平均长度 > 0
        assert result['le_wdg_w'] > 0
        assert result['le_wdg_l'] > 0

        print(f"✅ 绕组尺寸: wc_w={result['wc_w']*1e3:.2f}mm, wc_l={result['wc_l']*1e3:.2f}mm")

    def test_height_dimensions_calculation(self):
        """测试高度尺寸计算"""
        result = self.calc.calculate_height_dimensions(
            tPCB=1.6e-3,        # 1.6 mm PCB
            lam=0.15,           # 15% 绝缘厚度
            ww_w=5e-3,          # 5 mm 窗口
            dw=7e-3,            # 7 mm 磁芯半高
            un=0.5e-3,          # 0.5 mm 单位
            err=0.03
        )

        # 验证返回的字段
        assert 'hw' in result
        assert 'h0' in result
        assert 'hE' in result
        assert 'hI' in result
        assert 'errors_h' in result

        # 验证 hw = tPCB + lam * ww_w（离散化）
        expected_hw = 1.6e-3 + 0.15 * 5e-3  # = 2.35 mm
        # 离散化到 0.5mm → 2.5 mm
        assert abs(result['hw'] * 1e3 - 2.5) < 0.6, f"hw = {result['hw'] * 1e3} mm"

        # 验证 h0 = hw + 2 * dw
        expected_h0 = result['hw'] + 2 * 7e-3
        assert abs(result['h0'] - expected_h0) < 1e-9

        # 验证 hE = h0 - dw
        assert abs(result['hE'] - (result['h0'] - 7e-3)) < 1e-9

        # 验证 hI = dw
        assert abs(result['hI'] - 7e-3) < 1e-9

        # 验证公差数组长度
        assert len(result['errors_h']) == 3

        print(f"✅ 高度尺寸: h0={result['h0']*1e3:.1f}mm, hw={result['hw']*1e3:.1f}mm")

    def test_pcb_dimensions_calculation(self):
        """测试 PCB 尺寸计算"""
        result = self.calc.calculate_pcb_dimensions(
            w0=38e-3,
            l0=13e-3,
            ww_l=10e-3,
            tPCB=1.6e-3
        )

        # 验证返回的字段
        assert 'w_PCB' in result
        assert 'l_PCB' in result
        assert 'tPCB' in result

        # 验证 w_PCB = w0
        assert abs(result['w_PCB'] - 38e-3) < 1e-9

        # 验证 l_PCB = l0 + 2 * ww_l
        expected_l_PCB = 13e-3 + 2 * 10e-3
        assert abs(result['l_PCB'] - expected_l_PCB) < 1e-9

        # 验证 tPCB
        assert abs(result['tPCB'] - 1.6e-3) < 1e-9

        print(f"✅ PCB 尺寸: {result['w_PCB']*1e3:.1f}mm × {result['l_PCB']*1e3:.1f}mm")

    def test_complete_geometry_calculation(self):
        """测试完整几何计算流程"""
        result = self.calc.calculate_complete_geometry(
            # 基本输入
            w0=38e-3,
            w2=14e-3,
            Ae=180e-6,
            # PCB 参数
            tPCB=1.6e-3,
            ltot_max=60e-3,
            # 间隙参数
            sEdge=0.3e-3,
            dl_term=1.5e-3,
            dl_vias=0.5e-3,
            dl_creepage=6.0e-3,
            sCore=0.2e-3,
            # 其他参数
            lam=0.15,
            un=0.5e-3,
            err=0.03
        )

        # 验证返回类型
        from domain.models.results import GeometryResult
        assert isinstance(result, GeometryResult)

        # 验证关键字段存在且合理
        assert result.w0 > 0
        assert result.w1 > 0
        assert result.w2 > 0
        assert result.l0 > 0
        assert result.h0 > 0
        assert result.Ae > 0
        assert result.wc_w > 0
        assert result.wc_l > 0

        # 验证公差列表
        assert len(result.errors) == 7  # 4 (wl) + 3 (h)

        print(f"✅ 完整几何计算:")
        print(f"   磁芯: {result.w0*1e3:.1f} × {result.l0*1e3:.1f} × {result.h0*1e3:.1f} mm")
        print(f"   铜宽: wc_w={result.wc_w*1e3:.2f}mm, wc_l={result.wc_l*1e3:.2f}mm")
        print(f"   PCB:  {result.w_PCB*1e3:.1f} × {result.l_PCB*1e3:.1f} mm")

    def test_realistic_flyback_geometry(self):
        """测试真实 Flyback 设计的几何参数"""
        result = self.calc.calculate_complete_geometry(
            # 100W Flyback 典型尺寸
            w0=40e-3,           # 40 mm 外宽
            w2=15e-3,           # 15 mm 磁芯宽
            Ae=200e-6,          # 200 mm² 截面积
            tPCB=1.6e-3,        # 标准 1.6mm PCB
            ltot_max=70e-3,     # 70 mm 最大长度
            sEdge=0.3e-3,
            dl_term=2.0e-3,
            dl_vias=0.6e-3,
            dl_creepage=6.5e-3,
            sCore=0.3e-3,
            lam=0.2,
            un=0.5e-3,
            err=0.03
        )

        # 验证尺寸在合理范围内
        assert 30e-3 < result.w0 < 50e-3, f"外宽应在 30-50mm，实际: {result.w0*1e3}mm"
        assert 10e-3 < result.l0 < 20e-3, f"磁芯长应在 10-20mm，实际: {result.l0*1e3}mm"
        assert 10e-3 < result.h0 < 30e-3, f"总高应在 10-30mm，实际: {result.h0*1e3}mm"

        # 验证铜宽足够大（能够通过电流）
        assert result.wc_w > 2e-3, f"宽方向铜宽应 > 2mm，实际: {result.wc_w*1e3}mm"
        assert result.wc_l > 2e-3, f"长方向铜宽应 > 2mm，实际: {result.wc_l*1e3}mm"

        # 验证 PCB 尺寸合理
        assert result.l_PCB < 100e-3, f"PCB 长度应 < 100mm，实际: {result.l_PCB*1e3}mm"

        print(f"✅ 真实设计验证 (100W Flyback):")
        print(f"   磁芯尺寸: {result.w0*1e3:.1f} × {result.l0*1e3:.1f} × {result.h0*1e3:.1f} mm")
        print(f"   绕组铜宽: wc_w={result.wc_w*1e3:.2f}mm, wc_l={result.wc_l*1e3:.2f}mm")
        print(f"   PCB 尺寸: {result.w_PCB*1e3:.1f} × {result.l_PCB*1e3:.1f} × {result.tPCB*1e3:.1f} mm")


if __name__ == '__main__':
    # 运行测试
    pytest.main([__file__, '-v', '-s'])
