"""Read warehouse balances through the same endpoint as ERP's current inventory page."""
import math
import erp

TOOLS = [{
    'name': 'get_inventory',
    'description': ('查询物料/子件当前在库、量产库存、研发库存、库位和入库批次，使用ERP实时库存页面同一接口。'
                    '已知ZB料号优先填material_code精确查询；名称不清楚先keyword检索实际库存物料。'
                    '仓库结存与采购在途、返修欠料、交付计划成品stock不同，不能混算。'
                    '未匹配到登记批次不等于实物为零，查询失败不等于没有库存。不需要让用户代查或先问同事。'),
    'input_schema': {'type': 'object', 'properties': {
        'material_code': {'type': 'string', 'minLength': 1, 'maxLength': 100},
        'keyword': {'type': 'string', 'minLength': 1, 'maxLength': 100},
    }, 'anyOf': [{'required': ['material_code']}, {'required': ['keyword']}]},
}]
NAMES = {t['name'] for t in TOOLS}


def execute(name, args):
    """Return filtered warehouse facts without exposing arbitrary outbound/private fields."""
    if name != 'get_inventory':
        raise ValueError('未登记的库存工具')
    params = {k: args[k].strip() for k in ('material_code', 'keyword') if args.get(k, '').strip()}
    if not params:
        raise ValueError('请提供准确物料料号或库存名称关键词')
    if params.get('material_code'):
        params['material_code'] = params['material_code'].upper()
    data = erp.get('/api/erp/inventory/current', params, timeout=180)
    if (not isinstance(data, dict) or data.get('success') is not True or data.get('complete') is not True
            or data.get('source') != 'current_inventory' or not isinstance(data.get('materials'), list)
            or not isinstance(data.get('summary'), dict)):
        raise RuntimeError('ERP实时库存未完整读出，不能把查询失败当作零库存')
    if any(data.get('filters', {}).get(k) != v for k, v in params.items()):
        raise RuntimeError('ERP库存筛选未生效，不能返回其他物料的结存')
    materials = data['materials']
    if params.get('material_code') and any(row.get('material_code') != params['material_code'] for row in materials):
        raise RuntimeError('库存料号未精确匹配')
    for row in materials:
        for key in ('total_stock', 'stock_prod', 'stock_rnd'):
            if type(row.get(key)) not in (int, float) or not math.isfinite(row[key]):
                raise RuntimeError('库存数量字段不完整')
    rows = []
    for row in materials[:25]:
        batches = row.get('batches') or []
        allocations = row.get('locations') or []
        allocation_total = sum(float(location.get('qty') or 0) for location in allocations)
        location_status = ('unavailable' if not data.get('locations_complete') else
                           'unregistered' if not allocations else
                           'matched' if math.isclose(allocation_total, row['total_stock'], abs_tol=.001) else
                           'inconsistent')
        rows.append({**{k: row.get(k) for k in ('material', 'material_code', 'material_record_id',
                      'total_stock', 'stock_prod', 'stock_rnd', 'batch_count')},
                     'locations': allocations if location_status == 'matched' else None,
                     'location_status': location_status,
                     'registered_location_total': allocation_total if allocations else None,
                     'batches': [{k: b.get(k) for k in ('batch_record_id', 'batch_code', 'batch_number',
                         'supplier', 'order_no', 'receive_date_ms', 'qty_in', 'qty_out', 'qty_stock',
                         'purpose', 'is_rnd')} for b in batches[:100]],
                     'batch_details_complete': len(batches) <= 100})
    return {'success': True, 'complete': True, 'source': data['source'], 'filters': data['filters'],
            'queried_at': data.get('queried_at'), 'matched': bool(materials),
            'summary': data['summary'] if materials else None, 'materials': rows,
            'record_counts': {'matched_materials': len(materials),
                              'registered_batches': sum(len(row.get('batches') or []) for row in materials),
                              'positive_stock_batches': sum(b.get('qty_stock', 0) > 0 for row in materials for b in row.get('batches') or [])},
            'details_complete': len(materials) <= 25 and all(len(m.get('batches') or []) <= 100 for m in materials),
            'locations_complete': data.get('locations_complete', False),
            'note': 'ERP仓库账面在库，不含采购在途和欠料；量产库存与研发库存分别报告。material_count是物料种类，不是批次数；批次看registered_batches与positive_stock_batches。location_status=inconsistent表示旧库位分配与当前结存不符，不能把分配当作当前库存分布。unregistered/unavailable分别表示未登记/暂未取得，不代表没有实物库位。未匹配批次不等于实物为零。数量单位沿用仓库登记，不猜测片/套。'}
