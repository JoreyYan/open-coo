"""Warehouse reads preserve SKU identity and never report an unavailable source as zero."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest
from flask import Flask
sys.path.insert(0, str(Path(__file__).parents[1]))
with patch.dict(sys.modules, {'weasyprint': None}):  # Stock reads do not require the optional PDF renderer.
    import inbound_api as api
import inv_ledger_api as ledger


@pytest.fixture
def inventory(monkeypatch):
    def material(rid, code):return {'record_id':rid,'fields':{'物料编号':code,'产品名称':'同名磁芯'}}
    def batch(rid, mid, stock, **extra):return {'record_id':rid,'fields':{
        '物料':[{'record_ids':[mid]}],'库存编码':rid,'入库数量':stock,'在库数量':stock,**extra}}
    tables={api._MATERIAL_PROFILE:[material('M1','ZB-000010'),material('M2','ZB-000011')],
        api._SUPPLIER_TABLE:[],api._PURCHASE_TABLE:[{'record_id':'PO1','fields':{'采购目的':'研发样品'}}],
        api._OUTBOUND_MASTER:[],api._OUTBOUND_DETAIL:[],
        api._WAREHOUSE_TABLE:[batch('B1','M1',6),batch('B2','M1',2,关联采购订单=[{'record_ids':['PO1']}]),
            batch('OTHER','M2',999),batch('REVOKED','M1',100,批次备注='[已撤销]')],}
    monkeypatch.setattr(api,'_get_token',lambda:'test')
    def records(table, token, require_complete=False):
        assert require_complete
        return tables[table]
    monkeypatch.setattr(api,'_list_records',records)
    def batches(require_complete=False):
        assert require_complete
        return [batch('erp:E1','M1',3)]
    monkeypatch.setattr(api,'_erp_batches',batches)
    from infrastructure.supabase_client import SupabaseManager
    monkeypatch.setattr(SupabaseManager,'__init__',lambda self:None)
    monkeypatch.setattr(SupabaseManager,'client',SimpleNamespace(table=lambda _:SimpleNamespace(
        select=lambda _:SimpleNamespace(execute=lambda:SimpleNamespace(data=[])))),raising=False)
    app=Flask(__name__);app.register_blueprint(api.inbound_bp)
    return app.test_client(),tables


def test_exact_code_uses_same_balances_and_keeps_rnd_separate(inventory):
    client,_=inventory
    value=client.get('/api/erp/inventory/current?material_code=ZB-000010').json
    assert value['complete'] and value['source']=='current_inventory'
    assert len(value['materials'])==1
    assert value['summary']['total_stock']==11
    assert value['summary']['stock_prod']==9 and value['summary']['stock_rnd']==2
    assert value['materials'][0]['batch_count']==3
    all_rows=client.get('/api/erp/inventory/current').json['materials']
    assert len(all_rows)==2 and all_rows[0]['material']==all_rows[1]['material']


def test_failed_erp_batches_cannot_be_silently_removed(inventory,monkeypatch):
    client,_=inventory
    def failed(**kwargs):raise RuntimeError('ERP batch source unavailable')
    monkeypatch.setattr(api,'_erp_batches',failed)
    value=client.get('/api/erp/inventory/current')
    assert value.status_code==500 and value.json['success'] is False
    assert 'summary' not in value.json


@pytest.mark.parametrize('pages',[
    [{'code':999,'msg':'unavailable'}],
    [{'code':0,'data':{'items':[],'has_more':True}}],
    [{'code':0,'data':{'items':[],'has_more':True,'page_token':'a'}}]*2,
])
def test_remote_failure_or_broken_pagination_is_not_empty_success(monkeypatch,pages):
    responses=[Mock(json=lambda p=p:p) for p in pages]
    monkeypatch.setattr(api.requests,'get',Mock(side_effect=responses))
    with pytest.raises(RuntimeError):api._list_records('T','test',require_complete=True)


def test_complete_erp_batches_read_past_postgrest_page_limit():
    rows=[{'batch_record_id':f'erp:{i:04d}'} for i in range(1205)]
    class Query:
        def table(self,_):return self
        def select(self,_):return self
        def like(self,*_):return self
        def order(self,_):return self
        def range(self,a,b):self.bounds=a,b;return self
        def execute(self):return SimpleNamespace(data=rows[self.bounds[0]:self.bounds[1]+1])
    assert len(ledger.erp_batch_balances(Query(),require_complete=True))==1205


def test_virtual_batch_strict_errors_propagate(monkeypatch):
    monkeypatch.setattr(ledger,'_sb',Mock(side_effect=RuntimeError('offline')))
    with pytest.raises(RuntimeError):ledger.erp_virtual_batches(require_complete=True)
    assert ledger.erp_virtual_batches()==[]
