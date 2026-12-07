# -*- coding: utf-8 -*-
"""供应商主数据(对账基础):飞书供应商表 → Supabase supplier_profile 镜像。
付款方式是对账的关键字段:款到发货 / 货到付款 / 预付款 / 月结N天。
ERP页面可改付款条款 → 双写回飞书(备注格式统一)。"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
from datetime import datetime, timezone, timedelta

import requests
from flask import Blueprint, request, jsonify

supmaster_bp = Blueprint('supmaster', __name__)
_CN = timezone(timedelta(hours=8))
_APP = site_config.get('ERP_APP_TOKEN')
_SUPPLIER_T = site_config.get('SUPPLIER_TABLE_ID')


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _token():
    r = requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                      json={'app_id': os.getenv('FEISHU_APP_ID'),
                            'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15)
    return r.json().get('tenant_access_token')


def _txt(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return ','.join((x.get('text') or x.get('name') or '') if isinstance(x, dict) else str(x) for x in v)
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    return str(v)


def _parse_payment(s):
    """'月结30天'→('月结',30); '款到发货'→('款到发货',None)"""
    s = (s or '').strip()
    m = re.search(r'月结\s*(\d+)\s*天', s)
    if m:
        return '月结', int(m.group(1))
    if s in ('款到发货', '货到付款', '预付款'):
        return s, None
    return (s or None), None


def sync_suppliers():
    """飞书供应商表 → supplier_profile 全量upsert。返回条数。"""
    sb = _sb()
    token = _token()
    out, pt = [], None
    while True:
        p = {'page_size': 500}
        if pt:
            p['page_token'] = pt
        d = requests.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_SUPPLIER_T}/records',
                         headers={'Authorization': f'Bearer {token}'}, params=p, timeout=60).json().get('data') or {}
        out.extend(d.get('items') or [])
        if not d.get('has_more'):
            break
        pt = d.get('page_token')
        if not pt:
            break
    rows = []
    for r in out:
        f = r.get('fields') or {}
        name = _txt(f.get('供应商厂家')) or _txt(f.get('供应商厂家名称'))
        if not name.strip():
            continue
        method, days = _parse_payment(_txt(f.get('付款方式')))
        rows.append({
            'feishu_record_id': r['record_id'],
            'name': name.strip(),
            'code': _txt(f.get('供应商代码')).strip() or None,
            'category': _txt(f.get('供应商类别')).strip() or None,
            'payment_method': method,
            'monthly_days': days,
            'contact': _txt(f.get('联系人')).strip() or None,
            'phone': _txt(f.get('电话')).strip() or None,
            'email': _txt(f.get('邮箱')).strip() or None,
            'synced_at': datetime.now(_CN).isoformat(),
        })
    for i in range(0, len(rows), 100):
        sb.table('supplier_profile').upsert(rows[i:i + 100], on_conflict='feishu_record_id').execute()
    # 没有联系人的供应商:用飞书上的那一个播种为默认联系人
    try:
        have = {c['supplier_record_id'] for c in
                sb.table('supplier_contact').select('supplier_record_id').execute().data or []}
        seeds = [{'supplier_record_id': r['feishu_record_id'], 'name': r['contact'],
                  'phone': r.get('phone'), 'email': r.get('email'), 'is_default': True}
                 for r in rows if r.get('contact') and r['feishu_record_id'] not in have]
        for i in range(0, len(seeds), 100):
            sb.table('supplier_contact').insert(seeds[i:i + 100]).execute()
    except Exception:
        pass   # supplier_contact表未建时跳过
    return len(rows)


@supmaster_bp.route('/api/erp/suppliers/sync', methods=['POST'])
def suppliers_sync():
    try:
        n = sync_suppliers()
        return jsonify({'success': True, 'count': n})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@supmaster_bp.route('/api/erp/suppliers', methods=['GET'])
def suppliers_list():
    try:
        rows = _sb().table('supplier_profile').select('*').order('code').execute().data or []
        return jsonify({'success': True, 'items': rows})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _validate_payment(method, days):
    if method not in ('款到发货', '货到付款', '预付款', '月结'):
        return None, None, '付款方式须为 款到发货/货到付款/预付款/月结'
    if method == '月结':
        try:
            days = int(days)
            if days <= 0:
                raise ValueError
        except (ValueError, TypeError):
            return None, None, '月结必须填天数(如30)'
    else:
        days = None
    return method, days, None


@supmaster_bp.route('/api/erp/suppliers/<rid>/update', methods=['POST'])
def suppliers_update(rid):
    """整体编辑:名称/代码/类别/付款条款。经 md_write 写主数据(现在:先写飞书,再刷镜像和正式表),
    md_write 写成功后同步 supplier_profile。飞书写失败就整体报错,两边都不改。
    (ERP 供应商页已改用 /api/erp/master/supplier;这个旧入口留给可能还在调它的地方。)
    body: {name?, code?, category?, payment_method, monthly_days, by}"""
    d = request.get_json() or {}
    method, days, err = _validate_payment(str(d.get('payment_method') or '').strip(),
                                          d.get('monthly_days'))
    if err:
        return jsonify({'success': False, 'error': err}), 400
    values = {'payment_method': method, 'monthly_days': days}
    for key in ('name', 'code', 'category'):
        v = d.get(key)
        if v is not None and str(v).strip():
            values[key] = str(v).strip()
    import md_write
    try:
        res = md_write.update('供应商建档', rid, values, actor=str(d.get('by') or '').strip(), via='supplier-page')
    except md_write.MdWriteError as e:
        return jsonify({'success': False, 'error': str(e)}), e.status
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
    # 对账档案 supplier_profile 由 md_write 写完后一并对齐(md_write._after_write)
    return jsonify({'success': True, 'feishu_synced': res['feishu']['synced'], 'warning': res.get('warning')})


@supmaster_bp.route('/api/erp/suppliers/create', methods=['POST'])
def suppliers_create():
    """新增供应商:经 md_write 建主数据(飞书副本 + 正式表,重名会拦);对账档案 supplier_profile
    和默认联系人由 md_write 写完后一并补上(md_write._after_write)。
    body: {name*, code, category, payment_method*, monthly_days, contact_name, contact_phone, contact_email, by}"""
    d = request.get_json() or {}
    name = str(d.get('name') or '').strip()
    if not name:
        return jsonify({'success': False, 'error': '缺少供应商名称'}), 400
    method, days, err = _validate_payment(str(d.get('payment_method') or '款到发货').strip(),
                                          d.get('monthly_days'))
    if err:
        return jsonify({'success': False, 'error': err}), 400
    values = {'name': name, 'payment_method': method, 'monthly_days': days}
    for key, src in (('code', 'code'), ('category', 'category'), ('contact', 'contact_name'),
                     ('phone', 'contact_phone'), ('email', 'contact_email')):
        if str(d.get(src) or '').strip():
            values[key] = str(d[src]).strip()
    import md_write
    try:
        res = md_write.create('供应商建档', values, actor=str(d.get('by') or '').strip(), via='supplier-page')
    except md_write.MdWriteError as e:
        return jsonify({'success': False, 'error': str(e)}), e.status
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
    return jsonify({'success': True, 'feishu_record_id': res['id']})


# ---------- 联系人(多个,存Supabase;默认联系人同步回飞书) ----------

@supmaster_bp.route('/api/erp/suppliers/<rid>/contacts', methods=['GET'])
def contacts_list(rid):
    try:
        rows = _sb().table('supplier_contact').select('*') \
            .eq('supplier_record_id', rid).order('created_at').execute().data or []
        return jsonify({'success': True, 'items': rows})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _push_default_to_feishu(sb, rid):
    """把默认联系人写回主数据(联系人/电话/邮箱,经 md_write)+ supplier_profile"""
    rows = sb.table('supplier_contact').select('*').eq('supplier_record_id', rid)         .eq('is_default', True).limit(1).execute().data or []
    c = rows[0] if rows else None
    if not c:
        return False
    sb.table('supplier_profile').update({
        'contact': c['name'], 'phone': c.get('phone'), 'email': c.get('email'),
    }).eq('feishu_record_id', rid).execute()
    values = {'contact': c['name']}
    if c.get('phone'):
        values['phone'] = c['phone']
    if c.get('email'):
        values['email'] = c['email']
    import md_write
    try:
        return md_write.update('供应商建档', rid, values, via='supplier-contact')['feishu']['synced']
    except Exception:
        import traceback; traceback.print_exc()
        return False


@supmaster_bp.route('/api/erp/suppliers/<rid>/contacts/add', methods=['POST'])
def contacts_add(rid):
    """加联系人。body: {name*, phone, email, role, is_default}"""
    d = request.get_json() or {}
    name = str(d.get('name') or '').strip()
    if not name:
        return jsonify({'success': False, 'error': '缺少姓名'}), 400
    try:
        sb = _sb()
        existing = sb.table('supplier_contact').select('id').eq('supplier_record_id', rid).execute().data or []
        make_default = bool(d.get('is_default')) or not existing   # 第一个自动默认
        if make_default:
            sb.table('supplier_contact').update({'is_default': False}) \
                .eq('supplier_record_id', rid).execute()
        sb.table('supplier_contact').insert({
            'supplier_record_id': rid, 'name': name,
            'phone': str(d.get('phone') or '').strip() or None,
            'email': str(d.get('email') or '').strip() or None,
            'role': str(d.get('role') or '').strip() or None,
            'is_default': make_default,
        }).execute()
        synced = _push_default_to_feishu(sb, rid) if make_default else None
        return jsonify({'success': True, 'feishu_synced': synced})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@supmaster_bp.route('/api/erp/suppliers/<rid>/contacts/<cid>/set-default', methods=['POST'])
def contacts_set_default(rid, cid):
    try:
        sb = _sb()
        sb.table('supplier_contact').update({'is_default': False}).eq('supplier_record_id', rid).execute()
        sb.table('supplier_contact').update({'is_default': True}).eq('id', cid).execute()
        synced = _push_default_to_feishu(sb, rid)
        return jsonify({'success': True, 'feishu_synced': synced})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@supmaster_bp.route('/api/erp/suppliers/<rid>/contacts/<cid>/delete', methods=['POST'])
def contacts_delete(rid, cid):
    try:
        sb = _sb()
        rows = sb.table('supplier_contact').select('is_default').eq('id', cid).execute().data or []
        was_default = bool(rows and rows[0].get('is_default'))
        sb.table('supplier_contact').delete().eq('id', cid).execute()
        if was_default:
            # 剩下的第一个顶上默认
            rest = sb.table('supplier_contact').select('id').eq('supplier_record_id', rid) \
                .order('created_at').limit(1).execute().data or []
            if rest:
                sb.table('supplier_contact').update({'is_default': True}).eq('id', rest[0]['id']).execute()
                _push_default_to_feishu(sb, rid)
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
