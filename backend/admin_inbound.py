"""Explicit, authenticated owner-only exception to the IQC receiving workflow."""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
from datetime import datetime, timezone
from flask import jsonify
from receiving_iqc import receiving_context
from ww_kitting_api import actor

DIRECT_INBOUND_OWNER = site_config.get('DIRECT_INBOUND_OWNER')


def direct_capability():
    try:
        return jsonify(success=True, allowed=actor().strip().lower() == DIRECT_INBOUND_OWNER)
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 401
    except Exception:
        return jsonify(success=False, error='身份服务暂不可用'), 503


def direct_inbound(data, write_stock):
    # Never trust localStorage, caller-supplied email, roles, or flags.
    try:
        email = actor().strip().lower()
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 401
    except Exception:
        return jsonify(success=False, error='身份服务暂不可用'), 503
    if email != DIRECT_INBOUND_OWNER:
        return jsonify(success=False, error='仅指定账号可使用管理员直接入库'), 403
    try:
        reason = str(data.get('direct_reason') or '').strip()
        if not reason or len(reason) > 120:
            raise ValueError('请填写直接入库原因，最多120字')
        ctx = receiving_context(data)
        if not ctx['purchase_order_id'] or not ctx['line_key']:
            raise ValueError('管理员直接入库必须关联采购单及物料行')
        if data.get('iqc_id'):
            raise ValueError('已关联 IQC 的记录请走从 IQC 入库')
        from inbound_api import list_purchase_orders
        response = list_purchase_orders()
        if isinstance(response, tuple):
            return response
        result = response.get_json()
        if not result.get('success'):
            return response
        order = next((o for o in result['orders'] if o['record_id'] == ctx['purchase_order_id'] and o['line_key'] == ctx['line_key']), None)
        if not order or order['material_record_id'] != ctx['material_record_id']:
            raise ValueError('采购单或物料已不可入库，请刷新后重新选择')
        if ctx['qty'] > float(order['qty_remain']):
            raise ValueError('直接入库数量不能超过采购剩余数量')
        # Do not receive a batch that is already queued for inspection through this exception.
        from iqc_api import _sb
        pending = _sb().table('iqc_inspection').select('id').eq('receiving_context->>batch_number', ctx['batch_number']).neq('status', '已作废').limit(1).execute().data
        if pending:
            raise ValueError('该批号已送 IQC，请从 IQC 入库，勿重复直接入库')
        stamp = datetime.now(timezone.utc).isoformat()
        audit = f'[管理员直接入库] 操作人:{email} 时间:{stamp} 原因:{reason}'
        if ctx['iqc_files']:
            ctx['remark'] += ' [随货资料] ' + ' '.join(ctx['iqc_files'])
        payload = {**ctx, 'with_qc': False, 'allow_duplicate': False,
                   'line_no': order.get('line_no', 1),
                   'remark': audit + (' · ' + ctx['remark'] if ctx['remark'] else ''),
                   'batch_remark': audit + (' · ' + ctx['batch_remark'] if ctx['batch_remark'] else '')}
        return write_stock(data=payload, verified_admin=email)
    except (ValueError, TypeError, OverflowError) as e:
        return jsonify(success=False, error=str(e)), 400
    except Exception:
        return jsonify(success=False, error='直接入库结果未确认，请先核对入库记录，勿重复提交'), 503
