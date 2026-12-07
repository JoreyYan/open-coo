# -*- coding: utf-8 -*-
"""ERP 逐项判定加「缺项」:规格有、记录没有的项标出来;只判改规格 10 分钟以后测的记录。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from production_sync import _eval_items, _ts_ms, _SPEC_GRACE_MS  # noqa: E402

SPECS = {
    'Lx_2-3(uH)': {'mode': 'pm', 'standard': 65.75, 'tol_pct': 5, 'lo': None, 'hi': None},
    'Dcr_2-3(mOhm)': {'mode': 'max', 'standard': None, 'tol_pct': None, 'lo': None, 'hi': 24.5},
    '等效n': {'mode': 'pm', 'standard': 1.185, 'tol_pct': 0.8, 'lo': 1.17552, 'hi': 1.19448},
}
SPEC_UPD = _ts_ms('2026-10-22T07:52:00+00:00')   # 恒通磁芯检 v6 下发时间(北京 15:52)


def test_ts_parse_variants():
    a = _ts_ms('2026-10-22T08:03:16+00:00')
    assert a == _ts_ms('2026-10-22T08:03:16.000+00:00') == _ts_ms('2026-10-22 08:03:16Z')
    assert _ts_ms('2026-10-22T08:03:16.71502+00:00') - a == 715   # PostgREST 去掉末尾 0 的 5 位小数
    assert _ts_ms('不是时间') is None


def test_missing_flagged_after_spec_update():
    items = {'Lx_2-3(uH)': 64.6, 'Dcr_2-3(mOhm)': 17.7}            # 没有等效n
    out = _eval_items(items, SPECS, SPEC_UPD, '2026-10-22T08:30:00+00:00')
    assert out == {'等效n': '缺项'}


def test_missing_not_flagged_for_records_before_or_within_grace():
    items = {'Lx_2-3(uH)': 64.6, 'Dcr_2-3(mOhm)': 17.7}
    assert _eval_items(items, SPECS, SPEC_UPD, '2026-10-22T05:21:00+00:00') == {}   # 改规格之前
    within = SPEC_UPD + _SPEC_GRACE_MS - 60_000
    from datetime import datetime, timezone
    ts = datetime.fromtimestamp(within / 1000, timezone.utc).isoformat()
    assert _eval_items(items, SPECS, SPEC_UPD, ts) == {}                            # 10 分钟同步窗口内


def test_missing_not_flagged_without_spec_time():
    # 回退来的产品级规格没有更新时间,不知道测试时用的哪一版 → 不判缺项
    assert _eval_items({'Lx_2-3(uH)': 64.6}, SPECS, None, '2026-10-22T08:30:00+00:00') == {}


def test_out_of_range_still_reported_with_missing():
    items = {'Lx_2-3(uH)': 80.0}
    out = _eval_items(items, SPECS, SPEC_UPD, '2026-10-22T08:30:00+00:00')
    assert out['Dcr_2-3(mOhm)'] == '缺项' and out['等效n'] == '缺项'
    assert out['Lx_2-3(uH)'].endswith('> ±5.0%') or '> ±5' in out['Lx_2-3(uH)']


def test_complete_record_has_no_evals():
    items = {'Lx_2-3(uH)': 64.6, 'Dcr_2-3(mOhm)': 17.7, '等效n': 1.184}
    assert _eval_items(items, SPECS, SPEC_UPD, '2026-10-22T08:30:00+00:00') == {}


def test_old_call_signature_unchanged():
    assert _eval_items({'Dcr_2-3(mOhm)': 30.0}, SPECS) == {'Dcr_2-3(mOhm)': '30 > 上限24.5'}
    assert _eval_items({}, SPECS) == {}
    assert _eval_items({'x': 1}, {}) == {}
