"""Favorites Service

Manages user's favorited designs.
"""

from typing import List, Dict, Optional
from infrastructure.supabase_client import SupabaseManager


class FavoritesService:
    """Service for managing design favorites"""

    def __init__(self, access_token: Optional[str] = None):
        self.manager = SupabaseManager()
        self.client = self.manager.client
        self.access_token = access_token

    def _get_client(self):
        """Get client with auth header if token is available"""
        if self.access_token:
            # Set the JWT token for RLS by creating a new client with auth token
            import os
            from supabase import create_client
            url = os.getenv('SUPABASE_URL')
            key = os.getenv('SUPABASE_ANON_KEY')

            # Create client and set auth token for RLS
            client = create_client(url, key)
            # Use the auth method to set the JWT token for postgrest requests
            client.postgrest.auth(self.access_token)

            return client
        return self.client

    def add_favorite(self, user_id: str, design_data: Dict, result_id: Optional[str] = None, notes: Optional[str] = None) -> Dict:
        """Add a design to favorites

        Args:
            user_id: User ID
            design_data: Complete design object
            result_id: Optional link to optimization_results
            notes: Optional user notes

        Returns:
            Dict: The created favorite record
        """
        favorite = {
            'user_id': user_id,
            'design_data': design_data,
            'result_id': result_id,
            'notes': notes
        }

        try:
            client = self._get_client()
            print(f"[Favorites] Attempting to add favorite for user {user_id}")
            print(f"[Favorites] design_data.id = {design_data.get('id')}")
            print(f"[Favorites] result_id = {result_id}")
            result = client.table('design_favorites').insert(favorite).execute()
            print(f"[Favorites] Insert successful")
            return {
                'success': True,
                'data': result.data[0] if result.data else None
            }
        except Exception as e:
            print(f"[Favorites] Insert failed with exception: {type(e).__name__}")
            print(f"[Favorites] Exception message: {str(e)}")
            import traceback
            traceback.print_exc()
            # Handle duplicate favorites
            if 'duplicate' in str(e).lower() or 'unique' in str(e).lower():
                return {
                    'success': False,
                    'error': 'This design is already in your favorites'
                }
            return {
                'success': False,
                'error': str(e)
            }

    def remove_favorite(self, user_id: str, favorite_id: str) -> Dict:
        """Remove a design from favorites

        Args:
            user_id: User ID
            favorite_id: Favorite record ID

        Returns:
            Dict: Success status
        """
        try:
            client = self._get_client()
            result = client.table('design_favorites')\
                .delete()\
                .eq('id', favorite_id)\
                .eq('user_id', user_id)\
                .execute()

            return {
                'success': True,
                'deleted_count': len(result.data) if result.data else 0
            }
        except Exception as e:
            return {
                'success': False,
                'error': str(e)
            }

    def get_favorites(self, user_id: str, limit: int = 50, offset: int = 0) -> Dict:
        """Get user's favorite designs

        Args:
            user_id: User ID
            limit: Maximum number of favorites to return
            offset: Offset for pagination

        Returns:
            Dict: List of favorites
        """
        try:
            client = self._get_client()
            result = client.table('design_favorites')\
                .select('*')\
                .eq('user_id', user_id)\
                .order('created_at', desc=True)\
                .limit(limit)\
                .offset(offset)\
                .execute()

            return {
                'success': True,
                'data': result.data,
                'count': len(result.data) if result.data else 0
            }
        except Exception as e:
            return {
                'success': False,
                'error': str(e),
                'data': []
            }

    def update_notes(self, user_id: str, favorite_id: str, notes: str) -> Dict:
        """Update notes for a favorite

        Args:
            user_id: User ID
            favorite_id: Favorite record ID
            notes: New notes text

        Returns:
            Dict: Updated favorite
        """
        try:
            client = self._get_client()
            result = client.table('design_favorites')\
                .update({'notes': notes})\
                .eq('id', favorite_id)\
                .eq('user_id', user_id)\
                .execute()

            return {
                'success': True,
                'data': result.data[0] if result.data else None
            }
        except Exception as e:
            return {
                'success': False,
                'error': str(e)
            }

    def is_favorited(self, user_id: str, result_id: str) -> bool:
        """Check if a design is already favorited

        Args:
            user_id: User ID
            result_id: Result ID

        Returns:
            bool: True if already favorited
        """
        try:
            client = self._get_client()
            result = client.table('design_favorites')\
                .select('id')\
                .eq('user_id', user_id)\
                .eq('result_id', result_id)\
                .execute()

            return len(result.data) > 0 if result.data else False
        except Exception:
            return False
