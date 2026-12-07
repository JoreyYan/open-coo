# -*- coding: utf-8 -*-
"""任务结束或换负责人时,把挂在它名下、还没答的问询(ai_inquiry)一起收掉。

为什么要有:问询是按任务号挂着催人的。以前任务完成/作废只同步 coo_open_item,不动问询,
负责人换了也不收旧负责人名下的 —— 结果任务早结束了,问询还一直挂在对方的待答复里、每天提醒。
2026-12-02 清出来 60 条这样的问询,其中 14 条发给一位早就不负责这块的同事。

只收"上下文就是这条任务"的问询;一条问询同时挂了别的未结束任务时不动它。
收不掉不影响任务本身的状态变更:这里出错只记日志。
"""
import re
from datetime import datetime, timezone

_TASK = re.compile(r'T-\d{8}-\d+')
_ENDED = ('done', 'dropped')


def close_for_task(sb, task_no, reason, only_to_name=None):
    """关掉 task_no 名下未答的问询,返回被关掉的问询号。only_to_name 非空时只收发给这个人的。"""
    closed = []
    try:
        rows = (sb.table('ai_inquiry').select('id,thread_no,context_ref,to_name,status')
                .eq('status', 'open').like('context_ref', f'%{task_no}%').execute().data or [])
        at = datetime.now(timezone.utc).isoformat()
        for row in rows:
            refs = set(_TASK.findall(row.get('context_ref') or ''))
            if task_no not in refs:
                continue
            if only_to_name:
                if (row.get('to_name') or '').strip() != only_to_name.strip():
                    continue
            else:
                others = sorted(refs - {task_no})
                if others:
                    found = sb.table('harness_task').select('task_no,status').in_('task_no', others).execute().data or []
                    status = {t['task_no']: t.get('status') for t in found}
                    if any(status.get(no) not in _ENDED for no in others):
                        continue
            sb.table('ai_inquiry').update({'status': 'closed', 'answer': reason[:2000], 'answered_at': at}) \
                .eq('id', row['id']).eq('status', 'open').execute()
            closed.append(row.get('thread_no'))
    except Exception as error:
        print(f'[inquiry-followups] {task_no} 的问询没有收完: {error}', flush=True)
    return closed


def on_task_ended(sb, task):
    word = '完成' if task.get('status') == 'done' else '作废'
    return close_for_task(sb, task['task_no'], f"关联任务 {task['task_no']} 已{word}，这条问询不用再答复。")


def on_owner_changed(sb, task_no, old_owner, new_owner):
    if not old_owner or old_owner == new_owner:
        return []
    return close_for_task(sb, task_no, f'任务 {task_no} 的负责人已由{old_owner}改为{new_owner}，这条问询不用再答复。',
                          only_to_name=old_owner)
