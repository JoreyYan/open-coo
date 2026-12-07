"""Local-authority PO jobs never replay frozen Feishu data over canonical rows."""
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
import po_sync as P


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setenv('ERP_TABLES_WRITE', 'local')
    source = Mock(return_value=[{'record_id': 'recActive', 'fields': {'备注': '[已取消]'}}])
    monkeypatch.setattr(P, '_local_orders', source)
    monkeypatch.setattr(P, '_token', Mock(side_effect=AssertionError('No Feishu token request')))
    monkeypatch.setattr(P, '_list', Mock(side_effect=AssertionError('No Feishu table request')))
    return source


def test_scheduled_sync_reads_authoritative_records_without_rebuilding_items(local):
    ok, detail = P.sync_all()
    assert ok and '1条' in detail and '未运行飞书镜像同步' in detail
    local.assert_called_once()


def test_single_sync_acknowledges_active_cancelled_history_without_modifying_it(local):
    ok, detail = P.sync_one('recActive')
    assert ok and '本地历史采购记录' in detail


def test_deleted_or_missing_id_is_not_reported_synchronized(local):
    ok, detail = P.sync_one('recDeleted')
    assert not ok and '不存在' in detail


def test_local_recon_does_not_claim_an_independent_zero_difference_comparison(local):
    result = P.recon_mirror()
    assert result['authority'] == 'supabase'
    assert result['active_local'] == 1
    assert result['feishu_compared'] is False
    assert result['missing'] is None and result['drift'] is None


def test_local_read_failure_is_not_reported_as_success(local):
    local.side_effect = RuntimeError('canonical source unavailable')
    ok, detail = P.run_sync('test-local-read')
    assert not ok and 'canonical source unavailable' in detail


def test_frozen_source_webhook_cannot_overwrite_local_authority(local):
    app = Flask(__name__)
    app.register_blueprint(P.posync_bp)
    response = app.test_client().post('/hooks/po-changed', json={'record_id': 'recActive'})
    assert response.status_code == 409
    assert response.json['success'] is False
    local.assert_not_called()
