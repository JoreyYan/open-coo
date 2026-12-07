"""A native cutover freezes the Feishu archive instead of mirroring its own reads."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import feishu_mirror as fm


def test_native_business_tables_do_not_fetch_or_rewrite_feishu_archive(monkeypatch):
    monkeypatch.setenv('ERP_TABLES_WRITE', 'local')
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    monkeypatch.setattr(fm, '_sb', lambda: (_ for _ in ()).throw(AssertionError('database write')))
    monkeypatch.setattr(fm, '_token', lambda: (_ for _ in ()).throw(AssertionError('Feishu auth')))
    result = fm.run()
    assert result['ok'] and result['summary'] == {} and result['skipped']
    assert fm.refresh_soon('订单', '客户列表') is False


def test_partial_cutover_keeps_only_remaining_feishu_authorities(monkeypatch):
    monkeypatch.setenv('ERP_TABLES_WRITE', 'local')
    monkeypatch.setenv('MASTER_AUTHORITY', 'feishu')
    assert fm.source_tables(fm.MIRROR_TABLES) == fm.MASTER_TABLES
    monkeypatch.setenv('ERP_TABLES_WRITE', 'shadow')
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    assert fm.source_tables(fm.MIRROR_TABLES) == {
        tid: name for tid, name in fm.MIRROR_TABLES.items() if tid not in fm.MASTER_TABLES}


def test_shadow_mode_keeps_original_mirror_scope(monkeypatch):
    monkeypatch.setenv('ERP_TABLES_WRITE', 'shadow')
    monkeypatch.setenv('MASTER_AUTHORITY', 'feishu')
    assert fm.source_tables(fm.MIRROR_TABLES) == fm.MIRROR_TABLES
