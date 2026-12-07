"""拉载 Vbat 开始/末尾取值：只看满载的点，各取 30 秒中位数。不连数据库。"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import loadtest_api as lt  # noqa: E402

T0 = datetime(2026, 10, 26, 6, 56, 20, tzinfo=timezone.utc)


def _rows(points):
    """points: [(input_w, vbat_v)]，每秒一个点"""
    return [{'ts': (T0 + timedelta(seconds=i)).isoformat(), 'stage': 'transition' if i < 10 else 'steady_candidate',
             'input_w': w, 'vbat_v': v} for i, (w, v) in enumerate(points)]


class VbatEndsTests(unittest.TestCase):
    def test_skips_ramp_up_and_ramp_down(self):
        ramp = [(119, None), (285, None), (6830, 632.2), (14370, 627.2)]          # 上电爬升：电压偏高
        head = [(21330, 621.2)] * 40
        mid = [(21300, 620.7)] * 120
        tail = [(21300, 620.2)] * 40
        down = [(9000, 640.0), (300, 650.0)]                                      # 停机降功率
        e = lt._vbat_ends(_rows(ramp + head + mid + tail + down))
        self.assertEqual(e, {'vbat_start': 621.2, 'vbat_end': 620.2})

    def test_median_ignores_single_quantization_jump(self):
        pts = [(21300, 625.2)] * 20 + [(21300, 626.2)] + [(21300, 625.2)] * 100 + [(21300, 626.2)] * 25 + [(21300, 625.2)] * 6
        e = lt._vbat_ends(_rows(pts))
        self.assertEqual(e['vbat_start'], 625.2)
        self.assertEqual(e['vbat_end'], 626.2)

    def test_short_run_without_steady_uses_max_power(self):
        e = lt._vbat_ends(_rows([(100, None), (21000, 622.0), (21000, 622.0)]))
        self.assertEqual(e, {'vbat_start': 622.0, 'vbat_end': 622.0})

    def test_no_vbat_or_no_rows_gives_none(self):
        none = {'vbat_start': None, 'vbat_end': None}
        self.assertEqual(lt._vbat_ends([]), none)
        self.assertEqual(lt._vbat_ends(_rows([(21300, None)] * 100)), none)
        self.assertEqual(lt._vbat_ends(_rows([(0, 600.0)] * 5)), none)

    def test_metrics_include_vbat_and_view_passes_it_through(self):
        m = lt._metrics_from_samples(_rows([(21300, 621.2)] * 90))
        self.assertEqual((m['vbat_start'], m['vbat_end']), (621.2, 621.2))
        v = lt._view({'status': 'complete'}, m, {}, {})
        self.assertEqual((v['vbat_start'], v['vbat_end']), (621.2, 621.2))

    def test_needs_vbat_only_for_old_cache(self):
        old = {'sample_count': 3, 'summary': {'erp': {'v': lt.METRICS_VER, 'n': 3, 'eff': 0.97}}}
        new = {'sample_count': 3, 'summary': {'erp': {'v': lt.METRICS_VER, 'n': 3, 'vbat_start': None}}}
        stale = {'sample_count': 4, 'summary': {'erp': {'v': lt.METRICS_VER, 'n': 3}}}
        self.assertTrue(lt._needs_vbat(old))
        self.assertFalse(lt._needs_vbat(new))      # 算过但没数据(None)，不再反复补
        self.assertFalse(lt._needs_vbat(stale))    # 整个指标要重算，走 _compute_erp


if __name__ == '__main__':
    unittest.main()
