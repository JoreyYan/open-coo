"""Focused contract tests for the SOAI R&D progress API."""

import hashlib
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from flask import Flask


BACKEND = Path(__file__).parents[1]
sys.path.insert(0, str(BACKEND))

import rd_progress_api as api


class FakeQuery:
    def __init__(self, database, table):
        self.database = database
        self.table = table
        self.filters = []
        self.ordering = None
        self.row_limit = None
        self.operation = 'select'
        self.payload = None
        self.selected_fields = '*'
        self.ignore_duplicates = False
        self.on_conflict = None

    def select(self, _fields='*'):
        self.operation = 'select'
        self.selected_fields = _fields
        return self

    def eq(self, key, value):
        self.filters.append(('eq', key, value))
        return self

    def ilike(self, key, value):
        self.filters.append(('ilike', key, value))
        return self

    def gte(self, key, value):
        self.filters.append(('gte', key, value))
        return self

    def in_(self, key, values):
        self.filters.append(('in', key, list(values)))
        return self

    def order(self, key, desc=False):
        self.ordering = (key, desc)
        return self

    def limit(self, value):
        self.row_limit = value
        return self

    def insert(self, row):
        self.operation = 'insert'
        self.payload = deepcopy(row)
        return self

    def upsert(self, row, on_conflict=None, ignore_duplicates=False):
        self.operation = 'upsert'
        self.payload = deepcopy(row)
        self.on_conflict = on_conflict
        self.ignore_duplicates = ignore_duplicates
        return self

    def update(self, row):
        self.operation = 'update'
        self.payload = deepcopy(row)
        return self

    def delete(self):
        self.operation = 'delete'
        return self

    def _matches(self, row):
        for operation, key, expected in self.filters:
            value = row.get(key)
            if operation == 'eq' and value != expected:
                return False
            if operation == 'ilike' and str(value or '').casefold() != str(expected).casefold():
                return False
            if operation == 'gte' and str(value or '') < str(expected):
                return False
            if operation == 'in' and value not in expected:
                return False
        return True

    def execute(self):
        rows = self.database.tables.setdefault(self.table, [])
        matched = [row for row in rows if self._matches(row)]
        if self.operation == 'insert':
            saved = self.database.prepare(self.table, self.payload)
            rows.append(saved)
            return SimpleNamespace(data=[deepcopy(saved)])
        if self.operation == 'upsert':
            conflict_keys = [key.strip() for key in (self.on_conflict or '').split(',') if key.strip()]
            existing = next((row for row in rows if conflict_keys and all(
                row.get(key) == self.payload.get(key) for key in conflict_keys
            )), None)
            if existing and self.ignore_duplicates:
                return SimpleNamespace(data=[])
            if existing:
                existing.update(deepcopy(self.payload))
                return SimpleNamespace(data=[deepcopy(existing)])
            saved = self.database.prepare(self.table, self.payload)
            rows.append(saved)
            return SimpleNamespace(data=[deepcopy(saved)])
        if self.operation == 'update':
            for row in matched:
                row.update(deepcopy(self.payload))
            return SimpleNamespace(data=deepcopy(matched))
        if self.operation == 'delete':
            removed = deepcopy(matched)
            self.database.tables[self.table] = [row for row in rows if not self._matches(row)]
            return SimpleNamespace(data=removed)
        result = deepcopy(matched)
        if self.ordering:
            key, desc = self.ordering
            result.sort(key=lambda row: str(row.get(key) or ''), reverse=desc)
        if self.row_limit is not None:
            result = result[:self.row_limit]
        if self.selected_fields != '*':
            fields = [field.strip() for field in self.selected_fields.split(',')]
            result = [
                {key: row.get(key) for key in fields if key in row}
                for row in result
            ]
        return SimpleNamespace(data=result)


class FakeDatabase:
    def __init__(self, tables):
        self.tables = deepcopy(tables)
        self.counter = 0

    def table(self, name):
        return FakeQuery(self, name)

    def prepare(self, table, row):
        self.counter += 1
        saved = deepcopy(row)
        saved.setdefault('id', f'{table}-{self.counter}')
        now = datetime.now(timezone.utc).isoformat()
        saved.setdefault('reported_at', now)
        saved.setdefault('occurred_at', now)
        return saved


def make_app(database, require_auth=True):
    app = Flask(__name__)
    app.register_blueprint(api.rd_progress_bp)
    api._sb = lambda: database
    api._TOKEN = 'admin-shared-token'
    api._REQUIRE_AUTH = require_auth
    return app


def base_tables(member_token='member-secret'):
    now = datetime.now(timezone.utc)
    return {
        'rd_member': [
            {
                'id': 'm1',
                'name': '苗子豪',
                'email': 'miao@example.com',
                'role': 'engineer',
                'active': True,
            },
        ],
        'rd_member_token': [
            {
                'id': 't1',
                'member_id': 'm1',
                'token_hash': hashlib.sha256(member_token.encode()).hexdigest(),
                'expires_at': (now + timedelta(days=30)).isoformat(),
                'revoked_at': None,
            },
        ],
        'product_project': [
            {'id': 'p1', 'product_name': 'H260029A', 'part_no': 'ZZ-H260029A', 'stage': 'DVT', 'owner': '苗子豪'},
            {'id': 'p2', 'product_name': 'H260030B', 'part_no': 'ZZ-H260030B', 'stage': '立项研发', 'owner': '其他人'},
            {'id': 'p3', 'product_name': 'H260031C', 'part_no': 'ZZ-H260031C', 'stage': '立项研发', 'owner': '其他人'},
            {'id': 'p4', 'product_name': 'H250001D', 'part_no': 'ZZ-H250001D', 'stage': '停产', 'owner': '其他人'},
        ],
        'rd_project_member': [
            {'member_id': 'm1', 'project_id': 'p1', 'role': 'member'},
            {'member_id': 'm1', 'project_id': 'p2', 'role': 'viewer'},
        ],
        'rd_progress': [],
        'rd_artifact': [],
    }


def structured_payload(project_id='p1', event_id='rnd_1'):
    return {
        'reporter': '伪造姓名',
        'reporter_id': 'fake',
        'project': 'ZZ-H260029A',
        'project_id': project_id,
        'client_event_id': event_id,
        'summary': '验证装配间隙并记录干涉位置。',
        'status': '阻塞',
        'kind': 'blocker',
        'schema_version': 2,
        'next_step': '取得实测尺寸后修正基准并复测',
        'detail': {
            'objective': '消除端子侧干涉',
            'attempts': ['定位孔扩大 0.2 mm'],
            'observation': '端子侧仍有干涉',
            'hypothesis': '实物基准与模型基准不一致',
            'needed_help': '需要结构人员提供实测基准尺寸',
            'next_step': '取得实测尺寸后修正基准并复测',
            'event_class': 'work',
            'files': [{'path': '总装.SLDASM', 'kind': 'modified', 'change_count': 7, 'size': 1234}],
            'activity_ids': ['act_1'],
            'source': {'product': 'codex', 'plugin': 'soai-rd', 'version': '0.1.0'},
            'privacy': {'dialogue_included': False, 'file_content_included': False},
            'created_at': datetime.now(timezone.utc).isoformat(),
        },
    }


def test_member_identity_open_current_project_reporting_and_idempotency():
    database = FakeDatabase(base_tables())
    client = make_app(database).test_client()
    headers = {'Authorization': 'Bearer member-secret'}

    payload = structured_payload()
    first = client.post('/api/erp/ai/progress', json=payload, headers=headers)
    assert first.status_code == 200
    saved = database.tables['rd_progress'][0]
    assert saved['reporter'] == '苗子豪'
    assert saved['reporter_id'] == 'm1'
    assert saved['project_id'] == 'p1'
    assert saved['status'] == '已阻塞'
    assert saved['next_step'] == '取得实测尺寸后修正基准并复测'
    assert saved['event_detail']['next_step'] == '取得实测尺寸后修正基准并复测'
    assert saved['event_detail']['event_class'] == 'work'
    assert saved['event_detail']['files'][0]['path'] == '总装.SLDASM'
    assert saved['source_host'] is None

    duplicate = client.post('/api/erp/ai/progress', json=payload, headers=headers)
    assert duplicate.status_code == 200
    assert duplicate.get_json()['duplicate'] is True
    assert len(database.tables['rd_progress']) == 1

    viewer_project = structured_payload(project_id='p2', event_id='rnd_2')
    viewer_project['project'] = 'ZZ-H260030B'
    response = client.post('/api/erp/ai/progress', json=viewer_project, headers=headers)
    assert response.status_code == 200
    assert database.tables['rd_progress'][-1]['reporter_id'] == 'm1'

    unassigned_project = structured_payload(project_id='p3', event_id='rnd_3')
    unassigned_project['project'] = 'ZZ-H260031C'
    response = client.post('/api/erp/ai/progress', json=unassigned_project, headers=headers)
    assert response.status_code == 200
    assert database.tables['rd_progress'][-1]['project_id'] == 'p3'

    stopped_project = structured_payload(project_id='p4', event_id='rnd_4')
    stopped_project['project'] = 'ZZ-H250001D'
    response = client.post('/api/erp/ai/progress', json=stopped_project, headers=headers)
    assert response.status_code == 400
    assert '停产' in response.get_json()['error']


def test_progress_rejects_absolute_paths_and_file_content():
    database = FakeDatabase(base_tables())
    client = make_app(database).test_client()
    headers = {'Authorization': 'Bearer member-secret'}
    payload = structured_payload()
    payload['detail']['files'][0]['path'] = r'C:\Users\someone\private.SLDASM'
    assert client.post('/api/erp/ai/progress', json=payload, headers=headers).status_code == 400

    payload = structured_payload(event_id='rnd_bad_class')
    payload['detail']['event_class'] = 'chat-summary'
    response = client.post('/api/erp/ai/progress', json=payload, headers=headers)
    assert response.status_code == 400
    assert 'event_class' in response.get_json()['error']

    payload = structured_payload(event_id='rnd_2')
    payload['detail']['files'][0]['content'] = 'secret bytes'
    assert client.post('/api/erp/ai/progress', json=payload, headers=headers).status_code == 400

    payload = structured_payload(event_id='rnd_3')
    payload['detail'].pop('privacy')
    assert client.post('/api/erp/ai/progress', json=payload, headers=headers).status_code == 400

    payload = structured_payload(event_id='rnd_4')
    payload['artifacts'] = [{'title': '图纸', 'base64': 'secret bytes'}]
    assert client.post('/api/erp/ai/progress', json=payload, headers=headers).status_code == 400

    payload = structured_payload(event_id='rnd_5')
    payload['artifacts'] = [{'title': '图纸', 'url': 'data:text/plain;base64,c2VjcmV0'}]
    assert client.post('/api/erp/ai/progress', json=payload, headers=headers).status_code == 400


def test_private_artifact_upload_is_event_bound_deduplicated_and_downloadable(monkeypatch):
    database = FakeDatabase(base_tables())
    app = make_app(database)
    monkeypatch.setattr(
        api,
        '_create_artifact_upload_url',
        lambda bucket, path: f'https://storage.example/upload/{bucket}/{path}?token=signed',
    )
    monkeypatch.setattr(
        api,
        '_artifact_object_info',
        lambda _bucket, _path: {'metadata': {'size': 18}},
    )
    monkeypatch.setattr(
        api,
        '_create_artifact_download_url',
        lambda bucket, path, expires: f'https://storage.example/read/{bucket}/{path}?expires={expires}',
    )
    headers = {'Authorization': 'Bearer member-secret'}

    with app.test_client() as client:
        recorded = client.post(
            '/api/erp/ai/progress', json=structured_payload(), headers=headers
        )
        assert recorded.status_code == 200

        reserve_body = {
            'project_id': 'p1',
            'client_event_id': 'rnd_1',
            'relative_path': '仿真/磁场结果.aedt',
            'original_name': '磁场结果.aedt',
            'version_label': '仿真阶段结果',
            'size_bytes': 18,
            'sha256': 'a' * 64,
        }
        reserved = client.post(
            '/api/erp/ai/artifacts/reserve', json=reserve_body, headers=headers
        )
        assert reserved.status_code == 200
        reservation = reserved.get_json()
        assert reservation['success'] is True
        assert reservation['upload_required'] is True
        assert reservation['upload']['method'] == 'PUT'
        artifact_id = reservation['artifact']['id']

        completed = client.post(
            f'/api/erp/ai/artifacts/{artifact_id}/complete',
            json={'sha256': 'a' * 64, 'size_bytes': 18},
            headers=headers,
        )
        assert completed.status_code == 200
        assert completed.get_json()['artifact']['state'] == 'ready'
        assert database.tables['rd_progress'][0]['artifacts'][0]['id'] == artifact_id

        duplicate = client.post(
            '/api/erp/ai/artifacts/reserve', json=reserve_body, headers=headers
        )
        assert duplicate.status_code == 200
        assert duplicate.get_json()['duplicate'] is True
        assert duplicate.get_json()['upload_required'] is False
        assert len(database.tables['rd_artifact']) == 1

        overview = client.get(
            '/api/erp/ai/progress/overview?days=30&stale_days=7', headers=headers
        )
        assert overview.status_code == 200
        project = next(item for item in overview.get_json()['items'] if item['project_id'] == 'p1')
        assert project['artifact_count'] == 1
        assert project['artifacts'][0]['original_name'] == '磁场结果.aedt'

        download = client.get(
            f'/api/erp/ai/artifacts/{artifact_id}/download', headers=headers
        )
        assert download.status_code == 200
        assert download.get_json()['url'].startswith('https://storage.example/read/')


def test_artifact_reservation_waits_for_event_and_rejects_unsafe_files(monkeypatch):
    database = FakeDatabase(base_tables())
    app = make_app(database)
    monkeypatch.setattr(
        api,
        '_create_artifact_upload_url',
        lambda _bucket, _path: 'https://storage.example/upload?token=signed',
    )
    headers = {'Authorization': 'Bearer member-secret'}
    body = {
        'project_id': 'p1',
        'client_event_id': 'rnd_missing',
        'relative_path': '结果/报告.pdf',
        'size_bytes': 3,
        'sha256': 'b' * 64,
    }
    with app.test_client() as client:
        pending = client.post('/api/erp/ai/artifacts/reserve', json=body, headers=headers)
        assert pending.status_code == 409
        assert pending.get_json()['code'] == 'progress_pending'

        client.post('/api/erp/ai/progress', json=structured_payload(), headers=headers)
        body['client_event_id'] = 'rnd_1'
        body['relative_path'] = '../报告.pdf'
        unsafe = client.post('/api/erp/ai/artifacts/reserve', json=body, headers=headers)
        assert unsafe.status_code == 400

        body['relative_path'] = '结果/程序.exe'
        unsupported = client.post('/api/erp/ai/artifacts/reserve', json=body, headers=headers)
        assert unsupported.status_code == 400
        assert '文件类型' in unsupported.get_json()['error']


def test_bootstrap_returns_all_current_projects_and_excludes_stopped_projects():
    database = FakeDatabase(base_tables())
    client = make_app(database).test_client()
    response = client.get(
        '/api/erp/ai/progress/bootstrap',
        headers={'Authorization': 'Bearer member-secret'},
    )
    assert response.status_code == 200
    data = response.get_json()['data']
    assert data['member']['name'] == '苗子豪'
    assert [row['id'] for row in data['projects']] == ['p1', 'p2', 'p3']
    assert data['projects'][0]['code'] == 'ZZ-H260029A'
    by_id = {row['id']: row for row in data['projects']}
    assert by_id['p1']['role'] == 'member'
    assert by_id['p2']['role'] == 'viewer'
    assert by_id['p3']['role'] is None


def test_supabase_jwt_write_requires_exact_member_binding_and_ignores_body_identity(
        monkeypatch):
    database = FakeDatabase(base_tables())
    client = make_app(database).test_client()
    unbound_context = {
        'kind': 'supabase-jwt',
        'auth_user_id': 'u1',
        'member': {
            'id': None,
            'auth_user_id': 'u1',
            'name': 'rnd@example.com',
            'role': 'manager',
        },
        'manager': True,
    }
    monkeypatch.setattr(api, '_authenticate', lambda allow_legacy=True: (
        unbound_context, None
    ))
    denied = client.post('/api/erp/ai/progress', json=structured_payload())
    assert denied.status_code == 403
    assert database.tables['rd_progress'] == []

    bound_member = deepcopy(database.tables['rd_member'][0])
    bound_member['auth_user_id'] = 'u1'
    bound_context = {
        'kind': 'supabase-jwt',
        'auth_user_id': 'u1',
        'member': bound_member,
        'manager': False,
    }
    monkeypatch.setattr(api, '_authenticate', lambda allow_legacy=True: (
        bound_context, None
    ))
    payload = structured_payload(event_id='jwt_bound')
    payload['reporter'] = '伪造姓名'
    payload['reporter_id'] = 'm-other'
    accepted = client.post('/api/erp/ai/progress', json=payload)
    assert accepted.status_code == 200
    saved = database.tables['rd_progress'][0]
    assert saved['reporter'] == '苗子豪'
    assert saved['reporter_id'] == 'm1'


def test_code_only_project_lookup_rejects_same_field_and_cross_field_ambiguity():
    variants = [
        {
            'code': 'ZZ-H260029A',
            'project': {
                'id': 'duplicate-part-no',
                'product_name': 'another-name',
                'part_no': 'ZZ-H260029A',
                'stage': 'DVT',
            },
        },
        {
            'code': 'H260029A',
            'project': {
                'id': 'duplicate-product-name',
                'product_name': 'H260029A',
                'part_no': 'ZZ-OTHER',
                'stage': 'DVT',
            },
        },
        {
            'code': 'ZZ-H260029A',
            'project': {
                'id': 'cross-field-match',
                'product_name': 'ZZ-H260029A',
                'part_no': 'ZZ-CROSS',
                'stage': 'DVT',
            },
        },
    ]
    for index, variant in enumerate(variants):
        tables = base_tables()
        tables['product_project'].append(variant['project'])
        database = FakeDatabase(tables)
        client = make_app(database).test_client()
        payload = structured_payload(event_id=f'ambiguous_{index}')
        payload.pop('project_id')
        payload['project'] = variant['code']
        response = client.post(
            '/api/erp/ai/progress',
            json=payload,
            headers={'Authorization': 'Bearer member-secret'},
        )
        assert response.status_code == 409
        assert database.tables['rd_progress'] == []


def test_project_id_is_authoritative_and_part_no_is_canonical():
    database = FakeDatabase(base_tables())
    client = make_app(database).test_client()
    headers = {'Authorization': 'Bearer member-secret'}

    invalid_id = structured_payload(project_id='missing', event_id='invalid_id')
    response = client.post(
        '/api/erp/ai/progress', json=invalid_id, headers=headers
    )
    assert response.status_code == 400
    assert 'project_id' in response.get_json()['error']
    assert database.tables['rd_progress'] == []

    mismatched_part = structured_payload(event_id='wrong_part')
    mismatched_part['part_no'] = 'ZZ-H260030B'
    response = client.post(
        '/api/erp/ai/progress', json=mismatched_part, headers=headers
    )
    assert response.status_code == 400
    assert 'part_no' in response.get_json()['error']
    assert database.tables['rd_progress'] == []

    canonical = structured_payload(event_id='canonical_part')
    response = client.post(
        '/api/erp/ai/progress', json=canonical, headers=headers
    )
    assert response.status_code == 200
    assert database.tables['rd_progress'][0]['part_no'] == 'ZZ-H260029A'


def test_historical_project_backfill_only_accepts_unique_matches():
    sql = (BACKEND / 'sql' / 'rd_progress.sql').read_text(encoding='utf-8')
    assert 'candidate_project_matches' in sql
    assert 'unique_project_matches' in sql
    assert 'having count(*) = 1' in sql


def test_manager_overview_includes_silent_projects_and_historical_event_labels():
    tables = base_tables()
    now = datetime.now(timezone.utc)
    tables['rd_progress'] = [
        {
            'id': 'e1', 'project_id': 'p1', 'project': 'ZZ-H260029A',
            'reporter': '苗子豪', 'summary': '等待实测尺寸', 'status': '已阻塞',
            'occurred_at': (now - timedelta(days=1)).isoformat(),
            'reported_at': now.isoformat(),
        },
        {
            'id': 'e2', 'project_id': 'p2', 'project': 'ZZ-H260030B',
            'reporter': '其他人', 'summary': '完成首轮校核', 'status': '已完成',
            'occurred_at': (now - timedelta(days=10)).isoformat(),
            'reported_at': now.isoformat(),
        },
    ]
    tables['rd_project_overview'] = [
        {
            'project_id': 'p1',
            'latest_event_id': 'e1',
            'latest_summary': '等待实测尺寸',
            'latest_reporter': '苗子豪',
            'latest_status': '已阻塞',
            'latest_kind': 'blocker',
            'latest_blocked_by': '等待实测尺寸',
            'latest_next_step': '结构人员测量',
            'last_activity_at': (now - timedelta(days=1)).isoformat(),
            'recent_blocker_event_count': 1,
            'recent_waiting_event_count': 0,
            'recent_event_count': 1,
        },
        {
            'project_id': 'p2',
            'latest_event_id': 'e2',
            'latest_summary': '完成首轮校核',
            'latest_reporter': '其他人',
            'latest_status': '已完成',
            'latest_kind': 'progress',
            'last_activity_at': (now - timedelta(days=10)).isoformat(),
            'recent_blocker_event_count': 0,
            'recent_waiting_event_count': 0,
            'recent_event_count': 1,
        },
    ]
    database = FakeDatabase(tables)
    client = make_app(database).test_client()
    response = client.get(
        '/api/erp/ai/progress/overview?days=30&stale_days=7',
        headers={'Authorization': 'Bearer admin-shared-token'},
    )
    assert response.status_code == 200
    data = response.get_json()
    assert data['total_projects'] == 3
    assert data['active_projects'] == 2
    assert data['recent_blocker_events'] == 1
    by_id = {row['project_id']: row for row in data['items']}
    assert by_id['p1']['recent_blocker_event_count'] == 1
    assert by_id['p2']['is_stale'] is True
    assert by_id['p3']['latest_event'] is None
    unsupported = client.get(
        '/api/erp/ai/progress/overview?days=7',
        headers={'Authorization': 'Bearer admin-shared-token'},
    )
    assert unsupported.status_code == 400


def test_overview_groups_visible_recent_work_by_person_project_and_issue():
    tables = base_tables()
    now = datetime.now(timezone.utc)
    tables['rd_progress'] = [
        {
            'id': 'e1', 'project_id': 'p1', 'project': 'ZZ-H260029A',
            'reporter_id': 'm1', 'reporter': '苗子豪', 'reporter_role': 'engineer',
            'summary': '定位装配干涉', 'status': '已阻塞', 'kind': 'blocker',
            'blocked_by': '等待结构实测尺寸',
            'occurred_at': (now - timedelta(hours=2)).isoformat(),
            'reported_at': now.isoformat(),
        },
        {
            'id': 'e2', 'project_id': 'p2', 'project': 'ZZ-H260030B',
            'reporter_id': 'm1', 'reporter': '苗子豪', 'reporter_role': 'engineer',
            'summary': '完成首轮磁损校核', 'status': '已完成', 'kind': 'progress',
            'occurred_at': (now - timedelta(days=2)).isoformat(),
            'reported_at': now.isoformat(),
        },
        {
            'id': 'e2-help', 'project_id': 'p2', 'project': 'ZZ-H260030B',
            'reporter_id': 'm1', 'reporter': '苗子豪', 'reporter_role': 'engineer',
            'summary': '校核结果需要复核', 'status': '进行中', 'kind': 'progress',
            'event_detail': {'needed_help': '请主管确认边界条件'},
            'occurred_at': (now - timedelta(days=2, hours=1)).isoformat(),
            'reported_at': now.isoformat(),
        },
        {
            'id': 'e3', 'project_id': 'p2', 'project': 'ZZ-H260030B',
            'reporter_id': 'm2', 'reporter': '其他人', 'reporter_role': 'engineer',
            'summary': '等待样品', 'status': '等待', 'kind': 'waiting',
            'occurred_at': (now - timedelta(days=3)).isoformat(),
            'reported_at': now.isoformat(),
        },
        {
            'id': 'too-old', 'project_id': 'p1', 'project': 'ZZ-H260029A',
            'reporter_id': 'm3', 'reporter': '历史人员',
            'summary': '历史活动', 'status': '已完成', 'kind': 'progress',
            'occurred_at': (now - timedelta(days=31)).isoformat(),
            'reported_at': now.isoformat(),
        },
    ]
    tables['rd_project_overview'] = []
    database = FakeDatabase(tables)
    client = make_app(database).test_client()

    response = client.get(
        '/api/erp/ai/progress/overview?days=30&stale_days=7',
        headers={'Authorization': 'Bearer admin-shared-token'},
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data['active_people'] == 2
    assert data['recent_event_count'] == 4
    people = {row['reporter_id']: row for row in data['people']}
    miao = people['m1']
    assert miao['reporter'] == '苗子豪'
    assert miao['recent_event_count'] == 3
    assert miao['project_count'] == 2
    assert miao['latest_event']['id'] == 'e1'
    assert [row['id'] for row in miao['recent_activities']] == [
        'e1', 'e2', 'e2-help',
    ]
    assert [row['id'] for row in miao['recent_issues']] == ['e1', 'e2-help']
    assert miao['recent_issue_count'] == 2
    assert miao['recent_blocker_event_count'] == 1
    assert miao['recent_waiting_event_count'] == 0
    projects = {row['project_id']: row for row in miao['projects']}
    assert projects['p1']['project_name'] == 'H260029A'
    assert projects['p1']['recent_event_count'] == 1
    assert projects['p2']['stage'] == '立项研发'
    assert projects['p2']['recent_event_count'] == 2
    assert people['m2']['recent_waiting_event_count'] == 1


def test_overview_separates_archive_backfill_from_real_project_work():
    tables = base_tables()
    now = datetime.now(timezone.utc)
    archive_time = (now - timedelta(hours=1)).isoformat()
    work_time = (now - timedelta(days=2)).isoformat()
    tables['rd_progress'] = [
        {
            'id': 'archive-newest', 'project_id': 'p1',
            'project': 'ZZ-H260029A', 'reporter_id': 'm-archive',
            'reporter': '资料整理人',
            'summary': '[ZZ-H260029A]｜历史研发资料补录完成：共 16 项文件元数据已归档。',
            'event_detail': {
                'objective': '首次补录路径中明确标注项目编号的历史研发资料',
                'observation': '仅发送文件路径及变更元数据。',
                'next_step': '核对资料完整性后开始下一轮设计',
                'event_class': 'archive',
                'files': [{'path': 'archive/drawing.pdf'}],
            },
            'category': None, 'kind': 'milestone', 'status': '已完成',
            'next_step': '核对资料完整性后开始下一轮设计',
            'source': 'codex', 'occurred_at': archive_time,
            'reported_at': archive_time,
        },
        {
            'id': 'real-work', 'project_id': 'p1',
            'project': 'ZZ-H260029A', 'reporter_id': 'm1',
            'reporter': '苗子豪', 'summary': '完成绕组温升首轮测试',
            'event_detail': {
                'objective': '验证额定负载温升',
                'observation': '热点温度低于限值',
            },
            'kind': 'experiment', 'status': '已完成', 'source': 'codex',
            'next_step': '复测高温工况', 'occurred_at': work_time,
            'reported_at': work_time,
        },
        {
            'id': 'archive-only', 'project_id': 'p2',
            'project': 'ZZ-H260030B', 'reporter_id': 'm-archive',
            'reporter': '资料整理人', 'summary': '旧资料导入',
            'event_detail': {'event_class': 'historical_backfill'},
            'kind': 'milestone', 'status': '已完成', 'source': 'codex',
            'occurred_at': archive_time, 'reported_at': archive_time,
        },
        {
            'id': 'baseline-only', 'project_id': 'p3',
            'project': 'ZZ-H260031C', 'reporter_id': 'm1',
            'reporter': '苗子豪', 'summary': '项目阶段资料总结',
            'event_detail': {
                'objective': '形成已有研发工作的阶段基线',
                'observation': '已完成样机结构设计，尚未完成温升验证',
                'next_step': '资源允许后继续温升试验',
                'event_class': 'archive',
            },
            'kind': 'milestone', 'status': '进行中', 'source': 'codex',
            'next_step': '资源允许后继续温升试验',
            'occurred_at': archive_time, 'reported_at': archive_time,
        },
    ]
    tables['rd_project_overview'] = [
        {
            'project_id': 'p1', 'latest_event_id': 'archive-newest',
            'latest_summary': '[ZZ-H260029A]｜历史研发资料补录完成',
            'latest_reporter': '资料整理人', 'latest_status': '已完成',
            'latest_kind': 'milestone', 'last_activity_at': archive_time,
            'recent_event_count': 2,
        },
        {
            'project_id': 'p2', 'latest_event_id': 'archive-only',
            'latest_summary': '旧资料导入', 'latest_reporter': '资料整理人',
            'latest_status': '已完成', 'latest_kind': 'milestone',
            'last_activity_at': archive_time, 'recent_event_count': 1,
        },
        {
            'project_id': 'p3', 'latest_event_id': 'baseline-only',
            'latest_summary': '项目阶段资料总结', 'latest_reporter': '苗子豪',
            'latest_status': '进行中', 'latest_kind': 'milestone',
            'last_activity_at': archive_time, 'recent_event_count': 1,
        },
    ]
    database = FakeDatabase(tables)
    client = make_app(database).test_client()

    response = client.get(
        '/api/erp/ai/progress/overview?days=30&stale_days=7',
        headers={'Authorization': 'Bearer admin-shared-token'},
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data['total_projects'] == 3
    assert data['active_projects'] == 1
    assert data['recent_event_count'] == 1
    assert data['active_people'] == 1
    assert [row['reporter'] for row in data['people']] == ['苗子豪']
    by_project = {row['project_id']: row for row in data['items']}
    project = by_project['p1']
    assert project['latest_event']['id'] == 'real-work'
    assert [row['id'] for row in project['work_events']] == ['real-work']
    assert project['work_events'][0]['event_detail']['observation'] == '热点温度低于限值'
    assert project['work_events'][0]['next_step'] == '复测高温工况'
    assert project['recent_event_count'] == 1
    assert project['archive_event_count'] == 1
    assert project['baseline_event_count'] == 1
    assert project['baseline_event']['id'] == 'archive-newest'
    assert project['last_archive_at'] == archive_time
    assert project['last_activity_at'] == work_time
    archive_only = by_project['p2']
    assert archive_only['latest_event'] is None
    assert archive_only['work_events'] == []
    assert archive_only['recent_event_count'] == 0
    assert archive_only['archive_event_count'] == 1
    assert archive_only['baseline_event_count'] == 0
    assert archive_only['baseline_event'] is None
    assert archive_only['last_archive_at'] == archive_time
    assert archive_only['last_activity_at'] is None
    assert archive_only['is_stale'] is True
    baseline_only = by_project['p3']
    assert baseline_only['latest_event'] is None
    assert baseline_only['work_events'] == []
    assert baseline_only['recent_event_count'] == 0
    assert baseline_only['archive_event_count'] == 1
    assert baseline_only['baseline_event_count'] == 1
    assert baseline_only['baseline_event']['id'] == 'baseline-only'
    assert baseline_only['baseline_event']['event_detail']['observation'] == (
        '已完成样机结构设计，尚未完成温升验证'
    )
    assert baseline_only['last_activity_at'] is None
    assert baseline_only['is_stale'] is True


def test_archive_classifier_accepts_explicit_kind_without_historical_wording():
    assert api._is_archive_event({
        'kind': 'archive',
        'summary': 'Imported legacy project files',
        'event_detail': {},
    })
    assert not api._is_archive_event({
        'kind': 'milestone',
        'summary': '完成首轮样机评审',
        'event_detail': {'objective': '确认设计风险'},
    })
    assert api._is_archive_event({
        'kind': 'milestone',
        'summary': '历史研发资料自动补录：平面固态变压器SST，本批40项',
        'event_detail': {},
    })
    assert api._is_project_baseline_event({
        'kind': 'archive',
        'summary': '项目阶段资料总结',
        'next_step': '继续温升试验',
        'event_detail': {
            'objective': '形成已有研发工作的阶段基线',
            'observation': '已完成样机结构设计',
        },
    })
    assert not api._is_project_baseline_event({
        'kind': 'archive',
        'summary': '只导入了一批文件',
        'event_detail': {'objective': '整理目录'},
    })


def test_member_overview_people_stays_within_existing_project_visibility():
    tables = base_tables()
    now = datetime.now(timezone.utc).isoformat()
    tables['rd_progress'] = [
        {
            'id': 'visible', 'project_id': 'p1', 'project': 'ZZ-H260029A',
            'reporter_id': 'm1', 'reporter': '苗子豪',
            'summary': '可见活动', 'status': '进行中', 'kind': 'progress',
            'occurred_at': now, 'reported_at': now,
        },
        {
            'id': 'hidden', 'project_id': 'p3', 'project': 'ZZ-H260031C',
            'reporter_id': 'm2', 'reporter': '其他人',
            'summary': '不可见活动', 'status': '已阻塞', 'kind': 'blocker',
            'blocked_by': '不应泄露', 'occurred_at': now, 'reported_at': now,
        },
    ]
    tables['rd_project_overview'] = []
    database = FakeDatabase(tables)
    client = make_app(database).test_client()

    response = client.get(
        '/api/erp/ai/progress/overview?days=30&stale_days=7',
        headers={'Authorization': 'Bearer member-secret'},
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data['recent_event_count'] == 1
    assert data['active_people'] == 1
    assert [row['reporter'] for row in data['people']] == ['苗子豪']
    assert data['people'][0]['latest_event']['id'] == 'visible'
    assert data['recent_blockers'] == []


def test_manager_can_issue_revocable_token_and_grant_project():
    database = FakeDatabase(base_tables())
    client = make_app(database).test_client()
    admin_headers = {'Authorization': 'Bearer admin-shared-token'}
    issued = client.post(
        '/api/erp/ai/members/m1/tokens',
        json={'label': '苗子豪电脑', 'expires_days': 30},
        headers=admin_headers,
    )
    assert issued.status_code == 200
    plain = issued.get_json()['token']
    stored = database.tables['rd_member_token'][-1]
    assert plain.startswith('soai_')
    assert plain not in str(stored)
    assert stored['token_hash'] == hashlib.sha256(plain.encode()).hexdigest()

    granted = client.post(
        '/api/erp/ai/members/m1/projects',
        json={'project_id': 'p3', 'role': 'member'},
        headers=admin_headers,
    )
    assert granted.status_code == 200
    bootstrap = client.get(
        '/api/erp/ai/progress/bootstrap',
        headers={'Authorization': f'Bearer {plain}'},
    )
    assert bootstrap.status_code == 200
    projects = {
        row['id']: row for row in bootstrap.get_json()['data']['projects']
    }
    assert set(projects) == {'p1', 'p2', 'p3'}
    assert projects['p3']['role'] == 'member'


def test_auth_is_fail_closed_and_personal_manager_token_cannot_mutate_members():
    tables = base_tables()
    tables['rd_member'][0]['role'] = 'manager'
    database = FakeDatabase(tables)
    client = make_app(database).test_client()

    assert client.get('/api/erp/ai/progress').status_code == 401
    denied = client.post(
        '/api/erp/ai/members/m1/projects',
        json={'project_id': 'p3', 'role': 'member'},
        headers={'Authorization': 'Bearer member-secret'},
    )
    assert denied.status_code == 403


def test_supabase_user_requires_exact_auth_user_binding_not_email_match():
    tables = base_tables()
    database = FakeDatabase(tables)
    api._sb = lambda: database
    assert api._member_for_auth_user({'id': 'u1', 'email': 'miao@example.com'}) is None
    database.tables['rd_member'][0]['auth_user_id'] = 'u1'
    assert api._member_for_auth_user({'id': 'u1', 'email': 'miao@example.com'})['id'] == 'm1'


def test_list_uses_occurrence_time_and_hides_raw_fields():
    tables = base_tables()
    now = datetime.now(timezone.utc)
    tables['rd_progress'] = [
        {
            'id': 'old',
            'project_id': 'p1',
            'project': 'ZZ-H260029A',
            'reporter': '苗子豪',
            'summary': '离线期间的旧活动',
            'status': '进行中',
            'occurred_at': (now - timedelta(days=10)).isoformat(),
            'reported_at': now.isoformat(),
            'raw': {'dialogue': 'must not leak'},
        },
        {
            'id': 'recent',
            'project_id': 'p1',
            'project': 'ZZ-H260029A',
            'reporter': '苗子豪',
            'summary': '今天的活动',
            'status': '进行中',
            'occurred_at': now.isoformat(),
            'reported_at': now.isoformat(),
            'raw': {'dialogue': 'must not leak'},
        },
        {
            'id': 'unassigned',
            'project_id': 'p3',
            'project': 'ZZ-H260031C',
            'reporter': '其他人',
            'summary': '其他项目的活动',
            'status': '进行中',
            'occurred_at': now.isoformat(),
            'reported_at': now.isoformat(),
        },
    ]
    database = FakeDatabase(tables)
    client = make_app(database).test_client()
    response = client.get(
        '/api/erp/ai/progress?days=1',
        headers={'Authorization': 'Bearer member-secret'},
    )
    assert response.status_code == 200
    items = response.get_json()['items']
    assert [item['id'] for item in items] == ['recent']
    assert 'raw' not in items[0]


def test_auto_collection_can_be_switched_off_and_skips_chitchat(monkeypatch):
    # 自动采集现在默认开(客户端是 tools/soai_notify.py),只留 RD_DISABLE_AUTO 一个关闭开关。
    database = FakeDatabase(base_tables())
    client = make_app(database, require_auth=False).test_client()
    monkeypatch.setenv('RD_DISABLE_AUTO', '1')
    response = client.post('/api/erp/ai/progress/auto', json={'reporter': '测试'})
    assert response.status_code == 200
    assert 'RD_DISABLE_AUTO' in response.get_json()['skipped']
    monkeypatch.delenv('RD_DISABLE_AUTO')
    response = client.post('/api/erp/ai/progress/auto', json={'reporter': '测试', 'user_input': '在吗'})
    assert response.status_code == 200
    assert '闲聊' in response.get_json()['skipped']
    assert database.tables['rd_progress'] == []
