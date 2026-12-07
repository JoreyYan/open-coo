"""Explicit report waiver for the approved supplier/material pair only."""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
# 经批准可免报告放行的 (供应商全称, 物料编码),配置里是 [[供应商, 物料], …]
_WAIVED_PAIRS = {tuple(x) for x in site_config.get_json('IQC_REPORT_WAIVERS', [])}
import math
from iqc_evidence import inspection_item_state

WAIVER_RESULT = '免报告放行'


def eligible(inspection):
    return ((inspection.get('supplier_name'), inspection.get('material_code'))
            in _WAIVED_PAIRS)


def validate_release(inspection, accepted, rejected, reason):
    if not eligible(inspection):
        raise ValueError('该供应商或物料不适用免报告放行')
    if inspection.get('status') != '待检' or inspection.get('result') or inspection.get('issue_no'):
        raise ValueError('仅未判定且无品质异常单的待检批次可免报告放行')
    total = float(inspection.get('qty') or 0)
    if not all(math.isfinite(x) for x in (total, accepted, rejected)) or total <= 0 or accepted != total or rejected != 0:
        raise ValueError('免报告放行必须确认本批全部数量允收；有拒收请走正常检验流程')
    reason = str(reason or '').strip()
    if not reason or len(reason) > 200:
        raise ValueError('请填写不超过200字的免报告放行原因')
    if any(inspection_item_state(c, inspection.get('sampling')) == 'FAIL' for c in inspection.get('checks') or []):
        raise ValueError('已有不合格检验数据，不能免报告放行')
    original_note = str(inspection.get('note') or '').strip()
    return '【免报告放行，未填写完整IQC报告】' + reason + ('\n原备注：' + original_note if original_note else '')
