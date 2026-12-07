"""波形计算器单元测试

验证 WaveformCalculator 的各个功能是否正确。
"""
import pytest
import sys
from pathlib import Path

# 添加 backend 到路径
backend_path = Path(__file__).parent.parent.parent
sys.path.insert(0, str(backend_path))

from domain.calculators.waveform import WaveformCalculator


class TestWaveformCalculator:
    """WaveformCalculator 测试套件"""

    def setup_method(self):
        """每个测试前创建计算器实例"""
        self.calc = WaveformCalculator()

    def test_DCM_mode_small_power(self):
        """测试小功率时进入 DCM 模式"""
        result = self.calc.calculate(
            Lm=1000e-6,    # 1mH
            nn=4.81,       # 匝比
            P=30,          # 30W (小功率)
            Vin=400,       # 400V
            Vout=24,       # 24V
            fs=50e3        # 50kHz
        )

        assert result.mode == 'DCM', f"预期 DCM 模式，实际 {result.mode}"
        assert result.Ip_rms > 0, "原边 RMS 电流应大于 0"
        assert result.Is_rms > 0, "副边 RMS 电流应大于 0"
        assert result.Im_max > 0, "最大励磁电流应大于 0"
        # DCM 模式：Im_min = 0，所以 dIm = Im_max
        assert abs(result.dIm_max - result.Im_max) < 1e-6, "DCM 模式 dIm 应等于 Im_max"

    def test_CCM_mode_large_power(self):
        """测试大功率时进入 CCM 模式"""
        result = self.calc.calculate(
            Lm=1000e-6,
            nn=4.81,
            P=100,         # 100W (大功率)
            Vin=200,       # 低电压 → 更容易 CCM
            Vout=24,
            fs=50e3
        )

        assert result.mode == 'CCM', f"预期 CCM 模式，实际 {result.mode}"
        assert result.Ip_rms > 0
        assert result.Is_rms > 0
        assert result.Im_max > 0
        # CCM 模式：Im_min > 0，所以 dIm < Im_max
        assert result.dIm_max < result.Im_max, "CCM 模式 dIm 应小于 Im_max"

    def test_DCM_CCM_boundary(self):
        """测试 DCM/CCM 边界条件"""
        # 计算边界功率
        Pb = self.calc._calc_boundary_power(
            Lm=1000e-6,
            nn=4.81,
            Vin=400,
            Vout=24,
            fs=50e3
        )

        # 边界功率 - 1W，应该是 DCM
        result_dcm = self.calc.calculate(
            Lm=1000e-6, nn=4.81, P=Pb - 1,
            Vin=400, Vout=24, fs=50e3
        )
        assert result_dcm.mode == 'DCM', "边界功率以下应为 DCM"

        # 边界功率 + 1W，应该是 CCM
        result_ccm = self.calc.calculate(
            Lm=1000e-6, nn=4.81, P=Pb + 1,
            Vin=400, Vout=24, fs=50e3
        )
        assert result_ccm.mode == 'CCM', "边界功率以上应为 CCM"

    def test_worst_case_calculation(self):
        """测试全输入范围最恶劣工况计算"""
        result = self.calc.calculate_worst_case(
            Lm=1000e-6,
            nn=4.81,
            P=100,
            Vin_range=[200, 800],  # 输入电压范围
            Vout=24,
            fs=50e3
        )

        # 计算各个边界条件
        result_200V = self.calc.calculate(1000e-6, 4.81, 100, 200, 24, 50e3)
        result_800V = self.calc.calculate(1000e-6, 4.81, 100, 800, 24, 50e3)

        # 最恶劣工况应该是各项指标的最大值
        assert result.Ip_rms >= result_200V.Ip_rms, "Ip_rms 应取最大值"
        assert result.Ip_rms >= result_800V.Ip_rms
        assert result.Is_rms >= result_200V.Is_rms, "Is_rms 应取最大值"
        assert result.Is_rms >= result_800V.Is_rms
        assert result.Im_max >= result_200V.Im_max, "Im_max 应取最大值"
        assert result.Im_max >= result_800V.Im_max

    def test_voltage_stress(self):
        """测试电压应力计算"""
        result = self.calc.calculate(
            Lm=1000e-6,
            nn=4.81,
            P=50,
            Vin=400,
            Vout=24,
            fs=50e3
        )

        # 原边最大电压应该是 Vin + nn*Vout
        expected_Vp_max = 400 + 4.81 * 24
        assert abs(result.Vp_max - expected_Vp_max) < 1, f"Vp_max 计算错误: {result.Vp_max} vs {expected_Vp_max}"

        # 副边最大电压应该是 Vout + Vin/nn
        expected_Vs_max = 24 + 400 / 4.81
        assert abs(result.Vs_max - expected_Vs_max) < 1, f"Vs_max 计算错误: {result.Vs_max} vs {expected_Vs_max}"

    def test_different_inductances(self):
        """测试不同电感值的影响"""
        # 大电感 → DCM 更容易
        result_large_L = self.calc.calculate(
            Lm=2000e-6,    # 2mH
            nn=4.81,
            P=50,
            Vin=400,
            Vout=24,
            fs=50e3
        )

        # 小电感 → CCM 更容易
        result_small_L = self.calc.calculate(
            Lm=500e-6,     # 0.5mH
            nn=4.81,
            P=50,
            Vin=400,
            Vout=24,
            fs=50e3
        )

        # 电感越大，Im_max 越小（P = 0.5 * L * Im_max² * fs）
        assert result_large_L.Im_max < result_small_L.Im_max, "大电感应有更小的 Im_max"


if __name__ == '__main__':
    # 运行测试
    pytest.main([__file__, '-v'])
