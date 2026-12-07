"""Explicit subset of Bitable list/search parameters over Supabase-held records.

Unsupported expressions fail instead of returning an unfiltered or empty result.
There is no remote fallback. Source record IDs and ordinary field values survive.
"""
import json
import math

import erp_local_model as M


def _error(message):
    raise M.FieldError(M.E_UNSUPPORTED, message)


def _decode(value, label):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        _error(f'本地查询不支持此 {label} 表达式')


def _field_name(value, schema):
    if not isinstance(value, str):
        _error('查询字段名必须是文本')
    if value in schema.by_name:
        return value
    if value in schema.by_id:
        return schema.by_id[value]['field_name']
    raise M.FieldError(M.E_FIELD_NOT_FOUND, f'查询字段不存在: {value}')


def _matches(fields, condition, schema):
    if not isinstance(condition, dict):
        _error('查询条件必须是对象')
    if 'conditions' in condition or 'children' in condition:
        children = condition.get('conditions', condition.get('children'))
        conjunction = condition.get('conjunction', 'and')
        if not isinstance(children, list) or conjunction not in ('and', 'or'):
            _error('查询条件仅支持and/or及条件数组')
        results = [_matches(fields, child, schema) for child in children]
        return all(results) if conjunction == 'and' else any(results)
    name = _field_name(condition.get('field_name') or condition.get('field_id'), schema)
    value = fields.get(name)
    op = condition.get('operator')
    empty = value in (None, '', []) or M.display_text(value) == ''
    if op in ('isEmpty', 'isNotEmpty'):
        return empty if op == 'isEmpty' else not empty
    wanted = condition.get('value')
    if not isinstance(wanted, list) or len(wanted) != 1:
        _error('本地查询的每个比较条件必须提供一个value值')
    expected = wanted[0]
    if isinstance(expected, (dict, list)):
        _error('本地查询比较值必须是标量')
    text, match = M.display_text(value), str(expected)
    if op in ('is', 'isNot'):
        links = M.link_ids(value) if schema.by_name[name]['type'] in M.LINK_TYPES else None
        hit = match in links if links else text == match
        return hit if op == 'is' else not hit
    if op in ('contains', 'doesNotContain'):
        hit = match in text
        return hit if op == 'contains' else not hit
    if op in ('isGreater', 'isGreaterEqual', 'isLess', 'isLessEqual'):
        try:
            left, right = float(text), float(expected)
        except (ValueError, TypeError):
            return False
        if not math.isfinite(left) or not math.isfinite(right):
            return False
        return {'isGreater': left > right, 'isGreaterEqual': left >= right,
                'isLess': left < right, 'isLessEqual': left <= right}[op]
    _error(f'本地查询不支持操作符: {op}')


def query_records(records, schema, params, *, start=0, size=20):
    """Filter, sort, project and paginate records using the supported explicit syntax."""
    if params.get('view_id'):
        _error('本地查询不支持飞书view_id，请使用明确的筛选条件')
    records = list(records)
    if params.get('filter'):
        condition = _decode(params['filter'], 'filter')
        _matches({}, condition, schema)  # Validate even when the source table is empty.
        records = [r for r in records if _matches(r.get('fields') or {}, condition, schema)]
    if params.get('sort'):
        sorts = _decode(params['sort'], 'sort')
        if not isinstance(sorts, list):
            _error('sort必须是数组')
        for spec in reversed(sorts):
            if not isinstance(spec, dict) or not isinstance(spec.get('desc', False), bool):
                _error('sort项必须含field_name及布尔desc')
            name = _field_name(spec.get('field_name') or spec.get('field_id'), schema)
            numeric = schema.by_name[name]['type'] in (M.T_NUMBER, M.T_DATE, M.T_AUTO)
            def key(row):
                text = M.display_text((row.get('fields') or {}).get(name))
                if numeric:
                    try:
                        number = float(text)
                        return number if math.isfinite(number) else 0
                    except ValueError:
                        return 0
                return text
            records.sort(key=key, reverse=spec.get('desc', False))
    total = len(records)
    records = records[start:start + size]
    if params.get('field_names'):
        names = _decode(params['field_names'], 'field_names')
        if not isinstance(names, list) or not all(isinstance(v, str) for v in names):
            _error('field_names必须是字段名数组')
        names = [_field_name(name, schema) for name in names]
        records = [{**r, 'fields': {n: r.get('fields', {}).get(n) for n in names}} for r in records]
    return records, total
