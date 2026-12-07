# -*- coding: utf-8 -*-
"""一次规格下发改了什么:和上一版逐项比,给下发记录用。

2026-11-12 代工厂成品测试规格从 v2 变成 v3,事后既查不到是谁改的,也查不到改了哪一项 ——
飞书那条参数记录每次下发都整条覆盖。下发记录(deploy_param_log)里存这里算出的差异,
以后问"这个限值是哪天、谁、从多少改成多少"能直接答。
"""

# 测试项里值得记的字段;description 之类的说明文字不算规格变化
_ITEM_FIELDS = ('lower_limit', 'upper_limit', 'unit', 'standard_value', 'tolerance_pct', 'tolerance_mode', 'symbol')
# 配置顶层的开关;test_items 另算,product_code/product_name 是标识不是规格
_SKIP_TOP = ('test_items', 'product_code', 'product_name')


def _key(item):
    return f"{item.get('test_type', '')}_{item.get('pins', '')}"


def _items(config):
    out = {}
    for it in (config or {}).get('test_items') or []:
        if isinstance(it, dict):
            out[_key(it)] = it
    return out


def _same(a, b):
    """1500 和 1500.0 是同一个限值;空串和 None 都是"没填"。"""
    if a in ('', None) and b in ('', None):
        return True
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return float(a) == float(b)
    return a == b


def spec_changes(old, new):
    """→ {'added': [项名], 'removed': [项名], 'changed': [{item, field, from, to}], 'other': [{field, from, to}]}
    old 为 None 表示首次下发:所有项都算新增。"""
    before, after = _items(old), _items(new)
    changed = []
    for name in after:
        if name not in before:
            continue
        for field in _ITEM_FIELDS:
            a, b = before[name].get(field), after[name].get(field)
            if not _same(a, b):
                changed.append({'item': name, 'field': field, 'from': a, 'to': b})
    other = []
    old_top, new_top = (old or {}), (new or {})
    for field in sorted(set(old_top) | set(new_top)):
        if field in _SKIP_TOP:
            continue
        a, b = old_top.get(field), new_top.get(field)
        if old is not None and not _same(a, b):
            other.append({'field': field, 'from': a, 'to': b})
    return {
        'added': [n for n in after if n not in before],
        'removed': [n for n in before if n not in after],
        'changed': changed,
        'other': other,
    }


def changes_text(changes):
    """给人看的一行摘要;没有变化返回"内容未变"。"""
    parts = []
    if changes.get('added'):
        parts.append('新增 ' + '、'.join(changes['added']))
    if changes.get('removed'):
        parts.append('删除 ' + '、'.join(changes['removed']))
    for c in changes.get('changed') or []:
        parts.append(f"{c['item']} 的 {c['field']} {c['from']} → {c['to']}")
    for c in changes.get('other') or []:
        parts.append(f"{c['field']} 有改动")
    return '；'.join(parts) or '内容未变'
