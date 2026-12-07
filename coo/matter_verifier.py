"""Compare registered completion conditions with fresh, read-only business records."""
from copy import deepcopy
from hashlib import sha256
import json
import math
import re

# These GETs have been reviewed for absence of business writes. Other entities
# use exact PostgREST reads, since some ERP detail GETs also align or sync data.
ERP_READ_PATHS = frozenset({'/api/erp/deploy/stations', '/api/erp/deploy/params',
                          '/api/erp/deploy/param', '/api/erp/bom/positions', '/api/erp/quality/goals'})
RECORD_TABLES = frozenset({'iqc_inspection', 'supplier_asn', 'subitem_application', 'tech_doc',
    'product_specs', 'quality_issue', 'quality_goal', 'quality_patrol', 'md_product', 'md_subitem', 'md_supplier', 'md_customer',
    'purchase_order', 'purchase_order_item', 'erp_po', 'erp_po_item', 'bom_position', 'bom_position_subitem',
    'erp_record', 'ww_order', 'production_test', 'loadtest_runs', 'supplier_contact', 'inv_movement', 'mail_work_source'})


class EvidenceUnavailable(ValueError):
    """A missing, ambiguous or incomplete source cannot prove completion."""


def fingerprint(value):
    """Hash JSON business values independently of transport and polling timestamps."""
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def pointer(value, path):
    """Read an exact RFC 6901 pointer; missing fields remain unknown rather than zero."""
    if not isinstance(path, str) or (path and not path.startswith('/')):
        raise EvidenceUnavailable('字段路径须为 JSON Pointer')
    for token in path.split('/')[1:]:
        key = token.replace('~1', '/').replace('~0', '~')
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and re.fullmatch(r'0|[1-9][0-9]*', key) and int(key) < len(value):
            value = value[int(key)]
        else:
            raise EvidenceUnavailable('业务记录缺少字段：' + path)
    return value


def equal(actual, expected):
    """Compare JSON recursively, keeping booleans distinct from numeric quantities."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, dict) or isinstance(expected, dict):
        return (isinstance(actual, dict) and isinstance(expected, dict) and actual.keys() == expected.keys()
                and all(equal(actual[key], expected[key]) for key in actual))
    if isinstance(actual, list) or isinstance(expected, list):
        return (isinstance(actual, list) and isinstance(expected, list) and len(actual) == len(expected)
                and all(equal(left, right) for left, right in zip(actual, expected)))
    if isinstance(actual, (int, float)) or isinstance(expected, (int, float)):
        return (isinstance(actual, (int, float)) and isinstance(expected, (int, float))
                and math.isfinite(actual) and math.isfinite(expected) and actual == expected)
    return type(actual) is type(expected) and actual == expected


def selected(value, selector):
    """Select one exact business row; zero or multiple matches never prove completion."""
    if not selector:
        return value
    rows = pointer(value, selector['path'])
    if not isinstance(rows, list) or not selector.get('match'):
        raise EvidenceUnavailable('业务对象选择须明确匹配条件和记录集合')
    matches = []
    for row in rows:
        try:
            matched = all(equal(pointer(row, key), expected) for key, expected in selector['match'].items())
        except EvidenceUnavailable:
            matched = False
        if matched:
            matches.append(row)
    if len(matches) != 1:
        raise EvidenceUnavailable(f'业务对象无法唯一匹配，实际匹配 {len(matches)} 条')
    return matches[0]


def compare(value, check):
    """Evaluate one typed condition without truthiness, implicit numeric casts or model verdicts."""
    op, path = check['operator'], check['path']
    try:
        actual = pointer(value, path)
    except EvidenceUnavailable:
        if op == 'exists':
            return {'met': False, 'path': path, 'actual': None, 'reason': '必需字段不存在'}
        raise
    expected = check.get('expected')
    if op == 'exists':
        met = actual is not None and actual != '' and actual != [] and actual != {}
    elif op == 'eq':
        met = equal(actual, expected)
    elif op == 'in':
        if not isinstance(expected, list) or not expected:
            raise EvidenceUnavailable('允许值集合不能为空')
        met = any(equal(actual, item) for item in expected)
    elif op in ('gte', 'lte'):
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
               for x in (actual, expected)):
            raise EvidenceUnavailable('数量、日期序号等数值比较需要真实数值，不能将空值或文本转成零')
        met = actual >= expected if op == 'gte' else actual <= expected
    else:
        raise EvidenceUnavailable('不支持的验收比较方式')
    return {'met': met, 'path': path, 'operator': op, 'actual': deepcopy(actual),
            'expected': deepcopy(expected), 'reason': '符合条件' if met else '业务值尚未满足条件'}


def evaluate(plan, observations):
    """Produce results from actual snapshots; callers cannot supply a passed flag."""
    results = []
    for criterion in plan.get('criteria', []):
        source = observations.get(criterion['object_id'])
        result = {'criterion_id': criterion['id'], 'result': 'unknown', 'source_event_ids': [],
                  'note': '', 'checks': []}
        try:
            if not source or source.get('error'):
                raise EvidenceUnavailable((source or {}).get('error') or '未读取到验收对象')
            row = selected(source['value'], criterion.get('select'))
            result['source_event_ids'] = [source['event_id']]
            result['checks'] = [compare(row, check) for check in criterion['checks']]
            result['result'] = 'met' if result['checks'] and all(c['met'] for c in result['checks']) else 'not_met'
            result['note'] = criterion['description'] + '：' + ('已由业务记录验证' if result['result'] == 'met' else '尚未满足')
        except (EvidenceUnavailable, KeyError, TypeError) as error:
            result['note'] = str(error)
        results.append(result)
    return results


def complete_source(value):
    """Reject failed, partial or truncated API responses before evaluating business fields."""
    if not isinstance(value, (dict, list)):
        raise EvidenceUnavailable('业务接口没有返回完整 JSON 记录')
    if isinstance(value, dict):
        if value.get('error') or value.get('success') is False or value.get('ok') is False:
            raise EvidenceUnavailable('业务接口读取失败，不能证明完成')
        if any(value.get(key) for key in ('truncated', '_truncated', 'partial', 'has_more')):
            raise EvidenceUnavailable('业务接口返回不完整，请将验收对象缩小到准确单据或记录')
        if value.get('http_status', 200) >= 400:
            raise EvidenceUnavailable('业务接口返回错误状态')
    return value


def read_object(obj, actor):
    """Read registered ERP records or existing messages under the verified actor's permissions."""
    import data_tools
    import store
    kind, locator = obj['kind'], obj['locator']
    if kind == 'record' and locator.get('table') == 'mail_work_source':
        if set(locator) != {'table', 'key', 'value'} or locator.get('key') != 'event_id':
            raise EvidenceUnavailable('专属邮件来源以mail_work_source/event_id精确定位，不能选择其他邮箱或替换原文')
        from matter_sources import read_email
        return complete_source(read_email({'message_id': locator['value']}, actor))
    if kind == 'erp':
        if set(locator) - {'path', 'params'} or not locator.get('path', '').startswith('/api/erp/'):
            raise EvidenceUnavailable('ERP 验收对象必须是站内只读业务接口')
        path = locator['path']
        if path not in ERP_READ_PATHS:
            raise EvidenceUnavailable('此接口未经无副作用读取核定。使用 record 精确查询业务主库；任务依赖使用 task')
        return complete_source(data_tools.erp_get(locator, actor))
    if kind == 'record':
        if 'select' in locator and (not isinstance(locator['select'], str) or not locator['select'].strip()):
            raise EvidenceUnavailable('旧计划的record.locator.select须修订为列选择字符串；行匹配条件放在criterion.select，不暂停其他事项核验')
        if (set(locator) - {'table', 'key', 'value', 'select'} or locator.get('table') not in RECORD_TABLES
                or locator.get('key') not in ('id', 'iqc_no', 'zb_code', 'product_code', 'issue_no', 'record_id')
                or not isinstance(locator.get('value'), str) or not locator['value'].strip()):
            raise EvidenceUnavailable('正式业务记录须使用已开放表和准确唯一标识')
        result = complete_source(data_tools.supabase_query({'table': locator['table'], 'select': locator.get('select') or '*',
            'filters': [{'column': locator['key'], 'op': 'eq', 'value': locator['value']}], 'limit': 2}, actor))
        rows = result.get('items')
        if result.get('total') != 1 or not isinstance(rows, list) or len(rows) != 1:
            raise EvidenceUnavailable('业务记录不是唯一匹配，不能合并同名物料或同料号不同产品')
        return rows[0]
    if kind == 'task':
        if set(locator) != {'task_no'}:
            raise EvidenceUnavailable('依赖任务需要准确编号')
        rows = store.select('harness_task', {'select': '*', 'task_no': 'eq.' + locator['task_no']})
        if len(rows) != 1:
            raise EvidenceUnavailable('没有找到唯一的关联任务')
        return rows[0]
    if kind == 'feishu':
        if set(locator) != {'message_id'} or not re.fullmatch(r'om_[A-Za-z0-9_-]+', locator['message_id']):
            raise EvidenceUnavailable('沟通证据需要真实消息编号')
        if not actor.is_admin and actor.surface != 'system':
            raise EvidenceUnavailable('跨会话原文核验仅向已授权的统筹身份开放')
        rows = store.select('feishu_msg', {'select': '*', 'message_id': 'eq.' + locator['message_id']})
        if len(rows) != 1:
            raise EvidenceUnavailable('未找到原沟通记录，请先读取已有来源，不能要求人重复汇报')
        return rows[0]
    raise EvidenceUnavailable('未知的业务证据来源')
