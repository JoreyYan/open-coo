"""Independent BOM snapshots. Never writes source BOM, stock or work orders."""
import copy
import hashlib
import json
from datetime import datetime, timezone
from functools import wraps
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

import requests
from flask import Blueprint, jsonify, request

library_bp = Blueprint('bom_library', __name__)
TABLE = 'bom_library'


def sb_client():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def identity():
    from ww_kitting_api import actor
    return actor()


def endpoint(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            by = identity()
            return fn(by, *args, **kwargs)
        except PermissionError as e:
            return jsonify(success=False, error=str(e)), 401
        except ValueError as e:
            return jsonify(success=False, error=str(e)), 400
        except Exception as e:
            if any(code in str(e) for code in ('PGRST205', '42P01')):
                return jsonify(success=False, need_sql=True,
                               error='独立 BOM 表尚未准备好，请由负责人执行 backend/sql/bom_library.sql'), 503
            return jsonify(success=False, error='BOM 操作失败，请刷新核对结果后重试'), 503
    return wrapped


def all_rows(sb, table, order='id', columns='*'):
    rows = []
    while True:
        page = sb.table(table).select(columns).order(order).range(len(rows), len(rows) + 499).execute().data or []
        rows.extend(page)
        if len(page) < 500:
            return rows


def feishu_rows(table, token):
    from bom_binding_api import _ERP
    rows, cursor, seen = [], None, set()
    while True:
        params = {'page_size': 500}
        if cursor:
            params['page_token'] = cursor
        response = requests.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP}/tables/{table}/records',
                                headers={'Authorization': 'Bearer ' + token}, params=params, timeout=40)
        response.raise_for_status()
        data = response.json()
        if data.get('code') != 0 or 'data' not in data:
            raise RuntimeError('Source read failed')
        rows.extend(data['data'].get('items') or [])
        if not data['data'].get('has_more'):
            return rows
        cursor = data['data'].get('page_token')
        if not cursor or cursor in seen:
            raise RuntimeError('Incomplete source pagination')
        seen.add(cursor)


def catalog(sb, token):
    from bom_binding_api import _SUBITEM, _txt
    profiles = {p['zb_code']: p for p in all_rows(sb, 'subitem_profile', 'zb_code') if p.get('zb_code')}
    result = []
    for record in feishu_rows(_SUBITEM, token):
        f = record.get('fields', {})
        code = _txt(f.get('物料编号')).strip()
        if not code:
            continue
        profile = profiles.get(code, {})
        result.append({'code': code, 'name': _txt(f.get('产品名称')),
                       'record_id': record['record_id'], 'maker': profile.get('maker') or '',
                       'model': profile.get('maker_part_no') or _txt(f.get('生产厂家料号')),
                       'unit': _txt(f.get('单位')) or None})
    return result


def build_snapshots(products, positions, bindings, materials, approvals):
    """Use explicit source IDs. Name-only legacy rows match only unique product names."""
    groups, by_name, material_map = {}, {}, {}
    for material in materials:
        material_map.setdefault(material['code'], []).append(material)
    for product in products:
        key = 'product:' + product['record_id']
        groups[key] = {'product': product, 'positions': [], 'warnings': []}
        if product.get('name'):
            by_name.setdefault(product['name'], []).append(key)
    subs = {}
    for binding in bindings:
        subs.setdefault(str(binding['position_id']), []).append(binding)
    pos_ids = {str(p['id']) for p in positions}
    orphan_bindings = [b for b in bindings if str(b['position_id']) not in pos_ids]
    if orphan_bindings:
        raise ValueError(f'发现 {len(orphan_bindings)} 条无对应位置的绑定，请先核对原 BOM')
    for position in positions:
        name = position.get('product_name') or ''
        rid = position.get('product_feishu_id')
        key = 'product:' + str(rid) if rid else None
        if key not in groups:
            matches = by_name.get(name, []) if not rid else []
            key = matches[0] if len(matches) == 1 else 'legacy:' + (str(rid) if rid else name or str(position['id']))
            if key not in groups:
                groups[key] = {'product': {'name': name or '未填写产品名称', 'record_id': rid, 'part_no': None},
                               'positions': [], 'warnings': ['产品关联待核对：保留原 BOM 分组，未按相似名称猜测匹配']}
        groups[key]['positions'].append(position)
    result = []
    for key, group in sorted(groups.items()):
        product = group['product']
        warnings = list(group['warnings'])
        source_positions = sorted(group['positions'], key=lambda p: (p.get('sort_order') or 0, str(p['id'])))
        display_positions, source_bindings = [], []
        for pos in source_positions:
            original = sorted(subs.get(str(pos['id']), []), key=lambda b: str(b['id']))
            source_bindings.extend(original)
            choices = []
            for b in original:
                code = b.get('subitem_code') or ''
                hits = material_map.get(code, [])
                mat = hits[0] if len(hits) == 1 else {}
                if len(hits) != 1:
                    warnings.append(f'位置 {pos.get("position_name") or pos["id"]}：物料 {code or "未填写编码"} 的档案匹配数量为 {len(hits)}')
                choices.append({'id': 'source:' + str(b['id']), 'code': code,
                    'name': mat.get('name') or b.get('subitem_name') or '',
                    'maker': mat.get('maker') or '', 'model': mat.get('model') or '',
                    'unit': mat.get('unit'), 'material_record_id': mat.get('record_id'),
                    'origin': 'ERP复制', 'source_approval': b.get('approval_status'),
                    'source_version': b.get('version'),
                    'state': '停用' if b.get('is_active') is False else ('可替代' if b.get('approval_status') == '已承认' else '待确认'),
                    'note': '', 'added_by': None, 'added_at': None})
            display_positions.append({'id': str(pos['id']), 'name': pos.get('position_name'),
                'code': pos.get('position_code'), 'category': pos.get('category'), 'qty': pos.get('unit_qty'),
                'unit': pos.get('unit'), 'loss_rate': pos.get('loss_rate'), 'self_procured': pos.get('self_procured'),
                'primary_id': None, 'materials': choices})
        history = sorted([a for a in approvals if a.get('product_name') == product.get('name')],
                         key=lambda a: (a.get('created_at') or '', str(a.get('id') or '')), reverse=True)
        if history:
            warnings.append('承认书版本仅作来源参考，原系统未提供此版本的完整用料快照对应关系')
        if not display_positions:
            warnings.append('原 ERP 尚未配置 BOM 位置')
        if any(not p['materials'] for p in display_positions):
            warnings.append('存在未绑定物料的位置')
        if any(p['qty'] is None or not isinstance(p['qty'], (int, float)) or p['qty'] <= 0 for p in display_positions):
            warnings.append('存在单台用量未填写或无效的位置')
        result.append({'id': str(uuid5(NAMESPACE_URL, 'soai:bom-library:' + key)), 'source_key': key,
            'product_name': product.get('name') or '未填写产品名称', 'product_record_id': product.get('record_id'),
            'part_no': product.get('part_no'), 'source_revision': history[0].get('rev') if history else None,
            'positions': display_positions, 'warnings': list(dict.fromkeys(warnings)),
            'source_snapshot': {'product': product, 'positions': source_positions,
                                'bindings': source_bindings, 'approvals': history}})
    return result


def source_snapshots(sb):
    from bom_binding_api import _token, _PRODUCT, _txt
    token = _token()
    if not token:
        raise RuntimeError('Source authorization unavailable')
    products = [{'record_id': r['record_id'], 'name': _txt(r.get('fields', {}).get('产品名称')),
                 'part_no': _txt(r.get('fields', {}).get('产品料号')) or _txt(r.get('fields', {}).get('手动料号'))}
                for r in feishu_rows(_PRODUCT, token)]
    return build_snapshots(products, all_rows(sb, 'bom_position'), all_rows(sb, 'bom_position_subitem'),
                           catalog(sb, token), all_rows(sb, 'product_approval'))


def fingerprint(rows):
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def counts(rows):
    return {'products': len(rows), 'positions': sum(len(r['positions']) for r in rows),
            'materials': sum(len(p['materials']) for r in rows for p in r['positions']),
            'warnings': sum(bool(r['warnings']) for r in rows)}


def import_copies(sb, rows, by):
    """Only insert missing source keys. Repeating never replaces user alternatives."""
    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    for start in range(0, len(rows), 25):
        batch = [{**r, 'revision': 1, 'imported_by': by, 'imported_at': now,
                  'updated_by': by, 'updated_at': now, 'audit': []} for r in rows[start:start + 25]]
        result = sb.table(TABLE).upsert(batch, on_conflict='source_key', ignore_duplicates=True).execute()
        inserted += len(result.data or [])
    return inserted


@library_bp.route('/api/erp/bom-library/list', methods=['GET'])
@endpoint
def list_library(by):
    rows = all_rows(sb_client(), TABLE, columns='id,product_name,part_no,source_revision,positions,warnings,revision,imported_at,updated_at')
    return jsonify(success=True, items=rows, counts=counts(rows))


@library_bp.route('/api/erp/bom-library/preview', methods=['GET'])
@endpoint
def preview(by):
    sb = sb_client()
    existing = {r['source_key'] for r in all_rows(sb, TABLE, columns='id,source_key')}
    rows = source_snapshots(sb)
    return jsonify(success=True, fingerprint=fingerprint(rows), counts=counts(rows),
                   new_products=sum(r['source_key'] not in existing for r in rows),
                   existing_products=sum(r['source_key'] in existing for r in rows))


@library_bp.route('/api/erp/bom-library/import', methods=['POST'])
@endpoint
def import_library(by):
    sb = sb_client()
    rows = source_snapshots(sb)
    if (request.get_json() or {}).get('fingerprint') != fingerprint(rows):
        return jsonify(success=False, error='ERP 来源数据已变化，请重新预览后复制'), 409
    inserted = import_copies(sb, rows, by)
    return jsonify(success=True, inserted=inserted, skipped=len(rows) - inserted)


@library_bp.route('/api/erp/bom-library/materials', methods=['GET'])
@endpoint
def find_materials(by):
    from bom_binding_api import _token
    q = request.args.get('q', '').strip().lower()
    if not q:
        return jsonify(success=True, items=[], total=0)
    token = _token()
    if not token:
        raise RuntimeError('Source unavailable')
    from master_data import disabled_ids, SUBITEM
    off = disabled_ids(SUBITEM)    # 停用的子件搜不到;catalog() 本身不过滤(预览/导入/改 BOM 校验要看到全部)
    matches = [m for m in catalog(sb_client(), token) if m['record_id'] not in off
               and q in ' '.join(str(m.get(k) or '') for k in ('code', 'name', 'maker', 'model')).lower()]
    return jsonify(success=True, items=matches[:80], total=len(matches))


def get_library(sb, row_id):
    try:
        UUID(row_id)
    except (TypeError, ValueError):
        raise ValueError('无效的 BOM 编号') from None
    rows = sb.table(TABLE).select('*').eq('id', row_id).execute().data or []
    if not rows:
        raise ValueError('BOM 不存在')
    return rows[0]


@library_bp.route('/api/erp/bom-library/<row_id>', methods=['GET'])
@endpoint
def detail(by, row_id):
    row = get_library(sb_client(), row_id)
    row.pop('source_snapshot', None)
    return jsonify(success=True, item=row)


def mutate_copy(row, body, by, selected=None):
    positions = copy.deepcopy(row['positions'])
    pos = next((p for p in positions if p['id'] == str(body.get('position_id'))), None)
    if pos is None:
        raise ValueError('物料位置不存在')
    action = body.get('action')
    now = datetime.now(timezone.utc).isoformat()
    note = str(body.get('note') or '').strip()
    if len(note) > 500:
        raise ValueError('备注不能超过 500 字')
    if action == 'add':
        if not selected:
            raise ValueError('请从物料档案中选择有效物料')
        if any(m['code'] == selected['code'] for m in pos['materials']):
            raise ValueError('该位置已存在此物料（含停用项），不能重复添加')
        material = {**selected, 'id': str(uuid4()), 'material_record_id': selected['record_id'],
                    'state': '待确认', 'origin': '人工添加', 'note': note, 'added_by': by, 'added_at': now}
        pos['materials'].append(material)
        previous = None
    else:
        material = next((m for m in pos['materials'] if m['id'] == body.get('material_id')), None)
        if material is None:
            raise ValueError('物料不存在')
        previous = {'state': material['state'], 'primary_id': pos.get('primary_id')}
        if action == 'state':
            state = body.get('state')
            if state not in ('待确认', '可替代', '停用'):
                raise ValueError('无效的替代关系状态')
            material.update(state=state, note=note, confirmed_by=by, confirmed_at=now)
            if state != '可替代' and pos.get('primary_id') == material['id']:
                pos['primary_id'] = None
        elif action == 'primary':
            if material['state'] != '可替代':
                raise ValueError('请先确认此物料适用于本产品位置，再设为主料')
            pos['primary_id'] = material['id']
        else:
            raise ValueError('不支持的操作')
    audit = [*(row.get('audit') or []), {'at': now, 'by': by, 'action': action,
        'position_id': pos['id'], 'position_name': pos.get('name'), 'code': material['code'],
        'before': previous, 'after': {'state': material['state'], 'primary_id': pos.get('primary_id')}, 'note': note}]
    warnings = [w for w in row.get('warnings', []) if w != '存在未绑定物料的位置']
    if any(not p['materials'] for p in positions):
        warnings.append('存在未绑定物料的位置')
    return {'positions': positions, 'warnings': warnings, 'audit': audit, 'revision': row['revision'] + 1,
            'updated_at': now, 'updated_by': by}


@library_bp.route('/api/erp/bom-library/<row_id>/change', methods=['POST'])
@endpoint
def change(by, row_id):
    sb = sb_client()
    body = request.get_json() or {}
    row = get_library(sb, row_id)
    if body.get('revision') != row['revision']:
        return jsonify(success=False, error='其他人已修改此 BOM，请刷新后重试'), 409
    selected = None
    if body.get('action') == 'add':
        from bom_binding_api import _token
        token = _token()
        if not token:
            raise RuntimeError('Source unavailable')
        matches = [m for m in catalog(sb, token) if m['code'] == body.get('code')]
        if len(matches) != 1 or matches[0]['record_id'] != body.get('record_id'):
            raise ValueError('物料档案不存在、编码重复或已变化，请重新选择')
        selected = matches[0]
    patch = mutate_copy(row, body, by, selected)
    saved = sb.table(TABLE).update(patch).eq('id', row_id).eq('revision', row['revision']).execute().data or []
    if not saved:
        return jsonify(success=False, error='其他人已修改此 BOM，请刷新后重试'), 409
    saved[0].pop('source_snapshot', None)
    return jsonify(success=True, item=saved[0])
