"""PD registration uses authenticated channels and the existing station directory."""
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
import pd_recipes_api as api


@pytest.fixture
def setup(monkeypatch):
    rows = []
    def send(method, path, **kwargs):
        row = dict(record_id='recPD', fields=kwargs['json']['fields'])
        rows.append(row)
        return {'record': row}
    deployment = SimpleNamespace(DEPLOY_TABLE='stations', TEST_BASE_TOKEN='base',
        _list_records_of=lambda _:rows, _feishu_api=send, _flatten_text=lambda value:value or '')
    monkeypatch.setitem(sys.modules, 'deployment_config', deployment)
    monkeypatch.setattr(api, '_channel', lambda:dict(channel_id='a'*32, demo=False))
    app = Flask(__name__);app.register_blueprint(api.pd_recipes_bp)
    return app.test_client(), rows


def body():
    return dict(deployment_id='pd-'+'a'*16, company='TEST-company', line='TEST-line', station='TEST-PD')


def test_registration_retries_return_same_receipt_without_duplicate_write(setup):
    client, rows = setup
    first = client.post('/api/pdtest/stations/register', json=body())
    second = client.post('/api/pdtest/stations/register', json=body())
    assert first.status_code == second.status_code == 200
    assert first.json == second.json and len(rows) == 1


def test_registration_never_overwrites_existing_identity(setup):
    client, rows = setup
    assert client.post('/api/pdtest/stations/register', json=body()).status_code == 200
    assert client.post('/api/pdtest/stations/register', json={**body(), 'company':'OTHER'}).status_code == 409
    assert rows[0]['fields']['公司'] == 'TEST-company'


def test_missing_revoked_or_demo_channel_cannot_register(setup, monkeypatch):
    client, rows = setup
    monkeypatch.setattr(api, '_channel', lambda:dict(channel_id='a'*32,demo=True))
    assert client.post('/api/pdtest/stations/register', json=body()).status_code == 403
    def denied():raise PermissionError('revoked')
    monkeypatch.setattr(api, '_channel', denied)
    assert client.post('/api/pdtest/stations/register', json=body()).status_code == 401
    assert rows == []


def test_invalid_input_cannot_register(setup):
    client, rows = setup
    for patch in (dict(deployment_id='../bad'), dict(company=''), dict(line=5)):
        assert client.post('/api/pdtest/stations/register', json={**body(),**patch}).status_code == 400
    assert rows == []
