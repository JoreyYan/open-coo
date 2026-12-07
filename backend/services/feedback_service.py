"""
User Feedback Service
用户反馈服务：处理用户意见收集和管理
"""
from typing import Optional, Dict, Any, List
from datetime import datetime
import uuid


class FeedbackService:
    """用户反馈服务"""

    def __init__(self, supabase_client):
        """
        初始化反馈服务

        Args:
            supabase_client: Supabase客户端实例
        """
        self.supabase = supabase_client

    def submit_feedback(
        self,
        feedback_text: str,
        session_id: str,
        user_id: Optional[str] = None,
        user_email: Optional[str] = None,
        feedback_type: str = "general",
        page_url: Optional[str] = None,
        user_agent: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        提交用户反馈

        Args:
            feedback_text: 反馈内容
            session_id: 会话ID
            user_id: 用户ID（可选，未登录用户为None）
            user_email: 用户邮箱（可选）
            feedback_type: 反馈类型 ('bug', 'feature_request', 'general', 'praise', 'complaint')
            page_url: 提交反馈时所在的页面
            user_agent: 浏览器信息

        Returns:
            包含提交结果的字典
        """
        try:
            # 查找对应的chat_session_id
            chat_session_id = None
            if session_id:
                session_response = self.supabase.table("chat_sessions").select("id").eq(
                    "session_id", session_id
                ).execute()

                if session_response.data and len(session_response.data) > 0:
                    chat_session_id = session_response.data[0]["id"]

            # 构建反馈数据
            feedback_data = {
                "user_id": user_id,
                "user_email": user_email,
                "session_id": session_id,
                "chat_session_id": chat_session_id,
                "feedback_text": feedback_text.strip(),
                "feedback_type": feedback_type,
                "page_url": page_url,
                "user_agent": user_agent,
                "status": "pending",
                "priority": "medium"
            }

            # 插入反馈到数据库
            result = self.supabase.table("user_feedback").insert(feedback_data).execute()

            if result.data:
                feedback_id = result.data[0]["id"]

                return {
                    "success": True,
                    "feedback_id": feedback_id,
                    "message": "感谢您的反馈！我们会仔细考虑您的意见。如有需要，我们可能会通过您提供的联系方式与您沟通。",
                    "feedback": result.data[0]
                }
            else:
                return {
                    "success": False,
                    "message": "反馈提交失败，请稍后重试"
                }

        except Exception as e:
            print(f"[FeedbackService] Error submitting feedback: {str(e)}")
            return {
                "success": False,
                "message": f"反馈提交失败: {str(e)}"
            }

    def get_user_feedback(
        self,
        user_id: str,
        limit: int = 10,
        offset: int = 0
    ) -> Dict[str, Any]:
        """
        获取用户的所有反馈

        Args:
            user_id: 用户ID
            limit: 返回数量限制
            offset: 偏移量

        Returns:
            包含反馈列表的字典
        """
        try:
            response = self.supabase.table("user_feedback")\
                .select("*")\
                .eq("user_id", user_id)\
                .order("created_at", desc=True)\
                .range(offset, offset + limit - 1)\
                .execute()

            return {
                "success": True,
                "feedback_list": response.data,
                "count": len(response.data)
            }

        except Exception as e:
            print(f"[FeedbackService] Error getting user feedback: {str(e)}")
            return {
                "success": False,
                "message": f"获取反馈失败: {str(e)}"
            }

    def get_all_feedback(
        self,
        status: Optional[str] = None,
        feedback_type: Optional[str] = None,
        priority: Optional[str] = None,
        limit: int = 50,
        offset: int = 0
    ) -> Dict[str, Any]:
        """
        获取所有反馈（管理员功能）

        Args:
            status: 筛选状态 ('pending', 'reviewing', 'resolved', 'closed')
            feedback_type: 筛选类型
            priority: 筛选优先级
            limit: 返回数量限制
            offset: 偏移量

        Returns:
            包含反馈列表的字典
        """
        try:
            query = self.supabase.table("user_feedback").select("*")

            # 应用筛选条件
            if status:
                query = query.eq("status", status)
            if feedback_type:
                query = query.eq("feedback_type", feedback_type)
            if priority:
                query = query.eq("priority", priority)

            response = query\
                .order("created_at", desc=True)\
                .range(offset, offset + limit - 1)\
                .execute()

            return {
                "success": True,
                "feedback_list": response.data,
                "count": len(response.data)
            }

        except Exception as e:
            print(f"[FeedbackService] Error getting all feedback: {str(e)}")
            return {
                "success": False,
                "message": f"获取反馈失败: {str(e)}"
            }

    def update_feedback_status(
        self,
        feedback_id: str,
        status: str,
        admin_notes: Optional[str] = None,
        resolved_by: Optional[str] = None,
        priority: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        更新反馈状态（管理员功能）

        Args:
            feedback_id: 反馈ID
            status: 新状态 ('pending', 'reviewing', 'resolved', 'closed')
            admin_notes: 管理员备注
            resolved_by: 处理该反馈的管理员ID
            priority: 优先级

        Returns:
            包含更新结果的字典
        """
        try:
            update_data = {"status": status}

            if admin_notes:
                update_data["admin_notes"] = admin_notes
            if resolved_by:
                update_data["resolved_by"] = resolved_by
            if priority:
                update_data["priority"] = priority
            if status in ["resolved", "closed"]:
                update_data["resolved_at"] = datetime.utcnow().isoformat()

            result = self.supabase.table("user_feedback")\
                .update(update_data)\
                .eq("id", feedback_id)\
                .execute()

            return {
                "success": True,
                "message": "反馈状态已更新",
                "feedback": result.data[0] if result.data else None
            }

        except Exception as e:
            print(f"[FeedbackService] Error updating feedback status: {str(e)}")
            return {
                "success": False,
                "message": f"更新失败: {str(e)}"
            }

    def get_feedback_stats(self) -> Dict[str, Any]:
        """
        获取反馈统计信息（管理员功能）

        Returns:
            包含统计信息的字典
        """
        try:
            # 获取总数
            total = self.supabase.table("user_feedback").select("id", count="exact").execute()

            # 按状态统计
            pending = self.supabase.table("user_feedback").select("id", count="exact").eq("status", "pending").execute()
            reviewing = self.supabase.table("user_feedback").select("id", count="exact").eq("status", "reviewing").execute()
            resolved = self.supabase.table("user_feedback").select("id", count="exact").eq("status", "resolved").execute()

            # 按类型统计
            bugs = self.supabase.table("user_feedback").select("id", count="exact").eq("feedback_type", "bug").execute()
            features = self.supabase.table("user_feedback").select("id", count="exact").eq("feedback_type", "feature_request").execute()

            return {
                "success": True,
                "stats": {
                    "total": total.count,
                    "by_status": {
                        "pending": pending.count,
                        "reviewing": reviewing.count,
                        "resolved": resolved.count
                    },
                    "by_type": {
                        "bugs": bugs.count,
                        "feature_requests": features.count
                    }
                }
            }

        except Exception as e:
            print(f"[FeedbackService] Error getting feedback stats: {str(e)}")
            return {
                "success": False,
                "message": f"获取统计信息失败: {str(e)}"
            }
