"""IQC evidence completeness; a sampling plan is not a measured result."""
import math


def counting_sample_verdict(value):
    """Read explicit PASS/FAIL decisions, including legacy OK/NG samples."""
    if not isinstance(value, str):
        return None
    return {'PASS': 'PASS', 'OK': 'PASS', 'FAIL': 'FAIL', 'NG': 'FAIL'}.get(value.strip().upper())


def inspection_item_state(item, sampling=None):
    """Return a report label without inventing a verdict for missing evidence."""
    if item.get('evidence_status') == 'not_applicable':
        return '不适用'
    if item.get('evidence_status') == 'historical_confirmation' and item.get('pass') is True:
        if item.get('tol_type') == '目视' or item.get('judge') == '计数':
            return 'PASS'
    if item.get('evidence_status') == 'pending_spec':
        return '待补规格'
    if item.get('evidence_status') == 'supplier_report':
        return '供应商记录'
    samples = item.get('samples') or []
    structured = bool(item.get('category')) and item.get('tol_type') != '目视'
    if structured:
        key = f"{item.get('vl') or 'II'}|{item.get('judge') or '计量'}"
        plan = (sampling or {}).get(key) or {}
        required = plan.get('n')
        if not required or len(samples) < required:
            return '待补实测'
        for value in samples:
            if item.get('judge') == '计数':
                if counting_sample_verdict(value) is None:
                    return '待补实测'
            else:
                try:
                    if isinstance(value, bool) or not math.isfinite(float(value)):
                        return '待补实测'
                except (TypeError, ValueError):
                    return '待补实测'
        if item.get('judge') != '计数' and item.get('lower') is None and item.get('upper') is None:
            return '待补规格'
        if item.get('judge') == '计数':
            return 'FAIL' if item.get('pass') is False or any(counting_sample_verdict(v) == 'FAIL' for v in samples) else 'PASS'
    if item.get('pass') is True:
        return 'PASS'
    if item.get('pass') is False:
        return 'FAIL'
    return '待判定'


def inspection_missing_items(checks, sampling=None):
    """Explain incomplete items without changing the inspection disposition rules.

    Indices are zero-based. Counts describe valid samples in the submitted or
    stored item, and missing is the remaining sampling-plan quantity. A null
    required/missing count means the structured item has no sampling quantity.
    """
    missing_items = []
    for index, item in enumerate(checks or []):
        state = inspection_item_state(item, sampling)
        if state in ('PASS', 'FAIL', '不适用'):
            continue
        structured = bool(item.get('category')) and item.get('tol_type') != '目视'
        key = f"{item.get('vl') or 'II'}|{item.get('judge') or '计量'}"
        required = (((sampling or {}).get(key) or {}).get('n') or None) if structured else 0
        valid = blank = invalid = 0
        for value in item.get('samples') or []:
            if value is None or (isinstance(value, str) and not value.strip()):
                blank += 1
                continue
            if item.get('judge') == '计数':
                usable = counting_sample_verdict(value) is not None
            else:
                try:
                    usable = not isinstance(value, bool) and math.isfinite(float(value))
                except (TypeError, ValueError):
                    usable = False
            if usable:
                valid += 1
            else:
                invalid += 1
        missing = max(required - valid, 0) if required is not None else None
        needs_limits = structured and item.get('judge') != '计数' and item.get('lower') is None and item.get('upper') is None
        needs_verdict = item.get('pass') is not True and item.get('pass') is not False
        reasons = []
        if structured:
            if required is None:
                reasons.append('缺少抽样数量，请核对本单抽样方案')
            elif missing:
                reasons.append(f'需{required}个有效样本，已有{valid}个，尚缺{missing}个')
            if blank:
                reasons.append(f'已填样本中有{blank}个空值')
            if invalid:
                detail = '请选择PASS或FAIL' if item.get('judge') == '计数' else '须填写有限数值'
                reasons.append(f'已填样本中有{invalid}个非法值，{detail}')
        if needs_limits:
            reasons.append('缺少规格上下限，请先核对并补齐检验标准')
        if item.get('evidence_status') == 'pending_spec':
            reasons.append('规格仍标记为待补，需核对有效规格依据')
        if item.get('evidence_status') == 'supplier_report':
            reasons.append('仅有供应商记录，尚未形成我方检验结论')
            needs_verdict = True
        elif needs_verdict:
            reasons.append('尚未确认本项合格或不合格')
        missing_items.append({
            'index': index, 'item': item.get('item') or '', 'pin': item.get('pin') or '',
            'category': item.get('category') or '', 'state': state, 'reasons': reasons,
            'required': required, 'valid': valid, 'missing': missing,
            'blank': blank, 'invalid': invalid,
            'needs_limits': bool(needs_limits), 'needs_verdict': needs_verdict,
        })
    return missing_items
