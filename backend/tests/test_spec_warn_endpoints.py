# -*- coding: utf-8 -*-
"""规格有问题照样保存、只返回警告(业主 2026-10-23:有问题照存、标出来,不能挡)。飞书写入全部用替身。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from flask import Flask  # noqa: E402

import deployment_config as dc  # noqa: E402
import production_sync as ps  # noqa: E402

BAD = {'enable_eq_n': True, 'eq_n_vars': {'l_raw': 'A', 'lk_raw': 'B', 'l_aux': 'C'},
       'test_items': [{'test_type': 'Lx', 'pins': '2-3', 'symbol': ''},
                      {'test_type': 'Lk', 'pins': '2-3', 'symbol': ''}]}
GOOD = {'enable_eq_n': True, 'eq_n_vars': {'l_raw': 'A', 'lk_raw': 'B', 'l_aux': 'C'},
        'test_items': [{'test_type': 'Lx', 'pins': '2-3', 'symbol': 'A'},
                       {'test_type': 'Lk', 'pins': '2-3', 'symbol': 'B'},
                       {'test_type': 'Lx', 'pins': '6-5', 'symbol': 'C'}]}


@pytest.fixture
def client(monkeypatch):
    writes = []
    monkeypatch.setattr(dc, '_feishu_api', lambda method, path, **kw: writes.append((method, path, kw)) or {})
    monkeypatch.setattr(dc, '_find_param_record', lambda dep, code: None)
    monkeypatch.setattr(dc, '_mirror_to_supabase', lambda *a, **k: None)
    # 下发要认得出是谁(见 test_deploy_updater.py);这里只测规格警告,给一个固定的下发人
    monkeypatch.setattr(dc, '_deployer', lambda data=None: ('测试人', None))
    monkeypatch.setattr(dc, '_log_change', lambda *a, **k: None)
    monkeypatch.setattr(dc, '_list_records_of', lambda tid: [])
    monkeypatch.setattr(ps, '_config_table_id', lambda: 'tblTEST')
    app = Flask(__name__)
    app.register_blueprint(dc.deployment_bp)
    c = app.test_client()
    c.writes = writes
    return c


def test_deploy_param_saves_bad_spec_with_warnings(client):
    r = client.post('/api/erp/deploy/param', json={'deployment_id': '__t__', 'product_code': '__t__', 'config': BAD})
    d = r.get_json()
    assert r.status_code == 200 and d['ok'] is True and d['version'] == 1
    assert len(d['warnings']) == 3 and all('等效 n' in w for w in d['warnings'])
    assert len(client.writes) == 1 and client.writes[0][0] == 'POST'      # 照样写进飞书


def test_products_lib_saves_bad_spec_with_warnings(client):
    r = client.post('/api/erp/products-lib', json={'product_code': '__t__', 'config': BAD})
    d = r.get_json()
    assert r.status_code == 200 and d['ok'] is True and d['created'] is True
    assert len(d['warnings']) == 3
    assert len(client.writes) == 1


def test_good_spec_has_no_warnings(client):
    d = client.post('/api/erp/deploy/param', json={'deployment_id': '__t__', 'product_code': '__t__', 'config': GOOD}).get_json()
    assert d['ok'] is True and d['warnings'] == []
    d = client.post('/api/erp/products-lib', json={'product_code': '__t__', 'config': GOOD}).get_json()
    assert d['ok'] is True and d['warnings'] == []
