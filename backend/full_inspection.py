"""Serial-aligned full inspection using the released IQC specification definitions."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import re

from iqc_evidence import counting_sample_verdict
from iqc_standard_snapshot import definitions, fingerprint


class InspectionError(ValueError):
    """An actionable input, source or concurrent-edit failure."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def serial(value):
    """Require an explicit unit identifier; row numbers never identify a physical unit."""
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', value.strip()):
        raise InspectionError('产品序列号须为64字符以内的字母、数字、点、横线或下划线')
    return value.strip()


def quantity(value):
    if isinstance(value, bool):
        raise InspectionError('全检数量须为正整数')
    try:
        number = float(value)
    except (ValueError, TypeError):
        raise InspectionError('全检数量须为正整数') from None
    if not math.isfinite(number) or not number.is_integer() or not 1 <= number <= 10000:
        raise InspectionError('全检数量须为1至10000的整数，请按到货批次拆分')
    return int(number)


def snapshot(standard, qty):
    """Use the released criteria and require one result per unit for every inspection item."""
    if not standard or not standard.get('checks'):
        raise InspectionError('该物料尚无已发布的结构化检验标准，请先配置标准')
    result = deepcopy(standard)
    result['sampling'] = {key: {**value, 'n': quantity(qty), 'full': True, 'k': None}
                          for key, value in result.get('sampling', {}).items()}
    for check in result['checks']:
        key = (check.get('vl') or '') + '|' + (check.get('judge') or '')
        result['sampling'].setdefault(key, {'n': quantity(qty), 'full': True, 'k': None})
        check['samples'] = []
    return result


def verdict(check, value):
    """Return a unit result from the same numeric limits and counting tokens used by IQC."""
    if value is None or str(value).strip() == '':
        return '待检'
    if check.get('evidence_status') == 'pending_spec':
        return '待核规格'
    if check.get('judge') == '计数' or check.get('tol_type') == '目视':
        return counting_sample_verdict(str(value)) or '无效'
    if check.get('lower') is None and check.get('upper') is None:
        return '待核规格'
    try:
        number = float(value)
        if isinstance(value, bool) or not math.isfinite(number):
            raise ValueError()
    except (TypeError, ValueError):
        return '无效'
    return 'PASS' if ((check.get('lower') is None or number >= check['lower'])
                      and (check.get('upper') is None or number <= check['upper'])) else 'FAIL'


def matrix(inspection):
    """Count unique serials and require every configured item before accepting or rejecting a unit."""
    rows = []
    checks = inspection.get('checks') or []
    for index, code in enumerate(inspection.get('serial_numbers') or []):
        values = [(c.get('samples') or [])[index] if index < len(c.get('samples') or []) else '' for c in checks]
        states = [verdict(c, v) for c, v in zip(checks, values)]
        sources = [(c.get('sample_sources') or [])[index] if index < len(c.get('sample_sources') or []) else None for c in checks]
        complete = bool(states) and all(s in ('PASS', 'FAIL') for s in states) and not any(
            s and s.get('standard_review_required') for s in sources)
        state = ('FAIL' if 'FAIL' in states or any(s and s.get('instrument_result') == 'FAIL' for s in sources) else 'PASS') if complete else '未完成'
        rows.append({'serial': code, 'values': values, 'states': states, 'state': state})
    return {'rows': rows, 'registered': len(rows),
            'accepted': sum(r['state'] == 'PASS' for r in rows),
            'rejected': sum(r['state'] == 'FAIL' for r in rows),
            'pending': sum(r['state'] == '未完成' for r in rows),
            'unregistered': max(0, int(inspection.get('qty') or 0) - len(rows))}


def merge_cells(inspection, cells, actor, source='manual'):
    """Merge explicit serial/item cells without positional joins or overwriting imported evidence by hand."""
    if inspection.get('status') != '全检中':
        raise InspectionError('请先领取并开始作业，再登记测试结果', 409)
    if not isinstance(cells, list) or not cells or len(cells) > 100000:
        raise InspectionError('请提交1至100000个明确对应序列号和检验项的单元格')
    checks = deepcopy(inspection.get('checks') or [])
    codes = list(inspection.get('serial_numbers') or [])
    seen = set()
    at = datetime.now(timezone.utc).isoformat()
    for cell in cells:
        if not isinstance(cell, dict):
            raise InspectionError('测试单元格格式无效')
        code = serial(cell.get('serial'))
        index = cell.get('item_index')
        if type(index) is not int or not 0 <= index < len(checks):
            raise InspectionError('检验项目编号无效，请刷新标准后重试')
        if (code, index) in seen:
            raise InspectionError('同一序列号、同一检验项在本次提交中重复，请先核对')
        seen.add((code, index))
        if code not in codes:
            codes.append(code)
        if len(codes) > quantity(inspection['qty']):
            raise InspectionError('唯一产品序列号数量超过已领取数量，未保存')
        row_index = codes.index(code)
        check = checks[index]
        samples = list(check.get('samples') or [])
        evidence = list(check.get('sample_sources') or [])
        while len(samples) <= row_index:
            samples.append(''); evidence.append(None)
        while len(evidence) <= row_index:
            evidence.append(None)
        value = str(cell.get('value') if cell.get('value') is not None else '').strip()
        if value and verdict(check, value) == '无效':
            raise InspectionError(f'{code} / {check.get("item")}：测量值无效')
        prior = evidence[row_index]
        if prior and prior.get('kind') in ('electrical', 'pd') and source not in ('electrical', 'pd'):
            if samples[row_index] != value:
                raise InspectionError('仪器导入数据须从原测试记录重新导入，不能手工覆盖')
            continue
        provenance = cell.get('evidence') if source in ('electrical', 'pd', 'file') else None
        new_source = {'kind': source, 'actor': actor, 'at': at, **(provenance or {})}
        if samples[row_index] == value and prior and prior.get('kind') == source and not prior.get('standard_review_required'):
            # Re-importing an unchanged record must not manufacture a new retest.
            if source not in ('electrical', 'pd') or prior.get('record_id') == new_source.get('record_id'):
                continue
        samples[row_index] = value
        evidence[row_index] = new_source
        check.update(samples=samples, sample_sources=evidence)
    for check in checks:
        check['samples'] = list(check.get('samples') or []) + [''] * (len(codes) - len(check.get('samples') or []))
        check['sample_sources'] = list(check.get('sample_sources') or []) + [None] * (len(codes) - len(check.get('sample_sources') or []))
        check['sample_serials'] = list(codes)
    return {'checks': checks, 'serial_numbers': codes}


def realign(inspection, latest):
    """Preserve per-serial measurements for matching items and retain changed definitions in the operation audit."""
    keys = lambda c: (c.get('category'), c.get('item'), c.get('pin'))
    for checks in (inspection.get('checks') or [], latest.get('checks') or []):
        identities = [keys(c) for c in checks]
        if len(identities) != len(set(identities)):
            raise InspectionError('标准含名称、分类和测试端完全重复的项目，无法安全对齐；原记录保留，请先核对标准')
    previous = {keys(c): c for c in inspection.get('checks') or []}
    result = deepcopy(latest)
    for check in result['checks']:
        old = previous.get(keys(check))
        if old:
            for field in ('samples', 'sample_sources', 'sample_serials'):
                check[field] = deepcopy(old.get(field) or [])
            if definitions([old]) != definitions([check]):
                # Imported conditions were confirmed against the former specification.
                check['sample_sources'] = [{**s, 'standard_review_required': True} if s else s
                                           for s in check.get('sample_sources') or []]
    return result


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                    separators=(',', ':')).encode()).hexdigest()
