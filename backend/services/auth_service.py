"""
Authentication Service using Supabase Auth
"""
import re
import httpx
from typing import Optional, Dict, Any
from infrastructure.supabase_client import SupabaseManager


# ── 刷新令牌的「形状」诊断 ────────────────────────────────────────────
# 只报形状(长度 + 像什么),**绝不报值**:令牌是凭据,一个字符都不该进日志。
#
# 但形状是唯一能回答「浏览器到底发来了什么」的线索,因为 GoTrue 对**两种完全
# 不同的情况**回的都是 400:
#   格式就不合法         → "Refresh token is not valid"                      (validation_failed)
#   格式合法、库里查不到 → "Invalid Refresh Token: Refresh Token Not Found"   (refresh_token_not_found)
# 前者的意思是「发来的东西根本不是刷新令牌」——会话没过期,是我们发错了;
# 后者才是「这个会话真的没了」。这两句话分不清,线上就只能瞎猜,
# 而「登录已过期」的根因恰恰卡在这里:只看得见一行 401。
_LEGACY_REFRESH = re.compile(r'^[a-z0-9]{12}$')


def refresh_token_shape(tok) -> str:
    """令牌的形状。**不要**改成打印令牌本身,哪怕只打前几位。"""
    if tok is None:
        return 'none'
    if not isinstance(tok, str):
        return f'not-a-string:{type(tok).__name__}'
    n = len(tok)
    if n == 0:
        return 'empty'
    if _LEGACY_REFRESH.match(tok):
        kind = 'legacy12'
    elif n > 40 and tok.count('.') == 2 and tok.startswith('eyJ'):
        kind = 'jwt'
    else:
        kind = 'opaque'
    return f'len={n} kind={kind}'


def _retryable_auth_error(e: Exception) -> bool:
    status = getattr(e, 'status', None)
    return (type(e).__name__ == 'AuthRetryableError' or status == 0
            or isinstance(status, int) and 500 <= status < 600
            or isinstance(e, (TimeoutError, httpx.TransportError)))


def _refresh_failure(e: Exception) -> Dict[str, Any]:
    """把刷新失败分成两类:**令牌真的坏了** / **上游暂时不通**。

    分不清的代价是双向的:全当成前者,一次网络抖动就把全员登出;
    全当成后者,一枚死令牌会永远转圈 —— 用户被永久卡在「登录已过期」上。
    supabase_auth 对"可以重试"的定义是 AuthRetryableError(网络错误、502/503/504)。
    """
    retryable = _retryable_auth_error(e)
    return {
        'success': False,
        'retryable': bool(retryable),
        'invalid_token': not retryable,
        'error': str(e),
    }


def _upstream_unavailable(error):
    return (_retryable_auth_error(error)
            or getattr(error, 'code', None) in ('57014', '53300', 'PGRST000', 'PGRST003'))


class AuthService:
    """Handle user authentication operations"""

    def __init__(self):
        self.manager = SupabaseManager()
        self.client = self.manager.client

    def sign_up(self, email: str, password: str, display_name: Optional[str] = None,
                phone_number: Optional[str] = None, company: Optional[str] = None,
                department: Optional[str] = None) -> Dict[str, Any]:
        """
        Register a new user with email verification

        Note: Supabase will automatically send a verification email.
        User must verify email before they can sign in.

        Args:
            email: User email (required)
            password: User password (required)
            display_name: Optional display name
            phone_number: Optional phone number
            company: Optional company name
            department: Optional department/role

        Returns:
            dict with user info and session (session will be None if email confirmation required)
        """
        try:
            # Check if email already exists
            # Note: We cannot directly query auth.users with anon key
            # So we rely on Supabase's built-in duplicate detection
            # The sign_up call below will return an error if email exists

            # Sign up with Supabase Auth
            # Supabase will automatically send verification email if configured
            user_metadata = {}
            if display_name:
                user_metadata['display_name'] = display_name
            if phone_number:
                user_metadata['phone_number'] = phone_number
            if company:
                user_metadata['company'] = company
            if department:
                user_metadata['department'] = department

            response = self.client.auth.sign_up({
                "email": email,
                "password": password,
                "options": {
                    "data": user_metadata,
                    "email_redirect_to": None  # Use default redirect from Supabase settings
                }
            })

            if response.user:
                # Supabase 反邮箱枚举：邮箱已存在时不会抛错，而是返回 user 对象，
                # 但 identities 数组为空（新用户至少会有一个 identity 条目）。
                # 见：https://supabase.com/docs/reference/python/auth-signup
                identities = getattr(response.user, 'identities', None) or []
                if len(identities) == 0:
                    return {
                        "success": False,
                        "error": "此邮箱已经注册，请直接登录"
                    }

                # If email confirmation is required, session will be None
                # User needs to verify email before they can sign in
                needs_verification = response.session is None

                return {
                    "success": True,
                    "needs_verification": needs_verification,
                    "message": "Please check your email to verify your account" if needs_verification else "Registration successful",
                    "user": {
                        "id": response.user.id,
                        "email": response.user.email,
                        "display_name": display_name or email.split('@')[0],
                        "email_confirmed": response.user.email_confirmed_at is not None
                    },
                    "session": {
                        "access_token": response.session.access_token if response.session else None,
                        "refresh_token": response.session.refresh_token if response.session else None
                    } if response.session else None
                }
            else:
                return {
                    "success": False,
                    "error": "Registration failed"
                }

        except Exception as e:
            error_msg = str(e)
            print(f"[DEBUG] Registration error: {error_msg}")  # Debug log

            # Handle common Supabase errors
            if "already registered" in error_msg.lower() or "already exists" in error_msg.lower() or "duplicate" in error_msg.lower() or "user_already_exists" in error_msg.lower():
                print("[DEBUG] Detected duplicate email error")  # Debug log
                return {
                    "success": False,
                    "error": "此邮箱已经注册，请直接登录"
                }

            print(f"[DEBUG] Returning generic error: {error_msg}")  # Debug log
            return {
                "success": False,
                "error": error_msg
            }

    def resend_verification_email(self, email: str) -> Dict[str, Any]:
        """
        Resend verification email

        Args:
            email: User email

        Returns:
            dict with success status
        """
        try:
            self.client.auth.resend({
                "type": "signup",
                "email": email
            })

            return {
                "success": True,
                "message": "Verification email sent"
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def sign_in(self, email: str, password: str) -> Dict[str, Any]:
        """
        Sign in an existing user

        Args:
            email: User email
            password: User password

        Returns:
            dict with user info and session
        """
        try:
            response = self.client.auth.sign_in_with_password({
                "email": email,
                "password": password
            })

            if response.user:
                display_name = response.user.email
                try:
                    profiles = (self.client.table("user_profiles").select("display_name")
                                .eq("id", response.user.id).limit(1).execute().data)
                    if profiles:
                        display_name = profiles[0].get("display_name") or display_name
                except Exception as error:
                    if not _upstream_unavailable(error):
                        raise
                    print('[auth] 登录已验证，显示名暂不可用', flush=True)

                # 签发时也报一次形状。出问题时能一眼对比「刚发出去的」和「后来送回来的」
                # 是不是同一种东西 —— 没有这一步,"发来的不是刷新令牌"就无从证实。
                ses = getattr(response, 'session', None)
                print(f'[auth] 签发会话 refresh_token_shape='
                      f'{refresh_token_shape(getattr(ses, "refresh_token", None))}', flush=True)

                return {
                    "success": True,
                    "user": {
                        "id": response.user.id,
                        "email": response.user.email,
                        "display_name": display_name
                    },
                    "session": {
                        "access_token": response.session.access_token,
                        "refresh_token": response.session.refresh_token
                    }
                }
            else:
                return {
                    "success": False,
                    "error": "Invalid credentials"
                }

        except Exception as e:
            if _upstream_unavailable(e):
                print(f'[auth] 登录上游不可用 ({type(e).__name__})', flush=True)
                return {'success': False, 'retryable': True, 'error': '登录服务暂时不可用，请稍后重试。'}
            return {"success": False, "error": str(e)}

    def sign_out(self, access_token: str) -> Dict[str, Any]:
        """
        Sign out a user

        Args:
            access_token: User's access token

        Returns:
            dict with success status
        """
        try:
            # Set the session for this request
            self.client.auth.set_session(access_token, None)
            self.client.auth.sign_out()

            return {
                "success": True,
                "message": "Signed out successfully"
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

    def get_user_from_token(self, access_token: str) -> Optional[Dict[str, Any]]:
        """
        Get user info from access token

        Args:
            access_token: JWT access token

        Returns:
            User info dict or None
        """
        from erp_write_context import delegated_actor
        delegated = delegated_actor()
        if delegated:
            if not delegated.get('id'):
                return None
            return {'id': delegated['id'], 'email': delegated['email'], 'display_name': delegated['name']}
        try:
            # Get user from token
            response = self.client.auth.get_user(access_token)

            if response.user:
                # Get user profile
                profile = self.client.table("user_profiles")\
                    .select("display_name, company, department, phone_number")\
                    .eq("id", response.user.id)\
                    .single()\
                    .execute()

                return {
                    "id": response.user.id,
                    "email": response.user.email,
                    "display_name": profile.data.get("display_name") if profile.data else response.user.email,
                    "company": profile.data.get("company") if profile.data else None,
                    "department": profile.data.get("department") if profile.data else None,
                    "phone_number": profile.data.get("phone_number") if profile.data else None
                }
            return None

        except Exception as e:
            print(f"Error getting user from token: {e}")
            return None

    def refresh_token(self, refresh_token_str: str) -> Dict[str, Any]:
        """
        Refresh access token

        Args:
            refresh_token_str: Refresh token string

        Returns:
            dict with new tokens
        """
        try:
            # Supabase Python SDK: set_session(access_token, refresh_token)
            # automatically refreshes the token internally when access_token is None
            # So we ONLY call set_session, NOT refresh_session again
            response = self.client.auth.set_session(None, refresh_token_str)

            if response and response.session:
                return {
                    "success": True,
                    "session": {
                        "access_token": response.session.access_token,
                        "refresh_token": response.session.refresh_token
                    }
                }
            else:
                return {
                    "success": False,
                    "error": "Failed to refresh token - no session in response"
                }

        except Exception as e:
            # 不要只把 str(e) 往前一丢 —— 上层要据此把结果变成 503(重试)
            # 还是 401(重新登录),前端**必须**分得清这两件事。
            return _refresh_failure(e)

    def update_profile(self, user_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update user profile

        Args:
            user_id: User UUID
            data: Profile data to update

        Returns:
            dict with success status
        """
        try:
            # Update user profile
            response = self.client.table("user_profiles")\
                .update(data)\
                .eq("id", user_id)\
                .execute()

            return {
                "success": True,
                "profile": response.data[0] if response.data else None
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }
