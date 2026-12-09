"""Build one optimistic transaction containing ERP rows and reverse-link updates.

The database RPC owns the commit. Rebuilding after a version conflict merges
disjoint field patches; no row or reverse link is written before that RPC commits.
"""
import copy
import uuid
from datetime import datetime, timezone

import erp_local_model as M


def apply(engine, action, items, *, make_id, actor, record_ids=None, autos_list=None,
          attempts=5, expected_versions=None):
    """Execute a create/update/delete batch through the installed atomic ERP RPC."""
    store = engine.store
    store.require_atomic()
    table_id, table = items[0], engine.table(items[0])
    payloads = items[1]
    if action == 'create':
        ids = [rid or make_id() for rid in record_ids] if record_ids else [make_id() for _ in payloads]
        fields = [engine._convert(table, value) for value in payloads]
        created_at = engine.now()
        for index, value in enumerate(fields):
            for field in table.auto_fields():
                name = field['field_name']
                value[name] = ((autos_list or [None] * len(fields))[index] or {}).get(name) or \
                    M.autonumber(field, store.next_seq(table_id, name), created_at)
        first_pos = store.next_pos(table_id)
    elif action == 'update':
        ids = [item[0] for item in payloads]
        fields = [item[1] for item in payloads]
    elif action == 'delete':
        ids, fields = payloads, [{} for _ in payloads]
    else:
        raise M.FieldError(M.E_UNSUPPORTED, '不支持的ERP事务操作')
    if not all(isinstance(rid, str) and rid for rid in ids) or len(set(ids)) != len(ids):
        raise M.FieldError(M.E_UNSUPPORTED, '批次记录ID为空或重复')
    operation_id = str(uuid.uuid4())
    for _ in range(attempts):
        originals = {(table_id, row['record_id']): row for row in store.rows(table_id, ids=ids)}
        drafts, explicit, forward = {}, {}, []
        for index, rid in enumerate(ids):
            key = (table_id, rid)
            old = originals.get(key)
            if action == 'create':
                if old:
                    raise M.FieldError(1254090, '新记录ID已存在，请核对幂等执行记录')
                row = {'table_id': table_id, 'record_id': rid, 'fields': copy.deepcopy(fields[index]),
                       'created_time': created_at, 'last_modified_time': created_at,
                       'created_by': actor, 'last_modified_by': actor, 'pos': first_pos + index,
                       'deleted_at': None}
                patch = fields[index]
            else:
                if not old:
                    raise M.FieldError(M.E_RECORD_NOT_FOUND, f'RecordIdNotFound: {rid}')
                if (expected_versions is not None and rid in expected_versions
                        and int(old.get('last_modified_time') or 0) != expected_versions[rid]):
                    raise M.FieldError(1254090, '订单已被更新，请重新打开后再修改')
                patch = engine._convert(table, fields[index], old['fields']) if action == 'update' else {}
                row = {**copy.deepcopy(old), 'fields': {**old['fields'], **patch}}
                if action == 'delete':
                    row['deleted_at'] = datetime.now(timezone.utc).isoformat()
            drafts[key], explicit[key] = row, set(patch)
            forward.append((key, old, patch))

        # Gather every reverse target first, so one read per target table covers a
        # batch instead of one network round-trip for every linked record.
        edges, targets = [], {}
        for key, old, patch in forward:
            for field in table.fields:
                name = field['field_name']
                if field['type'] != M.T_DUPLEX or (action != 'delete' and name not in patch):
                    continue
                before = M.link_ids((old or {}).get('fields', {}).get(name)) or []
                after = [] if action == 'delete' else M.link_ids(drafts[key]['fields'].get(name)) or []
                target = field['property']['table_id']
                back = field['property']['back_field_name']
                for rid in list(dict.fromkeys(before + after)):
                    if (rid in before) == (rid in after):
                        continue
                    target_key = (target, rid)
                    edges.append((key[1], target_key, back, rid in after))
                    if target_key not in drafts:
                        targets.setdefault(target, set()).add(rid)
        for target, wanted in targets.items():
            originals.update({(target, row['record_id']): row for row in store.rows(target, ids=wanted)})
        for source, key, back, adding in edges:
            old = originals.get(key)
            if key not in drafts:
                if not old:
                    raise M.FieldError(M.E_LINK, f'关联记录不存在: {key[1]}')
                drafts[key] = copy.deepcopy(old)
            values = list(M.link_ids(drafts[key]['fields'].get(back)) or [])
            if back in explicit.get(key, set()) and (source in values) != adding:
                raise M.FieldError(M.E_LINK, '同一批次的双向关联指令冲突')
            if adding and source not in values:
                values.append(source)
            elif not adding and source in values:
                values.remove(source)
            drafts[key]['fields'][back] = values

        changes = []
        for key, row in drafts.items():
            old = originals.get(key)
            if old and row['fields'] == old['fields'] and row.get('deleted_at') == old.get('deleted_at'):
                continue
            expected = int(old.get('last_modified_time') or 0) if old else None
            row['last_modified_time'] = max(engine.now(), expected + 1) if old else created_at
            row['last_modified_by'] = actor
            changes.append({'table_id': key[0], 'record_id': key[1], 'expected_version': expected,
                            'row': row})
        if not changes or store.atomic_apply(operation_id, changes):
            for key, row in drafts.items():
                engine._remember_text(key[0], key[1], row['fields'], gone=bool(row.get('deleted_at')))
            if action == 'delete':
                return [{'deleted': True, 'record_id': rid} for rid in ids]
            context = engine.context()
            return [engine.record(table, drafts[(table_id, rid)], context) for rid in ids]
    raise M.FieldError(1254090, 'ERP记录持续被并发修改，整个事务未提交，请重新读取后重试')
