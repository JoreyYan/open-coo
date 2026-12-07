"""
会话管理服务：管理聊天会话的创建、更新、消息存储等

本文件有两套 API，用途不同，**不要互相顶替**：
  旧的一套（create_session / list_user_sessions …）服务官网 /ai 设计助手，行为保持不变。
  新的一套（*_scoped，kind='erp'）服务 ERP 侧边栏 soai 助手：会话按 (user_id, kind) 归属，
  查询条件里带 user_id，不是"查出来再在 Python 里比对"。

为什么要 kind：两张脸共用一张表，但会话内容绝不能串。/ai 的历史行没有 kind，默认值 'ai'
保证它们原样归到 /ai（见 backend/sql/assistant_session_kind.sql）。
"""
import re
import time
from typing import Optional, Dict, Any, List
from infrastructure.supabase_client import SupabaseManager
from datetime import datetime

_UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


def is_uuid(s) -> bool:
    """像不像 uuid。**用 uuid 列去 .eq 非 uuid 字符串会抛 22P02 变成 500**，先挡一道。"""
    return bool(_UUID_RE.match(str(s or '').strip()))


class SessionService:
    """处理会话管理操作"""

    def __init__(self):
        self.manager = SupabaseManager()
        self.client = self.manager.client

    def create_session(self, session_id: str, user_id: Optional[str] = None, title: str = "新对话") -> Dict[str, Any]:
        """
        创建新会话

        Args:
            session_id: 前端生成的 session_id
            user_id: 用户 UUID（可选，未登录用户为 None）
            title: 会话标题

        Returns:
            dict with session info
        """
        try:
            # 检查是否已存在该 session_id 的会话
            existing = self.client.table("chat_sessions")\
                .select("*")\
                .eq("session_id", session_id)\
                .execute()

            if existing.data and len(existing.data) > 0:
                # 已存在，返回现有会话
                return {
                    "success": True,
                    "session": existing.data[0],
                    "is_new": False
                }

            # 创建新会话
            session_data = {
                "session_id": session_id,
                "user_id": user_id,
                "title": title,
                "is_active": True
            }

            response = self.client.table("chat_sessions")\
                .insert(session_data)\
                .execute()

            if response.data and len(response.data) > 0:
                return {
                    "success": True,
                    "session": response.data[0],
                    "is_new": True
                }
            else:
                return {
                    "success": False,
                    "error": "Failed to create session"
                }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def update_session_title(self, chat_session_id: str, title: str) -> Dict[str, Any]:
        """
        更新会话标题

        Args:
            chat_session_id: 会话 UUID
            title: 新标题

        Returns:
            dict with success status
        """
        try:
            response = self.client.table("chat_sessions")\
                .update({"title": title})\
                .eq("id", chat_session_id)\
                .execute()

            return {
                "success": True,
                "session": response.data[0] if response.data else None
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def get_session_by_id(self, chat_session_id: str) -> Dict[str, Any]:
        """
        根据 UUID 获取会话详情

        Args:
            chat_session_id: 会话 UUID

        Returns:
            dict with session info
        """
        try:
            response = self.client.table("chat_sessions")\
                .select("*")\
                .eq("id", chat_session_id)\
                .single()\
                .execute()

            if response.data:
                return {
                    "success": True,
                    "session": response.data
                }
            else:
                return {
                    "success": False,
                    "error": "Session not found"
                }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def get_session_by_session_id(self, session_id: str) -> Dict[str, Any]:
        """
        根据 session_id 获取会话详情

        Args:
            session_id: 前端生成的 session_id

        Returns:
            dict with session info
        """
        try:
            response = self.client.table("chat_sessions")\
                .select("*")\
                .eq("session_id", session_id)\
                .execute()

            if response.data and len(response.data) > 0:
                return {
                    "success": True,
                    "session": response.data[0]
                }
            else:
                return {
                    "success": False,
                    "error": "Session not found"
                }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def list_user_sessions(self, user_id: Optional[str] = None, session_id: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
        """
        获取用户的会话列表

        Args:
            user_id: 用户 UUID（可选）
            session_id: 前端 session_id（用于未登录用户）
            limit: 返回数量限制

        Returns:
            dict with sessions list
        """
        try:
            # 如果同时提供了 user_id 和 session_id，查询两种情况：
            # 1. user_id 匹配的会话（已登录后创建的）
            # 2. session_id 匹配且 user_id 为 NULL 的会话（登录前创建的）
            if user_id and session_id:
                # 分别查询两类会话，然后合并
                query1 = self.client.table("chat_sessions")\
                    .select("*")\
                    .eq("user_id", user_id)\
                    .order("updated_at", desc=True)\
                    .limit(limit)

                query2 = self.client.table("chat_sessions")\
                    .select("*")\
                    .eq("session_id", session_id)\
                    .is_("user_id", "null")\
                    .order("updated_at", desc=True)\
                    .limit(limit)

                response1 = query1.execute()
                response2 = query2.execute()

                # 合并结果并按 updated_at 排序
                all_sessions = (response1.data or []) + (response2.data or [])
                all_sessions.sort(key=lambda x: x.get('updated_at', ''), reverse=True)

                return {
                    "success": True,
                    "sessions": all_sessions[:limit]
                }

            # 单独查询
            query = self.client.table("chat_sessions")\
                .select("*")\
                .order("updated_at", desc=True)\
                .limit(limit)

            if user_id:
                query = query.eq("user_id", user_id)
            elif session_id:
                query = query.eq("session_id", session_id)
            else:
                return {
                    "success": False,
                    "error": "Either user_id or session_id is required"
                }

            response = query.execute()

            return {
                "success": True,
                "sessions": response.data or []
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def add_message(self, chat_session_id: str, role: str, content: Optional[str] = None,
                    message_type: str = "text", card_data: Optional[Dict] = None) -> Dict[str, Any]:
        """
        添加消息到会话

        Args:
            chat_session_id: 会话 UUID
            role: user 或 assistant
            content: 消息内容（文本消息）
            message_type: text 或 card
            card_data: 卡片数据（JSON）

        Returns:
            dict with message info
        """
        try:
            # P0-2: 拒绝保存空的 text 消息
            if message_type == "text" and not content:
                print(f"[SessionService] 拒绝保存空的 text 消息 (role={role})")
                return {
                    "success": False,
                    "error": "Text message must have content"
                }

            message_data = {
                "chat_session_id": chat_session_id,
                "role": role,
                "content": content,
                "message_type": message_type,
                "card_data": card_data
            }

            response = self.client.table("session_messages")\
                .insert(message_data)\
                .execute()

            # 更新会话的 updated_at
            self.client.table("chat_sessions")\
                .update({"updated_at": datetime.utcnow().isoformat()})\
                .eq("id", chat_session_id)\
                .execute()

            if response.data and len(response.data) > 0:
                return {
                    "success": True,
                    "message": response.data[0]
                }
            else:
                return {
                    "success": False,
                    "error": "Failed to add message"
                }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def get_session_messages(self, chat_session_id: str) -> Dict[str, Any]:
        """
        获取会话的所有消息

        Args:
            chat_session_id: 会话 UUID

        Returns:
            dict with messages list
        """
        try:
            response = self.client.table("session_messages")\
                .select("*")\
                .eq("chat_session_id", chat_session_id)\
                .order("created_at", desc=False)\
                .execute()

            return {
                "success": True,
                "messages": response.data or []
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def link_design_to_session(self, chat_session_id: str, result_id: str) -> Dict[str, Any]:
        """
        将优化设计关联到会话

        Args:
            chat_session_id: 会话 UUID
            result_id: 优化结果 UUID

        Returns:
            dict with success status
        """
        try:
            link_data = {
                "chat_session_id": chat_session_id,
                "result_id": result_id
            }

            response = self.client.table("session_designs")\
                .insert(link_data)\
                .execute()

            return {
                "success": True,
                "link": response.data[0] if response.data else None
            }

        except Exception as e:
            # 如果已经存在关联，忽略错误
            if "duplicate" in str(e).lower() or "unique" in str(e).lower():
                return {"success": True, "message": "Link already exists"}
            return {
                "success": False,
                "error": str(e)
            }

    def get_session_designs(self, chat_session_id: str) -> Dict[str, Any]:
        """
        获取会话关联的所有设计

        Args:
            chat_session_id: 会话 UUID

        Returns:
            dict with designs list
        """
        try:
            response = self.client.table("session_designs")\
                .select("*, optimization_results(*)")\
                .eq("chat_session_id", chat_session_id)\
                .order("created_at", desc=False)\
                .execute()

            return {
                "success": True,
                "designs": response.data or []
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    # ================= ERP 侧边栏：带归属的会话（kind='erp'）=================
    #
    # 为什么另起一套而不是给旧方法加参数：旧方法在 /ai 页有匿名分支（user_id 可以是 None）、
    # 还依赖"全局按 session_id 去重"这个（有问题的）行为。改动它们等于同时改 /ai。
    # 这里全部是新方法，旧的一行不动。

    _kind_ok = None          # None=没探过 / True=有列 / False=缺列
    _kind_checked_at = 0.0   # 上次探测的时刻。只在"缺列"时用来做短 TTL，见下。
    _KIND_RETRY_SEC = 60     # 缺列的结论最多信 60 秒

    def _kind_ready(self) -> bool:
        """探一次 chat_sessions.kind 在不在（结果缓存）。

        缺列时的降级方向**只有一条**：报 migration_required，让调用方显示"需要执行迁移"。
        绝不退回"不过滤" —— 那会把 /ai 的会话和 ERP 助手的会话串起来，而且神不知鬼不觉。
        注意 _write_drop_missing 只覆盖写不覆盖读：写入会被静默剥掉 kind，
        而这里的 select('kind') 缺列时抛的是 PG 42703，是能看见的。

        **缺列的结论不能永久缓存**：迁移 SQL 是仓库负责人在 Supabase 手跑的，跑完之后
        后端进程并不会重启。缓存到进程结束的话，用户执行完迁移回来仍然一直收到 409
        migration_required，看起来像 SQL 没生效，实际要等下一次部署才恢复。
        所以：有列 → 永久缓存（列不会自己消失，探测零成本）；缺列 → 60 秒后重探，
        迁移一跑完最多一分钟就自愈。
        """
        now = time.time()
        stale_negative = (SessionService._kind_ok is False
                          and now - SessionService._kind_checked_at > SessionService._KIND_RETRY_SEC)
        if SessionService._kind_ok is None or stale_negative:
            try:
                self.client.table("chat_sessions").select("kind").limit(1).execute()
                SessionService._kind_ok = True
            except Exception as e:
                print(f"[SessionService] chat_sessions.kind 不可用，需执行 backend/sql/assistant_session_kind.sql: {e}")
                SessionService._kind_ok = False
            SessionService._kind_checked_at = now
        return SessionService._kind_ok

    def _migration(self) -> Dict[str, Any]:
        return {"success": False, "migration_required": True,
                "error": "chat_sessions 缺 kind 列，请在 Supabase 执行 backend/sql/assistant_session_kind.sql"}

    def create_session_scoped(self, session_id: str, user_id: str, kind: str = "erp",
                              title: str = "新会话") -> Dict[str, Any]:
        """按 (user_id, session_id, kind) 去重地建会话。

        旧 create_session 只按 session_id 去重、没有 user 作用域 —— 别人撞上同一个
        session_id 会把**他的会话**返回给你。这里把 user_id 写进去重条件。
        """
        if not self._kind_ready():
            return self._migration()
        try:
            existing = self.client.table("chat_sessions").select("*")\
                .eq("session_id", session_id).eq("user_id", user_id).eq("kind", kind)\
                .limit(1).execute()
            if existing.data:
                return {"success": True, "session": existing.data[0], "is_new": False}
            row = {"session_id": session_id, "user_id": user_id, "title": title,
                   "is_active": True, "kind": kind}
            resp = self.client.table("chat_sessions").insert(row).execute()
            if resp.data:
                return {"success": True, "session": resp.data[0], "is_new": True}
            return {"success": False, "error": "Failed to create session"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def list_sessions_scoped(self, user_id: str, kind: str = "erp", limit: int = 50) -> Dict[str, Any]:
        """这个人在这个入口下的会话列表。user_id 为空直接返回空 —— 不返回"全部"。"""
        if not user_id:
            return {"success": True, "sessions": []}
        if not self._kind_ready():
            return self._migration()
        try:
            resp = self.client.table("chat_sessions").select("*")\
                .eq("user_id", user_id).eq("kind", kind)\
                .order("updated_at", desc=True).limit(limit).execute()
            return {"success": True, "sessions": resp.data or []}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_owned_session(self, chat_session_id: str, user_id: str, kind: str = "erp") -> Dict[str, Any]:
        """取一条**属于这个人**的会话。

        user_id 写在 WHERE 里，不是查出来再在 Python 里比对 —— 后者只要有人忘写那个 if
        就漏了。取不到时调用方回 404（而不是 403）：403 等于确认"这条会话存在"。
        """
        if not is_uuid(chat_session_id):
            return {"success": False, "error": "Session not found"}
        if not user_id:
            return {"success": False, "error": "Session not found"}
        if not self._kind_ready():
            return self._migration()
        try:
            resp = self.client.table("chat_sessions").select("*")\
                .eq("id", chat_session_id).eq("user_id", user_id).eq("kind", kind)\
                .limit(1).execute()
            if resp.data:
                return {"success": True, "session": resp.data[0]}
            return {"success": False, "error": "Session not found"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def delete_session_scoped(self, chat_session_id: str, user_id: str, kind: str = "erp") -> Dict[str, Any]:
        """删自己的会话（连消息一起）。删不到就当删过了 —— 不告诉外面"这条存在但不是你的"。"""
        got = self.get_owned_session(chat_session_id, user_id, kind)
        if not got.get("success"):
            return got if got.get("migration_required") else {"success": True, "deleted": 0}
        try:
            self.client.table("session_messages").delete().eq("chat_session_id", chat_session_id).execute()
            self.client.table("chat_sessions").delete()\
                .eq("id", chat_session_id).eq("user_id", user_id).eq("kind", kind).execute()
            return {"success": True, "deleted": 1}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def rename_session_scoped(self, chat_session_id: str, user_id: str, title: str,
                              kind: str = "erp") -> Dict[str, Any]:
        got = self.get_owned_session(chat_session_id, user_id, kind)
        if not got.get("success"):
            return got
        try:
            resp = self.client.table("chat_sessions").update({"title": title})\
                .eq("id", chat_session_id).eq("user_id", user_id).eq("kind", kind).execute()
            return {"success": True, "session": resp.data[0] if resp.data else None}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def generate_session_title(self, messages: List[Dict[str, Any]]) -> str:
        """
        根据消息内容生成会话标题

        Args:
            messages: 消息列表

        Returns:
            生成的标题
        """
        # 简单的标题生成逻辑：从第一条用户消息中提取关键词
        for msg in messages:
            if msg.get("role") == "user" and msg.get("content"):
                content = msg["content"]
                # 提取关键词
                if "设计" in content or "优化" in content:
                    # 尝试提取参数
                    if "V" in content or "W" in content or "A" in content:
                        return f"{content[:20]}..." if len(content) > 20 else content
                    return "电源设计优化"
                elif "变压器" in content:
                    return "变压器设计"
                elif "损耗" in content:
                    return "损耗优化"
                elif "价格" in content:
                    return "成本优化"
                else:
                    # 返回前15个字符作为标题
                    return f"{content[:15]}..." if len(content) > 15 else content

        # 默认标题
        return "新对话"
