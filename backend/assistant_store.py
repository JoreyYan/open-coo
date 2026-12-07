# -*- coding: utf-8 -*-
"""ERP 侧读 coo 的两张新表:ai_inquiry(跨人问询)/ ai_schedule(延时任务)。

为什么单独一个模块而不是塞进 assistant_api.py:
  读写这两张表的地方不止侧边栏 —— 派工稿要数"待答条数"、晚间催办要挑人私聊。
  查询条件必须一致(尤其是"按 email 收窄"这一条),散在各处迟早有一处忘写。

**服务端用 service_role,RLS 被绕过**:所以下面每个查询都把 email 写进 WHERE,
不是查出来再在 Python 里过滤。凡是函数签名里没有 email 的,就不该存在。
"""
from typing import Any, Dict, List, Optional

from infrastructure.supabase_client import SupabaseManager

INQ = 'ai_inquiry'
SCHED = 'ai_schedule'
INQ_COLS = ('thread_no,from_email,from_name,to_email,to_name,question,answer,status,'
            'context_ref,answered_at,created_at')


def _sb():
    return SupabaseManager().client


def list_for(email: str, box: str = 'inbox', status: Optional[str] = None,
             limit: int = 50, accounts: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Read only the authenticated email and server-verified aliases, including its Feishu principal."""
    if not email:
        return []
    owned = sorted({email.strip().lower(), *(value.strip().lower() for value in accounts or [])})
    q = _sb().table(INQ).select(INQ_COLS).order('created_at', desc=True).limit(min(limit, 200))
    q = q.in_('to_email' if box == 'inbox' else 'from_email', owned)
    if status:
        q = q.eq('status', status)
    return q.execute().data or []


def counts(email: str, accounts: Optional[List[str]] = None) -> Dict[str, int]:
    """角标:问我且还没答的 / 我问出去且已答复的。"""
    if not email:
        return {'inbox_open': 0, 'outbox_answered': 0}
    owned = sorted({email.strip().lower(), *(value.strip().lower() for value in accounts or [])})
    try:
        sb = _sb()
        a = sb.table(INQ).select('id').in_('to_email', owned).eq('status', 'open').limit(500).execute().data or []
        b = sb.table(INQ).select('id').in_('from_email', owned).eq('status', 'answered').limit(500).execute().data or []
        return {'inbox_open': len(a), 'outbox_answered': len(b)}
    except Exception as e:
        print(f'[assistant] ai_inquiry 角标读取失败: {e}')
        return {'inbox_open': 0, 'outbox_answered': 0}


def schedules(email: str, limit: int = 30) -> List[Dict[str, Any]]:
    """我登记过的延时任务。"""
    if not email:
        return []
    try:
        return _sb().table(SCHED).select('id,action,label,run_at,status,result,created_at')\
            .eq('owner_email', email.strip().lower()).order('run_at', desc=True)\
            .limit(min(limit, 100)).execute().data or []
    except Exception as e:
        print(f'[assistant] ai_schedule 读取失败(需执行 backend/sql/ai_schedule.sql): {e}')
        return []
