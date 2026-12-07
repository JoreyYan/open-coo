"""Owner-scoped Feishu delivery progress and idempotent ERP task projections."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid

from jsonschema import Draft202012Validator
import requests


def _tool(name, description, properties, required):
    return {'name': name, 'description': description, 'inputSchema': {
        'type': 'object', 'additionalProperties': False,
        'properties': properties, 'required': required}}


_id = {'type': 'string', 'minLength': 1, 'maxLength': 200}
CATALOG = [
    _tool('get_delivery_board', '读取本人已接通的飞书产品交付甘特图、稳定节点编号、原计划、最新进展与ERP同步状态。先读后更新；库存、PCB与成品、不同发货阶段、备选节奏不可累计。未知写入回执也用此工具核对，不重复登记任务。',
          {'board_id': _id}, []),
    _tool('update_delivery_progress', '更新飞书甘特图已有节点的进展。progress必须逐字来自本次真实用户汇报，禁止从历史或自动跟进提示生成事实。只补进展与历史，不改原排程、数量、负责人或完成状态，不创建ERP任务；先get_delivery_board定位产品和稳定节点。',
          {'board_id': _id, 'record_key': _id,
           'progress': {'type': 'string', 'minLength': 2, 'maxLength': 8000}},
          ['board_id', 'record_key', 'progress']),
]


def _root():
    return Path(os.environ['COO_DELIVERY_BOARD_STATE_DIR'])


def _boards():
    if not os.getenv('COO_DELIVERY_BOARD_STATE_DIR'):
        return []
    path = _root() / 'boards.json'
    if not path.exists():
        return []
    value = json.loads(path.read_text(encoding='utf-8'))
    if value.get('version') != 1 or not isinstance(value.get('boards'), list):
        raise ValueError('交付看板配置版本无效')
    boards = value['boards']
    for board in boards:
        for key in ('id', 'owner_id', 'app_token', 'table_id', 'task_table_id', 'url'):
            if not isinstance(board.get(key), str) or not board[key]:
                raise ValueError('交付看板缺少配置：' + key)
        if not isinstance(board.get('products'), dict) or not isinstance(board.get('records'), list):
            raise ValueError('交付看板缺少产品与稳定节点映射')
    return boards


@contextmanager
def _db():
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / 'sync.sqlite', timeout=40)
    db.row_factory = sqlite3.Row
    try:
        db.execute('CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, owner TEXT NOT NULL, board TEXT NOT NULL, record_key TEXT NOT NULL, payload TEXT NOT NULL, result TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS sync_status (board TEXT PRIMARY KEY, checked_at TEXT NOT NULL, error TEXT)')
        db.commit()
        db.execute('BEGIN IMMEDIATE')
        yield db
        db.commit()
    finally:
        db.close()


def _api(method, board, suffix, body=None, params=None, table=None):
    import feishu
    path = '/bitable/v1/apps/' + board['app_token'] + '/tables/' + (table or board['table_id']) + suffix
    response = requests.request(method, feishu._FS + path, headers=feishu._h(),
                                json=body, params=params, timeout=20)
    response.raise_for_status()
    value = response.json()
    if value.get('code') != 0:
        raise RuntimeError('飞书交付表操作失败：' + str(value.get('code')) + ' ' + str(value.get('msg')))
    return value.get('data', {})


def _records(board, table=None):
    result = []
    params = {'page_size': 500}
    while True:
        page = _api('GET', board, '/records', params=params, table=table)
        result.extend(page.get('items') or [])
        if not page.get('has_more'):
            return result
        params['page_token'] = page['page_token']


def _text(value):
    if isinstance(value, list):
        return ''.join(str(v.get('text', '')) for v in value if isinstance(v, dict))
    return str(value or '')


def _receipt(board, key, record):
    return {'success': True, 'verified': True, 'board_id': board['id'], 'record_key': key,
            'record_id': record['record_id'], 'progress': _text(record['fields'].get('最新进展')),
            'url': board['url']}


def _verify_pending(db, board, records, owner):
    indexed = {r['record_id']: r for r in records}
    results = []
    for op in db.execute('SELECT * FROM operations WHERE owner=? AND board=?', (owner, board['id'])):
        if op['result']:
            results.append({'operation_id': op['id'], 'result': json.loads(op['result'])})
            continue
        payload = json.loads(op['payload'])
        record = indexed.get(payload['record_id'])
        if record and all(record['fields'].get(k) == v for k, v in payload['fields'].items()):
            result = _receipt(board, op['record_key'], record)
            db.execute('UPDATE operations SET result=? WHERE id=?', (json.dumps(result, ensure_ascii=False), op['id']))
            results.append({'operation_id': op['id'], 'result': result})
    return results[-100:]


def run(request):
    """Bind board access to the verified user; only current human reports can write."""
    args = request.get('arguments', {})
    definition = next(t for t in CATALOG if t['name'] == request['name'])
    Draft202012Validator(definition['inputSchema']).validate(args)
    owner = request['principal_id']
    boards = [b for b in _boards() if b['owner_id'] == owner]
    if args.get('board_id'):
        boards = [b for b in boards if b['id'] == args['board_id']]
        if not boards:
            raise PermissionError('当前身份没有该交付看板权限')
    if request['name'] == 'get_delivery_board':
        result = []
        if not boards:
            return {'boards': []}
        with _db() as db:
            for board in boards:
                records = _records(board)
                meaningful = [r for r in records if _text(r['fields'].get('稳定编号'))]
                counts = {product: sum(r['fields'].get('产品') == product for r in meaningful)
                          for product in board['products']}
                tasks = [r for r in _records(board, board['task_table_id']) if _text(r['fields'].get('任务号'))]
                status = db.execute('SELECT checked_at,error FROM sync_status WHERE board=?', (board['id'],)).fetchone()
                result.append({'board_id': board['id'], 'url': board['url'], 'products': board['products'],
                               'record_count': len(meaningful), 'product_counts': counts,
                               'erp_task_count': len(tasks), 'erp_tasks': tasks,
                               'records': meaningful, 'erp_sync': dict(status) if status else None,
                               'receipts': _verify_pending(db, board, records, owner)})
        return {'boards': result}
    if not request.get('human_message') or args['progress'] not in request.get('source_message', ''):
        raise PermissionError('进展必须来自本次已验证用户的实际汇报，自动提示和历史不能作为新进展')
    board = boards[0]
    entry = next((r for r in board['records'] if r['key'] == args['record_key']), None)
    if not entry:
        raise ValueError('稳定节点不在该产品交付看板中，先读取已有节点，不新建任务')
    with _db() as db:
        previous = db.execute('SELECT * FROM operations WHERE id=?', (request['operation_id'],)).fetchone()
        if previous:
            if previous['owner'] != owner or previous['board'] != board['id'] or previous['record_key'] != entry['key']:
                raise PermissionError('操作回执不属于当前身份和节点')
            if json.loads(previous['payload'])['fields']['最新进展'] != args['progress']:
                raise ValueError('同一操作标识不能更换进展内容')
            if previous['result']:
                return json.loads(previous['result'])
            found = _verify_pending(db, board, _records(board), owner)
            receipt = next((r['result'] for r in found if r['operation_id'] == previous['id']), None)
            if receipt:
                return receipt
            raise RuntimeError('原写入回执仍未确认，只读核实，不重复提交')
        record = _api('GET', board, '/records/' + entry['record_id'])['record']
        if _text(record['fields'].get('稳定编号')) != entry['key'] or record['fields'].get('产品') != entry['product']:
            raise ValueError('交付节点产品或稳定编号已变化，拒绝写入错误归属')
        now = datetime.now(timezone.utc)
        history = _text(record['fields'].get('进展历史'))
        old = _text(record['fields'].get('最新进展'))
        if not history:
            history = '初始汇报：' + old
        history += '\n' + now.isoformat() + '：' + args['progress']
        if len(history) > 80000:
            raise ValueError('进展历史已满，须归档后继续；未覆盖旧历史')
        fields = {'最新进展': args['progress'], '进展历史': history,
                  '进展更新时间': int(now.timestamp()*1000), '更新凭据': request['operation_id']}
        payload = {'record_id': entry['record_id'], 'fields': fields}
        db.execute('INSERT INTO operations(id,owner,board,record_key,payload) VALUES(?,?,?,?,?)',
                   (request['operation_id'], owner, board['id'], entry['key'], json.dumps(payload, ensure_ascii=False)))
        db.commit()  # The attempted payload survives process death and an unknown HTTP response.
        _api('PUT', board, '/records/' + entry['record_id'], {'fields': fields})
        actual = _api('GET', board, '/records/' + entry['record_id'])['record']
        if any(actual['fields'].get(k) != v for k, v in fields.items()):
            raise RuntimeError('进展读回尚未一致，保留待核实回执')
        result = _receipt(board, entry['key'], actual)
        db.execute('UPDATE operations SET result=? WHERE id=?', (json.dumps(result, ensure_ascii=False), request['operation_id']))
        return result


def _product(task):
    if task.get('scope_kind') == 'system':
        return ''
    if task.get('product_code'):
        return task['product_code']
    match = re.match(r'^归属产品料号[：:]\s*([A-Z0-9-]+)(?:\s|$)', task.get('detail') or '')
    return match[1] if match else ''


def _projection(task, product, code):
    progress = task.get('progress') or {}
    return {'任务号': task['task_no'], '产品': product, '产品料号': code, '事项': task.get('title') or '',
            '负责人': task.get('owner') or '', 'ERP登记状态': task.get('status') or '',
            '最新进展': '\n'.join(str(progress[k]) for k in ('text', 'waiting_on') if progress.get(k)),
            '截止时间': task.get('due_date') or '', '来源更新时间': progress.get('at') or task.get('updated_at') or ''}


def sync(tasks):
    """Project explicit product tasks without changing ERP, baseline plans, or manual progress."""
    errors = []
    for board in _boards():
        try:
            with _db() as db:
                by_code = {v: k for k, v in board['products'].items()}
                eligible = {t['task_no']: t for t in tasks if t.get('task_no') and _product(t) in by_code}
                existing = {_text(r['fields'].get('任务号')): r for r in _records(board, board['task_table_id'])}
                for number, task in eligible.items():
                    fields = _projection(task, by_code[_product(task)], _product(task))
                    digest = hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                    fields['同步凭据'] = digest
                    old = existing.get(number)
                    if old:
                        if any(_text(old['fields'].get(k)) != str(v) for k, v in fields.items()):
                            _api('PUT', board, '/records/' + old['record_id'], {'fields': fields}, table=board['task_table_id'])
                    else:
                        _api('POST', board, '/records', {'fields': fields}, table=board['task_table_id'],
                             params={'client_token': str(uuid.UUID(bytes=hashlib.sha256((board['app_token'] + '/' + number).encode()).digest()[:16], version=4))})
                main = {r['record_id']: r for r in _records(board)}
                for entry in board['records']:
                    record = main.get(entry['record_id'])
                    if not record:
                        raise ValueError('交付节点已不存在：' + entry['key'])
                    if _text(record['fields'].get('稳定编号')) != entry['key'] or record['fields'].get('产品') != entry['product']:
                        raise ValueError('节点归属已变化：' + entry['key'])
                    related = [eligible[n] for n in entry.get('refs', []) if n in eligible
                               and _product(eligible[n]) == board['products'][entry['product']]]
                    fields = {'ERP同步进展': '\n\n'.join(t['task_no'] + '：' + (_projection(t, '', '')['最新进展'] or '暂无登记进展') for t in related),
                              'ERP负责人': '、'.join(dict.fromkeys(t.get('owner') or '' for t in related)),
                              'ERP登记状态': '；'.join(t['task_no'] + ' ' + (t.get('status') or '') for t in related)}
                    if any(_text(record['fields'].get(k)) != v for k, v in fields.items()):
                        _api('PUT', board, '/records/' + entry['record_id'], {'fields': fields})
                db.execute('INSERT OR REPLACE INTO sync_status VALUES(?,?,NULL)',
                           (board['id'], datetime.now(timezone.utc).isoformat()))
        except Exception as error:
            with _db() as db:
                db.execute('INSERT OR REPLACE INTO sync_status VALUES(?,?,?)',
                           (board['id'], datetime.now(timezone.utc).isoformat(), str(error)))
            errors.append({'board_id': board['id'], 'error': str(error)})
    return errors
