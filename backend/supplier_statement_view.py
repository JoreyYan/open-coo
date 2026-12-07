"""Quantity-only supplier view; internal settlement calculations stay private."""


def quantity_statement(statement):
    return {
        **{key: statement.get(key) for key in ('payment_method', 'monthly_days', 'supplier_name')},
        'monthly': [{key: row.get(key) for key in ('month', 'qty', 'due_date', 'status')}
                    for row in statement.get('monthly') or []],
        'lines': [{key: row.get(key) for key in ('date_ms', 'batch_code', 'order_no', 'zb_code',
                   'material', 'product', 'part_no', 'qty')} for row in statement.get('lines') or []],
    }
