"""拉载轮次的工位（哪一套设备）：工位名 + USB-CAN 序列号。不连数据库。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import loadtest_api as lt  # noqa: E402


def _run(config):
    return {'status': 'complete', 'run_key': 'k', 'product_code': '26AK00525', 'config': config}


class SlotTests(unittest.TestCase):
    def test_multi_station_run_has_name_and_can_serial(self):
        cfg = {'station_id': 's2', 'station_name': '工位 B', 'module': 'm1',
               'device_binding': {'port': 'COM7', 'can_serial': '06025112024', 'location': '1-9.3.1'}}
        self.assertEqual(lt._slot(_run(cfg)), {'slot': '工位 B', 'slot_id': 's2', 'can_serial': '06025112024'})

    def test_falls_back_to_station_id_when_name_missing(self):
        self.assertEqual(lt._slot(_run({'station_id': 's52a709a0'})),
                         {'slot': 's52a709a0', 'slot_id': 's52a709a0', 'can_serial': None})

    def test_old_single_station_run_has_no_slot(self):
        none = {'slot': None, 'slot_id': None, 'can_serial': None}
        self.assertEqual(lt._slot(_run({'module': 'm1', 'voltage': 810})), none)
        self.assertEqual(lt._slot(_run(None)), none)
        self.assertEqual(lt._slot(_run({'station_name': '  ', 'device_binding': None})), none)

    def test_view_passes_slot_through(self):
        cfg = {'station_id': 's1', 'station_name': '工位 A', 'device_binding': {'can_serial': '06026032130'}}
        v = lt._view(_run(cfg), {}, {}, {})
        self.assertEqual((v['slot'], v['slot_id'], v['can_serial']), ('工位 A', 's1', '06026032130'))


if __name__ == '__main__':
    unittest.main()
