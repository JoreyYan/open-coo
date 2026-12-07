"""Read customer dispatches and sales invoices through existing ERP GET endpoints."""
from datetime import date, datetime, timezone, timedelta
import erp

_PAGE = {'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 50}}
_FILTERS = {key: {'type': 'string', 'minLength': 1, 'maxLength': 100} for key in ('customer', 'keyword', 'since', 'until')}
TOOLS = [
    {'name': 'get_customer_shipments',
     'description': '查询我们发给客户的出货/出库记录，含出库单号、客户、日期、产品、数量、仓库批次、批号、物流单号及关联INVOICE。回答最近出货哪批、某产品出货记录时先查此工具，不用供应商ASN或交付计划替代。默认排除撤销，日期按北京时间，按出库日期倒序；items_preview不完整时用get_customer_shipment继续读明细。登记不代表客户签收。',
     'input_schema': {'type': 'object', 'properties': {**_FILTERS, **_PAGE, 'include_revoked': {'type': 'boolean'}}}},
    {'name': 'get_customer_shipment',
     'description': '按get_customer_shipments返回的准确出库单号，分页读取该单全部产品、数量和批次明细；撤销记录会明确标识。仅查询用途为出货的单，不把委外发料或供应商来料当客户出货。',
     'input_schema': {'type': 'object', 'properties': {'outbound_no': {'type': 'string', 'minLength': 1, 'maxLength': 100}, **_PAGE}, 'required': ['outbound_no']}},
    {'name': 'get_sales_invoices',
     'description': '查询销售INVOICE/PL出货单，含单号、客户、日期、总数量、关联出库单、出货阶段及运输方式。keyword可搜INVOICE号或出库单号。与出库记录是同一业务的不同单据，不能相加计出货量；未关联出库的历史INVOICE不能据此推断批次或签收。要查产品批次用get_customer_shipments。',
     'input_schema': {'type': 'object', 'properties': {**_FILTERS, **_PAGE, 'include_revoked': {'type': 'boolean'}}}},
]
NAMES = {tool['name'] for tool in TOOLS}
_NOTE = '仅为 ERP 登记事实，不等于客户已签收；销售 INVOICE 与关联出库记录不可重复累计。批次为空表示原记录未登记，不得猜测。'


def _filters(args):
    """Validate dates and pagination before any ERP request."""
    offset, limit = args.get('offset', 0), args.get('limit', 10)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError('分页要求 offset>=0，limit 为 1 到 50')
    dates = {}
    for key in ('since', 'until'):
        if args.get(key):
            dates[key] = date.fromisoformat(args[key]).isoformat()
            if dates[key] != args[key]:
                raise ValueError('日期请用 YYYY-MM-DD 北京时间')
    if dates.get('since') and dates.get('until') and dates['since'] > dates['until']:
        raise ValueError('截止日期不能早于开始日期')
    return dates


def _get(path, field):
    """Provider errors remain failures, never a successful empty shipment search."""
    data = erp.get(path, timeout=180)
    if not isinstance(data, dict) or data.get('success') is not True or not isinstance(data.get(field), list):
        raise RuntimeError('ERP 出货查询失败或格式异常，不能据此断言没有出货记录')
    return data


def _date(value):
    if value is None or value == '':
        return None
    return datetime.fromtimestamp(float(value) / 1000, timezone(timedelta(hours=8))).date().isoformat()


def _lines(rows):
    """Project only product/batch facts, excluding arbitrary private fields and file credentials."""
    return [{key: row.get(key) for key in ('name', 'material_no', 'batch_code', 'batch_number', 'service', 'qty')} for row in rows]


def _outbound(row, links_complete):
    return {'outbound_no': row.get('order_no'), 'date': _date(row.get('date_ms')), 'customer': row.get('customer'),
            'total_qty': row.get('total_qty'), 'line_count': len(row.get('items') or []),
            'tracking_no': row.get('tracking_no'), 'related_order': row.get('related_order'),
            'is_revoked': bool(row.get('is_revoked') or '[已撤销]' in (row.get('remark') or '')),
            'invoice_status': row.get('invoice_status') if links_complete else None,
            'invoices': [{key: invoice.get(key) for key in ('invoice_no', 'qty')} for invoice in row.get('invoices') or []] if links_complete else None,
            'invoice_links_complete': links_complete}


def _matches(row, args, dates, text):
    if row['is_revoked'] and not args.get('include_revoked', False):
        return False
    if args.get('customer') and args['customer'].casefold() not in str(row.get('customer') or '').casefold():
        return False
    if args.get('keyword') and args['keyword'].casefold() not in text.casefold():
        return False
    return not dates or bool(row['date'] and (not dates.get('since') or row['date'] >= dates['since'])
                             and (not dates.get('until') or row['date'] <= dates['until']))


def _page(rows, args):
    offset, limit = args.get('offset', 0), args.get('limit', 10)
    return {'total': len(rows), 'offset': offset, 'items': rows[offset:offset + limit],
            'next_offset': offset + limit if offset + limit < len(rows) else None}


def execute(name, args, actor):
    """Read fixed ERP routes under the trusted caller's existing customer-data permissions."""
    if not actor.financial:
        raise PermissionError('客户出货信息只有采购、财务和管理员可查')
    dates = _filters(args)
    if name in ('get_customer_shipments', 'get_customer_shipment'):
        data = _get('/api/erp/outbound/list', 'orders')
        links = data.get('invoice_links_complete', False)
        source = [row for row in data['orders'] if row.get('purpose') == '出货']
        if name == 'get_customer_shipment':
            source = [row for row in source if row.get('order_no') == args['outbound_no']]
            if len(source) != 1:
                raise ValueError('未找到唯一的客户出货记录，请先查询准确出库单号')
            row = source[0]
            return {'success': True, 'kind': 'customer_outbound_detail', 'shipment': _outbound(row, links),
                    **_page(_lines(row.get('items') or []), args), 'note': _NOTE}
        rows = []
        for original in source:
            row = _outbound(original, links)
            lines = _lines(original.get('items') or [])
            text = ' '.join(str(value or '') for value in row.values()) + ' ' + ' '.join(str(value or '') for line in lines for value in line.values())
            if _matches(row, args, dates, text):
                rows.append({**row, 'items_preview': lines[:5], 'items_preview_complete': len(lines) <= 5})
        rows.sort(key=lambda row: (row['date'] or '', row['outbound_no'] or ''), reverse=True)
        return {'success': True, 'kind': 'customer_outbound', **_page(rows, args), 'note': _NOTE,
                'invoice_links_complete': links, 'undated_count': sum(not row.get('date_ms') for row in source)}
    if name == 'get_sales_invoices':
        data = _get('/api/erp/invoice/list', 'invoices')
        rows = []
        for original in data['invoices']:
            row = {key: original.get(key) for key in ('invoice_no', 'customer', 'total_qty', 'detail_count', 'stage', 'shipping', 'unlinked_count', 'unlinked_qty')}
            row.update(date=_date(original.get('date_ms')),
                       is_revoked=bool(original.get('is_revoked') or '[已撤销]' in (original.get('remark') or '')),
                       outbounds=[{key: outbound.get(key) for key in ('outbound_no', 'qty')} for outbound in original.get('outbounds') or []],
                       outbound_links_complete=data.get('outbound_links_complete', False))
            if _matches(row, args, dates, ' '.join(str(value or '') for value in row.values())):
                rows.append(row)
        rows.sort(key=lambda row: (row['date'] or '', row['invoice_no'] or ''), reverse=True)
        return {'success': True, 'kind': 'sales_invoice', **_page(rows, args), 'note': _NOTE,
                'outbound_links_complete': data.get('outbound_links_complete', False)}
    raise ValueError('未登记的出货查询工具')
