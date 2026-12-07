"""Usage Limits Service

Manages usage limits for both registered and unregistered users.
Unregistered users: 10 chats + 1 design
Registered users: Unlimited
"""

from typing import Optional, Dict
from infrastructure.supabase_client import SupabaseManager


class UsageLimitsService:
    """Service for managing user usage limits"""

    # Limits for unregistered users
    MAX_CHAT_COUNT_UNREGISTERED = 10
    MAX_DESIGN_COUNT_UNREGISTERED = 0

    def __init__(self):
        self.manager = SupabaseManager()
        self.client = self.manager.client

    def get_or_create_usage(self, user_id: Optional[str] = None, session_id: Optional[str] = None) -> Dict:
        """Get or create usage record for user or session

        Args:
            user_id: User ID for registered users
            session_id: Session ID for unregistered users

        Returns:
            Dict with usage information
        """
        if not user_id and not session_id:
            raise ValueError("Either user_id or session_id must be provided")

        # Try to fetch existing record
        query = self.client.table('user_usage_limits').select('*')

        if user_id:
            query = query.eq('user_id', user_id)
        else:
            query = query.eq('session_id', session_id)

        result = query.execute()

        if result.data:
            return result.data[0]

        # Create new record
        # Database constraint: only user_id OR session_id should be set, not both
        new_record = {
            'chat_count': 0,
            'design_count': 0
        }

        if user_id:
            new_record['user_id'] = user_id
        else:
            new_record['session_id'] = session_id

        result = self.client.table('user_usage_limits').insert(new_record).execute()
        return result.data[0] if result.data else new_record

    def check_chat_limit(self, user_id: Optional[str] = None, session_id: Optional[str] = None) -> Dict:
        """Check if user can send chat message

        Returns:
            Dict: {
                'allowed': bool,
                'current_count': int,
                'max_count': int or None,
                'is_registered': bool
            }
        """
        if user_id:
            # Registered users have unlimited access
            usage = self.get_or_create_usage(user_id=user_id)
            return {
                'allowed': True,
                'current_count': usage['chat_count'],
                'max_count': None,
                'is_registered': True
            }

        # Unregistered users have limits
        usage = self.get_or_create_usage(session_id=session_id)
        current_count = usage['chat_count']

        return {
            'allowed': current_count < self.MAX_CHAT_COUNT_UNREGISTERED,
            'current_count': current_count,
            'max_count': self.MAX_CHAT_COUNT_UNREGISTERED,
            'is_registered': False
        }

    def check_design_limit(self, user_id: Optional[str] = None, session_id: Optional[str] = None) -> Dict:
        """Check if user can start design optimization

        Returns:
            Dict: {
                'allowed': bool,
                'current_count': int,
                'max_count': int or None,
                'is_registered': bool
            }
        """
        if user_id:
            # Registered users have unlimited access
            usage = self.get_or_create_usage(user_id=user_id)
            return {
                'allowed': True,
                'current_count': usage['design_count'],
                'max_count': None,
                'is_registered': True
            }

        # Unregistered users have limits
        usage = self.get_or_create_usage(session_id=session_id)
        current_count = usage['design_count']

        return {
            'allowed': current_count < self.MAX_DESIGN_COUNT_UNREGISTERED,
            'current_count': current_count,
            'max_count': self.MAX_DESIGN_COUNT_UNREGISTERED,
            'is_registered': False
        }

    def increment_chat_count(self, user_id: Optional[str] = None, session_id: Optional[str] = None) -> Dict:
        """Increment chat count"""
        usage = self.get_or_create_usage(user_id=user_id, session_id=session_id)

        new_count = usage['chat_count'] + 1

        # Update the record
        query = self.client.table('user_usage_limits').update({
            'chat_count': new_count
        })

        if user_id:
            query = query.eq('user_id', user_id)
        else:
            query = query.eq('session_id', session_id)

        result = query.execute()
        return result.data[0] if result.data else usage

    def increment_design_count(self, user_id: Optional[str] = None, session_id: Optional[str] = None) -> Dict:
        """Increment design count"""
        usage = self.get_or_create_usage(user_id=user_id, session_id=session_id)

        new_count = usage['design_count'] + 1

        # Update the record
        query = self.client.table('user_usage_limits').update({
            'design_count': new_count
        })

        if user_id:
            query = query.eq('user_id', user_id)
        else:
            query = query.eq('session_id', session_id)

        result = query.execute()
        return result.data[0] if result.data else usage

    def get_usage_stats(self, user_id: Optional[str] = None, session_id: Optional[str] = None) -> Dict:
        """Get usage statistics for display"""
        usage = self.get_or_create_usage(user_id=user_id, session_id=session_id)
        is_registered = user_id is not None

        return {
            'chat_count': usage['chat_count'],
            'chat_max': None if is_registered else self.MAX_CHAT_COUNT_UNREGISTERED,
            'design_count': usage['design_count'],
            'design_max': None if is_registered else self.MAX_DESIGN_COUNT_UNREGISTERED,
            'is_registered': is_registered
        }
