# -*- coding: utf-8 -*-
"""新料号(基础物料清单 8 位料号)↔ ZB 对照:读取、维护(表结构见 sql/md_material.sql)。

2026-10-29 起两套料号并行:新料号为主(界面、对外单据先显示它),ZB 为辅。
ZB 仍是系统内部的关联键(BOM、采购、库存、技术资料、承认都按 ZB 串),这里只负责"ZB → 显示哪个新号"。
两套号是多对多,所以一律按列表处理:一个 ZB 可能有几个新号,一个新号也可能挂几个 ZB。

旧界面投影用 codes_by_zb():读失败时可照旧显示 ZB。权威料号反查用 lookup(),逐源核对完整计数,读取失败不得回答没有对照。
"""
import re
import threading
import time
import traceback
import unicodedata

ZB_RE = re.compile(r'^ZBR?-\d{6}$')
CODE_RE = re.compile(r'^\d{8}$')
CONFIDENCE = ('确定', '较可能')
SQL_HINT = '新料号表还没建:请先在 Supabase 执行 backend/sql/md_material.sql'
LOG_TABLE = '新料号'          # md_change_log.table_name
EDIT_COLS = {'name': '品名', 'description': '描述', 'unit': '单位', 'project': '项目',
             'attr': '物料属性', 'maker': '厂商', 'note': '备注'}
_TTL = 60

_cache = {'at': 0.0, 'data': None}
_lock = threading.Lock()


class MaterialError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def table_missing(e):
    s = str(e)
    return getattr(e, 'code', '') in ('42P01', 'PGRST205') or 'PGRST205' in s or (
        'md_material' in s and ('does not exist' in s or 'schema cache' in s))


def norm_zb(v):
    s = str(v or '').strip().upper().replace('_', '-')
    m = re.fullmatch(r'(ZBR?)-?(\d{1,6})', s)
    return f'{m.group(1)}-{int(m.group(2)):06d}' if m else s


def _page(q_fn):
    out, off = [], 0
    while True:
        rows = q_fn().range(off, off + 999).execute().data or []
        out += rows
        if len(rows) < 1000:
            return out
        off += 1000


def load_all(sb=None):
    """全部新料号(含停用)+ 各自的 ZB 对照。表不在时抛 MaterialError(503)。"""
    sb = sb or _sb()
    try:
        mats = _page(lambda: sb.table('md_material').select('*').order('code'))
        links = _page(lambda: sb.table('md_material_zb').select('*').order('id'))
    except Exception as e:
        if table_missing(e):
            raise MaterialError(SQL_HINT, 503) from None
        raise
    by_code = {}
    for l in links:
        by_code.setdefault(l['material_code'], []).append(l)
    for m in mats:
        m['zbs'] = by_code.get(m['code'], [])
    return mats


def codes_by_zb(force=False):
    """{ZB: [{code, name, confidence, disabled}]},新号按料号排序。读不到时返回 {}(界面照旧显示 ZB)。

    缓存 60 秒;本进程里的写操作会清缓存。
    """
    now = time.time()
    if not force and _cache['data'] is not None and now - _cache['at'] < _TTL:
        return _cache['data']
    with _lock:
        if not force and _cache['data'] is not None and time.time() - _cache['at'] < _TTL:
            return _cache['data']
        out = {}
        try:
            for m in load_all():
                for l in m['zbs']:
                    out.setdefault(l['zb_code'], []).append({
                        'code': m['code'], 'name': m.get('name') or '',
                        'confidence': l.get('confidence') or '确定',
                        'disabled': bool(m.get('disabled')),
                    })
            for v in out.values():
                v.sort(key=lambda x: (x['disabled'], x['code']))
        except MaterialError:
            out = {}                          # 表还没建:静默,照旧显示 ZB
        except Exception:
            traceback.print_exc()
            if _cache['data'] is not None:    # 偶发网络错误:先用旧的
                return _cache['data']
            out = {}
        _cache['data'], _cache['at'] = out, time.time()
        return out


def forget():
    _cache['at'] = 0.0


def codes_for(zb):
    """一个 ZB 的新号(只含在用的)"""
    return [c for c in codes_by_zb().get(norm_zb(zb), []) if not c['disabled']]


def subitem_names(zbs, sb=None):
    """{ZB/ZBR: 名称}:量产子件取 md_subitem,研发子件取 rd_subitem;读不到的不返回。"""
    sb = sb or _sb()
    zbs = sorted({norm_zb(z) for z in zbs if z})
    out = {}
    zb = [z for z in zbs if z.startswith('ZB-')]
    zbr = [z for z in zbs if z.startswith('ZBR-')]
    for i in range(0, len(zb), 200):
        try:
            for r in sb.table('md_subitem').select('zb_code,name').in_('zb_code', zb[i:i + 200]).execute().data or []:
                out[r['zb_code']] = r.get('name') or ''
        except Exception:
            traceback.print_exc()
            break
    for i in range(0, len(zbr), 200):
        try:
            for r in sb.table('rd_subitem').select('code,name').in_('code', zbr[i:i + 200]).execute().data or []:
                out[r['code']] = r.get('name') or ''
        except Exception:
            traceback.print_exc()
            break
    return out


def _lookup_rows(sb, table, key):
    """Read and count every source page; lookup never uses the UI's empty-cache fallback."""
    rows, seen, total = [], set(), None
    while True:
        try:
            result = sb.table(table).select('*', count='exact').order(key).range(len(rows), len(rows) + 999).execute()
        except Exception as error:
            raise MaterialError(f'料号查询来源 {table} 暂不可读，尚不能判断是否存在对照', 503) from error
        page, count = getattr(result, 'data', None), getattr(result, 'count', None)
        if not isinstance(page, list) or type(count) is not int or count < 0 or count > 100000:
            raise MaterialError(f'料号查询来源 {table} 未返回完整计数，尚不能判断是否存在对照', 503)
        if total is None:
            total = count
        if count != total:
            raise MaterialError(f'料号查询来源 {table} 在翻页期间变化，请重新查询', 503)
        for row in page:
            identifier = row.get(key) if isinstance(row, dict) else None
            if type(identifier) not in (str, int) or identifier in seen:
                raise MaterialError(f'料号查询来源 {table} 缺少唯一编号或分页重复', 503)
            seen.add(identifier)
        rows.extend(page)
        if len(rows) == total:
            return rows
        if not page or len(rows) > total:
            raise MaterialError(f'料号查询来源 {table} 分页不完整，尚不能判断是否存在对照', 503)


def _lookup_text(value):
    return unicodedata.normalize('NFKC', str(value or '')).strip().casefold()


def lookup(query, offset=0, limit=50, sb=None):
    """Reverse-read formal codes, internal ZB/ZBR and manufacturer models without changing any identity.

    Exact active registered mappings may provide a display code. Prefix/name
    candidates, conflicting manufacturer records and unconfirmed mappings retain
    their evidence and cannot resolve a formal code for the requested object.
    """
    if not isinstance(query, str) or not query.strip() or len(query) > 200 or '\x00' in query:
        raise MaterialError('q须为1～200字的正式料号、ZB/ZBR、厂牌料号或名称')
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise MaterialError('分页要求offset>=0且limit为1～100')
    sb = sb or _sb()
    tables = {'md_material': 'code', 'md_material_zb': 'id', 'md_subitem': 'id',
              'subitem_profile': 'zb_code', 'rd_subitem': 'code'}
    sources = {table: _lookup_rows(sb, table, key) for table, key in tables.items()}
    materials = {row['code']: row for row in sources['md_material']}
    if any(not CODE_RE.fullmatch(code) for code in materials):
        raise MaterialError('新料号主档包含非8位数字编号，尚不能确认正式料号', 503)
    subitems = {}
    for table, code_key in (('md_subitem', 'zb_code'), ('rd_subitem', 'code')):
        for row in sources[table]:
            code = norm_zb(row.get(code_key))
            if not ZB_RE.fullmatch(code) or code in subitems:
                raise MaterialError(f'料号查询来源 {table} 的内部编号缺失或重复', 503)
            subitems[code] = (row, table)
    profiles = {}
    for row in sources['subitem_profile']:
        code = norm_zb(row['zb_code'])
        if not ZB_RE.fullmatch(code) or code in profiles:
            raise MaterialError('子件补充档案的内部编号缺失或重复', 503)
        profiles[code] = row
    links = {}
    for row in sources['md_material_zb']:
        if row.get('material_code') not in materials:
            raise MaterialError('料号对照引用的新料号主档缺失，尚不能判断正式归属', 503)
        if not ZB_RE.fullmatch(norm_zb(row.get('zb_code'))):
            raise MaterialError('料号对照的内部ZB/ZBR编号无效，尚不能确认关联', 503)
        links.setdefault(norm_zb(row.get('zb_code')), []).append(row)
    normalized_query = unicodedata.normalize('NFKC', query).strip()
    query_text, query_zb = _lookup_text(normalized_query), norm_zb(normalized_query)
    code_query = normalized_query if re.fullmatch(r'[0-9]{8}', normalized_query) else None
    zb_query = query_zb if ZB_RE.fullmatch(query_zb) else None
    pairs = [(code, link, materials[link['material_code']]) for code, group in links.items() for link in group]
    pairs += [(code, None, None) for code in set(subitems) | set(profiles) if code not in links]
    linked = {link['material_code'] for group in links.values() for link in group}
    pairs += [(None, None, material) for code, material in materials.items() if code not in linked]
    matches = []
    for zb, link, material in pairs:
        master, master_table = subitems.get(zb, ({}, None))
        profile = profiles.get(zb, {})
        maker_numbers = []
        for row, table in ((master, master_table), (profile, 'subitem_profile')):
            value = row.get('maker_part_no')
            if value:
                maker_numbers.append({'value': value, 'source': table + '.maker_part_no'})
        evidence = []
        def consider(value, table, field):
            if not value:
                return
            normalized = _lookup_text(value)
            if normalized == query_text:
                kind = 'exact'
            elif len(query_text) >= 3 and normalized.startswith(query_text):
                kind = 'prefix'
            elif query_text in normalized:
                kind = 'contains'
            else:
                return
            evidence.append({'source': table, 'field': field, 'kind': kind, 'value': value})
        if code_query:
            if material and material['code'] == code_query:
                evidence.append({'source': 'md_material', 'field': 'code', 'kind': 'exact', 'value': code_query})
        elif zb_query:
            if zb == zb_query:
                evidence.append({'source': master_table or 'md_material_zb', 'field': 'zb_code', 'kind': 'exact', 'value': zb})
        else:
            for row, table, fields in ((master, master_table, ('name', 'maker_part_no', 'foundry_part_no')),
                    (profile, 'subitem_profile', ('maker_part_no', 'industry_name')),
                    (material or {}, 'md_material', ('name', 'description', 'legacy_name'))):
                for field in fields:
                    consider(row.get(field), table, field)
        if not evidence:
            continue
        query_match = 'exact' if any(e['kind'] == 'exact' and e['field'] in
                                    ('code', 'zb_code', 'maker_part_no', 'foundry_part_no') for e in evidence) else 'candidate'
        maker_conflict = len({_lookup_text(value['value']) for value in maker_numbers}) > 1
        subitem_available = bool(master) and master.get('active') is not False and not master.get('disabled')
        disabled = bool((material or {}).get('disabled')) or (bool(master) and not subitem_available)
        confidence = link.get('confidence') if link else None
        if disabled:
            status = 'disabled'
        elif not material:
            status = 'unmapped'
        elif not link:
            status = 'unlinked'
        elif confidence == '确定' and subitem_available:
            status = 'confirmed'
        else:
            status = 'candidate'
        needs_verification = status != 'confirmed' or query_match != 'exact' or maker_conflict
        display = material['code'] if material and (code_query or not needs_verification) else None
        matches.append({
            'formal_material_code': material['code'] if material else None, 'display_code': display,
            'internal_zb_code': zb, 'name': (material or {}).get('name') or master.get('name') or '',
            'subitem_name': master.get('name'), 'material_description': (material or {}).get('description'),
            'maker_part_numbers': maker_numbers, 'maker_part_no_conflict': maker_conflict,
            'query_match': query_match, 'match_basis': evidence, 'mapping_confidence': confidence,
            'mapping_status': status, 'needs_verification': needs_verification, 'disabled': bool(disabled),
            'subitem_available': subitem_available, 'material_source': (material or {}).get('source'),
            'mapping_note': link.get('note') if link else None,
            'confirmed_at': link.get('confirmed_at') if link else None,
            'confirmed_by': link.get('confirmed_by') if link else None,
            'kingdee_source_verified': False,
            'source_records': {'md_material': (material or {}).get('code'),
                'md_material_zb': link.get('id') if link else None,
                'md_subitem': master.get('id') if master_table == 'md_subitem' else None,
                'rd_subitem': master.get('code') if master_table == 'rd_subitem' else None,
                'subitem_profile': profile.get('zb_code')},
        })
    matches.sort(key=lambda row: (row['query_match'] != 'exact', row['disabled'],
                                 row['formal_material_code'] or '', row['internal_zb_code'] or ''))
    total = len(matches)
    page = matches[offset:offset + limit]
    next_offset = offset + len(page) if offset + len(page) < total else None
    return {'success': True, 'complete': True, 'query': query.strip(), 'total': total, 'offset': offset,
            'limit': limit, 'next_offset': next_offset, 'ambiguous': total > 1,
            'sources_checked': list(tables), 'source_counts': {table: len(rows) for table, rows in sources.items()},
            'items': page, 'note': '正式料号主显示，ZB/ZBR仅为内部关联键；确定为原登记置信度，不等于人工承认或产品批准；新号来源不自动认定为金蝶。'}


# ---------------- 维护(页面上改;权限在接口层判) ----------------

def _log(sb, code, action, actor, changes, note=None):
    try:
        sb.table('md_change_log').insert({
            'table_name': LOG_TABLE, 'record_id': code, 'action': action, 'actor': actor or None,
            'via': 'material-codes', 'authority': 'md', 'changes': changes, 'note': note,
        }).execute()
    except Exception:
        traceback.print_exc()


def _clean_text(v, limit=500):
    s = str(v if v is not None else '').strip()
    return s[:limit] or None


def _get(sb, code):
    try:
        rows = sb.table('md_material').select('*').eq('code', code).limit(1).execute().data or []
    except Exception as e:
        if table_missing(e):
            raise MaterialError(SQL_HINT, 503) from None
        raise
    if not rows:
        raise MaterialError(f'没有这个新料号:{code}', 404)
    return rows[0]


def create(values, actor, sb=None):
    sb = sb or _sb()
    code = str((values or {}).get('code') or '').strip()
    if not CODE_RE.fullmatch(code):
        raise MaterialError('新料号要 8 位数字')
    name = _clean_text(values.get('name'), 200)
    if not name:
        raise MaterialError('品名必填')
    try:
        if sb.table('md_material').select('code').eq('code', code).limit(1).execute().data:
            raise MaterialError(f'新料号 {code} 已经有了')
    except MaterialError:
        raise
    except Exception as e:
        if table_missing(e):
            raise MaterialError(SQL_HINT, 503) from None
        raise
    row = {'code': code, 'name': name, 'source': 'erp', 'created_by': actor, 'updated_by': actor}
    for col in EDIT_COLS:
        if col != 'name' and col in values:
            row[col] = _clean_text(values.get(col), 2000 if col in ('description', 'note') else 200)
    res = sb.table('md_material').insert(row).execute()
    _log(sb, code, 'create', actor, {k: [None, v] for k, v in row.items() if k in EDIT_COLS})
    forget()
    return (res.data or [row])[0]


def update(code, values, actor, sb=None):
    sb = sb or _sb()
    old = _get(sb, code)
    patch, changes = {}, {}
    for col in EDIT_COLS:
        if col not in (values or {}):
            continue
        v = _clean_text(values[col], 2000 if col in ('description', 'note') else 200)
        if col == 'name' and not v:
            raise MaterialError('品名不能为空')
        if v != old.get(col):
            patch[col] = v
            changes[col] = [old.get(col), v]
    if not patch:
        return old, {}
    patch['updated_by'] = actor
    res = sb.table('md_material').update(patch).eq('code', code).execute()
    _log(sb, code, 'update', actor, changes)
    forget()
    return (res.data or [{**old, **patch}])[0], changes


def set_disabled(code, disabled, actor, reason=None, sb=None):
    sb = sb or _sb()
    old = _get(sb, code)
    if bool(old.get('disabled')) == bool(disabled):
        return old
    from datetime import datetime, timezone
    patch = {'disabled': bool(disabled), 'updated_by': actor,
             'disabled_at': datetime.now(timezone.utc).isoformat() if disabled else None,
             'disabled_by': actor if disabled else None}
    res = sb.table('md_material').update(patch).eq('code', code).execute()
    _log(sb, code, 'disable' if disabled else 'enable', actor, {'disabled': [bool(old.get('disabled')), bool(disabled)]},
         note=_clean_text(reason, 300))
    forget()
    return (res.data or [{**old, **patch}])[0]


def _zb_exists(sb, zb):
    """ZB 查 md_subitem(在用),ZBR 查 rd_subitem;两张表都读不到时放行(None)"""
    try:
        if zb.startswith('ZBR-'):
            return bool(sb.table('rd_subitem').select('code').eq('code', zb).limit(1).execute().data)
        return bool(sb.table('md_subitem').select('zb_code').eq('zb_code', zb).eq('active', True)
                    .limit(1).execute().data)
    except Exception:
        traceback.print_exc()
        return None


def add_zb(code, zb, actor, note=None, confidence='确定', sb=None):
    sb = sb or _sb()
    _get(sb, code)
    zb = norm_zb(zb)
    if not ZB_RE.fullmatch(zb):
        raise MaterialError('ZB 编码格式不对(ZB-000123 或研发子件 ZBR-000012)')
    if confidence not in CONFIDENCE:
        raise MaterialError('把握只能是 确定 / 较可能')
    if _zb_exists(sb, zb) is False:
        raise MaterialError(f'ERP 里没有子件 {zb}(刚建的子件等几分钟同步过来再加)')
    if sb.table('md_material_zb').select('id').eq('material_code', code).eq('zb_code', zb).limit(1).execute().data:
        raise MaterialError(f'{code} 已经对上 {zb} 了')
    row = {'material_code': code, 'zb_code': zb, 'confidence': confidence, 'note': _clean_text(note, 500),
           'created_by': actor}
    if confidence == '确定':
        from datetime import datetime, timezone
        row['confirmed_at'] = datetime.now(timezone.utc).isoformat()
        row['confirmed_by'] = actor
    res = sb.table('md_material_zb').insert(row).execute()
    _log(sb, code, 'update', actor, {'zb': [None, zb]}, note=f'加对照 {zb}({confidence})')
    forget()
    return (res.data or [row])[0]


def _link(sb, code, zb):
    rows = sb.table('md_material_zb').select('*').eq('material_code', code).eq('zb_code', norm_zb(zb)) \
        .limit(1).execute().data or []
    if not rows:
        raise MaterialError(f'{code} 没有对照 {zb}', 404)
    return rows[0]


def confirm_zb(code, zb, actor, sb=None):
    sb = sb or _sb()
    link = _link(sb, code, zb)
    from datetime import datetime, timezone
    patch = {'confidence': '确定', 'confirmed_at': datetime.now(timezone.utc).isoformat(), 'confirmed_by': actor}
    res = sb.table('md_material_zb').update(patch).eq('id', link['id']).execute()
    _log(sb, code, 'update', actor, {'zb_confidence': [link.get('confidence'), '确定']}, note=f'核对无误 {link["zb_code"]}')
    forget()
    return (res.data or [{**link, **patch}])[0]


def remove_zb(code, zb, actor, sb=None):
    sb = sb or _sb()
    link = _link(sb, code, zb)
    sb.table('md_material_zb').delete().eq('id', link['id']).execute()
    _log(sb, code, 'update', actor, {'zb': [link['zb_code'], None]},
         note=f'去掉对照 {link["zb_code"]}(原把握 {link.get("confidence")},依据 {link.get("note") or "无"})')
    forget()
    return link
