"""铁损计算器单元测试

验证 CoreLossCalculator 的各个功能是否正确。
"""
import pytest
import sys
from pathlib import Path

# 添加 backend 到路径
backend_path = Path(__file__).parent.parent.parent
sys.path.insert(0, str(backend_path))

from domain.calculators.core_loss import CoreLossCalculator


class TestCoreLossCalculator:
    """CoreLossCalculator 测试套件"""

    def setup_method(self):
        """每个测试前创建计算器实例"""
        self.calc = CoreLossCalculator()

    def test_core_volume_calculation(self):
        """测试磁芯体积计算"""
        Ve = self.calc.calculate_core_volume(
            Ae=150e-6,  # 150 mm²
            le=0.12     # 120 mm
        )

        expected_Ve = 150e-6 * 0.12
        assert abs(Ve - expected_Ve) < 1e-12, f"磁芯体积计算错误: {Ve} vs {expected_Ve}"
        print(f"磁芯体积: Ve = {Ve * 1e9:.3f} mm³")

    def test_magnetic_flux_density_calculation(self):
        """测试磁感应强度计算"""
        result = self.calc.calculate_magnetic_flux_density(
            Lm=1000e-6,     # 1 mH
            Im_max=5.0,     # 5 A
            Np=20,          # 20 匝
            Ae=150e-6       # 150 mm²
        )

        # B = Lm * Im / (Np * Ae)
        expected_Bmax = 1000e-6 * 5.0 / (20 * 150e-6)
        assert abs(result['Bmax'] - expected_Bmax) < 1e-6, \
            f"Bmax 计算错误: {result['Bmax']} vs {expected_Bmax}"

        # Bm = Bmax / 2 (假设 DCM)
        assert abs(result['Bm'] - expected_Bmax / 2) < 1e-6, \
            f"Bm 计算错误: {result['Bm']} vs {expected_Bmax / 2}"

        print(f"磁感应强度: Bmax = {result['Bmax']:.3f} T, Bm = {result['Bm']:.3f} T")

    def test_core_loss_basic(self):
        """测试基本铁损计算"""
        Pfe = self.calc.calculate_core_loss(
            Ve=18e-9,           # 18000 mm³
            fs=100e3,           # 100 kHz
            Bm=0.15,            # 0.15 T
            Tref=100,           # 100℃
            Ffe=1.0,            # 无修正
            core_material='DMR95'
        )

        assert Pfe > 0, "铁损应大于 0"
        assert Pfe < 10, "铁损应在合理范围内（< 10W）"
        print(f"铁损: Pfe = {Pfe:.3f} W")

    def test_frequency_scaling(self):
        """测试频率缩放特性（Pv ∝ f^α，α ≈ 1.6）"""
        # 50 kHz
        Pfe_50kHz = self.calc.calculate_core_loss(
            Ve=18e-9, fs=50e3, Bm=0.15,
            Tref=100, Ffe=1.0, core_material='DMR95'
        )

        # 100 kHz（频率翻倍）
        Pfe_100kHz = self.calc.calculate_core_loss(
            Ve=18e-9, fs=100e3, Bm=0.15,
            Tref=100, Ffe=1.0, core_material='DMR95'
        )

        # 频率翻倍，损耗应增加约 2^α 倍（α ≈ 1.6，所以约 3 倍）
        ratio = Pfe_100kHz / Pfe_50kHz
        assert 2.5 < ratio < 3.5, f"频率翻倍，损耗应增加约 3 倍，实际: {ratio:.3f}"
        print(f"频率缩放验证: Pfe(100kHz) / Pfe(50kHz) = {ratio:.3f} (理论值 ≈ 3.0)")

    def test_flux_density_scaling(self):
        """测试磁感应强度缩放特性（Pv ∝ B^β，β ≈ 2.6）"""
        # 0.1 T
        Pfe_01T = self.calc.calculate_core_loss(
            Ve=18e-9, fs=100e3, Bm=0.1,
            Tref=100, Ffe=1.0, core_material='DMR95'
        )

        # 0.2 T（磁感翻倍）
        Pfe_02T = self.calc.calculate_core_loss(
            Ve=18e-9, fs=100e3, Bm=0.2,
            Tref=100, Ffe=1.0, core_material='DMR95'
        )

        # 磁感翻倍，损耗应增加约 2^β 倍（β ≈ 2.6，所以约 6 倍）
        ratio = Pfe_02T / Pfe_01T
        assert 5.0 < ratio < 7.0, f"磁感翻倍，损耗应增加约 6 倍，实际: {ratio:.3f}"
        print(f"磁感缩放验证: Pfe(0.2T) / Pfe(0.1T) = {ratio:.3f} (理论值 ≈ 6.0)")

    def test_correction_factor(self):
        """测试修正系数功能"""
        # 无修正
        Pfe_no_correction = self.calc.calculate_core_loss(
            Ve=18e-9, fs=100e3, Bm=0.15,
            Tref=100, Ffe=1.0, core_material='DMR95'
        )

        # 1.2 倍修正
        Pfe_corrected = self.calc.calculate_core_loss(
            Ve=18e-9, fs=100e3, Bm=0.15,
            Tref=100, Ffe=1.2, core_material='DMR95'
        )

        # 修正系数应线性影响铁损
        ratio = Pfe_corrected / Pfe_no_correction
        assert abs(ratio - 1.2) < 0.01, f"修正系数应线性影响，实际: {ratio:.3f}"
        print(f"修正系数验证: Pfe(Ffe=1.2) / Pfe(Ffe=1.0) = {ratio:.3f} (理论值 = 1.2)")

    def test_temperature_effect(self):
        """测试温度影响"""
        # 25℃
        Pfe_25C = self.calc.calculate_core_loss(
            Ve=18e-9, fs=100e3, Bm=0.15,
            Tref=25, Ffe=1.0, core_material='DMR95'
        )

        # 100℃
        Pfe_100C = self.calc.calculate_core_loss(
            Ve=18e-9, fs=100e3, Bm=0.15,
            Tref=100, Ffe=1.0, core_material='DMR95'
        )

        # 温度升高，铁损应变化（具体趋势取决于材料）
        assert Pfe_25C != Pfe_100C, "温度应影响铁损"
        print(f"温度影响: Pfe(25℃) = {Pfe_25C:.3f} W, Pfe(100℃) = {Pfe_100C:.3f} W")

    def test_complete_calculation_flow(self):
        """测试完整计算流程"""
        result = self.calc.calculate_from_waveform(
            Lm=1000e-6,     # 1 mH
            Im_max=2.0,     # 2 A（降低电流以减小磁感）
            Np=40,          # 40 匝（增加匝数以减小磁感）
            Ae=150e-6,      # 150 mm²
            le=0.12,        # 120 mm
            fs=100e3,       # 100 kHz
            Tref=100,       # 100℃
            Ffe=1.0,        # 无修正
            core_material='DMR95'
        )

        assert 'Ve' in result, "应返回磁芯体积"
        assert 'Bmax' in result, "应返回最大磁感应强度"
        assert 'Bm' in result, "应返回磁感应强度幅值"
        assert 'Pfe' in result, "应返回铁损"

        assert result['Pfe'] > 0, "铁损应大于 0"
        assert result['Bmax'] < 0.5, "磁感应强度应在合理范围内（< 0.5T）"

        print(f"完整流程验证:")
        print(f"  磁芯体积: Ve = {result['Ve'] * 1e9:.3f} mm³")
        print(f"  最大磁感: Bmax = {result['Bmax']:.3f} T")
        print(f"  磁感幅值: Bm = {result['Bm']:.3f} T")
        print(f"  铁损:     Pfe = {result['Pfe']:.3f} W")

    def test_realistic_flyback_design(self):
        """测试真实的 Flyback 设计参数"""
        result = self.calc.calculate_from_waveform(
            Lm=1200e-6,     # 1.2 mH
            Im_max=2.0,     # 2.0 A（降低峰值电流）
            Np=30,          # 30 匝（增加匝数）
            Ae=180e-6,      # 180 mm²
            le=0.15,        # 150 mm
            fs=100e3,       # 100 kHz
            Tref=100,       # 100℃
            Ffe=1.0,
            core_material='DMR95'
        )

        # 验证铁损在合理范围内（100W 设计，铁损应 < 15W）
        assert result['Pfe'] < 15.0, f"100W 设计铁损应 < 15W，实际: {result['Pfe']:.3f} W"
        assert result['Pfe'] > 0.001, "铁损应在合理范围内"

        # 验证磁感应强度不饱和（< 0.5T）
        assert result['Bmax'] < 0.5, f"磁感应强度应不饱和，实际: {result['Bmax']:.3f} T"

        print(f"真实设计验证 (100W Flyback):")
        print(f"  磁芯体积: {result['Ve'] * 1e9:.1f} mm³")
        print(f"  最大磁感: {result['Bmax']:.3f} T")
        print(f"  铁损:     {result['Pfe']:.3f} W")
        print(f"  效率损失: {result['Pfe'] / 100 * 100:.2f}%")


if __name__ == '__main__':
    # 运行测试
    pytest.main([__file__, '-v', '-s'])
