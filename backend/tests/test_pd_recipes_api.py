import copy
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
import pytest
from flask import Flask

sys.path.insert(0,str(Path(__file__).parents[1]))
pd=importlib.import_module('pd_recipes_api')


class Query:
    def __init__(self,db,table):self.db=db;self.table=table;self.filters=[];self.fields='*';self.maximum=1000;self.change=None;self.add=None;self.sort=None
    def select(self,fields='*'):self.fields=fields;return self
    def eq(self,k,v):self.filters.append((k,v));return self
    def order(self,k,desc=False):self.sort=(k,desc);return self
    def limit(self,n):self.maximum=n;return self
    def insert(self,row):self.add=copy.deepcopy(row);return self
    def update(self,row):self.change=row;return self
    def execute(self):
        if self.table=='pdtest_recipes_latest':
            latest={}
            for row in self.db.rows['pdtest_recipe_versions']:
                if row['revision']>latest.get(row['recipe_id'],{}).get('revision',0):latest[row['recipe_id']]=row
            source=list(latest.values())
        else:source=self.db.rows[self.table]
        if self.add is not None:
            r=self.add;r.setdefault('saved_at',datetime.now(timezone.utc).isoformat());r.setdefault('created_at',r['saved_at'])
            if self.table=='pdtest_recipe_versions' and any(x['recipe_id']==r['recipe_id'] and x['revision']==r['revision'] for x in source):raise RuntimeError('duplicate')
            source.append(r);return SimpleNamespace(data=[copy.deepcopy(r)])
        rows=[r for r in source if all(r.get(k)==v for k,v in self.filters)]
        if self.change:
            for r in rows:r.update(self.change)
        if self.sort:rows=sorted(rows,key=lambda r:r.get(self.sort[0],''),reverse=self.sort[1])
        rows=copy.deepcopy(rows[:self.maximum])
        if self.fields!='*':rows=[{k:r.get(k) for k in self.fields.split(',')} for r in rows]
        return SimpleNamespace(data=rows)


class DB:
    def __init__(self):self.rows={'pdtest_recipe_versions':[],'pdtest_recipe_channels':[]}
    def table(self,name):return Query(self,name)


def body():
    return {'name':'PD DEMO','demo':True,'product_code':'DEMO-22KW','recipe':{'method':3,'module_model':'A195004','open_correction_enabled':False,
      'stages':[dict(stage=1,voltage_v=1000,frequency_hz=50,pd_range=2,pd_count=1,pd_max_pc=5,pd_average_pc=5,current_high_a=.0001,current_low_a=0,
                    flashover_a=0,rise_s=.3,test_s=1,fall_s=.3,delay_s=0,pause_s=None)]}}


@pytest.fixture
def setup(monkeypatch):
    db=DB();monkeypatch.setattr(pd,'_sb',lambda:db);monkeypatch.setattr(pd,'_reader_auth',lambda:True)
    app=Flask(__name__);app.register_blueprint(pd.pd_recipes_bp)
    return app.test_client(),db


def test_versions_are_immutable_and_conflict_blocks_lost_updates(setup):
    c,db=setup;b=body();a=c.post(pd.BASE+'/recipes',json=b).json['item'];old=copy.deepcopy(a)
    b.update(recipe_id=a['recipe_id'],expected_revision=1);b['recipe']['stages'][0]['test_s']=2
    assert c.post(pd.BASE+'/recipes',json=b).json['item']['revision']==2
    assert db.rows['pdtest_recipe_versions'][0]==old
    assert c.post(pd.BASE+'/recipes',json=b).status_code==409
    assert c.get(pd.BASE+'/recipes?demo=1').json['items'][0]['revision']==2
    assert c.get(pd.BASE+'/recipes').json['items']==[]


def test_recipe_and_channel_management_require_erp_auth(setup,monkeypatch):
    c,_=setup;monkeypatch.setattr(pd,'_reader_auth',lambda:False)
    for path in ['/recipes','/recipe-channels']:
        assert c.get(pd.BASE+path).status_code==401
        assert c.post(pd.BASE+path,json=body()).status_code==401


def test_scoped_sync_key_cannot_write_and_revoke_blocks_read(setup):
    c,db=setup;c.post(pd.BASE+'/recipes',json=body())
    result=c.post(pd.BASE+'/recipe-channels',json={'name':'DEMO-PD','demo':True}).json
    _,channel,key=result['code'].split('.')
    assert db.rows['pdtest_recipe_channels'][0]['key_hash']!=key
    headers={'X-PD-Channel':channel,'X-PD-Key':key}
    assert c.get('/api/pdtest/recipes/sync').status_code==401
    assert c.get('/api/pdtest/recipes/sync',headers=headers).json['items'][0]['name']=='PD DEMO'
    assert c.post(pd.BASE+'/recipe-channels/'+channel+'/revoke').status_code==200
    assert c.get('/api/pdtest/recipes/sync',headers=headers).status_code==401
    listing=c.get(pd.BASE+'/recipe-channels').json['items'];assert 'key_hash' not in str(listing) and key not in str(listing)


@pytest.mark.parametrize('value',[99999,float('nan'),True])
def test_invalid_voltage_never_published(setup,value):
    c,db=setup;b=body();b['recipe']['stages'][0]['voltage_v']=value
    assert c.post(pd.BASE+'/recipes',json=b).status_code==400
    assert db.rows['pdtest_recipe_versions']==[]


def test_validation_digest_matches_workstation_contract():
    # Golden digest produced with the v0.4 workstation validator for this fixture.
    actual=pd.validate_recipe(body()['recipe'])
    assert actual['stages'][0]['frequency_hz']==50
    assert pd.digest(actual)=='e9c6b518c2660058b002757b104022e7d1451d1a067817a76aaa9c174c65679d'
