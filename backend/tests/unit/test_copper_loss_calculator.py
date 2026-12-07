"""铜损计算器单元测试

验证 CopperLossCalculator 的各个功能是否正确。
"""
import pytest
import sys
from pathlib import Path

# 添加 backend 到路径
backend_path = Path(__file__).parent.parent.parent
sys.path.insert(0, str(backend_path))

from domain.calculators.copper_loss import CopperLossCalculator


class TestCopperLossCalculator:
    """CopperLossCalculator 测试套件"""

    def setup_method(self):
        """每个测试前创建计算器实例"""
        self.calc = CopperLossCalculator()

    def test_primary_loss_basic(self):
        """测试原边铜损基本计算"""
        Pcu_p = self.calc.calculate_primary_loss(
            Kp=4,           # 4层
            Np=20,          # 20匝
            le_wdg_w=0.15,  # 宽方向平均长度 150mm
            le_wdg_l=0.20,  # 长方向平均长度 200mm
            tcoz=2,         # 2oz 铜厚
            wc_w=0.005,     # 宽方向铜宽 5mm
            wc_l=0.006,     # 长方向铜宽 6mm
            Ip_rms=3.5      # 3.5A RMS
        )

        assert Pcu_p > 0, "原边铜损应大于 0"
        assert Pcu_p < 50, "原边铜损应在合理范围内（< 50W）"
        print(f"原边铜损: Pcu_p = {Pcu_p:.3f} W")

    def test_secondary_loss_basic(self):
        """测试副边铜损基本计算"""
        Pcu_s = self.calc.calculate_secondary_loss(
            Ks=4,           # 4层
            Ns_tot=4,       # 4匝（副边匝数少）
            le_wdg_w=0.15,
            le_wdg_l=0.20,
            tcoz=2,
            wc_w=0.008,     # 副边铜宽更大（电流大）
            wc_l=0.010,
            Is_rms=15.0     # 15A RMS（副边电流大）
        )

        assert Pcu_s > 0, "副边铜损应大于 0"
        assert Pcu_s < 10, "副边铜损应在合理范围内（< 10W）"
        print(f"副边铜损: Pcu_s = {Pcu_s:.3f} W")

    def test_total_loss_calculation(self):
        """测试总铜损计算"""
        result = self.calc.calculate_total_loss(
            Kp=4, Np=20, Ip_rms=3.5,
            Ks=4, Ns_tot=4, Is_rms=15.0,
            le_wdg_w=0.15, le_wdg_l=0.20,
            tcoz=2, wc_w=0.005, wc_l=0.006
        )

        assert 'Pcu_p' in result, "应返回原边铜损"
        assert 'Pcu_s' in result, "应返回副边铜损"
        assert 'Pcu_total' in result, "应返回总铜损"

        # 验证总和关系
        assert abs(result['Pcu_total'] - (result['Pcu_p'] + result['Pcu_s'])) < 1e-6, \
            "总铜损应等于原边 + 副边"

        print(f"原边铜损: {result['Pcu_p']:.3f} W")
        print(f"副边铜损: {result['Pcu_s']:.3f} W")
        print(f"总铜损:   {result['Pcu_total']:.3f} W")

    def test_current_scaling(self):
        """测试电流缩放特性（P ∝ I²）"""
        # 基准电流
        Pcu_p_1A = self.calc.calculate_primary_loss(
            Kp=4, Np=20,
            le_wdg_w=0.15, le_wdg_l=0.20,
            tcoz=2, wc_w=0.005, wc_l=0.006,
            Ip_rms=1.0
        )

        # 2倍电流
        Pcu_p_2A = self.calc.calculate_primary_loss(
            Kp=4, Np=20,
            le_wdg_w=0.15, le_wdg_l=0.20,
            tcoz=2, wc_w=0.005, wc_l=0.006,
            Ip_rms=2.0
        )

        # 电流翻倍，功率应增加4倍
        ratio = Pcu_p_2A / Pcu_p_1A
        assert abs(ratio - 4.0) < 0.01, f"电流翻倍，功率应增加4倍，实际: {ratio:.3f}"
        print(f"电流缩放验证: Pcu(2A) / Pcu(1A) = {ratio:.3f} (理论值 = 4.0)")

    def test_copper_thickness_effect(self):
        """测试铜厚影响（铜厚增加，电阻减小，损耗减小）"""
        # 1oz 铜厚
        Pcu_1oz = self.calc.calculate_primary_loss(
            Kp=4, Np=20,
            le_wdg_w=0.15, le_wdg_l=0.20,
            tcoz=1,         # 1oz
            wc_w=0.005, wc_l=0.006,
            Ip_rms=3.5
        )

        # 2oz 铜厚（电阻应约为一半，损耗应约为一半）
        Pcu_2oz = self.calc.calculate_primary_loss(
            Kp=4, Np=20,
            le_wdg_w=0.15, le_wdg_l=0.20,
            tcoz=2,         # 2oz
            wc_w=0.005, wc_l=0.006,
            Ip_rms=3.5
        )

        # 铜厚翻倍，电阻约减半，损耗约减半
        assert Pcu_2oz < Pcu_1oz, "铜厚增加，损耗应减小"
        ratio = Pcu_1oz / Pcu_2oz
        assert 1.8 < ratio < 2.2, f"铜厚翻倍，损耗应约减半，实际: {ratio:.3f}"
        print(f"铜厚效应验证: Pcu(1oz) / Pcu(2oz) = {ratio:.3f} (理论值 ≈ 2.0)")

    def test_turn_number_effect(self):
        """测试匝数影响（匝数增加，电阻增加，损耗增加）"""
        # 8匝（与层数相同，每层2匝）
        Pcu_8T = self.calc.calculate_primary_loss(
            Kp=4, Np=8,
            le_wdg_w=0.15, le_wdg_l=0.20,
            tcoz=2, wc_w=0.005, wc_l=0.006,
            Ip_rms=3.5
        )

        # 16匝（匝数翻倍，每层4匝）
        Pcu_16T = self.calc.calculate_primary_loss(
            Kp=4, Np=16,
            le_wdg_w=0.15, le_wdg_l=0.20,
            tcoz=2, wc_w=0.005, wc_l=0.006,
            Ip_rms=3.5
        )

        # 匝数翻倍，损耗应增加（但不一定是简单的2倍关系，取决于层数分配）
        assert Pcu_16T > Pcu_8T, "匝数增加，损耗应增加"
        ratio = Pcu_16T / Pcu_8T
        assert 1.5 < ratio < 5.0, f"匝数翻倍，损耗应显著增加，实际: {ratio:.3f}"
        print(f"匝数效应验证: Pcu(16T) / Pcu(8T) = {ratio:.3f}")

    def test_realistic_flyback_design(self):
        """测试真实的 Flyback 设计参数"""
        # 模拟一个 100W Flyback 设计
        result = self.calc.calculate_total_loss(
            Kp=8,           # 原边 8 层
            Np=24,          # 原边 24 匝
            Ip_rms=2.5,     # 原边 RMS 电流 2.5A
            Ks=8,           # 副边 8 层
            Ns_tot=8,       # 副边 8 匝
            Is_rms=10.0,    # 副边 RMS 电流 10A
            le_wdg_w=0.12,  # 宽方向 120mm
            le_wdg_l=0.18,  # 长方向 180mm
            tcoz=2,         # 2oz 铜厚
            wc_w=0.008,     # 宽方向铜宽 8mm
            wc_l=0.010      # 长方向铜宽 10mm
        )

        # 验证铜损在合理范围内（100W 设计，铜损应 < 20W）
        assert result['Pcu_total'] < 20.0, f"100W 设计铜损应 < 20W，实际: {result['Pcu_total']:.3f} W"
        assert result['Pcu_total'] > 0.1, "铜损应在合理范围内"

        print(f"真实设计验证 (100W Flyback):")
        print(f"  原边铜损: {result['Pcu_p']:.3f} W")
        print(f"  副边铜损: {result['Pcu_s']:.3f} W")
        print(f"  总铜损:   {result['Pcu_total']:.3f} W")
        print(f"  效率损失: {result['Pcu_total'] / 100 * 100:.2f}%")


if __name__ == '__main__':
    # 运行测试
    pytest.main([__file__, '-v', '-s'])
