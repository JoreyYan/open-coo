# -*- coding: utf-8 -*-
"""Periodic read-only Kingdee Cloud scanner, SOAI md_material synchronizer, and anomaly impulse emitter.

Safety rules:
1. 100% physical read-only toward Kingdee OpenAPI (all Kingdee queries delegate to `kingdee_tools`).
2. Writes ONLY go from Kingdee `bd_material` (8-digit formal codes) -> SOAI Supabase `md_material`
   using `ignore-duplicates` so human-curated ERP fields (`maker`, `project`, `note`, `legacy_name`)
   are never overwritten, while newly added Kingdee 8-digit materials and enable/disable flips stay in sync.
3. Throttled via `cursors['kingdee_scan_at']` (default every 30 minutes) and fail-isolated so transient
   external Kingdee gateway blips never disrupt factory real-time stream invariants.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re

import requests

import kingdee_tools
import store

_CN = timezone(timedelta(hours=8))
_KD8_RE = re.compile(r'^\d{8}$')
_CHUNK_SIZE = 100


class _SystemFinancialActor:
    """Internal system actor used only inside periodic background anomaly scanning."""
    financial = True


def _parse_ts(val):
    s = str(val or '').strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _hash_part(items):
    raw = '|'.join(str(x) for x in items)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def _kingdee_configured():
    return all(
        (os.getenv(k) or '').strip()
        for k in (
            'KINGDEE_BASE_URL',
            'KINGDEE_CLIENT_ID',
            'KINGDEE_CLIENT_SECRET',
            'KINGDEE_IDENTITY',
            'KINGDEE_USERNAME',
            'KINGDEE_ACCOUNT_ID',
        )
    )


def _combine_description(item):
    modelnum = (item.get('modelnum') or '').strip()
    desc = (item.get('description') or '').strip()
    group_name = (item.get('group_name') or '').strip()
    parts = []
    if modelnum:
        parts.append(modelnum)
    if desc and desc not in modelnum and modelnum not in desc:
        parts.append(desc)
    elif desc and not modelnum:
        parts.append(desc)
    if not parts and group_name:
        parts.append(group_name)
    return ' | '.join(parts) if parts else None


def sync_materials_to_soai(kd_index=None):
    """Sync missing 8-digit formal materials and enable/disable state from Kingdee bd_material -> SOAI md_material."""
    if not store.ok():
        return {'ok': False, 'reason': 'store_not_configured', 'inserted': 0, 'updated_disabled': 0, 'skipped_non_8digit': 0}
    if kd_index is None:
        if not _kingdee_configured():
            return {'ok': False, 'reason': 'kingdee_not_configured', 'inserted': 0, 'updated_disabled': 0, 'skipped_non_8digit': 0}
        kingdee_tools.clear_cache()
        kd_index = kingdee_tools._load_material_index()

    kd_mats = kd_index.get('by_number') or {}
    md_mats = kd_index.get('md_by_code') or {}

    to_insert = []
    to_patch_disabled = []
    skipped_non_8digit = 0

    for code, item in sorted(kd_mats.items()):
        if not _KD8_RE.match(code):
            skipped_non_8digit += 1
            continue
        kd_disabled = not bool(item.get('enabled', True))
        if code not in md_mats:
            to_insert.append({
                'code': code,
                'name': (item.get('name') or code).strip() or code,
                'description': _combine_description(item),
                'unit': (item.get('unit') or '').strip() or None,
                'legacy_name': (item.get('oldnumber') or '').strip() or None,
                'disabled': kd_disabled,
                'source': 'kingdee-sync',
                'created_by': 'kingdee-sync',
                'updated_by': 'kingdee-sync',
            })
        else:
            erp_disabled = bool(md_mats[code].get('erp_disabled'))
            if kd_disabled != erp_disabled:
                to_patch_disabled.append((code, kd_disabled))

    inserted_codes = []
    for i in range(0, len(to_insert), _CHUNK_SIZE):
        chunk = to_insert[i:i + _CHUNK_SIZE]
        resp = requests.post(
            f'{store.URL}/rest/v1/md_material?on_conflict=code',
            headers=store._h({'Prefer': 'resolution=ignore-duplicates,return=representation'}),
            data=json.dumps(chunk, ensure_ascii=False).encode('utf-8'),
            timeout=30,
        )
        if resp.status_code >= 300:
            raise RuntimeError(f'md_material sync insert {resp.status_code}: {resp.text[:200]}')
        rows = resp.json() if resp.text.strip() else []
        if isinstance(rows, list):
            inserted_codes.extend(str(r.get('code') or '') for r in rows if r.get('code'))

    now_iso = datetime.now(timezone.utc).isoformat()
    updated_codes = []
    for code, kd_disabled in to_patch_disabled:
        payload = {
            'disabled': kd_disabled,
            'disabled_at': now_iso if kd_disabled else None,
            'disabled_by': 'kingdee-sync' if kd_disabled else None,
            'updated_by': 'kingdee-sync',
        }
        resp = requests.patch(
            f'{store.URL}/rest/v1/md_material',
            params={'code': f'eq.{code}'},
            headers=store._h({'Prefer': 'return=representation'}),
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            timeout=30,
        )
        if resp.status_code >= 300:
            raise RuntimeError(f'md_material sync patch {resp.status_code}: {resp.text[:200]}')
        updated_codes.append(code)

    if inserted_codes or updated_codes:
        kingdee_tools.clear_cache()

    return {
        'ok': True,
        'inserted': len(inserted_codes),
        'inserted_codes': inserted_codes[:50],
        'updated_disabled': len(updated_codes),
        'updated_codes': updated_codes[:30],
        'skipped_non_8digit': skipped_non_8digit,
    }


def periodic_scan(cursors, now=None):
    """Run 30-min throttled Kingdee -> SOAI material sync and emit deduplicated cross-system anomaly impulses."""
    if not store.ok() or not _kingdee_configured():
        return {'ran': False, 'impulses': []}

    now = now or datetime.now(timezone.utc)
    now_cn = now.astimezone(_CN)
    interval_sec = max(300, int(os.getenv('SOAI_KINGDEE_SCAN_INTERVAL_SEC', '1800')))

    last_dt = _parse_ts(cursors.get('kingdee_scan_at'))
    if last_dt and (now - last_dt).total_seconds() < interval_sec:
        return {'ran': False, 'impulses': []}

    err_dt = _parse_ts(cursors.get('kingdee_scan_error_at'))
    if err_dt and (now - err_dt).total_seconds() < 300:
        return {'ran': False, 'impulses': []}

    try:
        sync_res = sync_materials_to_soai()
        audit = kingdee_tools.execute('audit_kingdee_anomalies', {'days': 180}, actor=_SystemFinancialActor())
    except Exception as exc:
        cursors['kingdee_scan_error_at'] = now.isoformat()
        return {'ran': False, 'error': str(exc)[:240], 'impulses': []}

    cursors['kingdee_scan_at'] = now.isoformat()
    cursors.pop('kingdee_scan_error_at', None)

    impulses = []
    if not (9 <= now_cn.hour <= 20):
        return {
            'ran': True,
            'synced_materials': sync_res,
            'summary': audit.get('summary') or {},
            'impulses': impulses,
        }

    # 1. Sales order sync blockers & quantity discrepancies (XSDD <-> SOAI customer orders)
    so_sync = audit.get('sales_order_sync') or {}
    missing_cpo = so_sync.get('missing_customer_po') or []
    prod_unmapped = so_sync.get('product_missing_kingdee_code') or []
    cust_unmatched = so_sync.get('customer_unmatched') or []
    qty_mismatch = so_sync.get('qty_mismatch') or []
    blocked_total = len(missing_cpo) + len(prod_unmapped) + len(cust_unmatched) + len(qty_mismatch)
    if blocked_total > 0:
        fp_tokens = sorted(
            [f"cpo:{r.get('billno')}#{r.get('seq')}" for r in missing_cpo]
            + [f"map:{r.get('billno')}#{r.get('seq')}:{r.get('kingdee_code')}" for r in prod_unmapped]
            + [f"cust:{r.get('billno')}#{r.get('seq')}" for r in cust_unmatched]
            + [f"qty:{r.get('customer_po')}:{r.get('kingdee_code')}:{r.get('kingdee_qty')}:{r.get('soai_qty')}" for r in qty_mismatch]
        )
        impulses.append({
            'kind': 'kingdee_so_sync_anomaly',
            'severity': 'high',
            'fingerprint': f'kd-so-sync:{_hash_part(fp_tokens)}',
            'title': (
                f'金蝶↔SOAI 销售订单同步阻塞/差异：{len(missing_cpo)} 行漏填客户PO号、'
                f'{len(prod_unmapped)} 行产品未绑8位料号、{len(qty_mismatch)} 组数量不一致'
            ),
            'summary': (
                f'金蝶定期巡检发现 {blocked_total} 处销售订单（XSDD）未能正常同步或对账不一致：'
                f'其中 {len(missing_cpo)} 行在金蝶销售订单备注漏填客户 PO 订单号，'
                f'{len(prod_unmapped)} 行因 SOAI 产品主档（md_product.kingdee_code）未绑定对应 8 位正式料号被拦截，'
                f'{len(cust_unmatched)} 行客户名未唯一匹配，{len(qty_mismatch)} 组两边数量不一致。'
                '请先查 list_tasks 避免重复建单，再私聊销售/订单或主数据负责人补齐客户 PO 号与产品金蝶料号映射。'
            ),
            'evidence': {
                'missing_customer_po': missing_cpo[:15],
                'product_missing_kingdee_code': prod_unmapped[:15],
                'customer_unmatched': cust_unmatched[:10],
                'qty_mismatch': qty_mismatch[:10],
                'rd_yf_sample_orders_count': len(so_sync.get('rd_yf_sample_orders') or []),
            },
        })

    # 2. Receiving / IQC / Putaway backlog inside Kingdee (CGSL -> CGRK)
    rec_anom = audit.get('receiving_iqc_anomalies') or {}
    stale_iqc = [r for r in (rec_anom.get('pending_iqc') or []) if int(r.get('age_days') or 0) >= 2]
    stale_putaway = [r for r in (rec_anom.get('qualified_not_inbounded') or []) if int(r.get('age_days') or 0) >= 1]
    unqual_hold = rec_anom.get('unqualified_hold') or []
    if stale_iqc or stale_putaway:
        fp_tokens = sorted(
            [f"iqc:{r.get('billno')}:{r.get('material_code')}:{r.get('pending_iqc_qty')}" for r in stale_iqc]
            + [f"put:{r.get('billno')}:{r.get('material_code')}:{r.get('pending_putaway_qty')}" for r in stale_putaway]
        )
        impulses.append({
            'kind': 'kingdee_cgsl_backlog',
            'severity': 'high',
            'fingerprint': f'kd-cgsl:{_hash_part(fp_tokens)}',
            'title': (
                f'金蝶收料单滞留告警：{len(stale_iqc)} 笔 IQC 超 48h 未检、'
                f'{len(stale_putaway)} 笔合格跨日未下推 CGRK 入库'
            ),
            'summary': (
                f'金蝶实账巡检检测到采购收料单（CGSL）存在滞留：{len(stale_iqc)} 笔收料超 2 天仍停在「待检」，'
                f'{len(stale_putaway)} 笔检验合格跨日未下推采购入库单（CGRK）'
                f'（另有当日待下推 {len(rec_anom.get("qualified_not_inbounded") or []) - len(stale_putaway)} 笔、'
                f'收料判退记录 {len(unqual_hold)} 笔）。请核对既有任务并私聊品质/仓库推进金蝶过账闭环。'
            ),
            'evidence': {
                'stale_pending_iqc': stale_iqc[:15],
                'qualified_not_inbounded': (rec_anom.get('qualified_not_inbounded') or [])[:15],
                'unqualified_hold': unqual_hold[:10],
            },
        })

    # 3. Kingdee Purchase Order real overdue delivery (excluding default biz_date == deliver_date pseudo-due)
    po_anom = audit.get('purchase_order_anomalies') or {}
    real_overdue = po_anom.get('real_overdue_lines') or []
    if real_overdue:
        fp_tokens = sorted(
            f"{r.get('billno')}:{r.get('material_code')}:{r.get('deliver_date')}"
            for r in real_overdue
        )
        impulses.append({
            'kind': 'kingdee_po_overdue',
            'severity': 'medium',
            'fingerprint': f'kd-po-overdue:{_hash_part(fp_tokens)}',
            'title': f'金蝶采购订单真实交期逾期：{len(real_overdue)} 行已填承诺交期的 CGDD 逾期未入库完结',
            'summary': (
                f'金蝶实账巡检发现 {len(real_overdue)} 行已明确填写非录单日交期的采购订单（CGDD）已逾期仍未入库完结'
                f'（另有 {len(po_anom.get("default_bizdate_due_lines") or [])} 行属于录单未改默认当天伪交期）。'
                '请核对采购在途与排产需求，必要时私聊采购确认真实到货日并在金蝶更新交期。'
            ),
            'evidence': {
                'real_overdue_lines': real_overdue[:15],
                'default_bizdate_due_count': len(po_anom.get('default_bizdate_due_lines') or []),
                'received_not_inbounded_lines': (po_anom.get('received_not_inbounded_lines') or [])[:10],
            },
        })

    return {
        'ran': True,
        'synced_materials': sync_res,
        'summary': audit.get('summary') or {},
        'impulses': impulses,
    }
