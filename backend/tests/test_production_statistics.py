"""Dashboard and AI share China dates, product-aware unit counts and complete pages."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import sys
import pytest
from flask import Flask

sys.path.insert(0,str(Path(__file__).parents[1]))
import production_sync as api
from production_filters import window, page_context


class Query:
    def __init__(self,rows):self.rows=rows;self.filters=[];self.sort=[];self.bounds=(0,999999);self.fields='*'
    def select(self,fields='*',**kwargs):self.fields=fields;return self
    def eq(self,key,value):self.filters.append(lambda r:r.get(key)==value);return self
    def is_(self,key,value):return self.eq(key,None)
    def ilike(self,key,value):self.filters.append(lambda r:value.strip('%') in (r.get(key) or ''));return self
    def gte(self,key,value):self.filters.append(lambda r:datetime.fromisoformat(r[key])>=datetime.fromisoformat(value));return self
    def lte(self,key,value):self.filters.append(lambda r:datetime.fromisoformat(r[key])<=datetime.fromisoformat(value));return self
    def order(self,key,desc=False):self.sort.append((key,desc));return self
    def range(self,lo,hi):self.bounds=(lo,hi);return self
    def limit(self,n):self.bounds=(0,n-1);return self
    def execute(self):
        rows=[r for r in self.rows if all(f(r) for f in self.filters)]
        for key,desc in reversed(self.sort):rows.sort(key=lambda r:r.get(key) or '',reverse=desc)
        total=len(rows);lo,hi=self.bounds;rows=deepcopy(rows[lo:hi+1])
        if self.fields!='*':rows=[{k.strip():r.get(k.strip()) for k in self.fields.split(',')} for r in rows]
        return SimpleNamespace(data=rows,count=total)


def row(i,core,result,product='P',at=None,company='北磁'):
    return dict(id=i,core_number=core,record_number='00' if core is None else None,serial_code=None,overall=result,product_code=product,
                timestamp=at or f'2026-10-08T0{i}:00:00+08:00',company=company,line='22kw',station='磁芯测试段',items={'L':100+i})


@pytest.fixture
def setup(monkeypatch):
    rows=[row(1,'A','FAIL'),row(2,'A','PASS'),row(3,'B','PASS'),row(4,'B','FAIL'),
          row(5,'C','FAIL'),row(6,None,'PASS'),row(7,'A','PASS',product='Q')]
    manager=SimpleNamespace(client=SimpleNamespace(table=lambda _:Query(rows)))
    monkeypatch.setattr(api,'SupabaseManager',lambda:manager)
    app=Flask(__name__);app.register_blueprint(api.production_sync_bp)
    return app.test_client(),rows,manager


def test_summary_uses_dashboard_core_identifier_and_separates_verdicts(setup):
    client,_,_=setup
    result=client.get('/api/erp/production/batch-summary',query_string={
        'product':'P','company':'北磁','line':'22kw','station':'磁芯测试段','from':'2026-10-08','to':'2026-10-08'}).json
    assert result['complete'] and result['raw']=={'total':6,'pass':3,'fail':3}
    assert result['id_field']=='core_number'
    assert result['units']['total']==3
    assert (result['units']['qualified'],result['units']['warning'],result['units']['never_pass'])==(1,1,1)
    assert result['units']['ever_pass']==2 and result['no_id_records']==1
    assert result['filters']['since']=='2026-10-08T00:00:00+08:00'


def test_omitted_product_aggregates_each_products_own_units(setup):
    client,_,_=setup
    result=client.get('/api/erp/production/batch-summary',query_string={'from':'2026-10-08','to':'2026-10-08','company':'北磁'}).json
    assert result['raw']['total']==7 and result['units']['total']==4
    assert result['units']['qualified']==2 and len(result['products'])==2


def test_china_midnight_inclusion_and_exact_station_scope(setup):
    client,rows,_=setup
    rows[:]=[row(1,'A','PASS',at='2026-10-07T16:00:00+00:00'),
             row(2,'B','PASS',at='2026-10-08T15:59:59.999999+00:00'),
             row(3,'C','PASS',at='2026-10-08T16:00:00+00:00'),
             row(4,'D','PASS',company='北磁其他')]
    params={'product':'P','from':'2026-10-08','to':'2026-10-08','company':'北磁'}
    result=client.get('/api/erp/production/batch-summary',query_string=params).json
    assert result['raw']['total']==2
    records=client.get('/api/erp/production/records',query_string={
        'mode':'raw','offset':0,'limit':10,'match':'exact','company':'北磁','since':'2026-10-08','until':'2026-10-08'}).json
    assert records['total']==2 and {r['id'] for r in records['items']}=={1,2}


def test_raw_pages_keep_all_rows_with_identical_timestamps(setup):
    client,rows,_=setup
    rows[:]=[row(i,'A','PASS',at='2026-10-08T01:00:00+08:00') for i in range(1,1206)]
    params=dict(mode='raw',match='exact',company='北磁',since='2026-10-08',until='2026-10-08',limit=500)
    found=[];offset=0
    while True:
        result=client.get('/api/erp/production/records',query_string={**params,'offset':offset}).json
        assert result['total']==1205
        found.extend(r['id'] for r in result['items'])
        if result['next_offset'] is None:break
        offset=result['next_offset']
    assert len(found)==len(set(found))==1205


def test_incomplete_statistics_never_report_success(setup,monkeypatch):
    client,_,_=setup
    def failed(*args,**kwargs):raise RuntimeError('database connection lost after one page')
    monkeypatch.setattr(api,'_classify_product',failed)
    result=client.get('/api/erp/production/batch-summary?product=P')
    assert result.status_code==503 and result.json['success'] is False


def test_complete_fetch_detects_cap_instead_of_silent_partial_counts():
    with pytest.raises(RuntimeError):api._fetch_all(lambda:Query([{'id':i} for i in range(5)]),page_size=2,hard_cap=4,require_complete=True)
    assert len(api._fetch_all(lambda:Query([{'id':i} for i in range(4)]),page_size=2,hard_cap=4,require_complete=True))==4


@pytest.mark.parametrize('start,end',[('2026-10-09','2026-10-08'),('2026-10-08T10:00:00','2026-10-09'),('invalid','2026-10-09')])
def test_invalid_or_ambiguous_dates_are_rejected(start,end):
    with pytest.raises(ValueError):window(start,end)


def test_page_context_accepts_only_query_fields():
    value=page_context(dict(kind='production',filters={'company':'北磁','since':'2026-10-08','until':'2026-10-16'}))
    assert value['filters']['until']=='2026-10-16T23:59:59.999999+08:00'
    for bad in [dict(kind='production',filters={'roles':'admin'}),dict(kind='other',filters={}),dict(kind='production',filters={'since':3})]:
        with pytest.raises(ValueError):page_context(bad)
