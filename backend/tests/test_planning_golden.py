# -*- coding: utf-8 -*-
"""/api/erp/delivery/planning 的返回不能变:每日派工(harness_api)靠它的 gap 和在途来催料。

快照 planning_golden.json 是在抽取复用函数**之前**用同一套模拟数据跑出来的。
确实要改 planning 的输出时,设 REGEN_PLANNING_GOLDEN=1 重跑本测试生成新快照,
并在 PR 里说明为什么变、派工会受什么影响。
"""
import json
import os
import sys
import unittest
from pathlib import Path

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parent))
import planning_fixture as fx  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / 'fixtures' / 'planning_golden.json'


def run_planning():
    app = Flask(__name__)
    app.register_blueprint(fx.dp.delivery_bp)
    with fx.mocked():
        r = app.test_client().get('/api/erp/delivery/planning')
    return r.status_code, r.get_json()


class PlanningGoldenTests(unittest.TestCase):
    def test_output_identical_to_snapshot(self):
        code, data = run_planning()
        self.assertEqual(code, 200)
        self.assertTrue(data['success'], data)
        if os.getenv('REGEN_PLANNING_GOLDEN') == '1':
            GOLDEN.parent.mkdir(exist_ok=True)
            GOLDEN.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding='utf-8')
        expected = json.loads(GOLDEN.read_text(encoding='utf-8'))
        self.assertEqual(data, expected)

    def test_snapshot_exercises_the_interesting_branches(self):
        """快照本身要有料:不然"没变"什么也证明不了"""
        data = json.loads(GOLDEN.read_text(encoding='utf-8'))
        prods = {p['product']: p for p in data['products']}
        self.assertEqual(set(prods), {'P1', 'P2'})
        self.assertEqual(data['unbound_products'], ['P3'])
        self.assertGreater(prods['P1']['makeable']['finished'], 0)          # 成品池
        self.assertTrue(prods['P1']['processing_pos'])                        # 加工单在途
        pos = {x['position_code']: x for x in prods['P1']['positions']}
        self.assertTrue(pos['T1']['factory_missing'])                         # 代工厂负结存
        self.assertFalse(pos['W1']['self_procured'])                          # 厂供位
        self.assertFalse(pos['SVC']['self_procured'])                         # 服务位
        p2 = {x['position_code']: x for x in prods['P2']['positions']}
        self.assertGreater(p2['C1']['intransit'], 0)                          # 特采在途
        self.assertGreater(p2['PCB1']['stock_rnd'], 0)                        # 研发/未验证在库


if __name__ == '__main__':
    unittest.main()
