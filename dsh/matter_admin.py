"""Prepare or apply an audited matter backfill; running without --apply is read-only."""
import dsh_config  # 本公司配置(值在 coo/site_config.json)
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
import identity
import matter_import
import matter_schema
import matter_service
import matter_store
import matter_verifier
import task_board
import task_progress


def run(plans, directory, *, apply=False, close=False):
    tasks = task_board.read_table('harness_task')
    by_number = {t['task_no']: t for t in tasks}
    prepared = []
    actor = identity.Actor(email=dsh_config.get('SOAI_ERP_SERVICE_EMAIL'),
                           name='David Zhang / COO', roles=frozenset({'admin'}), surface='system', trace='matter-bootstrap')
    previous = identity.current()
    identity.set_current(actor)
    try:
        for entry in plans:
            number = matter_schema.task_no(entry['task_no'])
            task = by_number.get(number)
            if not task:
                raise ValueError('原ERP任务不存在：' + number)
            plan = matter_schema.plan(entry['plan'])
            original = '\n'.join(str(task.get(k) or '') for k in ('title', 'detail', 'ref'))
            if any(c['scope_quote'] not in original for c in plan['criteria']):
                raise ValueError('计划超出原任务范围：' + number)
            observations = {}
            for obj in plan['objects']:
                try:
                    value = matter_verifier.read_object(obj, actor)
                    observations[obj['id']] = {'value': value, 'event_id': 'preview-only'}
                except (ValueError, RuntimeError) as error:
                    observations[obj['id']] = {'error': str(error)}
            prepared.append({'task_no': number, 'status_before': task['status'],
                             'plan': plan, 'preview': matter_verifier.evaluate(plan, observations)})
        if not apply:
            return {'applied': False, 'original_task_count': len(tasks), 'prepared': prepared,
                    'notice': '只读预览；preview-only不是存证，不代表已关单'}
        matter_service.require_enabled()
        if os.getenv('SOAI_DAVID_AUTONOMY') != 'on':
            raise PermissionError('服务器未开启David自主办理')
        if not isinstance(directory, dict) or not isinstance(directory.get('users'), list):
            raise ValueError('导入需要可信服务器身份目录')
        registered = matter_import.sync_registry(actor, directory['users'])
        if registered['errors']:
            raise ValueError('身份导入存在冲突；停止关单')
        matter_service._summaries(tasks, initialize=True)
        progress = matter_import.import_progress(tasks, task_progress.read(), actor)
        if progress['errors']:
            raise ValueError('历史来源导入存在冲突；停止关单')
        results = []
        for entry in prepared:
            number, plan = entry['task_no'], entry['plan']
            existing = matter_store.get_context(number)
            if not plan['roles']:
                plan['roles'] = matter_import.owner_roles(by_number[number], registered['parties'])['roles']
            current_plan = existing['matter'].get('plan') or {}
            if current_plan and current_plan != plan:
                raise ValueError('已有不同的事项计划，需先核对修订：' + number)
            key = 'bootstrap:' + matter_verifier.fingerprint({'task_no': number, 'plan': plan})
            matter_service.save_plan(number, plan, existing['matter']['revision'], existing['task_fingerprint'], actor, key)
            verified = matter_service.verify(number, actor, key + ':verify', close=close)
            results.append({'task_no': number, 'before': entry['status_before'], 'closure': verified['closure'],
                            'verification': verified['verification']})
        return {'applied': True, 'original_task_count': len(tasks), 'registry_changed': len(registered['changed']),
                'registry_warnings': registered['invalid'], 'progress_imported': len(progress['imported']),
                'progress_warnings': progress['invalid'], 'results': results}
    finally:
        identity.set_current(previous)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plans', required=True, type=Path)
    parser.add_argument('--directory', type=Path)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--close', action='store_true')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = run(json.loads(args.plans.read_text(encoding='utf-8')),
                 json.loads(args.directory.read_text(encoding='utf-8')) if args.directory else None,
                 apply=args.apply, close=args.close)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'applied': result['applied'], 'tasks': result['original_task_count'], 'report': str(args.output)}))
