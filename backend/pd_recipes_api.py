"""ERP owns immutable PD recipes. Workstations receive scoped, revocable read keys."""
import hashlib
import hmac
import re
import secrets
import uuid
import threading
import time
from flask import Blueprint, jsonify, request
from pdtest_api import _sb, _reader_auth, _bad, _text
from pd_recipe_validation import validate_recipe, digest

pd_recipes_bp = Blueprint('pd_recipes', __name__)
BASE = '/api/erp/pdtest'
CHANNEL_META = 'channel_id,name,demo,revoked,created_at'
_registration_lock = threading.Lock()


def _channel():
    """Return the authenticated PD channel, including its production/demo scope."""
    channel_id = request.headers.get('X-PD-Channel', '')
    secret = request.headers.get('X-PD-Key', '')
    if not re.fullmatch('[a-f0-9]{32}', channel_id) or not re.fullmatch('[a-f0-9]{64}', secret):
        raise PermissionError('请先在ERP生成工位同步码。')
    rows = _sb().table('pdtest_recipe_channels').select('*').eq('channel_id', channel_id).limit(1).execute().data
    if not rows or rows[0]['revoked'] or not hmac.compare_digest(rows[0]['key_hash'], hashlib.sha256(secret.encode()).hexdigest()):
        raise PermissionError('同步码无效或已撤销。')
    return rows[0]


def _latest(demo):
    return _sb().table('pdtest_recipes_latest').select('*').eq('demo', demo).order('saved_at', desc=True).limit(1000).execute().data or []


@pd_recipes_bp.route(BASE + '/recipes', methods=['GET', 'POST'])
def recipes():
    if not _reader_auth(): return _bad('请登录ERP。',401)
    if request.method == 'GET':
        try: return jsonify(ok=True, items=_latest(request.args.get('demo') == '1'))
        except Exception: return _bad('线上配方暂不可用。',503)
    try:
        if request.content_length and request.content_length > 128 * 1024: return _bad('配方内容过大。',413)
        body = request.get_json()
        if not isinstance(body,dict): return _bad('请求格式无效。')
        name = _text(body.get('name')); product = _text(body.get('product_code')) or ''
        if not name or len(name)>80: return _bad('配方名称为1～80字符。')
        recipe = validate_recipe(body.get('recipe'))
        demo = body.get('demo',False)
        if type(demo) is not bool: return _bad('演示标记无效。')
        recipe_id = body.get('recipe_id') or uuid.uuid4().hex
        if not re.fullmatch('[a-f0-9]{32}',recipe_id): return _bad('配方ID无效。')
        expected = body.get('expected_revision',0)
        if type(expected) is not int or not 0<=expected<999999: return _bad('配方版本无效。')
        db = _sb()
        prior = db.table('pdtest_recipe_versions').select('*').eq('recipe_id',recipe_id).order('revision',desc=True).limit(1).execute().data
        if (prior[0]['revision'] if prior else 0) != expected: return _bad('线上配方已更新，请重新载入后修改。',409)
        if prior and prior[0]['demo'] != demo: return _bad('不能改变配方的生产/演示类别。')
        row = dict(recipe_id=recipe_id, revision=expected+1, name=name, product_code=product,
                   recipe=recipe, digest=digest(recipe), demo=demo)
        try: result = db.table('pdtest_recipe_versions').insert(row).execute().data
        except Exception:
            exists = db.table('pdtest_recipe_versions').select('revision').eq('recipe_id',recipe_id).eq('revision',expected+1).execute().data
            if exists: return _bad('配方版本冲突，请重新载入。',409)
            raise
        return jsonify(ok=True, item=result[0])
    except (ValueError, TypeError, OverflowError): return _bad('配方格式或参数范围无效，请核对全部字段。')
    except Exception: return _bad('保存线上配方失败，未确认发布。',503)


@pd_recipes_bp.route(BASE + '/recipe-channels', methods=['GET','POST'])
def channels():
    if not _reader_auth(): return _bad('请登录ERP。',401)
    try:
        db = _sb()
        if request.method == 'GET':
            rows = db.table('pdtest_recipe_channels').select(CHANNEL_META).order('created_at',desc=True).limit(200).execute().data
            return jsonify(ok=True,items=rows)
        body = request.get_json() or {}
        name = _text(body.get('name')); demo = body.get('demo',False)
        if not name or len(name)>80 or type(demo) is not bool: return _bad('请填写工位名称。')
        channel_id = uuid.uuid4().hex; secret = secrets.token_hex(32)
        row = dict(channel_id=channel_id,name=name,demo=demo,revoked=False,
                   key_hash=hashlib.sha256(secret.encode()).hexdigest())
        db.table('pdtest_recipe_channels').insert(row).execute()
        return jsonify(ok=True,channel_id=channel_id,code='pd1.'+channel_id+'.'+secret)
    except Exception: return _bad('同步码服务暂不可用。',503)


@pd_recipes_bp.route(BASE + '/recipe-channels/<channel_id>/revoke',methods=['POST'])
def revoke(channel_id):
    if not _reader_auth(): return _bad('请登录ERP。',401)
    if not re.fullmatch('[a-f0-9]{32}',channel_id): return _bad('工位ID无效。')
    try:
        _sb().table('pdtest_recipe_channels').update({'revoked':True}).eq('channel_id',channel_id).execute()
        return jsonify(ok=True)
    except Exception: return _bad('撤销失败。',503)


@pd_recipes_bp.route('/api/pdtest/recipes/sync')
def sync():
    try:
        channel = _channel()
        return jsonify(ok=True,items=_latest(channel['demo']),channel_name=channel['name'])
    except PermissionError as exc: return _bad(str(exc),401)
    except Exception: return _bad('线上配方暂不可用，已缓存配方仍保留。',503)


@pd_recipes_bp.route('/api/pdtest/stations/register', methods=['POST'])
def register_station():
    """Register one installation in the existing station directory; retries reuse its ID.

    A production PD channel permits initial registration only, never editing an
    existing station. Conflicting names or a different channel require ERP review.
    """
    try:
        channel = _channel()
        if channel['demo']: return _bad('演示同步码不能登记生产工位。',403)
        body = request.get_json()
        if not isinstance(body, dict): return _bad('登记内容无效。')
        dep = body.get('deployment_id', '')
        if not isinstance(dep, str) or not re.fullmatch('pd-[a-f0-9]{16}', dep): return _bad('工位ID无效。')
        if any(not isinstance(body.get(key), str) for key in ('company', 'line', 'station')):
            return _bad('公司、产线和工位必须为文本。')
        values = {key: _text(body.get(key)) for key in ('company', 'line', 'station')}
        if any(not v or len(v) > 200 for v in values.values()): return _bad('请填写公司、产线和工位，各不超过200字。')
        from deployment_config import DEPLOY_TABLE, TEST_BASE_TOKEN, _list_records_of, _feishu_api, _flatten_text
        marker = 'PDTest channel:' + channel['channel_id']
        with _registration_lock:
            prior = [r for r in _list_records_of(DEPLOY_TABLE)
                     if _flatten_text((r.get('fields') or {}).get('工位ID')) == dep]
            if prior:
                fields = prior[0].get('fields') or {}
                actual = {k: _flatten_text(fields.get(f)) for k, f in
                          (('company', '公司'), ('line', '产线'), ('station', '工段'))}
                if len(prior) != 1 or actual != values or _flatten_text(fields.get('说明')) != marker:
                    return _bad('该工位ID已登记且信息不同，请在ERP核对。',409)
                if (_flatten_text(fields.get('启用')) or '启用') != '启用':
                    return _bad('该工位已停用，请联系ERP管理员。',403)
                record_id = prior[0]['record_id']
            else:
                result = _feishu_api('POST', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{DEPLOY_TABLE}/records',
                    json={'fields': {'工位ID': dep, '公司': values['company'], '产线': values['line'],
                                    '工段': values['station'], '说明': marker, '启用': '启用',
                                    '注册时间': int(time.time() * 1000)}})
                record_id = result['record']['record_id']
        return jsonify(ok=True, deployment_id=dep, record_id=record_id)
    except PermissionError as exc: return _bad(str(exc),401)
    except Exception: return _bad('登记结果未确认；请用相同工位ID重试，勿重新生成。',503)
