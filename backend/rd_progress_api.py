# -*- coding: utf-8 -*-
"""研发进度汇报接收端。

同事在自己电脑上用 Codex 干活，机器是他们的——ERP 管不了也不该管。
这里只负责**把汇报收下来并汇总成公司能看见的东西**，所以设计原则是：

1. **摩擦最小**：除了 reporter 和 summary，其余全可选。字段填不全也收，
   收下来总比丢了强。
2. **不校验不审批**：这是流水不是工单。写错了再补一条，不做修改删除。
3. **汇总要能直接用**：/digest 出的是能直接发飞书群的文本，不是一堆 JSON。
"""
from __future__ import annotations
import hashlib
import json
import os
import secrets
from pathlib import PurePosixPath, PureWindowsPath
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from flask import Blueprint, g, jsonify, request

rd_progress_bp = Blueprint('rd_progress', __name__)
_CN = timezone(timedelta(hours=8))

# 共享令牌只保留给旧 CLI 和管理员；同事插件使用数据库中的个人令牌。
_TOKEN = os.getenv('AI_ACCESS_TOKEN', '').strip()
_REQUIRE_AUTH = os.getenv('RD_REQUIRE_AUTH', 'true').strip().lower() in ('1', 'true', 'yes', 'on')
_PUBLIC_EVENT_FIELDS = (
    'id,reported_at,occurred_at,reporter,reporter_id,reporter_role,'
    'project,project_id,part_no,summary,event_detail,category,kind,status,'
    'blocked_by,next_step,artifacts,dfmea_refs,spec_refs,task_refs,source'
)
_ARTIFACT_BUCKET = os.getenv('RD_ARTIFACT_BUCKET', 'rd-milestones').strip()
_ARTIFACT_MAX_BYTES = int(os.getenv('RD_ARTIFACT_MAX_BYTES', str(512 * 1024 * 1024)))
_ARTIFACT_DOWNLOAD_SECONDS = int(os.getenv('RD_ARTIFACT_DOWNLOAD_SECONDS', '600'))
_ARTIFACT_EXTENSIONS = {
    item.strip().lower() if item.strip().startswith('.') else f'.{item.strip().lower()}'
    for item in os.getenv(
        'RD_ARTIFACT_EXTENSIONS',
        'aedt,aedtz,csv,doc,docx,dwg,dxf,igs,iges,jpg,jpeg,md,pdf,png,pptx,'
        'sldasm,slddrw,sldprt,step,stp,tsv,txt,xls,xlsx',
    ).split(',')
    if item.strip()
}
_ARCHIVE_EVENT_VALUES = {
    'archive', 'archival', 'backfill', 'historical-archive',
    'historical_archive', 'historical-backfill', 'historical_backfill',
}
_ARCHIVE_TEXT_MARKERS = (
    '历史研发资料补录', '历史研发资料自动补录', '历史资料补录',
    '研发资料补录完成', '研发资料与阶段证据新版补录',
)


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _s(v, n=4000):
    return (str(v).strip()[:n] or None) if v not in (None, '') else None


def _presented_token():
    header = (request.headers.get('Authorization') or '').strip()
    if header.lower().startswith('bearer '):
        return header[7:].strip()
    return (request.headers.get('X-SOAI-Token')
            or request.args.get('token') or '').strip()


def _manager_role(role):
    return str(role or '').strip().lower() in {
        'manager', 'admin', '管理', '主管', '研发主管'
    }


def _member_by_id(member_id):
    if not member_id:
        return None
    rows = (_sb().table('rd_member').select('*').eq('id', member_id)
            .eq('active', True).limit(1).execute().data or [])
    return rows[0] if rows else None


def _member_for_auth_user(user):
    sb = _sb()
    user_id = _s(user.get('id'), 80)
    rows = []
    if user_id:
        rows = (sb.table('rd_member').select('*').eq('auth_user_id', user_id)
                .eq('active', True).limit(1).execute().data or [])
    return rows[0] if rows else None


def _authenticate(allow_legacy=True):
    """Return an auth context and an optional Flask denial response."""
    token = _presented_token()
    if not token:
        if _REQUIRE_AUTH or not allow_legacy:
            return None, (jsonify({'success': False, 'error': '缺少访问令牌'}), 401)
        return {'kind': 'legacy', 'member': None, 'manager': True}, None

    if _TOKEN and secrets.compare_digest(token, _TOKEN):
        return {'kind': 'shared', 'member': None, 'manager': True}, None

    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    try:
        rows = (_sb().table('rd_member_token').select('*')
                .eq('token_hash', token_hash).limit(1).execute().data or [])
        if rows:
            token_row = rows[0]
            expires_at = token_row.get('expires_at')
            not_expired = True
            if expires_at:
                parsed = datetime.fromisoformat(str(expires_at).replace('Z', '+00:00'))
                not_expired = parsed > datetime.now(timezone.utc)
            if not token_row.get('revoked_at') and not_expired:
                member = _member_by_id(token_row.get('member_id'))
                if member:
                    try:
                        _sb().table('rd_member_token').update(
                            {'last_used_at': datetime.now(timezone.utc).isoformat()}
                        ).eq('id', token_row.get('id')).execute()
                    except Exception:
                        pass
                    return {
                        'kind': 'member-token',
                        'member': member,
                        'manager': _manager_role(member.get('role')),
                    }, None
    except Exception:
        # 迁移尚未执行时，仍允许共享令牌和既有 Supabase 登录继续判断。
        pass

    try:
        from services.auth_service import AuthService
        user = AuthService().get_user_from_token(token)
    except Exception:
        user = None
    if user:
        member = None
        try:
            member = _member_for_auth_user(user)
        except Exception:
            pass
        email = str(user.get('email') or '').strip().lower()
        fallback_manager = False
        try:
            from role_api import get_role, is_admin
            fallback_manager = is_admin(email) or email in get_role('rnd')
        except Exception:
            pass
        if member or fallback_manager:
            return {
                'kind': 'supabase-jwt',
                'auth_user_id': user.get('id'),
                'member': member or {
                    'id': None,
                    'auth_user_id': user.get('id'),
                    'email': email,
                    'name': user.get('display_name') or email,
                    'role': 'manager',
                    'active': True,
                },
                'manager': fallback_manager or _manager_role((member or {}).get('role')),
            }, None

    return None, (jsonify({'success': False, 'error': '访问令牌无效或已撤销'}), 401)


def _auth():
    context, deny = _authenticate()
    if deny:
        return deny
    g.rd_auth = context
    return None


def _require_manager():
    context, deny = _authenticate(allow_legacy=False)
    if deny:
        return None, deny
    if not context.get('manager'):
        return None, (jsonify({'success': False, 'error': '需要研发主管权限'}), 403)
    g.rd_auth = context
    return context, None


def _require_shared_token():
    """Authorize high-impact member, token, and project-read association mutations."""
    if not _TOKEN:
        return None, (jsonify({
            'success': False,
            'error': '服务端尚未配置 AI_ACCESS_TOKEN，管理操作已禁用',
        }), 503)
    token = _presented_token()
    if not token or not secrets.compare_digest(token, _TOKEN):
        return None, (jsonify({'success': False, 'error': '需要 Railway 管理令牌'}), 403)
    context = {'kind': 'shared', 'member': None, 'manager': True}
    g.rd_auth = context
    return context, None


def _project_code(project):
    return _s(project.get('part_no'), 200) or _s(project.get('product_name'), 200)


def _is_current_project(project):
    return bool(project and project.get('id') and project.get('stage') != '停产')


class _AmbiguousProjectError(ValueError):
    """Raised when a project code resolves to more than one database row."""


def _project_from_input(sb, project_id, project_code):
    if project_id:
        rows = (sb.table('product_project').select('*').eq('id', project_id)
                .limit(1).execute().data or [])
        return rows[0] if rows else None
    if not project_code:
        return None

    candidates = {}
    for field in ('part_no', 'product_name'):
        rows = (sb.table('product_project').select('*').eq(field, project_code)
                .limit(2).execute().data or [])
        for row in rows:
            if row.get('id'):
                candidates[row['id']] = row
    if len(candidates) > 1:
        raise _AmbiguousProjectError('项目编号对应多个项目，请改用明确的 project_id')
    return next(iter(candidates.values()), None)


def _accessible_project_ids(context):
    if context.get('manager') or context.get('kind') in ('shared', 'legacy'):
        return None
    member = context.get('member') or {}
    if not member.get('id'):
        return []
    rows = (_sb().table('rd_project_member').select('project_id')
            .eq('member_id', member['id']).execute().data or [])
    return [row['project_id'] for row in rows if row.get('project_id')]


def _safe_file_path(value):
    raw = str(value or '').strip()
    if not raw or PurePosixPath(raw).is_absolute() or PureWindowsPath(raw).is_absolute():
        return None
    if '..' in PurePosixPath(raw.replace('\\', '/')).parts:
        return None
    return raw.replace('\\', '/')[:500]


def _event_detail(value, require_privacy=False):
    if value in (None, ''):
        return {}, None
    if not isinstance(value, dict):
        return {}, _s(value, 8000)
    privacy = value.get('privacy') or {}
    if not isinstance(privacy, dict):
        raise ValueError('privacy 必须是对象')
    if require_privacy and (
            privacy.get('dialogue_included') is not False
            or privacy.get('file_content_included') is not False):
        raise ValueError('个人插件必须明确声明不含对话原文和文件内容')
    if privacy and (
            privacy.get('dialogue_included') is not False
            or privacy.get('file_content_included') is not False):
        raise ValueError('不接受对话原文或文件内容')
    if any(value.get(key) not in (None, '', [], {}) for key in (
            'dialogue', 'transcript', 'prompt', 'file_content', 'content', 'base64')):
        raise ValueError('detail 含有不允许的对话或文件内容字段')

    event_class = _s(value.get('event_class'), 30)
    if event_class not in (None, 'work', 'archive'):
        raise ValueError('detail.event_class 必须是 work 或 archive')
    clean = {
        'objective': _s(value.get('objective'), 500),
        'observation': _s(value.get('observation'), 1000),
        'hypothesis': _s(value.get('hypothesis'), 1000),
        'needed_help': _s(value.get('needed_help'), 1000),
        'next_step': _s(value.get('next_step'), 1000),
        'event_class': event_class,
        'privacy': {'dialogue_included': False, 'file_content_included': False},
    }
    clean['attempts'] = [
        str(item).strip()[:500] for item in (value.get('attempts') or [])
        if str(item).strip()
    ][:12]
    clean['activity_ids'] = [
        str(item)[:100] for item in (value.get('activity_ids') or [])
    ][:20]
    source = value.get('source') or {}
    if isinstance(source, dict):
        clean['source'] = {
            key: _s(source.get(key), 100)
            for key in ('product', 'plugin', 'version') if source.get(key)
        }
    files = []
    for item in (value.get('files') or [])[:100]:
        if not isinstance(item, dict):
            raise ValueError('files 只接受文件元数据对象')
        if any(item.get(key) not in (None, '') for key in (
                'content', 'contents', 'data', 'base64', 'body')):
            raise ValueError('files 不接受文件内容')
        path = _safe_file_path(item.get('path'))
        if not path:
            raise ValueError('文件路径必须是授权项目内的相对路径')
        file_row = {'path': path}
        if item.get('kind') in ('created', 'modified', 'deleted'):
            file_row['kind'] = item['kind']
        if isinstance(item.get('change_count'), int):
            file_row['change_count'] = max(1, min(item['change_count'], 100000))
        if isinstance(item.get('size'), int):
            file_row['size'] = max(0, item['size'])
        files.append(file_row)
    clean['files'] = files
    if value.get('created_at'):
        try:
            parsed = datetime.fromisoformat(str(value['created_at']).replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('timezone required')
            clean['created_at'] = parsed.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError) as error:
            raise ValueError('detail.created_at 不是有效时间') from error
    return {key: val for key, val in clean.items() if val not in (None, [], {})}, None


def _artifact_metadata(values):
    if isinstance(values, dict):
        values = [values]
    clean = []
    for item in (values or [])[:30]:
        if not isinstance(item, dict):
            raise ValueError('artifacts 只接受元数据对象')
        if any(item.get(key) not in (None, '') for key in (
                'content', 'contents', 'data', 'base64', 'body', 'bytes')):
            raise ValueError('artifacts 不接受文件内容')
        url = _s(item.get('url'), 1000)
        if url and urlparse(url).scheme.lower() not in ('http', 'https'):
            raise ValueError('artifact url 只允许 http/https')
        sha256 = _s(item.get('sha256'), 64)
        if sha256 and (
                len(sha256) != 64
                or any(char not in '0123456789abcdefABCDEF' for char in sha256)):
            raise ValueError('artifact sha256 格式无效')
        clean_item = {
            'id': _s(item.get('id'), 100),
            'title': _s(item.get('title'), 300),
            'type': _s(item.get('type'), 80),
            'url': url,
            'sha256': sha256.lower() if sha256 else None,
        }
        if isinstance(item.get('size_bytes'), int):
            clean_item['size_bytes'] = max(0, item['size_bytes'])
        clean.append({key: value for key, value in clean_item.items() if value is not None})
    return clean


def _artifact_public(row):
    """Return artifact fields that are safe to expose to ERP clients."""
    return {
        key: row.get(key)
        for key in (
            'id', 'project_id', 'progress_id', 'uploaded_by', 'original_name',
            'version_label', 'size_bytes', 'sha256', 'state', 'created_at', 'ready_at',
        )
        if row.get(key) is not None
    }


def _artifact_original_name(relative_path, supplied_name):
    safe_path = _safe_file_path(relative_path)
    if not safe_path:
        raise ValueError('文件必须来自已登记研发目录，并使用相对路径')
    derived = PurePosixPath(safe_path).name
    supplied = _s(supplied_name, 300)
    if supplied and supplied != derived:
        raise ValueError('original_name 必须与相对路径中的文件名一致')
    suffix = PurePosixPath(derived).suffix.lower()
    if suffix not in _ARTIFACT_EXTENSIONS:
        raise ValueError(f'不允许自动上传此文件类型：{suffix or "无扩展名"}')
    return safe_path, derived, suffix


def _artifact_sha256(value):
    digest = _s(value, 64)
    if not digest or len(digest) != 64 or any(
            char not in '0123456789abcdefABCDEF' for char in digest):
        raise ValueError('sha256 格式无效')
    return digest.lower()


def _artifact_size(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError('size_bytes 必须是非负整数')
    if value > _ARTIFACT_MAX_BYTES:
        raise ValueError(
            f'文件超过自动上传上限（{_ARTIFACT_MAX_BYTES // (1024 * 1024)} MB）'
        )
    return value


def _artifact_bucket(bucket_id=None):
    return _sb().storage.from_(bucket_id or _ARTIFACT_BUCKET)


def _create_artifact_upload_url(bucket_id, object_path):
    value = _artifact_bucket(bucket_id).create_signed_upload_url(object_path)
    url = value.get('signed_url') or value.get('signedUrl')
    parsed = urlparse(str(url or ''))
    if parsed.scheme != 'https' and parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}:
        raise RuntimeError('文件存储没有返回安全的上传地址')
    return str(url)


def _artifact_object_info(bucket_id, object_path):
    return _artifact_bucket(bucket_id).info(object_path)


def _create_artifact_download_url(bucket_id, object_path, expires_in):
    value = _artifact_bucket(bucket_id).create_signed_url(object_path, expires_in)
    url = value.get('signedURL') or value.get('signedUrl') or value.get('signed_url')
    parsed = urlparse(str(url or ''))
    if parsed.scheme != 'https' and parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}:
        raise RuntimeError('文件存储没有返回安全的下载地址')
    return str(url)


def _artifact_info_size(value):
    if isinstance(value, list):
        value = value[0] if value else {}
    if not isinstance(value, dict):
        return None
    candidates = [value.get('size'), value.get('contentLength')]
    metadata = value.get('metadata')
    if isinstance(metadata, dict):
        candidates.extend((metadata.get('size'), metadata.get('contentLength')))
    for candidate in candidates:
        try:
            if candidate is not None:
                return int(candidate)
        except (TypeError, ValueError):
            continue
    return None


def _artifact_write_identity(context):
    member = context.get('member') or {}
    if context.get('kind') in ('member-token', 'supabase-jwt'):
        if not member.get('id') or not _s(member.get('name'), 60):
            raise PermissionError('当前登录账号尚未绑定有效的研发成员')
        if (
                context.get('kind') == 'supabase-jwt'
                and str(member.get('auth_user_id') or '')
                != str(context.get('auth_user_id') or '')):
            raise PermissionError('当前登录账号与研发成员绑定不一致')
    return member.get('id')


@rd_progress_bp.route('/api/erp/ai/artifacts/reserve', methods=['POST'])
def reserve_artifact():
    """Reserve one private, content-addressed milestone file for direct upload."""
    deny = _auth()
    if deny:
        return deny
    d = request.get_json(silent=True) or {}
    try:
        uploader_id = _artifact_write_identity(g.rd_auth)
        project_id = _s(d.get('project_id'), 80)
        client_event_id = _s(d.get('client_event_id'), 100)
        if not project_id or not client_event_id:
            raise ValueError('缺少 project_id 或 client_event_id')
        project = _project_from_input(_sb(), project_id, None)
        if not project:
            raise ValueError('project_id 对应的项目不存在')
        if (
                g.rd_auth.get('kind') in ('member-token', 'supabase-jwt')
                and not _is_current_project(project)):
            raise ValueError('项目已停产，不能自动上传当前研发文件')
        relative_path, original_name, suffix = _artifact_original_name(
            d.get('relative_path'), d.get('original_name')
        )
        digest = _artifact_sha256(d.get('sha256'))
        size_bytes = _artifact_size(d.get('size_bytes'))
    except PermissionError as error:
        return jsonify({'success': False, 'error': str(error)}), 403
    except (ValueError, _AmbiguousProjectError) as error:
        return jsonify({'success': False, 'error': str(error)}), 400

    sb = _sb()
    progress_rows = (sb.table('rd_progress').select('id,reporter_id,project_id')
                     .eq('client_event_id', client_event_id).limit(1).execute().data or [])
    if not progress_rows:
        return jsonify({
            'success': False,
            'error': '对应研发事件尚未入库，请稍后重试',
            'code': 'progress_pending',
        }), 409
    progress = progress_rows[0]
    if progress.get('project_id') != project_id:
        return jsonify({'success': False, 'error': '文件项目与研发事件项目不一致'}), 409
    if uploader_id and progress.get('reporter_id') != uploader_id:
        return jsonify({'success': False, 'error': '只能给本人提交的研发事件上传文件'}), 403

    try:
        matches = (sb.table('rd_artifact').select('*')
                   .eq('project_id', project_id).eq('sha256', digest)
                   .order('created_at', desc=True).limit(10).execute().data or [])
        ready = next((row for row in matches if row.get('state') == 'ready'), None)
        if ready:
            return jsonify({
                'success': True,
                'duplicate': True,
                'upload_required': False,
                'artifact': _artifact_public(ready),
            })

        artifact = next((row for row in matches if row.get('state') == 'reserved'), None)
        object_path = f'{project_id}/{digest[:2]}/{digest}{suffix}'
        row = {
            'project_id': project_id,
            'progress_id': progress.get('id'),
            'uploaded_by': uploader_id,
            'bucket_id': _ARTIFACT_BUCKET,
            'object_path': object_path,
            'original_name': original_name,
            'version_label': _s(d.get('version_label'), 100),
            'size_bytes': size_bytes,
            'sha256': digest,
            'state': 'reserved',
            'ready_at': None,
        }
        if artifact:
            result = (sb.table('rd_artifact').update(row)
                      .eq('id', artifact['id']).execute())
        else:
            failed = next((item for item in matches if item.get('state') == 'failed'), None)
            if failed:
                result = (sb.table('rd_artifact').update(row)
                          .eq('id', failed['id']).execute())
            else:
                result = sb.table('rd_artifact').insert(row).execute()
        artifact = (result.data or [artifact or failed or row])[0]
        upload_url = _create_artifact_upload_url(_ARTIFACT_BUCKET, object_path)
        return jsonify({
            'success': True,
            'duplicate': False,
            'upload_required': True,
            'artifact': _artifact_public(artifact),
            'upload': {'method': 'PUT', 'url': upload_url, 'multipart_field': 'file'},
            'relative_path': relative_path,
        })
    except Exception as error:
        try:
            if 'artifact' in locals() and artifact and artifact.get('id'):
                (sb.table('rd_artifact').update({'state': 'failed'})
                 .eq('id', artifact['id']).execute())
        except Exception:
            # A failed status update must not hide the storage error returned to the client.
            pass
        return jsonify({'success': False, 'error': f'创建文件上传任务失败: {error}'}), 500


@rd_progress_bp.route('/api/erp/ai/artifacts/<artifact_id>/complete', methods=['POST'])
def complete_artifact(artifact_id):
    """Verify a directly uploaded object and make it visible in ERP."""
    deny = _auth()
    if deny:
        return deny
    try:
        uploader_id = _artifact_write_identity(g.rd_auth)
    except PermissionError as error:
        return jsonify({'success': False, 'error': str(error)}), 403
    sb = _sb()
    rows = (sb.table('rd_artifact').select('*').eq('id', artifact_id)
            .limit(1).execute().data or [])
    if not rows:
        return jsonify({'success': False, 'error': '文件上传任务不存在'}), 404
    artifact = rows[0]
    if uploader_id and artifact.get('uploaded_by') != uploader_id:
        return jsonify({'success': False, 'error': '不能完成其他人员的文件上传任务'}), 403
    d = request.get_json(silent=True) or {}
    if d.get('sha256') and str(d['sha256']).lower() != artifact.get('sha256'):
        return jsonify({'success': False, 'error': '文件哈希与预留任务不一致'}), 409
    if d.get('size_bytes') is not None and d.get('size_bytes') != artifact.get('size_bytes'):
        return jsonify({'success': False, 'error': '文件大小与预留任务不一致'}), 409
    try:
        info = _artifact_object_info(artifact['bucket_id'], artifact['object_path'])
        stored_size = _artifact_info_size(info)
        if stored_size is not None and stored_size != artifact.get('size_bytes'):
            return jsonify({'success': False, 'error': '存储中的文件大小校验失败'}), 409
        ready_at = datetime.now(timezone.utc).isoformat()
        updated = (sb.table('rd_artifact').update({'state': 'ready', 'ready_at': ready_at})
                   .eq('id', artifact_id).execute().data or [{**artifact, 'state': 'ready', 'ready_at': ready_at}])[0]
        progress_id = artifact.get('progress_id')
        if progress_id:
            progress_rows = (sb.table('rd_progress').select('id,artifacts')
                             .eq('id', progress_id).limit(1).execute().data or [])
            if progress_rows:
                metadata = list(progress_rows[0].get('artifacts') or [])
                if not any(item.get('id') == artifact_id for item in metadata if isinstance(item, dict)):
                    metadata.append({
                        'id': artifact_id,
                        'title': artifact.get('original_name'),
                        'type': PurePosixPath(artifact.get('original_name') or '').suffix.lower(),
                        'sha256': artifact.get('sha256'),
                        'size_bytes': artifact.get('size_bytes'),
                    })
                    sb.table('rd_progress').update({'artifacts': metadata[-30:]}).eq(
                        'id', progress_id
                    ).execute()
        return jsonify({'success': True, 'artifact': _artifact_public(updated)})
    except Exception as error:
        return jsonify({'success': False, 'error': f'确认文件上传失败: {error}'}), 500


@rd_progress_bp.route('/api/erp/ai/artifacts/<artifact_id>/download', methods=['GET'])
def download_artifact(artifact_id):
    """Return a short-lived URL for an ERP-visible private R&D artifact."""
    deny = _auth()
    if deny:
        return deny
    rows = (_sb().table('rd_artifact').select('*').eq('id', artifact_id)
            .eq('state', 'ready').limit(1).execute().data or [])
    if not rows:
        return jsonify({'success': False, 'error': '文件不存在或尚未上传完成'}), 404
    artifact = rows[0]
    accessible = _accessible_project_ids(g.rd_auth)
    if accessible is not None and artifact.get('project_id') not in accessible:
        return jsonify({'success': False, 'error': '没有该项目文件的读取权限'}), 403
    try:
        url = _create_artifact_download_url(
            artifact['bucket_id'], artifact['object_path'], _ARTIFACT_DOWNLOAD_SECONDS
        )
        return jsonify({
            'success': True,
            'url': url,
            'expires_in': _ARTIFACT_DOWNLOAD_SECONDS,
            'artifact': _artifact_public(artifact),
        })
    except Exception as error:
        return jsonify({'success': False, 'error': f'创建下载地址失败: {error}'}), 500


@rd_progress_bp.route('/api/erp/ai/progress', methods=['POST'])
def submit_progress():
    """接收旧式人工汇报或 soai-rd 的结构化研发事件。"""
    deny = _auth()
    if deny:
        return deny
    d = request.get_json(silent=True) or {}
    if any(d.get(key) not in (None, '', [], {}) for key in (
            'user_input', 'assistant_output', 'dialogue', 'transcript', 'file_content')):
        return jsonify({'success': False, 'error': '进度接口不接受对话原文或文件内容'}), 400
    summary = _s(d.get('summary'), 2000)
    if not summary:
        return jsonify({'success': False, 'error': '缺少 summary(做了什么)'}), 400

    context = g.rd_auth
    member = context.get('member')
    personal_request = context.get('kind') in ('member-token', 'supabase-jwt')
    if personal_request:
        bound_member = bool(
            member and member.get('id') and _s(member.get('name'), 60)
        )
        exact_jwt_binding = (
            context.get('kind') != 'supabase-jwt'
            or (
                str(member.get('auth_user_id') or '')
                == str(context.get('auth_user_id') or '')
                and bool(context.get('auth_user_id'))
            )
        ) if member else False
        if not bound_member or not exact_jwt_binding:
            return jsonify({
                'success': False,
                'error': '当前登录账号尚未绑定有效的研发成员',
            }), 403
        reporter = _s(member.get('name'), 60)
        reporter_id = member.get('id')
    else:
        reporter = _s((member or {}).get('name'), 60) or _s(d.get('reporter'), 60)
        reporter_id = (member or {}).get('id') or _s(d.get('reporter_id'), 80)
    if not reporter:
        return jsonify({'success': False, 'error': '缺少可识别的人员身份'}), 400

    sb = _sb()
    project_id = _s(d.get('project_id'), 80)
    requested_project = _s(d.get('project'), 200)
    requested_part_no = _s(d.get('part_no'), 60)
    try:
        project_row = _project_from_input(sb, project_id, requested_project)
    except _AmbiguousProjectError as error:
        return jsonify({'success': False, 'error': str(error)}), 409
    except Exception as error:
        return jsonify({'success': False, 'error': f'项目查询失败: {error}'}), 500
    if project_row:
        if (
                context.get('kind') in ('member-token', 'supabase-jwt')
                and not _is_current_project(project_row)):
            return jsonify({'success': False, 'error': '项目已停产，不能作为当前研发项目上报'}), 400
        canonical_project = _project_code(project_row)
        if project_id and requested_project and requested_project not in {
                canonical_project, _s(project_row.get('product_name'), 200)}:
            return jsonify({'success': False, 'error': 'project 与 project_id 不一致'}), 400
        canonical_part_no = _s(project_row.get('part_no'), 60)
        if requested_part_no and requested_part_no != canonical_part_no:
            return jsonify({'success': False, 'error': 'part_no 与 project_id 不一致'}), 400
        project_id = project_row.get('id')
        requested_project = canonical_project
        requested_part_no = canonical_part_no
    elif project_id:
        return jsonify({'success': False, 'error': 'project_id 对应的项目不存在'}), 400
    elif context.get('kind') in ('member-token', 'supabase-jwt'):
        return jsonify({'success': False, 'error': '项目不存在或无效'}), 400

    try:
        detail_input = d.get('event_detail', d.get('detail'))
        require_privacy = context.get('kind') in ('member-token', 'supabase-jwt')
        if require_privacy and not isinstance(detail_input, dict):
            raise ValueError('个人插件只接受结构化 detail')
        event_detail, legacy_detail = _event_detail(
            detail_input, require_privacy=require_privacy
        )
    except ValueError as error:
        return jsonify({'success': False, 'error': str(error)}), 400

    status = _s(d.get('status'), 20) or '进行中'
    status = {'阻塞': '已阻塞', '完成': '已完成'}.get(status, status)
    if status not in ('进行中', '已完成', '已阻塞', '等待', '已取消'):
        status = '进行中'
    if d.get('blocked_by') and status == '进行中':
        status = '已阻塞'
    kind = _s(d.get('kind'), 30) or 'progress'
    if kind not in ('progress', 'experiment', 'decision', 'blocker', 'waiting', 'milestone'):
        kind = 'progress'

    blocked_by = _s(d.get('blocked_by'), 1000)
    if kind == 'blocker' and not blocked_by:
        parts = []
        if event_detail.get('observation'):
            parts.append('现象：' + event_detail['observation'])
        if event_detail.get('hypothesis'):
            parts.append('判断：' + event_detail['hypothesis'])
        if event_detail.get('needed_help'):
            parts.append('需要：' + event_detail['needed_help'])
        blocked_by = _s('；'.join(parts), 1000)
    next_step = _s(d.get('next_step'), 1000) or _s(event_detail.get('next_step'), 1000)

    occurred_at = event_detail.get('created_at') or _s(d.get('occurred_at'), 80)
    if occurred_at:
        try:
            occurred_at = datetime.fromisoformat(str(occurred_at).replace('Z', '+00:00'))
            if occurred_at.tzinfo is None:
                raise ValueError('timezone required')
            occurred_at = occurred_at.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'occurred_at 不是有效时间'}), 400
    else:
        occurred_at = datetime.now(timezone.utc).isoformat()

    def _arr(key):
        value = d.get(key)
        if not value:
            return None
        if isinstance(value, str):
            value = [item.strip() for item in value.replace('，', ',').split(',') if item.strip()]
        return [str(item)[:120] for item in value][:50] or None

    try:
        artifacts = _artifact_metadata(d.get('artifacts'))
    except ValueError as error:
        return jsonify({'success': False, 'error': str(error)}), 400
    client_event_id = _s(
        d.get('client_event_id') or request.headers.get('Idempotency-Key'), 100
    )
    if context.get('kind') in ('member-token', 'supabase-jwt') and not client_event_id:
        return jsonify({'success': False, 'error': '个人插件请求缺少 client_event_id'}), 400
    row = {
        'reporter': reporter,
        'reporter_id': reporter_id,
        'reporter_role': _s((member or {}).get('role'), 30) or _s(d.get('reporter_role'), 30),
        'project': requested_project,
        'project_id': project_id,
        'part_no': requested_part_no,
        'summary': summary,
        'detail': legacy_detail,
        'event_detail': event_detail,
        'category': _s(d.get('category'), 30),
        'status': status,
        'kind': kind,
        'blocked_by': blocked_by,
        'next_step': next_step,
        'artifacts': artifacts,
        'dfmea_refs': _arr('dfmea_refs'),
        'spec_refs': _arr('spec_refs'),
        'task_refs': _arr('task_refs'),
        'source': 'codex' if event_detail.get('source') else (_s(d.get('source'), 30) or 'codex'),
        'source_host': None if event_detail else _s(d.get('source_host'), 200),
        'client_event_id': client_event_id,
        'occurred_at': occurred_at,
        'raw': {
            'schema_version': d.get('schema_version'),
            'activity_ids': event_detail.get('activity_ids', []),
        } if event_detail else None,
    }
    try:
        if row['client_event_id']:
            result = sb.table('rd_progress').upsert(
                row, on_conflict='client_event_id', ignore_duplicates=True
            ).execute()
        else:
            result = sb.table('rd_progress').insert(row).execute()
        record = (result.data or [{}])[0]
        duplicate = bool(row['client_event_id'] and not result.data)
        if duplicate:
            record = (sb.table('rd_progress').select(
                'id,reported_at,reporter_id,project_id,summary,kind,occurred_at'
            )
                      .eq('client_event_id', row['client_event_id'])
                      .limit(1).execute().data or [{}])[0]
            compared = ('reporter_id', 'project_id', 'summary', 'kind', 'occurred_at')
            if any(record.get(key) != row.get(key) for key in compared):
                return jsonify({
                    'success': False,
                    'error': 'client_event_id 已被另一条不同事件使用',
                }), 409
        return jsonify({
            'success': True,
            'id': record.get('id'),
            'reported_at': record.get('reported_at'),
            'duplicate': duplicate,
            'message': f'已记录：{reporter} · {summary[:40]}',
        })
    except Exception as error:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(error)}), 500


@rd_progress_bp.route('/api/erp/ai/progress', methods=['GET'])
def list_progress():
    """查进度。?reporter= &project= &days=7 &status="""
    deny = _auth()
    if deny:
        return deny
    try:
        days = int(request.args.get('days') or 7)
    except (TypeError, ValueError):
        days = 7
    since = (datetime.now(_CN) - timedelta(days=max(1, min(days, 180)))).isoformat()
    try:
        q = _sb().table('rd_progress').select(_PUBLIC_EVENT_FIELDS).gte('occurred_at', since)
        project_ids = _accessible_project_ids(g.rd_auth)
        if project_ids == []:
            return jsonify({'success': True, 'count': 0, 'items': []})
        if project_ids is not None:
            q = q.in_('project_id', project_ids)
        for k in ('reporter', 'project', 'part_no', 'status'):
            v = request.args.get(k)
            if v:
                q = q.eq(k, v)
        rows = q.order('occurred_at', desc=True).limit(500).execute().data or []
        return jsonify({'success': True, 'count': len(rows), 'items': rows})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@rd_progress_bp.route('/api/erp/ai/progress/digest', methods=['GET'])
def digest():
    """按人汇总，出一段能直接发飞书群的文本。?days=1

    刻意输出成文本而不是 JSON：汇总的价值在于**被人看见**，
    一堆 JSON 没人会读。
    """
    deny = _auth()
    if deny:
        return deny
    try:
        days = int(request.args.get('days') or 1)
    except (TypeError, ValueError):
        days = 1
    days = max(1, min(days, 30))
    since = (datetime.now(_CN) - timedelta(days=days)).isoformat()
    try:
        query = _sb().table('rd_progress').select(_PUBLIC_EVENT_FIELDS).gte('occurred_at', since)
        project_ids = _accessible_project_ids(g.rd_auth)
        if project_ids == []:
            rows = []
        else:
            if project_ids is not None:
                query = query.in_('project_id', project_ids)
            rows = (query.order('occurred_at', desc=True).limit(500)
                    .execute().data or [])
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500

    by_who = {}
    for r in rows:
        by_who.setdefault(r['reporter'], []).append(r)

    period = '今天' if days == 1 else f'近 {days} 天'
    lines = [f'【研发进度 · {period}】{datetime.now(_CN).strftime("%Y-%m-%d %H:%M")}', '']
    blocked_all = []
    for who in sorted(by_who, key=lambda w: -len(by_who[w])):
        rs = by_who[who]
        role = next((x.get('reporter_role') for x in rs if x.get('reporter_role')), '')
        lines.append(f'▎{who}{f"（{role}）" if role else ""} — {len(rs)} 条')
        for r in rs[:8]:
            mark = {'已完成': '✅', '已阻塞': '⛔', '已取消': '✖'}.get(r['status'], '·')
            proj = f"[{r.get('project') or r.get('part_no')}] " if (r.get('project') or r.get('part_no')) else ''
            lines.append(f'  {mark} {proj}{r["summary"]}')
            if r.get('blocked_by'):
                lines.append(f'      卡在：{r["blocked_by"]}')
                blocked_all.append((who, r['summary'], r['blocked_by']))
        if len(rs) > 8:
            lines.append(f'  …另有 {len(rs) - 8} 条')
        lines.append('')

    if blocked_all:
        lines.append('── 近期阻塞事件（历史记录，需结合最新状态确认）──')
        for who, s, b in blocked_all:
            lines.append(f'  ⛔ {who}：{s} —— {b}')
        lines.append('')

    if not rows:
        lines.append('（无人汇报）')

    return jsonify({'success': True, 'days': days,
                    'people': len(by_who), 'entries': len(rows),
                    'blocked': len(blocked_all),
                    'text': '\n'.join(lines).rstrip()})


def _current_projects():
    sb = _sb()
    query = sb.table('product_project').select(
        'id,product_name,part_no,stage,owner,created_at'
    )
    projects = query.order('created_at').execute().data or []
    return [row for row in projects if _is_current_project(row)]


def _project_roles(member_id):
    if not member_id:
        return {}
    mappings = (_sb().table('rd_project_member').select('project_id,role')
                .eq('member_id', member_id).execute().data or [])
    return {
        row['project_id']: row.get('role')
        for row in mappings if row.get('project_id')
    }


def _projects_for_context(context):
    projects = _current_projects()
    if context.get('manager') or context.get('kind') in ('shared', 'legacy'):
        return projects, {row['id']: 'lead' for row in projects}
    member = context.get('member') or {}
    if not member.get('id'):
        return [], {}
    roles = _project_roles(member['id'])
    return [row for row in projects if row.get('id') in roles], roles


def _event_time(row):
    value = row.get('occurred_at') or row.get('reported_at')
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _is_archive_event(event):
    """Identify archive/backfill events, including the historical producer format."""
    detail = event.get('event_detail')
    detail = detail if isinstance(detail, dict) else {}
    explicit_values = (
        event.get('source'),
        event.get('category'),
        event.get('kind'),
        detail.get('event_class'),
        detail.get('event_type'),
        detail.get('activity_type'),
        detail.get('record_type'),
        detail.get('mode'),
    )
    if any(
            str(value or '').strip().lower() in _ARCHIVE_EVENT_VALUES
            for value in explicit_values):
        return True
    if detail.get('archive') is True or detail.get('backfill') is True:
        return True
    searchable = ' '.join(str(value or '') for value in (
        event.get('summary'), detail.get('objective'), detail.get('observation')
    ))
    return any(marker in searchable for marker in _ARCHIVE_TEXT_MARKERS)


def _is_project_baseline_event(event):
    """Identify a useful project-stage summary carried by archive evidence."""
    if not _is_archive_event(event):
        return False
    detail = event.get('event_detail')
    if not isinstance(detail, dict):
        return False
    return bool(
        _s(detail.get('objective'), 500)
        and _s(detail.get('observation'), 1000)
        and (
            _s(event.get('next_step'), 1000)
            or _s(detail.get('next_step'), 1000)
        )
    )


def _people_overview(events, projects, issue_since):
    """Group visible recent events into the people-oriented overview response."""
    ordered_events = sorted(events, key=_event_time, reverse=True)
    project_by_id = {row.get('id'): row for row in projects if row.get('id')}

    member_ids_by_name = {}
    for event in ordered_events:
        reporter_name = str(event.get('reporter') or '').strip().casefold()
        reporter_id = event.get('reporter_id')
        if reporter_name and reporter_id:
            member_ids_by_name.setdefault(reporter_name, set()).add(reporter_id)

    people_by_key = {}
    for event in ordered_events:
        reporter = str(event.get('reporter') or '').strip() or '未知人员'
        normalized_name = reporter.casefold()
        reporter_id = event.get('reporter_id')
        matching_ids = member_ids_by_name.get(normalized_name, set())
        if not reporter_id and len(matching_ids) == 1:
            reporter_id = next(iter(matching_ids))
        person_key = ('id', reporter_id) if reporter_id else ('name', normalized_name)
        person = people_by_key.setdefault(person_key, {
            'reporter_id': reporter_id,
            'reporter': reporter,
            'reporter_role': event.get('reporter_role'),
            'recent_event_count': 0,
            'project_count': 0,
            'recent_issue_count': 0,
            'recent_blocker_event_count': 0,
            'recent_waiting_event_count': 0,
            'last_activity_at': None,
            'latest_event': None,
            'projects': [],
            'recent_activities': [],
            'recent_issues': [],
            '_project_by_key': {},
        })
        if not person['reporter_id'] and reporter_id:
            person['reporter_id'] = reporter_id
        if not person['reporter_role'] and event.get('reporter_role'):
            person['reporter_role'] = event.get('reporter_role')
        if person['latest_event'] is None:
            person['latest_event'] = event
            person['last_activity_at'] = (
                event.get('occurred_at') or event.get('reported_at')
            )
        person['recent_event_count'] += 1
        if len(person['recent_activities']) < 8:
            person['recent_activities'].append(event)

        project_id = event.get('project_id')
        project = project_by_id.get(project_id) or {}
        project_key = project_id or event.get('project') or event.get('part_no') or 'unassigned'
        project_item = person['_project_by_key'].setdefault(project_key, {
            'project_id': project_id,
            'project': (
                event.get('project') or event.get('part_no')
                or (_project_code(project) if project else None)
            ),
            'project_name': project.get('product_name'),
            'stage': project.get('stage'),
            'recent_event_count': 0,
            'last_activity_at': None,
        })
        project_item['recent_event_count'] += 1
        if project_item['last_activity_at'] is None:
            project_item['last_activity_at'] = (
                event.get('occurred_at') or event.get('reported_at')
            )

        event_detail = event.get('event_detail')
        needed_help = (
            event_detail.get('needed_help')
            if isinstance(event_detail, dict) else None
        )
        is_recent_issue = _event_time(event) >= issue_since and (
            event.get('status') in ('已阻塞', '等待')
            or event.get('kind') in ('blocker', 'waiting')
            or bool(event.get('blocked_by'))
            or bool(needed_help)
        )
        if is_recent_issue:
            person['recent_issue_count'] += 1
            if event.get('status') == '已阻塞':
                person['recent_blocker_event_count'] += 1
            if event.get('status') == '等待':
                person['recent_waiting_event_count'] += 1
            if len(person['recent_issues']) < 8:
                person['recent_issues'].append(event)

    people = []
    for person in people_by_key.values():
        person['projects'] = list(person.pop('_project_by_key').values())
        person['project_count'] = len(person['projects'])
        person['projects'].sort(
            key=lambda row: _event_time({'occurred_at': row.get('last_activity_at')}),
            reverse=True,
        )
        people.append(person)
    people.sort(key=lambda row: _event_time(row.get('latest_event') or {}), reverse=True)
    return people


@rd_progress_bp.route('/api/erp/ai/progress/bootstrap', methods=['GET'])
def progress_bootstrap():
    """Return the authenticated member and every current project they may select."""
    context, deny = _authenticate(allow_legacy=False)
    if deny:
        return deny
    member = context.get('member')
    if not member or not member.get('id'):
        return jsonify({'success': False, 'error': '登录账号尚未绑定研发成员'}), 403
    try:
        projects = _current_projects()
        roles = _project_roles(member.get('id'))
        return jsonify({
            'success': True,
            'data': {
                'member': {
                    'id': member.get('id'),
                    'name': member.get('name'),
                    'role': member.get('role'),
                },
                'projects': [
                    {
                        'id': row.get('id'),
                        'code': _project_code(row),
                        'name': row.get('product_name'),
                        'stage': row.get('stage'),
                        'role': roles.get(row.get('id')),
                    }
                    for row in projects
                ],
            },
        })
    except Exception as error:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(error)}), 500


@rd_progress_bp.route('/api/erp/ai/progress/overview', methods=['GET'])
def progress_overview():
    """Return all accessible projects, including projects with no R&D events."""
    deny = _auth()
    if deny:
        return deny
    if (
            g.rd_auth.get('kind') == 'supabase-jwt'
            and (
                not (g.rd_auth.get('member') or {}).get('id')
                or str((g.rd_auth.get('member') or {}).get('auth_user_id') or '')
                != str(g.rd_auth.get('auth_user_id') or '')
            )):
        return jsonify({
            'success': False,
            'error': '当前主管账号尚未绑定 rd_member.auth_user_id',
        }), 403
    try:
        requested_window_days = max(1, min(int(request.args.get('days') or 30), 180))
        stale_after_days = max(1, min(int(request.args.get('stale_days') or 7), 90))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'days 必须是整数'}), 400
    if requested_window_days != 30:
        return jsonify({
            'success': False,
            'error': '主管 overview 的研发活动窗口固定为 30 天；阻塞/等待窗口固定为 7 天',
        }), 400
    try:
        # The SQL overview supplies every visible project, including silent ones;
        # event rows are classified here so archival imports do not count as work.
        window_days = 30
        projects, _ = _projects_for_context(g.rd_auth)
        project_ids = [row['id'] for row in projects if row.get('id')]
        now = datetime.now(timezone.utc)
        blocker_window_days = 7
        recent_since = now - timedelta(days=blocker_window_days)
        window_since = now - timedelta(days=window_days)
        if project_ids:
            overview_rows = (_sb().table('rd_project_overview').select('*')
                             .in_('project_id', project_ids).execute().data or [])
            recent_events = (_sb().table('rd_progress').select(_PUBLIC_EVENT_FIELDS)
                             .in_('project_id', project_ids)
                             .gte('occurred_at', window_since.isoformat())
                             .order('occurred_at', desc=True).limit(1000)
                             .execute().data or [])
            recent_blockers = (_sb().table('rd_progress').select(_PUBLIC_EVENT_FIELDS)
                               .in_('project_id', project_ids)
                               .eq('status', '已阻塞')
                               .gte('occurred_at', recent_since.isoformat())
                               .order('occurred_at', desc=True).limit(30)
                               .execute().data or [])
            ready_artifacts = (_sb().table('rd_artifact').select(
                'id,project_id,progress_id,uploaded_by,original_name,version_label,'
                'size_bytes,sha256,state,created_at,ready_at'
            ).in_('project_id', project_ids).eq('state', 'ready')
                               .order('ready_at', desc=True).limit(1000)
                               .execute().data or [])
        else:
            overview_rows = []
            recent_events = []
            recent_blockers = []
            ready_artifacts = []
        by_project = {row.get('project_id'): row for row in overview_rows}
        artifacts_by_project = {}
        for artifact in ready_artifacts:
            artifacts_by_project.setdefault(artifact.get('project_id'), []).append(
                _artifact_public(artifact)
            )
        events_by_project = {}
        recent_work_events = []
        for event in sorted(recent_events, key=_event_time, reverse=True):
            event_group = events_by_project.setdefault(event.get('project_id'), {
                'work': [],
                'baseline': [],
                'archive': [],
            })
            if _is_archive_event(event):
                event_group['archive'].append(event)
                if _is_project_baseline_event(event):
                    event_group['baseline'].append(event)
            else:
                event_group['work'].append(event)
                recent_work_events.append(event)
        recent_blockers = [
            event for event in recent_blockers if not _is_archive_event(event)
        ]

        items = []
        for project in projects:
            aggregate = by_project.get(project.get('id')) or {}
            aggregate_latest = None
            if aggregate.get('latest_event_id'):
                aggregate_latest = {
                    'id': aggregate.get('latest_event_id'),
                    'project_id': project.get('id'),
                    'project': _project_code(project),
                    'summary': aggregate.get('latest_summary'),
                    'reporter': aggregate.get('latest_reporter'),
                    'status': aggregate.get('latest_status'),
                    'kind': aggregate.get('latest_kind'),
                    'blocked_by': aggregate.get('latest_blocked_by'),
                    'next_step': aggregate.get('latest_next_step'),
                    'occurred_at': aggregate.get('last_activity_at'),
                }
            project_events = events_by_project.get(project.get('id')) or {
                'work': [],
                'baseline': [],
                'archive': [],
            }
            work_events = project_events['work']
            baseline_events = project_events['baseline']
            archive_events = project_events['archive']
            baseline = baseline_events[0] if baseline_events else None
            latest = work_events[0] if work_events else aggregate_latest
            archive_event_ids = {
                event.get('id') for event in archive_events if event.get('id')
            }
            if latest and (
                    latest.get('id') in archive_event_ids
                    or _is_archive_event(latest)):
                latest = None
            latest_at = _event_time(latest) if latest else None
            stale_days = (now - latest_at).days if latest_at else None
            recent_project_events = [
                event for event in work_events if _event_time(event) >= recent_since
            ]
            item = {
                'project_id': project.get('id'),
                'project': _project_code(project),
                'project_name': project.get('product_name'),
                'stage': project.get('stage'),
                'owner': project.get('owner'),
                'last_activity_at': (
                    latest.get('occurred_at') or latest.get('reported_at')
                ) if latest else None,
                'stale_days': stale_days,
                'is_stale': latest is None or stale_days >= stale_after_days,
                'recent_blocker_event_count': sum(
                    event.get('status') == '已阻塞'
                    for event in recent_project_events
                ),
                'recent_waiting_event_count': sum(
                    event.get('status') == '等待'
                    for event in recent_project_events
                ),
                'recent_event_count': len(work_events),
                'archive_event_count': len(archive_events),
                'baseline_event_count': len(baseline_events),
                'last_archive_at': (
                    archive_events[0].get('occurred_at')
                    or archive_events[0].get('reported_at')
                ) if archive_events else None,
                'baseline_event': baseline,
                'latest_event': latest,
                'work_events': work_events[:5],
                'artifact_count': len(artifacts_by_project.get(project.get('id'), [])),
                'artifacts': artifacts_by_project.get(project.get('id'), [])[:20],
            }
            items.append(item)

        items.sort(key=lambda row: (
            not row['is_stale'],
            -(row['stale_days'] if row['stale_days'] is not None else 999999),
            row.get('project') or '',
        ))
        recent_blockers.sort(key=_event_time, reverse=True)
        people = _people_overview(recent_work_events, projects, recent_since)
        return jsonify({
            'success': True,
            'generated_at': now.isoformat(),
            'window_days': window_days,
            'blocker_window_days': blocker_window_days,
            'requested_window_days': requested_window_days,
            'stale_after_days': stale_after_days,
            'total_projects': len(items),
            'active_projects': sum(row['recent_event_count'] > 0 for row in items),
            'stale_projects': sum(row['is_stale'] for row in items),
            'active_people': len(people),
            'recent_event_count': len(recent_work_events),
            'recent_blocker_events': len(recent_blockers),
            'recent_blockers': recent_blockers[:30],
            'people': people,
            'items': items,
        })
    except Exception as error:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(error)}), 500


@rd_progress_bp.route('/api/erp/ai/members', methods=['GET', 'POST'])
def members():
    """人员名册。Codex 用它校对 reporter 名字，避免同一个人写成三种叫法。"""
    if request.method == 'POST':
        _, deny = _require_shared_token()
    else:
        _, deny = _require_manager()
    if deny:
        return deny
    sb = _sb()
    if request.method == 'GET':
        try:
            rows = (sb.table('rd_member').select('*').eq('active', True)
                    .order('name').execute().data or [])
            return jsonify({'success': True, 'items': rows})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
    d = request.get_json(silent=True) or {}
    name = _s(d.get('name'), 60)
    if not name:
        return jsonify({'success': False, 'error': '缺 name'}), 400
    try:
        result = sb.table('rd_member').upsert({
            'name': name,
            'email': _s(d.get('email'), 120),
            'auth_user_id': _s(d.get('auth_user_id'), 80),
            'role': _s(d.get('role'), 30) or 'engineer',
            'feishu_open_id': _s(d.get('feishu_open_id'), 120),
            'task_table_url': _s(d.get('task_table_url'), 500),
            'note': _s(d.get('note'), 1000),
        }, on_conflict='name').execute()
        return jsonify({'success': True, 'item': (result.data or [{}])[0]})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@rd_progress_bp.route('/api/erp/ai/members/<member_id>/tokens', methods=['POST'])
def issue_member_token(member_id):
    """Issue one opaque plugin token; only its SHA-256 digest is stored."""
    context, deny = _require_shared_token()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    try:
        expires_days = max(1, min(int(body.get('expires_days') or 365), 3650))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'expires_days 必须是整数'}), 400
    try:
        member = _member_by_id(member_id)
        if not member:
            return jsonify({'success': False, 'error': '成员不存在或已停用'}), 404
        token = 'soai_' + secrets.token_urlsafe(32)
        row = {
            'member_id': member_id,
            'token_hash': hashlib.sha256(token.encode('utf-8')).hexdigest(),
            'label': _s(body.get('label'), 120) or 'Codex 插件',
            'expires_at': (datetime.now(timezone.utc) + timedelta(days=expires_days)).isoformat(),
            'created_by': (context.get('member') or {}).get('id'),
        }
        result = _sb().table('rd_member_token').insert(row).execute()
        saved = (result.data or [{}])[0]
        return jsonify({
            'success': True,
            'token': token,
            'token_id': saved.get('id'),
            'member': {'id': member.get('id'), 'name': member.get('name')},
            'expires_at': row['expires_at'],
            'warning': '令牌只显示这一次，请单独发给本人',
        })
    except Exception as error:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(error)}), 500


@rd_progress_bp.route('/api/erp/ai/members/<member_id>/tokens/<token_id>', methods=['DELETE'])
def revoke_member_token(member_id, token_id):
    _, deny = _require_shared_token()
    if deny:
        return deny
    try:
        result = (_sb().table('rd_member_token')
                  .update({'revoked_at': datetime.now(timezone.utc).isoformat()})
                  .eq('id', token_id).eq('member_id', member_id).execute())
        if not result.data:
            return jsonify({'success': False, 'error': '令牌不存在'}), 404
        return jsonify({'success': True})
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 500


@rd_progress_bp.route('/api/erp/ai/members/<member_id>/projects', methods=['POST'])
def associate_member_project(member_id):
    """Associate a member with a project for read visibility, not report authorization."""
    _, deny = _require_shared_token()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    project_id = _s(body.get('project_id'), 80)
    role = _s(body.get('role'), 20) or 'member'
    if not project_id or role not in ('member', 'lead', 'viewer'):
        return jsonify({'success': False, 'error': '缺 project_id 或 role 无效'}), 400
    try:
        if not _member_by_id(member_id):
            return jsonify({'success': False, 'error': '成员不存在或已停用'}), 404
        if not _project_from_input(_sb(), project_id, None):
            return jsonify({'success': False, 'error': '项目不存在'}), 404
        row = {'member_id': member_id, 'project_id': project_id, 'role': role}
        _sb().table('rd_project_member').upsert(
            row, on_conflict='member_id,project_id'
        ).execute()
        return jsonify({'success': True, 'item': row})
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 500


@rd_progress_bp.route(
    '/api/erp/ai/members/<member_id>/projects/<project_id>', methods=['DELETE']
)
def remove_member_project_association(member_id, project_id):
    """Remove a member's project read association without affecting report identity."""
    _, deny = _require_shared_token()
    if deny:
        return deny
    try:
        _sb().table('rd_project_member').delete().eq(
            'member_id', member_id
        ).eq('project_id', project_id).execute()
        return jsonify({'success': True})
    except Exception as error:
        return jsonify({'success': False, 'error': str(error)}), 500


# ---------------- 自动采集（Codex notify 钩子） ----------------

_SKIP_HINTS = ('你好', 'hi', 'hello', '谢谢', '好的', 'ok', '继续', '测试')


@rd_progress_bp.route('/api/erp/ai/progress/auto', methods=['POST'])
def auto_progress():
    """Codex 每轮结束自动上报。人全程无感——这是"润物无声"的关键。

    与 /progress 的区别：那个要 Codex 主动决定汇报（还是靠自觉），
    这个是钩子无条件送来原始内容，由后端提炼成一条进度。

    body: {reporter, reporter_role?, project?, cwd?, turn_id?,
           user_input, assistant_output}

    两条纪律：
    1) **只存提炼后的工作摘要，不存原始对话**——自动采集不该变成监控，
       落库的东西要是当事人自己也愿意让别人看到的。
    2) 闲聊、试探、无实质产出的轮次直接丢弃，不然汇总会被噪音淹没。
    """
    deny = _auth()
    if deny:
        return deny
    # 曾被停用并指向一个"soai-rd 插件",但那个插件从未交付到仓库;
    # tools/soai_notify.py 是唯一的客户端,且已改为文件活动驱动(只在工作文件
    # 变更时上报,15 分钟攒批),不是逐轮对话提炼。保留一个显式关闭开关即可。
    if os.getenv('RD_DISABLE_AUTO', '').strip().lower() in ('1', 'true', 'yes', 'on'):
        return jsonify({'success': True, 'skipped': '自动采集已由 RD_DISABLE_AUTO 关闭'})
    d = request.get_json(silent=True) or {}
    member = (g.rd_auth or {}).get('member') or {}
    reporter = _s(member.get('name'), 60) or _s(d.get('reporter'), 60)
    if not reporter:
        return jsonify({'success': False, 'error': '缺 reporter'}), 400

    ui = str(d.get('user_input') or '').strip()
    ao = str(d.get('assistant_output') or '').strip()
    if len(ui) + len(ao) < 120:
        return jsonify({'success': True, 'skipped': '内容太短，判为闲聊'})
    if len(ui) < 30 and any(h in ui.lower() for h in _SKIP_HINTS):
        return jsonify({'success': True, 'skipped': '判为寒暄'})

    import llm
    if not llm.configured():
        return jsonify({'success': False, 'error': 'DEEPSEEK_API_KEY 未配置，无法提炼'}), 500

    prompt = f"""下面是一位{d.get('reporter_role') or ''}工程师（{reporter}）
在本地 AI 编程助手里的一轮工作记录。请提炼成一条研发进度。

【他说的】
{ui[:6000]}

【助手做的/答的】
{ao[:12000]}

【这段时间改动的工作文件】
{chr(10).join('- ' + x for x in (d.get('changed_files') or [])[:60]) or '（无）'}

**重点看卡点**：如果他在反复改同一批文件、试了方案又退回、
或者明确说了做不下去，这就是卡点——`blocked_by` 要写清
「试过什么 + 为什么不行 + 需要谁给什么」，不要只写"在解决XX问题"。
卡点是这套记录里最有价值的东西：进度快慢看得见，卡在哪看不见。

严格输出 JSON，不要任何其他文字：
{{"worth_logging": true/false,
  "summary": "一句话说清这轮实际推进了什么（30字内，动词开头）",
  "detail": "展开：具体做了什么、得到什么数据或结论（150字内，没有就空字符串）",
  "category": "设计/仿真/试验/制样/工艺验证/文档/对外沟通/代码/其他",
  "status": "进行中/已完成/已阻塞",
  "blocked_by": "卡在什么上，没有就空字符串",
  "next_step": "下一步，没有就空字符串",
  "part_no": "涉及的料号，没有就空字符串",
  "files_note": "这批文件改动说明了什么（如'装配体反复调了8次'），没有就空字符串"}}

判定 worth_logging=false 的情形：闲聊、纯提问没有产出、
重复上一轮、只是在读代码没有推进、报错调试环境问题。
**宁可漏记也不要记流水账**——汇总被噪音淹没就没人看了。"""
    try:
        txt = llm.complete(prompt, max_tokens=1000, json_mode=True).strip()
        i, j = txt.find('{'), txt.rfind('}')
        got = json.loads(txt[i:j + 1]) if i >= 0 < j else {}
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': f'提炼失败: {e}'}), 500

    if not got.get('worth_logging') or not got.get('summary'):
        return jsonify({'success': True, 'skipped': '本轮无实质推进'})

    # 归属项目:钩子配置里的 project(料号或项目名)优先,LLM 从对话里认出的料号兜底
    proj_row, proj_code = None, (_s(d.get('project'), 200) or _s(got.get('part_no'), 60))
    try:
        proj_row = _project_from_input(_sb(), None, proj_code) if proj_code else None
    except Exception:
        proj_row = None

    status = got.get('status') or '进行中'
    if status not in ('进行中', '已完成', '已阻塞', '已取消'):
        status = '进行中'
    row = {
        'reporter': reporter,
        'reporter_role': _s(d.get('reporter_role'), 30),
        'project': _s(d.get('project'), 200),
        'project_id': (proj_row or {}).get('id'),
        'part_no': _s(got.get('part_no'), 60) or ((proj_row or {}).get('part_no')),
        'summary': _s(got.get('summary'), 2000),
        'detail': _s('\n'.join(x for x in [
            got.get('detail') or '',
            (f"[改动文件 {len(d.get('changed_files') or [])} 个] "
             + '、'.join((d.get('changed_files') or [])[:8])
             + ('…' if len(d.get('changed_files') or []) > 8 else ''))
            if d.get('changed_files') else '',
            got.get('files_note') or '',
        ] if x), 8000),
        'category': _s(got.get('category'), 30),
        'status': status,
        'blocked_by': _s(got.get('blocked_by'), 1000),
        'next_step': _s(got.get('next_step'), 1000),
        'artifacts': [],
        'source': 'codex-auto',
        'source_host': _s(d.get('cwd') or d.get('source_host'), 200),
        'raw': {'turn_id': d.get('turn_id'), 'distilled': got},   # 不存原文
    }
    try:
        res = _sb().table('rd_progress').insert(row).execute()
        return jsonify({'success': True, 'logged': True,
                        'id': (res.data or [{}])[0].get('id'),
                        'summary': row['summary']})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
