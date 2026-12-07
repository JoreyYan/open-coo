"""Transient master-data protocol failures do not masquerade as absent invoice orders."""
import copy
from collections import Counter
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest
from flask import Flask
from postgrest.exceptions import APIError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import invoice_api as inv
import master_data as md
import md_model as mm


class Select:
    def __init__(self, db, table):
        self.db, self.name, self.columns = db, table, '*'
        self.filters, self.start, self.stop = [], 0, None

    def select(self, columns):
        self.columns = columns
        return self

    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def order(self, _):
        return self

    def range(self, start, end):
        self.start, self.stop = start, end + 1
        return self

    def limit(self, count):
        self.stop = count
        return self

    def execute(self):
        key = self.name, self.columns, self.start
        self.db.calls[key] += 1
        failures = self.db.failures.get(key, [])
        if failures:
            raise failures.pop(0)
        rows = sorted((row for row in self.db.tables.get(self.name, []) if all(f(row) for f in self.filters)),
                      key=lambda row: row['id'])
        rows = copy.deepcopy(rows[self.start:self.stop])
        return SimpleNamespace(data=rows)


class Database:
    def __init__(self):
        self.tables = {
            'md_product': [{'id': 'p1', 'name': '22kW', 'part_no': 'ZZ-H2500011', 'active': True}],
            'md_seller': [{'id': 's1', 'short_name': '出货主体', 'active': True}],
            'md_customer': [{'id': 'c1', 'short_name': '乐马', 'active': True}],
            'md_supplier': [], 'md_subitem': [],
        }
        self.calls, self.failures = Counter(), {}

    def table(self, name):
        return Select(self, name)


@pytest.fixture
def reads(monkeypatch):
    db, waits = Database(), []
    monkeypatch.setattr(md, '_sb', lambda: db)
    monkeypatch.setattr(mm.time, 'sleep', waits.append)
    return db, waits


@pytest.mark.parametrize('failures', [1, 2])
def test_native_records_retry_only_the_failed_read_page(reads, failures):
    db, waits = reads
    db.failures['md_product', '*', 0] = [httpx.RemoteProtocolError('HTTP/2 connection terminated') for _ in range(failures)]
    rows = md.native_records(md.PRODUCT)
    assert [row['record_id'] for row in rows] == ['p1']
    assert db.calls['md_product', '*', 0] == failures + 1
    assert waits == [0.2, 0.4][:failures]
    assert db.calls['md_product', 'id,name', 0] == 1


def test_single_record_lookup_has_the_same_bounded_read_retry(reads):
    db, waits = reads
    db.failures['md_seller', '*', 0] = [httpx.RemoteProtocolError('connection terminated')]
    assert md.native_records(md.SELLER, 's1')[0]['record_id'] == 's1'
    assert db.calls['md_seller', '*', 0] == 2 and waits == [0.2]


def test_context_name_lookup_recovers_without_restarting_completed_reads(reads):
    db, waits = reads
    db.failures['md_supplier', 'id,name', 0] = [httpx.RemoteProtocolError('connection terminated')]
    assert mm.load_context(db)['产品型号'] == {'p1': '22kW'}
    assert db.calls['md_customer', 'id,short_name', 0] == 1
    assert db.calls['md_supplier', 'id,name', 0] == 2
    assert waits == [0.2]


def test_a_failed_second_page_does_not_duplicate_records_or_retry_the_first_page(reads):
    db, _ = reads
    db.tables['md_supplier'] = [{'id': f's{index:04}', 'name': f'Supplier {index}', 'active': True}
                                for index in range(1001)]
    db.failures['md_supplier', '*', 1000] = [httpx.RemoteProtocolError('connection terminated')]
    rows = md.native_records(md.SUPPLIER)
    assert len(rows) == len({row['record_id'] for row in rows}) == 1001
    assert db.calls['md_supplier', '*', 0] == 1
    assert db.calls['md_supplier', '*', 1000] == 2


@pytest.mark.parametrize('stage', [('md_product', '*', 0), ('md_supplier', 'id,name', 0)])
def test_exhausted_native_reads_fail_without_empty_results_or_remote_fallback(reads, monkeypatch, stage):
    db, waits = reads
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    db.failures[stage] = [httpx.RemoteProtocolError('connection terminated') for _ in range(3)]
    with pytest.raises(httpx.RemoteProtocolError):
        md.list_records(md.PRODUCT, lambda: pytest.fail('native data fell back to Feishu'))
    assert db.calls[stage] == 3 and waits == [0.2, 0.4]


@pytest.mark.parametrize('error', [APIError({'code': '42501', 'message': 'permission denied', 'details': '', 'hint': ''}),
                                  ValueError('invalid projection'), RuntimeError('missing relation'),
                                  httpx.ConnectError('SDK connection failure'), httpx.ReadTimeout('SDK read timeout'),
                                  httpx.LocalProtocolError('invalid local request')])
def test_non_remote_protocol_errors_are_not_retried_by_an_additional_layer(reads, error):
    db, waits = reads
    db.failures['md_product', '*', 0] = [error]
    with pytest.raises(type(error)):
        md.native_records(md.PRODUCT)
    assert db.calls['md_product', '*', 0] == 1 and waits == []


@pytest.mark.parametrize('path,key', [('/api/erp/invoice/orders?customer_name=乐马', 'orders'),
                                     ('/api/erp/invoice/sellers', 'sellers')])
def test_real_invoice_get_recovers_from_its_master_context_protocol_failure(reads, monkeypatch, path, key):
    db, waits = reads
    db.failures['md_supplier', 'id,name', 0] = [httpx.RemoteProtocolError('ConnectionTerminated PROTOCOL_ERROR')]
    monkeypatch.setattr(inv, '_get_token', lambda: 'fixture-token')

    def records(table, token):
        assert token == 'fixture-token'
        if table == inv._ORDER_TABLE:
            return [{'record_id': 'order1', 'fields': {
                '订单号码': '0100190400', '客户': '乐马', '产品': [{'record_ids': ['p1'], 'text': '22kW'}],
                '下单数量（QTY）': '1000', '已出数量': '0', '是否完结': '未完结',
            }}]
        return md.native_records(table)

    monkeypatch.setattr(inv, '_list_records', records)
    app = Flask(__name__)
    app.register_blueprint(inv.invoice_bp)
    response = app.test_client().get(path)
    assert response.status_code == 200 and response.json['success'] is True
    assert len(response.json[key]) == 1
    assert db.calls['md_supplier', 'id,name', 0] == 2 and waits == [0.2]


def test_exhausted_context_failure_remains_an_explicit_invoice_error(reads, monkeypatch):
    db, _ = reads
    db.failures['md_supplier', 'id,name', 0] = [httpx.RemoteProtocolError('ConnectionTerminated PROTOCOL_ERROR') for _ in range(3)]
    monkeypatch.setattr(inv, '_get_token', lambda: 'fixture-token')
    monkeypatch.setattr(inv, '_list_records', lambda table, token: md.native_records(table))
    app = Flask(__name__)
    app.register_blueprint(inv.invoice_bp)
    response = app.test_client().get('/api/erp/invoice/sellers')
    assert response.status_code == 500 and response.json['success'] is False
    assert 'sellers' not in response.json
