"""Private ERP attachment storage, independent of Feishu uploads.

Legacy Feishu file tokens remain stable keys in erp_file. Native tokens are opaque
IDs, never URLs; download links are short-lived signed links to private buckets.
"""
import hashlib
import re
import uuid


PRIVATE_BUCKETS = frozenset(('erp-files', 'feishu-mirror'))
NATIVE_PREFIX = 'erpfile_'


class AttachmentError(ValueError):
    """An attachment is missing, unmigrated, or cannot be served privately."""


def save_attachment(store, name, data, mime):
    """Upload bytes to the existing private ERP bucket and persist their token index."""
    if not isinstance(data, bytes) or not data:
        raise AttachmentError('附件内容为空')
    name = str(name or 'attachment.bin').replace('\\', '/').split('/')[-1] or 'attachment.bin'
    mime = str(mime or 'application/octet-stream')
    token = NATIVE_PREFIX + uuid.uuid4().hex
    digest = hashlib.sha256(data).hexdigest()
    # Supabase Storage rejects Unicode in object keys (InvalidKey). Keep the
    # original Unicode filename in erp_file for display, but use an ASCII-only
    # key segment for the private object path.
    safe_name = re.sub(r'[^A-Za-z0-9._-]+', '_', name, flags=re.ASCII)[:160]
    path = f'native/{token}/{digest}/{safe_name}'
    store.require_private_bucket('erp-files')
    store.upload('erp-files', path, data, mime)
    store.save_file({'file_token': token, 'name': name, 'size': len(data), 'mime': mime,
                     'bucket': 'erp-files', 'storage_path': path})
    return {'file_token': token, 'name': name, 'size': len(data), 'type': mime}


def attachment_location(store, token):
    """Resolve a registered native/legacy token; unknown files never fall back to Feishu."""
    row = store.files([token]).get(token)
    if not row or not row.get('storage_path'):
        raise AttachmentError('附件尚未迁入私有存储，请先完成原件迁移；文件标识保持不变')
    bucket = row.get('bucket')
    if bucket not in PRIVATE_BUCKETS:
        raise AttachmentError('附件存储桶不在ERP私有桶清单中')
    store.require_private_bucket(bucket)
    path = row['storage_path']
    if not isinstance(path, str) or path.startswith(('/', 'http:', 'https:')) or '..' in path.split('/'):
        raise AttachmentError('附件存储路径无效')
    return row, bucket, path


def signed_attachment_url(store, token, seconds=600):
    """Issue a bounded-lifetime signed URL for an existing private attachment."""
    if not isinstance(seconds, int) or isinstance(seconds, bool) or not 1 <= seconds <= 600:
        raise AttachmentError('附件链接有效期必须在1至600秒内')
    _, bucket, path = attachment_location(store, token)
    url = store.signed_url(bucket, path, seconds)
    if not isinstance(url, str) or not url.startswith('https://'):
        raise AttachmentError('无法生成私有附件临时链接')
    return url


def download_attachment(store, token):
    """Read stored bytes and verify size plus native-file content hash before serving."""
    row, bucket, path = attachment_location(store, token)
    data = store.download(bucket, path)
    if not isinstance(data, bytes):
        raise AttachmentError('私有附件读取结果无效')
    if row.get('size') is not None and len(data) != int(row['size']):
        raise AttachmentError('附件大小与登记信息不一致')
    if token.startswith(NATIVE_PREFIX):
        parts = path.split('/')
        if (len(parts) < 4 or parts[0] != 'native' or parts[1] != token
                or not re.fullmatch(r'[0-9a-f]{64}', parts[2])
                or hashlib.sha256(data).hexdigest() != parts[2]):
            raise AttachmentError('附件内容完整性校验失败')
    return data, row.get('mime') or 'application/octet-stream'
