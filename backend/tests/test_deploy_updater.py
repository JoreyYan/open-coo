# -*- coding: utf-8 -*-
"""规格的下发和撤回要记到人:认不出是谁就不让改,自报的名字盖不过登录身份。飞书和数据库全部用替身。

起因:2026-11-12 恒通成品测试规格 v3 的更新人只留下一个 "ERP"(页面不带登录信息,接口也不要求),
事后查不到是谁改的、改了什么。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from flask import Flask  # noqa: E402

import deployment_config as dc  # noqa: E402
import middleware.auth_middleware as am  # noqa: E402
import role_api  # noqa: E402

OLD = {'test_items': [{'test_type': 'Dcr', 'pins': '2-3', 'unit': 'mOhm', 'upper_limit': 24.5, 'symbol': 'H'}]}
NEW = {'test_items': OLD['test_items'] + [
    {'test_type': 'Dcr', 'pins': '7-8', 'unit': 'Ohm', 'lower_limit': 1500, 'upper_limit': 160000, 'symbol': 'N'}]}
DEP, CODE = '恒通-智子专线-22kw成品测试', 'ZZ-H2500011'
BODY = {'deployment_id': DEP, 'product_code': CODE, 'config': NEW}
QIUKE = '冯岩(qiuke@example.com)'


class _Auth:
    """登录校验替身:token 'good' 是 qiuke@example.com,其他都无效。"""

    def get_user_from_token(self, token):
        if token == 'good':
            return {'id': 'u1', 'email': 'QiuKe@example.com', 'display_name': 'qiuke@example.com'}
        return None


@pytest.fixture
def client(monkeypatch):
    writes, logs = [], []
    record = {'record_id': 'rec1', 'fields': {'版本': '3', '配置JSON': dc.jsonlib.dumps(OLD, ensure_ascii=False)}}
    monkeypatch.setattr(dc, '_feishu_api', lambda method, path, **kw: writes.append((method, kw.get('json'))) or {})
    monkeypatch.setattr(dc, '_find_param_record', lambda dep, code: record)
    monkeypatch.setattr(dc, '_mirror_to_supabase', lambda *a, **k: None)
    monkeypatch.setattr(dc, '_log_change', lambda *a: logs.append(a))
    monkeypatch.setattr(am, 'AuthService', _Auth)
    monkeypatch.setattr(role_api, 'authoritative_name', lambda email: {'qiuke@example.com': '冯岩'}.get(email, ''))
    monkeypatch.setenv('COO_KEY', 'internal-key')
    app = Flask(__name__)
    app.register_blueprint(dc.deployment_bp)
    c = app.test_client()
    c.writes, c.logs = writes, logs
    return c


def test_nobody_identified_means_nothing_is_written(client):
    attempts = [
        ({}, BODY),                                                  # 没登录
        ({}, {**BODY, 'updated_by': '冯岩'}),                         # 没登录,光自报名字
        ({'Authorization': 'Bearer expired'}, BODY),                 # 登录失效
        ({'X-COO-Key': 'wrong'}, {**BODY, 'updated_by': '脚本'}),     # 内部密钥不对
        ({'X-COO-Key': 'internal-key'}, BODY),                       # 内部脚本没写是谁
        ({'X-COO-Key': 'internal-key'}, {**BODY, 'updated_by': 'ERP'}),
    ]
    for headers, body in attempts:
        r = client.post('/api/erp/deploy/param', json=body, headers=headers)
        assert r.status_code == 401 and '登录' in r.get_json()['error'], (headers, body.get('updated_by'))
    r = client.delete('/api/erp/deploy/param?deployment_id=d&product_code=p')
    assert r.status_code == 401
    assert client.writes == [] and client.logs == []


def test_a_logged_in_person_is_recorded_by_real_name_whatever_the_body_claims(client):
    r = client.post('/api/erp/deploy/param', json={**BODY, 'updated_by': '赵明远'}, headers={'Authorization': 'Bearer good'})
    d = r.get_json()
    assert r.status_code == 200 and d['version'] == 4 and d['updated_by'] == QIUKE
    method, payload = client.writes[0]
    assert method == 'PUT' and payload['fields']['更新人'] == QIUKE and payload['fields']['版本'] == 4
    # 下发记录:工位、产品、动作、版本、谁、邮箱、上一版、这一版
    assert client.logs == [(DEP, CODE, 'deploy', 4, QIUKE, 'qiuke@example.com', OLD, NEW)]


def test_an_internal_script_is_recorded_under_the_name_it_states(client):
    who = '赵明远(Claude Code 代改)'
    r = client.post('/api/erp/deploy/param', json={**BODY, 'updated_by': who}, headers={'X-COO-Key': 'internal-key'})
    assert r.status_code == 200 and r.get_json()['updated_by'] == who
    assert client.writes[0][1]['fields']['更新人'] == who
    assert client.logs[0][4:6] == (who, None)


def test_a_withdrawal_is_recorded_too(client):
    r = client.delete('/api/erp/deploy/param', query_string={'deployment_id': DEP, 'product_code': CODE},
                      headers={'Authorization': 'Bearer good'})
    assert r.status_code == 200 and r.get_json()['updated_by'] == QIUKE
    assert client.writes[0][0] == 'DELETE'
    assert client.logs == [(DEP, CODE, 'delete', 3, QIUKE, 'qiuke@example.com', None, None)]


def test_reading_specs_stays_open_for_stations_and_pages(client, monkeypatch):
    monkeypatch.setattr(dc, '_list_records_of', lambda tid: [])
    assert client.get('/api/erp/deploy/params', query_string={'deployment_id': DEP}).status_code == 200
    got = client.get('/api/erp/deploy/param', query_string={'deployment_id': DEP, 'product_code': CODE}).get_json()
    assert got['config'] == OLD
