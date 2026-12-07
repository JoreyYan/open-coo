"""工位管理 + 参数下发。
飞书是软件端唯一能连的通道，所以参数权威放飞书两张表：
  _工位     DEPLOY_TABLE_ID    工位ID/公司/产线/工段/说明/启用/注册时间
  _产品参数  PARAM_TABLE_ID     工位ID/产品编号/产品名称/配置JSON/版本/更新时间/更新人

ERP 通过 Railway 读写飞书（Railway 网络好），改参数时 版本+1。
软件端轮询飞书本工位参数，版本变了就拉取覆盖本地。

同时把参数镜像写 Supabase product_specs（供质量分析读），软件不碰 Supabase。
"""
from __future__ import annotations
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import json as jsonlib
import time
from datetime import datetime
from station_auth import station_guard
from flask import Blueprint, jsonify, request

# 复用 production_sync 里的飞书访问工具
from production_sync import (
    TEST_BASE_TOKEN, _feishu_api, _feishu_token, _list_records, _flatten_text,
)
import io
import os
import re
from infrastructure.supabase_client import SupabaseManager
from middleware.auth_middleware import optional_auth
from spec_check import spec_problems
from spec_changes import spec_changes, changes_text

deployment_bp = Blueprint('deployment_config', __name__)


def _spec_warnings(config):
    """规格检查(等效 n 缺符号、符号重复)只出警告、不拦保存(业主 2026-10-23:有问题照存、标出来,不能挡)。
    保存成功的返回里带 warnings,页面上红字提示;工位 1.7.7 遇到这种规格会把缺项判不合格,问题照样暴露。"""
    try:
        return spec_problems(config)
    except Exception:
        return []

def _deployer(data=None):
    """这次下发/撤回是谁做的 → (给人看的名字, 邮箱);认不出来返回 (None, None)。

    登录用户取登录身份,请求体里自报的名字不算数。内部脚本(带 X-COO-Key)没有登录身份,
    必须在请求体里写明 updated_by。两样都没有就不让改:2026-11-12 代工厂成品测试规格 v3
    的更新人只留下一个 "ERP",事后查不到是谁。"""
    user = getattr(request, 'user', None) or {}
    email = str(user.get('email') or '').strip().lower()
    name = ''
    if email:
        try:   # 通讯录里的实名优先:账号资料里的显示名常常就是邮箱
            import role_api
            name = str(role_api.authoritative_name(email) or '').strip()
        except Exception:
            name = ''
    name = name or str(user.get('display_name') or user.get('name') or '').strip()
    if name.lower() == email:
        name = ''
    if email or name:
        return (f'{name}({email})' if name and email else (name or email)), (email or None)
    expected = (os.getenv('COO_KEY') or '').strip()
    given = (request.headers.get('X-COO-Key') or '').strip()
    stated = str((data or {}).get('updated_by') or request.args.get('updated_by') or '').strip()
    if expected and given == expected and stated and stated.upper() != 'ERP':
        return stated[:60], None
    return None, None


_NEED_LOGIN = '请先登录 ERP 再操作：规格的下发和撤回要记录是谁做的'


def _log_change(dep, code, action, version, who, email, old_cfg, new_cfg):
    """下发记录:每次下发/撤回一行,飞书那条参数记录只留得住最后一版。写不进去不阻断下发
    (表还没建时就是这样,建表 SQL 见 sql/deploy_param_log.sql),只在日志里留一行。"""
    try:
        changes = spec_changes(old_cfg, new_cfg) if new_cfg is not None else {'removed': ['(整份规格撤回)']}
        SupabaseManager().client.table('deploy_param_log').insert({
            'deployment_id': dep, 'product_code': code, 'action': action, 'version': version,
            'updated_by': who, 'updated_by_email': email, 'changes': changes,
            'summary': changes_text(changes) if new_cfg is not None else '撤回下发',
            'config': new_cfg,
        }).execute()
    except Exception as e:
        print(f'[deploy] 下发记录没写成(不阻断): {dep} {code} v{version} by {who}: {e}', flush=True)


DEPLOY_TABLE = site_config.get('DEPLOY_TABLE_ID')   # _工位
PARAM_TABLE = site_config.get('PARAM_TABLE_ID')    # _产品参数

CAL_TABLE_NAME = '_扣偏校验记录'     # 软件端自动建表,这里按名查ID后缓存
_cal_table_id: str | None = None


def _find_cal_table() -> str | None:
    global _cal_table_id
    if _cal_table_id:
        return _cal_table_id
    try:
        data = _feishu_api('GET', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables?page_size=100')
        for t in (data.get('items') or []):
            if t.get('name') == CAL_TABLE_NAME:
                _cal_table_id = t.get('table_id')
                return _cal_table_id
    except Exception:
        pass
    return None


# ── 工位管理 ────────────────────────────────────────────────
@deployment_bp.route('/api/erp/deploy/stations', methods=['GET'])
def list_stations():
    """列出所有已注册工位"""
    try:
        recs = _list_records_of(DEPLOY_TABLE)
        out = []
        for r in recs:
            f = r.get('fields') or {}
            out.append({
                'record_id': r.get('record_id'),
                'deployment_id': _flatten_text(f.get('工位ID')),
                'company': _flatten_text(f.get('公司')),
                'line': _flatten_text(f.get('产线')),
                'station': _flatten_text(f.get('工段')),
                'note': _flatten_text(f.get('说明')),
                'active': _flatten_text(f.get('启用')) or '启用',
                'registered_at': f.get('注册时间'),
            })
        # 按公司/产线/工段排序
        out.sort(key=lambda x: (x['company'], x['line'], x['station']))
        return jsonify({'ok': True, 'stations': out})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/deploy/station/<record_id>', methods=['PATCH'])
def update_station(record_id):
    """修改工位（启用/停用、说明）"""
    data = request.get_json() or {}
    fields = {}
    if 'active' in data:
        fields['启用'] = data['active']
    if 'note' in data:
        fields['说明'] = data['note']
    if not fields:
        return jsonify({'ok': False, 'error': '无可更新字段'}), 400
    try:
        _feishu_api('PUT', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{DEPLOY_TABLE}/records/{record_id}',
                    json={'fields': fields})
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── 参数下发 ────────────────────────────────────────────────
@deployment_bp.route('/api/erp/deploy/params', methods=['GET'])
def list_params():
    """列某工位下发的所有产品参数。query: ?deployment_id=xxx"""
    dep = request.args.get('deployment_id')
    try:
        recs = _list_records_of(PARAM_TABLE)
        out = []
        for r in recs:
            f = r.get('fields') or {}
            did = _flatten_text(f.get('工位ID'))
            if dep and did != dep:
                continue
            out.append({
                'record_id': r.get('record_id'),
                'deployment_id': did,
                'product_code': _flatten_text(f.get('产品编号')),
                'product_name': _flatten_text(f.get('产品名称')),
                'version': f.get('版本') or 0,
                'updated_at': f.get('更新时间'),
                'updated_by': _flatten_text(f.get('更新人')),
            })
        out.sort(key=lambda x: (x['deployment_id'], x['product_code']))
        return jsonify({'ok': True, 'params': out})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/deploy/param', methods=['GET'])
def get_param():
    """取某工位某产品的完整配置JSON。query: ?deployment_id=xxx&product_code=yyy"""
    dep = request.args.get('deployment_id')
    code = request.args.get('product_code')
    if not (dep and code):
        return jsonify({'ok': False, 'error': '缺 deployment_id 或 product_code'}), 400
    try:
        rec = _find_param_record(dep, code)
        if not rec:
            return jsonify({'ok': False, 'error': '未找到该工位该产品的参数'}), 404
        f = rec.get('fields') or {}
        cfg = {}
        try:
            cfg = jsonlib.loads(_flatten_text(f.get('配置JSON')) or '{}')
        except Exception:
            cfg = {}
        return jsonify({
            'ok': True,
            'record_id': rec.get('record_id'),
            'deployment_id': dep,
            'product_code': code,
            'version': f.get('版本') or 0,
            'config': cfg,
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/deploy/param', methods=['POST'])
@optional_auth
def upsert_param():
    """下发/更新某工位某产品的参数。要登录:更新人取登录身份(内部脚本带 X-COO-Key 并写明 updated_by)。
    Body: { deployment_id, product_code, product_name, config(dict) }
    存在则版本+1，不存在则新建 version=1。同时镜像写 Supabase product_specs,并记一条下发记录。"""
    data = request.get_json() or {}
    who, who_email = _deployer(data)
    if not who:
        return jsonify({'ok': False, 'error': _NEED_LOGIN}), 401
    dep = data.get('deployment_id')
    code = data.get('product_code')
    config = data.get('config')
    if not (dep and code and isinstance(config, dict)):
        return jsonify({'ok': False, 'error': '缺 deployment_id / product_code / config'}), 400
    warnings = _spec_warnings(config)
    product_name = data.get('product_name') or config.get('product_name') or ''
    updated_by = who
    now_ms = int(time.time() * 1000)
    cfg_text = jsonlib.dumps(config, ensure_ascii=False)

    try:
        rec = _find_param_record(dep, code)
        old_cfg = None
        if rec:
            try:
                old_cfg = jsonlib.loads(_flatten_text(rec.get('fields', {}).get('配置JSON')) or '{}')
            except Exception:
                old_cfg = {}
            old_ver = int(rec.get('fields', {}).get('版本') or 0)
            new_ver = old_ver + 1
            _feishu_api('PUT', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{PARAM_TABLE}/records/{rec["record_id"]}',
                        json={'fields': {
                            '产品名称': product_name,
                            '配置JSON': cfg_text,
                            '版本': new_ver,
                            '更新时间': now_ms,
                            '更新人': updated_by,
                        }})
        else:
            new_ver = 1
            _feishu_api('POST', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{PARAM_TABLE}/records',
                        json={'fields': {
                            '工位ID': dep,
                            '产品编号': code,
                            '产品名称': product_name,
                            '配置JSON': cfg_text,
                            '版本': new_ver,
                            '更新时间': now_ms,
                            '更新人': updated_by,
                        }})
        # 镜像写 Supabase product_specs（供质量分析读；软件不碰）
        _mirror_to_supabase(dep, code, config, new_ver)
        _log_change(dep, code, 'deploy', new_ver, who, who_email, old_cfg, config)
        return jsonify({'ok': True, 'version': new_ver, 'warnings': warnings, 'updated_by': who})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── 产线软件安装包下载（发版通道 _软件版本 表的最新版本）────────
RELEASE_TABLE = site_config.get('RELEASE_TABLE_ID')  # _软件版本


def _latest_release(software: str = 'smarton'):
    """取某个软件的最新版本。软件标识：smarton(变压器测试) / moduletest(拉载测试)。"""
    def vkey(v):
        try:
            return tuple(int(x) for x in str(v).strip().lstrip('vV').split('.'))
        except Exception:
            return (0,)
    best = None
    for r in _list_records_of(RELEASE_TABLE):
        f = r.get('fields') or {}
        # 历史记录无「软件」字段时视为 smarton
        sw = (_flatten_text(f.get('软件')) or 'smarton').strip()
        if sw != software:
            continue
        ver = _flatten_text(f.get('版本号')).strip().lstrip('vV')
        att = f.get('安装包') or []
        if not ver or not att:
            continue
        a = att[0]
        item = {'version': ver, 'software': sw,
                'notes': _flatten_text(f.get('说明')).strip(),
                'file_token': a.get('file_token'), 'file_name': a.get('name') or '',
                'file_size': int(a.get('size') or 0), 'published_at': f.get('发布时间')}
        if best is None or vkey(item['version']) > vkey(best['version']):
            best = item
    return best


@deployment_bp.route('/api/erp/software/latest', methods=['GET'])
def software_latest():
    """最新产线软件版本信息（不含下载凭据）。"""
    denied = station_guard(pd_channel=True)
    if denied:
        return denied
    software = request.args.get('software', 'smarton')
    try:
        rel = _latest_release(software)
        if not rel:
            return jsonify({'ok': False, 'error': f'发版通道暂无 {software} 版本'}), 404
        out = {k: v for k, v in rel.items() if k != 'file_token'}
        # Existing releases store the verified archive digest in their notes.
        checksum = re.search(r'SHA-256:\s*([a-fA-F0-9]{64})', rel.get('notes', ''))
        if checksum:
            out['sha256'] = checksum.group(1).lower()
        out['ok'] = True
        return jsonify(out)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/software/download', methods=['GET'])
def software_download():
    """下载最新安装包：优先 302 到飞书临时直链，失败则经本服务代理流式下载。"""
    denied = station_guard(pd_channel=True)
    if denied:
        return denied
    from flask import redirect, Response
    import requests as _rq
    software = request.args.get('software', 'smarton')
    try:
        rel = _latest_release(software)
        if not rel:
            return jsonify({'ok': False, 'error': f'发版通道暂无 {software} 版本'}), 404
        try:
            data = _feishu_api('GET', f'/drive/v1/medias/batch_get_tmp_download_url?file_tokens={rel["file_token"]}')
            urls = data.get('tmp_download_urls') or []
            if urls and urls[0].get('tmp_download_url'):
                return redirect(urls[0]['tmp_download_url'], code=302)
        except Exception:
            pass
        from production_sync import _feishu_token
        r = _rq.get(f'https://open.feishu.cn/open-apis/drive/v1/medias/{rel["file_token"]}/download',
                    headers={'Authorization': f'Bearer {_feishu_token()}'},
                    stream=True, timeout=(10, 600))
        r.raise_for_status()
        name = rel['file_name'] or f'smarton-release-v{rel["version"]}.zip'
        return Response(r.iter_content(1 << 20), content_type='application/zip',
                        headers={'Content-Disposition': f'attachment; filename="{name}"'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── 发版中继(工位软件安装包) ─────────────────────────────────
# 本机直传 open.feishu.cn 的 4MB 分片经常 RemoteDisconnected;Railway 到飞书稳定。
# 流程:本机把 zip 切成 1MB 小块 POST 到 /relay-upload/chunk → /relay-upload/publish 由服务器
# 拼包、按飞书 upload_prepare/part/finish 传成 bitable 附件、在 _软件版本 表建记录。
import tempfile as _tempfile
import shutil as _shutil
_RELAY_DIR = os.path.join(_tempfile.gettempdir(), 'soai-relay')


@deployment_bp.route('/api/erp/admin/relay-upload/chunk', methods=['POST'])
def relay_upload_chunk():
    """form: upload_id, seq, file"""
    uid = re.sub(r'[^A-Za-z0-9_-]', '', request.form.get('upload_id') or '')
    try:
        seq = int(request.form.get('seq') or -1)
    except ValueError:
        seq = -1
    fl = request.files.get('file')
    if not uid or seq < 0 or fl is None:
        return jsonify({'ok': False, 'error': '缺 upload_id/seq/file'}), 400
    d = os.path.join(_RELAY_DIR, uid)
    os.makedirs(d, exist_ok=True)
    data = fl.read()
    with open(os.path.join(d, f'{seq:06d}.part'), 'wb') as f:
        f.write(data)
    return jsonify({'ok': True, 'seq': seq, 'size': len(data)})


@deployment_bp.route('/api/erp/admin/relay-upload/status', methods=['GET'])
def relay_upload_status():
    uid = re.sub(r'[^A-Za-z0-9_-]', '', request.args.get('upload_id') or '')
    d = os.path.join(_RELAY_DIR, uid)
    have = sorted(int(x.split('.')[0]) for x in os.listdir(d)) if uid and os.path.isdir(d) else []
    return jsonify({'ok': True, 'have': have, 'count': len(have)})


@deployment_bp.route('/api/erp/admin/relay-upload/publish', methods=['POST'])
def relay_upload_publish():
    """json: upload_id, total, file_name, version, notes, (sha256 可选校验)
    拼包 → 飞书分片上传(bitable_file 挂到测试库) → _软件版本 表建记录 → 清理"""
    body = request.get_json() or {}
    uid = re.sub(r'[^A-Za-z0-9_-]', '', body.get('upload_id') or '')
    total = int(body.get('total') or 0)
    name = str(body.get('file_name') or '').strip()
    version = str(body.get('version') or '').strip()
    notes = str(body.get('notes') or '')
    # 发版通道按「软件」字段区分（smarton 变压器测试 / moduletest 拉载测试）；不传按 smarton，兼容旧脚本
    software = re.sub(r'[^a-z0-9_-]', '', str(body.get('software') or 'smarton').lower()) or 'smarton'
    if not (uid and total > 0 and name and version):
        return jsonify({'ok': False, 'error': '缺 upload_id/total/file_name/version'}), 400
    d = os.path.join(_RELAY_DIR, uid)
    parts = [os.path.join(d, f'{i:06d}.part') for i in range(total)]
    missing = [i for i, pth in enumerate(parts) if not os.path.exists(pth)]
    if missing:
        return jsonify({'ok': False, 'error': f'缺块 {missing[:20]}', 'missing': missing}), 400
    buf = io.BytesIO()
    for pth in parts:
        with open(pth, 'rb') as f:
            buf.write(f.read())
    data = buf.getvalue()
    if body.get('sha256'):
        import hashlib
        if hashlib.sha256(data).hexdigest() != body['sha256']:
            return jsonify({'ok': False, 'error': '拼包后 sha256 不一致'}), 400
    size = len(data)
    try:
        # 飞书分片上传(挂到测试库 bitable 附件)
        r = _feishu_api('POST', '/drive/v1/medias/upload_prepare', json={
            'file_name': name, 'parent_type': 'bitable_file', 'parent_node': TEST_BASE_TOKEN, 'size': size})
        upload_id, block_size, block_num = r['upload_id'], r['block_size'], r['block_num']
        tok = _feishu_token()
        import requests as _rq
        for seq in range(block_num):
            chunk = data[seq * block_size:(seq + 1) * block_size]
            last = None
            for attempt in range(4):
                try:
                    rr = _rq.post('https://open.feishu.cn/open-apis/drive/v1/medias/upload_part',
                                  headers={'Authorization': f'Bearer {tok}'},
                                  data={'upload_id': upload_id, 'seq': seq, 'size': len(chunk)},
                                  files={'file': chunk}, timeout=300).json()
                    if rr.get('code') == 0:
                        last = None
                        break
                    last = rr
                except Exception as e:
                    last = str(e)
                time.sleep(3)
            if last:
                return jsonify({'ok': False, 'error': f'分片 {seq + 1}/{block_num} 上传失败: {last}'}), 502
        r2 = _feishu_api('POST', '/drive/v1/medias/upload_finish', json={'upload_id': upload_id, 'block_num': block_num})
        file_token = r2['file_token']
        rec = _feishu_api('POST', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{RELEASE_TABLE}/records', json={'fields': {
            '软件': software, '版本号': version, '说明': notes, '安装包': [{'file_token': file_token}],
            '发布时间': int(time.time() * 1000)}})
        _shutil.rmtree(d, ignore_errors=True)
        return jsonify({'ok': True, 'file_token': file_token, 'size': size, 'blocks': block_num,
                        'record_id': (rec.get('record') or {}).get('record_id')})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/deploy/param/history', methods=['GET'])
def param_history():
    """某工位某产品的下发记录,新的在前。query: ?deployment_id=xxx&product_code=yyy"""
    dep = request.args.get('deployment_id')
    code = request.args.get('product_code')
    if not (dep and code):
        return jsonify({'ok': False, 'error': '缺 deployment_id 或 product_code'}), 400
    try:
        rows = (SupabaseManager().client.table('deploy_param_log')
                .select('action,version,updated_by,summary,changes,created_at')
                .eq('deployment_id', dep).eq('product_code', code)
                .order('created_at', desc=True).limit(50).execute().data or [])
        return jsonify({'ok': True, 'history': rows})
    except Exception as e:
        # 表没建时页面照常能用,只是没有历史
        return jsonify({'ok': True, 'history': [], 'note': f'下发记录暂不可用: {str(e)[:120]}'})


@deployment_bp.route('/api/erp/deploy/param', methods=['DELETE'])
@optional_auth
def delete_param():
    """撤回某工位某产品的下发。query: ?deployment_id=xxx&product_code=yyy
    删飞书 _产品参数 记录 + Supabase 镜像行；产线软件下次同步会把本地文件移入 _archived。"""
    dep = request.args.get('deployment_id')
    code = request.args.get('product_code')
    if not (dep and code):
        return jsonify({'ok': False, 'error': '缺 deployment_id 或 product_code'}), 400
    who, who_email = _deployer()
    if not who:
        return jsonify({'ok': False, 'error': _NEED_LOGIN}), 401
    try:
        rec = _find_param_record(dep, code)
        if not rec:
            return jsonify({'ok': False, 'error': '未找到该工位该产品的参数'}), 404
        _feishu_api('DELETE', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{PARAM_TABLE}/records/{rec["record_id"]}')
        try:
            sb = SupabaseManager()
            sb.client.table('product_specs').delete() \
                .eq('deployment_id', dep).eq('product_code', code).execute()
        except Exception as e:
            print(f'[deploy] 删除 Supabase 镜像失败(不阻断): {e}')
        _log_change(dep, code, 'delete', int(float(rec.get('fields', {}).get('版本') or 0)), who, who_email, None, None)
        return jsonify({'ok': True, 'updated_by': who})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/deploy/calibrations', methods=['GET'])
def list_calibrations():
    """列扣偏校验记录(软件端推到 _扣偏校验记录 表)。
    query: ?deployment_id=xxx&limit=50"""
    dep = request.args.get('deployment_id')
    try:
        limit = int(request.args.get('limit') or 50)
    except (ValueError, TypeError):
        limit = 50
    try:
        table_id = _find_cal_table()
        if not table_id:
            return jsonify({'ok': True, 'calibrations': [], 'note': '还没有任何扣偏校验记录(表未创建)'})
        recs = _list_records_of(table_id)
        out = []
        for r in recs:
            f = r.get('fields') or {}
            did = _flatten_text(f.get('工位ID'))
            if dep and did != dep:
                continue
            out.append({
                'record_id': r.get('record_id'),
                'time': f.get('校验时间'),
                'cal_id': _flatten_text(f.get('校验ID')),
                'deployment_id': did,
                'company': _flatten_text(f.get('公司')),
                'line': _flatten_text(f.get('产线')),
                'station': _flatten_text(f.get('工段')),
                'product_code': _flatten_text(f.get('产品')),
                'result': _flatten_text(f.get('结果')),
                'tolerance_pct': f.get('容差%'),
                'detail': _flatten_text(f.get('明细')),
            })
        out.sort(key=lambda x: x.get('time') or 0, reverse=True)
        return jsonify({'ok': True, 'calibrations': out[:limit]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/deploy/templates', methods=['GET'])
def list_templates():
    """从飞书 _产品配置 拿所有产品作为下发模板（下发新产品时选一个作起点）"""
    try:
        from production_sync import _config_table_id
        tid = _config_table_id()
        recs = _list_records_of(tid)
        out = []
        for r in recs:
            f = r.get('fields') or {}
            code = _flatten_text(f.get('产品编号'))
            if not code:
                continue
            try:
                cfg = jsonlib.loads(_flatten_text(f.get('配置JSON')) or '{}')
            except Exception:
                cfg = {}
            out.append({
                'product_code': code,
                'product_name': _flatten_text(f.get('产品名称')),
                'config': cfg,
            })
        out.sort(key=lambda x: x['product_code'])
        return jsonify({'ok': True, 'templates': out})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── 内部工具 ────────────────────────────────────────────────
def _list_records_of(table_id: str):
    records = []
    page_token = ''
    while True:
        qs = 'page_size=500'
        if page_token:
            qs += f'&page_token={page_token}'
        data = _feishu_api('GET', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{table_id}/records?{qs}')
        records.extend(data.get('items') or [])
        if not data.get('has_more'):
            break
        page_token = data.get('page_token') or ''
        if not page_token:
            break
    return records


def _find_param_record(dep: str, code: str):
    for r in _list_records_of(PARAM_TABLE):
        f = r.get('fields') or {}
        if _flatten_text(f.get('工位ID')) == dep and _flatten_text(f.get('产品编号')) == code:
            return r
    return None


def _mirror_to_supabase(dep: str, code: str, config: dict, version: int):
    """把参数镜像写 Supabase product_specs（键: deployment_id+product_code）。
    失败不阻断（飞书已成功即算下发成功）。
    表里原来没有 version 列,整行 upsert 一直报错、镜像从没写进去过(2026-10-23 查出);
    现在缺哪列就去掉哪列重试,加列 SQL 见 sql/product_specs_version.sql。"""
    row = {
        'deployment_id': dep,
        'product_code': code,
        'product_name': config.get('product_name', ''),
        'test_items': config.get('test_items', []),
        'eq_n_vars': config.get('eq_n_vars', {}),
        'enable_eq_n': bool(config.get('enable_eq_n', False)),
        'require_record_number': bool(config.get('require_record_number', True)),
        'require_core_number': bool(config.get('require_core_number', False)),
        'raw_config': config,
        'version': version,
        'updated_at': datetime.utcnow().isoformat() + 'Z',
    }
    try:
        sb = SupabaseManager()
        for _ in range(4):
            try:
                sb.client.table('product_specs').upsert(row, on_conflict='deployment_id,product_code').execute()
                return
            except Exception as e:
                m = re.search(r"Could not find the '(\w+)' column", str(e))
                if m and m.group(1) in row and m.group(1) not in ('deployment_id', 'product_code'):
                    row.pop(m.group(1))
                    continue
                raise
    except Exception as e:
        print(f'[deploy] 镜像 Supabase 失败(不阻断): {e}')


# ── 产品参数库（操作员在 ERP 完整创建产品定义，存飞书 _产品配置）────
@deployment_bp.route('/api/erp/products-lib', methods=['GET'])
def list_products_lib():
    """列产品库所有产品（含完整配置），可视化查看。"""
    try:
        from production_sync import _config_table_id
        tid = _config_table_id()
        recs = _list_records_of(tid)
        out = []
        for r in recs:
            f = r.get('fields') or {}
            code = _flatten_text(f.get('产品编号'))
            if not code:
                continue
            try:
                cfg = jsonlib.loads(_flatten_text(f.get('配置JSON')) or '{}')
            except Exception:
                cfg = {}
            out.append({
                'record_id': r.get('record_id'),
                'product_code': code,
                'product_name': _flatten_text(f.get('产品名称')),
                'config': cfg,
                'updated_at': f.get('更新时间'),
            })
        out.sort(key=lambda x: x['product_code'])
        return jsonify({'ok': True, 'products': out})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/products-lib', methods=['POST'])
def upsert_product_lib():
    """新建/更新产品定义到飞书 _产品配置。
    Body: { product_code, product_name, config(dict) }"""
    data = request.get_json() or {}
    code = (data.get('product_code') or '').strip()
    config = data.get('config')
    if not (code and isinstance(config, dict)):
        return jsonify({'ok': False, 'error': '缺 product_code 或 config'}), 400
    warnings = _spec_warnings(config)
    name = data.get('product_name') or config.get('product_name') or ''
    config['product_code'] = code
    config['product_name'] = name
    now_ms = int(time.time() * 1000)
    cfg_text = jsonlib.dumps(config, ensure_ascii=False)
    try:
        from production_sync import _config_table_id
        tid = _config_table_id()
        rec = None
        for r in _list_records_of(tid):
            f = r.get('fields') or {}
            if _flatten_text(f.get('产品编号')) == code:
                rec = r
                break
        fields = {'产品编号': code, '产品名称': name, '配置JSON': cfg_text, '更新时间': now_ms}
        if rec:
            _feishu_api('PUT', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{tid}/records/{rec["record_id"]}',
                        json={'fields': fields})
        else:
            _feishu_api('POST', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{tid}/records',
                        json={'fields': fields})
        return jsonify({'ok': True, 'created': rec is None, 'warnings': warnings})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@deployment_bp.route('/api/erp/products-lib/<path:code>', methods=['DELETE'])
def delete_product_lib(code):
    """从产品库删除产品。"""
    try:
        from production_sync import _config_table_id
        tid = _config_table_id()
        for r in _list_records_of(tid):
            f = r.get('fields') or {}
            if _flatten_text(f.get('产品编号')) == code:
                _feishu_api('DELETE', f'/bitable/v1/apps/{TEST_BASE_TOKEN}/tables/{tid}/records/{r["record_id"]}')
                return jsonify({'ok': True})
        return jsonify({'ok': False, 'error': '未找到该产品'}), 404
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
