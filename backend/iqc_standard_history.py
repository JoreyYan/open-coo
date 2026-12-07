"""Apply pending IQC criteria with a verified, immutable copy of the prior evidence."""
from datetime import datetime, timezone
import hashlib
import json
import uuid

from iqc_standard_snapshot import conditional_update, merge_pending_standard


BUCKET = 'tech-docs'


def align_pending_inspection(sb, inspection, latest_snapshot, *, actor, reason):
    """Archive the original snapshot, then atomically replace criteria and attach its receipt.

    A storage failure leaves the inspection unchanged. A concurrent row edit returns
    None and leaves the unlinked archive intact; it is never substituted for a receipt.
    Completed inspections are rejected by merge_pending_standard.
    """
    migration = merge_pending_standard(inspection, latest_snapshot)
    if not migration['changed']:
        return inspection
    revision_id = str(uuid.uuid4())
    at = datetime.now(timezone.utc).isoformat()
    summary = migration['summary']
    payload = {
        'schema_version': 1, 'revision_id': revision_id, 'inspection_id': inspection['id'],
        'iqc_no': inspection.get('iqc_no'), 'material_code': inspection.get('material_code'),
        'qty': inspection.get('qty'), 'created_at': at, 'actor': actor, 'reason': reason,
        **summary,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(',', ':'), allow_nan=False).encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()
    path = f"iqc/insp/{inspection['id']}/standard-history/{revision_id}.json"
    bucket = sb.storage.from_(BUCKET)
    bucket.upload(path, raw, {'content-type': 'application/json', 'upsert': 'false'})
    stored = bucket.download(path)
    if hashlib.sha256(stored).hexdigest() != digest:
        raise ValueError('标准更新依据校验失败，原检验数据未更改')
    receipt = {
        'kind': 'iqc_standard_revision', 'revision_id': revision_id,
        'title': f"标准更新依据 v{inspection.get('standard_version') or '?'} → "
                 f"v{latest_snapshot.get('standard_version') or '?'} · {at[:10]}",
        'file_url': bucket.get_public_url(path), 'bucket': BUCKET, 'path': path,
        'sha256': digest, 'created_at': at,
        'before_fingerprint': summary['before_fingerprint'],
        'after_fingerprint': summary['after_fingerprint'],
    }
    changes = {**migration['patch'], 'files': [*(inspection.get('files') or []), receipt]}
    return conditional_update(sb, inspection, changes)
