# -*- coding: utf-8 -*-
"""规格保存前的检查:等效 n 要用的符号必须在测试项里找得到,测试项符号不能重复。

工位软件(autotest agent/test_runner.py)按测试项的 symbol 找 A/B/C 算 n = √((A−B)/C)。
符号空了工位就算不出 n、也不报错。2026-10-22 代工厂磁芯检规格 v5 就是这样,一整个下午没有 N 值。
所以下发、存产品库时过一遍这里:有问题**照样保存**,只把问题作为警告返回、页面红字提示
(业主 2026-10-23:有问题照存、标出来,不能挡)。前端 src/lib/specCheck.ts 是同一套规则,两边要改一起改。

「有效符号」与工位一致:测试项根本没有 symbol 这个键时,工位按位置补 A、B、C…;
有这个键但是空串或 null,就是没有符号。
"""

# (eq_n_vars 里的键, 默认符号, 给人看的说明)
_ROLES = (
    ('l_raw', 'A', '原边电感,一般是 Lx_2-3'),
    ('lk_raw', 'B', '漏感,一般是 Lk_2-3'),
    ('l_aux', 'C', '副边电感,一般是 Lx_6-5'),
)


def _index_symbol(idx):
    """与工位 _index_to_symbol 相同:0→A … 25→Z,26→AA"""
    n, out = idx, ''
    while True:
        out = chr(65 + n % 26) + out
        n = n // 26 - 1
        if n < 0:
            return out


def effective_symbol(item, idx):
    if not isinstance(item, dict):
        return ''
    if 'symbol' not in item:
        return _index_symbol(idx)
    return str(item.get('symbol') or '').strip().upper()


def _label(item):
    return f"{item.get('test_type', '')}_{item.get('pins', '')}"


def spec_problems(config):
    """→ 问题列表(中文,直接给人看);空列表 = 可以保存"""
    if not isinstance(config, dict):
        return ['规格内容格式不对']
    items = [it for it in (config.get('test_items') or []) if isinstance(it, dict)]
    problems = []

    owners = {}
    for i, it in enumerate(items):
        s = effective_symbol(it, i)
        if s:
            owners.setdefault(s, []).append(_label(it))
    for s, labels in owners.items():
        if len(labels) > 1:
            problems.append(f"符号 {s} 重复了:{'、'.join(labels)},一个符号只能标一个测试项")

    if config.get('enable_eq_n'):
        en = config.get('eq_n_vars') or {}
        for key, default, desc in _ROLES:
            want = str(en.get(key) or default).strip().upper() or default
            if want not in owners:
                problems.append(f"开了等效 n 计算,要用符号 {want}({desc}),但没有测试项标了 {want}")
    return problems
