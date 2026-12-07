"""成本评估器单元测试

验证 CostEvaluator 的各个功能是否正确。
"""
import pytest
import sys
from pathlib import Path

# 添加 backend 到路径
backend_path = Path(__file__).parent.parent.parent
sys.path.insert(0, str(backend_path))

from domain.calculators.cost import CostEvaluator


class TestCostEvaluator:
    """CostEvaluator 测试套件"""

    def setup_method(self):
        """每个测试前创建评估器实例"""
        self.evaluator = CostEvaluator()

    def test_pcb_price_calculation(self):
        """测试 PCB 价格计算"""
        price = self.evaluator.calculate_pcb_price(
            w_PCB=40e-3,    # 40 mm
            l_PCB=50e-3,    # 50 mm
            K=8,            # 8 层板
            tcoz=2          # 2oz 铜厚
        )

        assert price > 0, "PCB 价格应大于 0"
        assert price < 50, "PCB 价格应在合理范围内（< 50 元）"

        print(f"PCB 价格: {price:.2f} 元")

    def test_pcb_price_layer_scaling(self):
        """测试 PCB 层数对价格的影响"""
        # 4 层板
        price_4layer = self.evaluator.calculate_pcb_price(
            w_PCB=40e-3, l_PCB=50e-3, K=4, tcoz=2
        )

        # 8 层板（层数翻倍）
        price_8layer = self.evaluator.calculate_pcb_price(
            w_PCB=40e-3, l_PCB=50e-3, K=8, tcoz=2
        )

        # 层数越多，价格越高
        assert price_8layer > price_4layer, "8 层板应比 4 层板贵"

        ratio = price_8layer / price_4layer
        print(f"层数效应: 8层/4层 = {ratio:.2f}")

    def test_pcb_price_copper_thickness_scaling(self):
        """测试铜厚对价格的影响"""
        # 1oz 铜厚
        price_1oz = self.evaluator.calculate_pcb_price(
            w_PCB=40e-3, l_PCB=50e-3, K=8, tcoz=1
        )

        # 2oz 铜厚
        price_2oz = self.evaluator.calculate_pcb_price(
            w_PCB=40e-3, l_PCB=50e-3, K=8, tcoz=2
        )

        # 铜厚越大，价格越高
        assert price_2oz > price_1oz, "2oz 应比 1oz 贵"

        ratio = price_2oz / price_1oz
        print(f"铜厚效应: 2oz/1oz = {ratio:.2f}")

    def test_core_price_calculation(self):
        """测试磁芯价格计算"""
        price = self.evaluator.calculate_core_price(
            Ve=18e-9,           # 18000 mm³
            unit_price=4.8e3,   # 4800 元/m³
            quantity_factor=20  # 批量 20
        )

        assert price > 0, "磁芯价格应大于 0"
        assert price < 10, "磁芯价格应在合理范围内（< 10 元）"

        print(f"磁芯价格: {price:.2f} 元")

    def test_core_price_volume_scaling(self):
        """测试磁芯体积对价格的影响（线性关系）"""
        # 10000 mm³
        price_10mm3 = self.evaluator.calculate_core_price(
            Ve=10e-9, unit_price=4.8e3, quantity_factor=20
        )

        # 20000 mm³（体积翻倍）
        price_20mm3 = self.evaluator.calculate_core_price(
            Ve=20e-9, unit_price=4.8e3, quantity_factor=20
        )

        # 体积翻倍，价格应翻倍（线性关系）
        ratio = price_20mm3 / price_10mm3
        assert abs(ratio - 2.0) < 0.01, f"体积翻倍，价格应翻倍，实际: {ratio:.2f}"

        print(f"体积效应: 20mm³/10mm³ = {ratio:.2f}")

    def test_total_cost_calculation(self):
        """测试总成本计算"""
        result = self.evaluator.calculate_total_cost(
            w_PCB=40e-3,
            l_PCB=50e-3,
            K=8,
            tcoz=2,
            Ve=18e-9,
            core_unit_price=4.8e3,
            core_quantity_factor=20.0
        )

        # 验证返回类型
        from domain.models.results import PriceResult
        assert isinstance(result, PriceResult)

        # 验证字段
        assert result.price_PCB > 0
        assert result.price_core > 0
        assert result.price_total > 0

        # 验证总和关系
        assert abs(result.price_total - (result.price_PCB + result.price_core)) < 1e-6

        print(f"总成本: PCB={result.price_PCB:.2f}元 + 磁芯={result.price_core:.2f}元 = {result.price_total:.2f}元")

    def test_design_comparison(self):
        """测试设计比较"""
        design_a = {
            'w_PCB': 40e-3,
            'l_PCB': 50e-3,
            'K': 8,
            'tcoz': 2,
            'Ve': 18e-9
        }

        design_b = {
            'w_PCB': 45e-3,
            'l_PCB': 55e-3,
            'K': 10,
            'tcoz': 2,
            'Ve': 20e-9
        }

        result = self.evaluator.compare_designs(design_a, design_b)

        # 验证返回字段
        assert 'design_a_cost' in result
        assert 'design_b_cost' in result
        assert 'difference' in result
        assert 'cheaper' in result

        # 验证差异计算
        expected_diff = result['design_a_cost'] - result['design_b_cost']
        assert abs(result['difference'] - expected_diff) < 1e-6

        # 验证便宜的选择
        if result['difference'] < 0:
            assert result['cheaper'] == 'A'
        elif result['difference'] > 0:
            assert result['cheaper'] == 'B'
        else:
            assert result['cheaper'] == 'Equal'

        print(f"设计比较:")
        print(f"  设计 A: {result['design_a_cost']:.2f} 元")
        print(f"  设计 B: {result['design_b_cost']:.2f} 元")
        print(f"  差异:   {result['difference']:.2f} 元")
        print(f"  更便宜: {result['cheaper']}")

    def test_cost_estimation_by_power(self):
        """测试根据功率估算成本"""
        # 100W 功率估算
        result = self.evaluator.estimate_cost_by_power(
            power=100,
            efficiency=0.95
        )

        # 验证返回字段
        assert 'estimated_pcb_cost' in result
        assert 'estimated_core_cost' in result
        assert 'estimated_total_cost' in result
        assert 'note' in result

        # 验证成本在合理范围内
        assert result['estimated_total_cost'] > 0
        assert result['estimated_total_cost'] < 50, "100W 估算成本应 < 50 元"

        # 验证总和关系
        expected_total = result['estimated_pcb_cost'] + result['estimated_core_cost']
        assert abs(result['estimated_total_cost'] - expected_total) < 1e-6

        print(f"100W 功率估算:")
        print(f"  PCB 成本:  {result['estimated_pcb_cost']:.2f} 元")
        print(f"  磁芯成本:  {result['estimated_core_cost']:.2f} 元")
        print(f"  总成本:    {result['estimated_total_cost']:.2f} 元")

    def test_power_scaling_in_estimation(self):
        """测试功率缩放对估算成本的影响"""
        # 50W
        result_50W = self.evaluator.estimate_cost_by_power(50, 0.95)

        # 100W（功率翻倍）
        result_100W = self.evaluator.estimate_cost_by_power(100, 0.95)

        # 功率翻倍，成本应增加（但不是线性的，因为有 ^0.7 和 ^0.6 指数）
        ratio = result_100W['estimated_total_cost'] / result_50W['estimated_total_cost']
        assert 1.5 < ratio < 2.0, f"功率翻倍，成本应增加 1.5-2.0 倍，实际: {ratio:.2f}"

        print(f"功率缩放: 100W/50W = {ratio:.2f}")

    def test_realistic_flyback_cost(self):
        """测试真实 Flyback 设计的成本"""
        result = self.evaluator.calculate_total_cost(
            w_PCB=42e-3,        # 42 mm
            l_PCB=55e-3,        # 55 mm
            K=10,               # 10 层板
            tcoz=2,             # 2oz 铜厚
            Ve=25e-9,           # 25000 mm³
            core_unit_price=4.8e3,
            core_quantity_factor=20.0
        )

        # 验证成本在合理范围内
        assert 1 < result.price_total < 20, f"100W Flyback 成本应在 1-20 元，实际: {result.price_total:.2f} 元"

        # 验证 PCB 和磁芯成本都大于 0
        assert result.price_PCB > 0, "PCB 成本应大于 0"
        assert result.price_core >= 0, "磁芯成本应 >= 0"

        # 计算 PCB 成本占比
        if result.price_core > 0:
            pcb_ratio = result.price_PCB / result.price_total
            print(f"  PCB 成本占比: {pcb_ratio * 100:.1f}%")
        else:
            print(f"  注意：磁芯成本为 0，可能是体积太小")

        print(f"真实设计成本 (100W Flyback):")
        print(f"  PCB 成本:  {result.price_PCB:.2f} 元")
        print(f"  磁芯成本:  {result.price_core:.2f} 元")
        print(f"  总成本:    {result.price_total:.2f} 元")


if __name__ == '__main__':
    # 运行测试
    pytest.main([__file__, '-v', '-s'])
