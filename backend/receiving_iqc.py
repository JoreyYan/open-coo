"""Warehouse receiving creates a pending IQC only; no inventory writes."""
import math
from uuid import UUID
from flask import jsonify
from batch_number import validate_number


def positive_qty(value):
    try:
        qty = float(value)
    except (ValueError, TypeError):
        raise ValueError('送检数量必须为有效数字') from None
    if not math.isfinite(qty) or qty <= 0:
        raise ValueError('送检数量必须大于 0')
    return qty


def receiving_context(data):
    number = validate_number(data.get('batch_number'))
    qty = positive_qty(data.get('qty'))
    price = float(data.get('unit_price') or 0)
    if not math.isfinite(price) or price < 0:
        raise ValueError('单价必须为有效的非负数')
    date = int(data.get('receive_date_ms') or 0)
    if date <= 0:
        raise ValueError('请填写收货日期')
    return {**{k: str(data.get(k) or '').strip() for k in (
        'purchase_order_id', 'line_key', 'material_record_id', 'receiver_name',
        'batch_remark', 'remark', 'shelf_location')},
        'batch_number': number, 'qty': qty, 'unit_price': price,
        'receive_date_ms': date, 'source': 'warehouse_receiving',
        'iqc_files': [str(u).strip() for u in data.get('iqc_files', []) if str(u).strip()]}


def create_receiving_iqc(data):
    from iqc_api import _sb, _std_snapshot, _with_iqc_no
    from inbound_api import list_purchase_orders, _get_token, _ensure_batch_number_unused
    try:
        rid = str(UUID(str(data.get('request_id') or '')))
        ctx = receiving_context(data)
    except (ValueError, TypeError, OverflowError) as e:
        return jsonify(success=False, error=str(e) or '收货信息格式错误'), 400
    try:
        sb = _sb()
        # Explicit column read: never silently discard receiving metadata on an old schema.
        prior = sb.table('iqc_inspection').select('id,iqc_no,status,receiving_context').eq('id', rid).execute().data or []
        if prior:
            if prior[0].get('receiving_context') != ctx:
                return jsonify(success=False, error='这次送检已经提交，请在 IQC 列表核对，勿重复提交或修改重试'), 409
            return jsonify(success=True, inspection=prior[0], replayed=True)
        response = list_purchase_orders()
        if isinstance(response, tuple):
            return response
        result = response.get_json()
        if not result.get('success'):
            return response
        order = next((o for o in result['orders'] if o['line_key'] == ctx['line_key']
                      and o['record_id'] == ctx['purchase_order_id']), None)
        if not order:
            raise ValueError('采购单或物料行已不可收货，请刷新后重新选择')
        if ctx['material_record_id'] != order['material_record_id']:
            raise ValueError('物料与采购单不一致')
        if not order.get('material_code'):
            raise ValueError('采购物料缺少 ZB 编码，请先补全档案再送检')
        if ctx['qty'] > float(order['qty_remain']):
            raise ValueError('送检数量超过采购剩余数量')
        token = _get_token()
        if not token:
            raise RuntimeError('Cannot verify existing receipt numbers')
        _ensure_batch_number_unused(ctx['batch_number'], token)
        row = {'id': rid, 'status': '待检', 'po_record_id': order['record_id'],
               'po_no': order['order_no'], 'supplier_name': order['supplier'],
               'material': order['material'], 'material_code': order['material_code'],
               'qty': ctx['qty'], 'receiving_context': ctx,
               'note': f"仓库收货送检；入库批号 {ctx['batch_number']}；收货人 {ctx['receiver_name']}；{ctx['remark']}",
               'files': [{'title': '收货随附资料', 'file_url': u} for u in ctx['iqc_files']]}
        snap = _std_snapshot(sb, order['material_code'], ctx['qty'])
        if snap:
            row.update(snap)
        _with_iqc_no(sb, row)
        try:
            saved = sb.table('iqc_inspection').insert(row).execute().data
        except Exception:
            # Lost response/concurrent retry: primary key guarantees at most one inspection.
            saved = sb.table('iqc_inspection').select('*').eq('id', rid).execute().data
            if not saved or saved[0].get('receiving_context') != ctx:
                raise
        return jsonify(success=True, inspection=saved[0])
    except ValueError as e:
        return jsonify(success=False, error=str(e)), 400
    except Exception as e:
        if '23505' in str(e) or 'duplicate key' in str(e):
            return jsonify(success=False, error='该批号已送检，请到 IQC 列表核对，勿重复提交'), 409
        if 'receiving_context' in str(e):
            return jsonify(success=False, error='请先由负责人执行 receiving_context.sql 数据库变更，再提交送检'), 503
        return jsonify(success=False, error='送检未确认成功，请保持当前表单重试或到 IQC 列表核对'), 503


def validate_iqc_receipt(data):
    """Check the actual inspection, never accept an uploaded file as inspection approval."""
    from iqc_api import _sb
    try:
        rid = str(UUID(str(data.get('iqc_id') or '')))
    except (ValueError, TypeError):
        raise ValueError('请先提交 IQC 来料检验，检验完成后从 IQC 入库') from None
    rows = _sb().table('iqc_inspection').select('*').eq('id', rid).execute().data or []
    if not rows or rows[0].get('status') != '已完成':
        raise ValueError('IQC 尚未检验完成或已入库，不能入库')
    insp = rows[0]
    qty = positive_qty(data.get('qty'))
    remaining = float(insp.get('accepted_qty') or 0) - float(insp.get('inbounded_qty') or 0)
    if qty > remaining:
        raise ValueError('本次入库数量超过 IQC 剩余允收数量')
    if data.get('purchase_order_id') != insp.get('po_record_id'):
        raise ValueError('入库采购单与 IQC 检验单不一致')
    ctx = insp.get('receiving_context') or {}
    if ctx and (data.get('line_key') != ctx.get('line_key') or
                (data.get('material_record_id') or '') != ctx.get('material_record_id')):
        raise ValueError('入库物料与送检物料不一致')
    return insp


def receive_after_iqc(data, write_stock):
    """Manual receiving: serialize stock creation; an uncertain write stays locked for reconciliation."""
    from iqc_api import _sb
    try:
        rid = str(UUID(str(data.get('iqc_id') or '')))
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', rid).execute().data or []
        ctx = (rows[0].get('receiving_context') or {}) if rows else {}
        full = bool(rows and rows[0].get('inspection_kind') == 'full')
        full_actor = None
        if full:
            from iqc_api import _pd_import_actor
            full_actor = _pd_import_actor()
            if not full_actor:
                return jsonify(success=False, error='请登录ERP后办理全检入库'), 401
        request_id = str(data.get('receipt_request_id') or '')
        last = ctx.get('last_receipt') or {}
        if request_id and last.get('request_id') == request_id:
            return jsonify(last['response'])
        insp = validate_iqc_receipt(data)
        if full:
            if not ctx:
                ctx = {'source': 'full_inspection', 'purchase_order_id': data.get('purchase_order_id'),
                       'line_key': data.get('line_key'), 'material_record_id': data.get('material_record_id')}
        if not ctx and not full:
            return write_stock()  # Preserve existing ASN closure flow.
        UUID(request_id)
        from inbound_api import _get_token, _ensure_batch_number_unused, _require_iqc
        from batch_number import prepare_inbound
        prepare_inbound(dict(data))
        _, err = _require_iqc(data)
        if err:
            return err
        token = _get_token()
        if not token:
            raise RuntimeError('Cannot verify receipt number')
        _ensure_batch_number_unused(data['batch_number'], token)
        qty = positive_qty(data.get('qty'))
        previous = insp.get('inbounded_qty')
        claimed_ctx = {**ctx, 'inbound_attempt': {'request_id': request_id, 'qty': qty}}
        query = sb.table('iqc_inspection').update({'status': '入库处理中', 'receiving_context': claimed_ctx}).eq('id', rid).eq('status', '已完成')
        query = query.is_('inbounded_qty', 'null') if previous is None else query.eq('inbounded_qty', previous)
        if not query.execute().data:
            return jsonify(success=False, error='该检验单正在入库或状态已变化，请刷新核对'), 409
    except (ValueError, TypeError) as e:
        return jsonify(success=False, error=str(e) or '请从 IQC 入库重新选择检验单'), 400
    except Exception:
        return jsonify(success=False, error='IQC 状态核验失败，请稍后重试'), 503
    # No automatic unlock on failure: a network error may occur AFTER a stock write.
    try:
        response = write_stock()
        resp = response[0] if isinstance(response, tuple) else response
        result = resp.get_json()
        if not result.get('success'):
            return jsonify(success=False, error=(result.get('error') or '入库失败') + '；该 IQC 已锁定，请核对库存后处理，勿重复入库'), 409
        done = float(previous or 0) + qty
        status = '已入库' if done + float(insp.get('rejected_qty') or 0) >= float(insp.get('qty') or 0) - 1e-6 else '已完成'
        result['iqc_marked'] = True
        if full:
            receipt = sb.rpc('complete_full_inspection_receipt', {
                'p_id': rid, 'p_request_id': request_id, 'p_actor': full_actor,
                'p_qty': qty, 'p_response': result}).execute().data
            if not isinstance(receipt, dict) or receipt.get('success') is not True:
                raise RuntimeError('Full inspection stock receipt is unconfirmed')
            return jsonify(receipt['response'])
        final_ctx = {**ctx, 'last_receipt': {'request_id': request_id, 'response': result}}
        saved = sb.table('iqc_inspection').update({'status': status, 'inbounded_qty': done, 'receiving_context': final_ctx}).eq('id', rid).eq('status', '入库处理中').execute().data
        if not saved:
            raise RuntimeError('IQC closure failed')
        return jsonify(result)
    except Exception:
        return jsonify(success=False, error='入库结果待核对，该 IQC 已锁定以防重复入库，请联系管理员核对库存'), 503
