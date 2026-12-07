"""API Endpoints Extension - Usage Limits and Favorites

Add these endpoints to api.py
"""

# Add imports at the top of api.py:
# from services.usage_limits import UsageLimitsService
# from services.favorites import FavoritesService


# ==================== Usage Limits Endpoints ====================

@app.route('/api/usage/check', methods=['POST'])
@optional_auth
def check_usage():
    """Check usage limits for user or session

    Headers (optional):
        Authorization: Bearer <access_token>

    Request Body:
        {
            "session_id": "browser_session_xxx"  // Required if not authenticated
        }

    Response:
        {
            "success": true,
            "chat": {
                "current": 5,
                "max": 10,  // null for registered users
                "allowed": true
            },
            "design": {
                "current": 0,
                "max": 1,  // null for registered users
                "allowed": true
            },
            "is_registered": false
        }
    """
    try:
        data = request.get_json() or {}
        user_id = getattr(request, 'user_id', None)
        session_id = data.get('session_id')

        if not user_id and not session_id:
            return jsonify({
                'success': False,
                'error': 'Either user authentication or session_id is required'
            }), 400

        limits_service = UsageLimitsService()
        stats = limits_service.get_usage_stats(user_id=user_id, session_id=session_id)
        chat_limit = limits_service.check_chat_limit(user_id=user_id, session_id=session_id)
        design_limit = limits_service.check_design_limit(user_id=user_id, session_id=session_id)

        return jsonify({
            'success': True,
            'chat': {
                'current': stats['chat_count'],
                'max': stats['chat_max'],
                'allowed': chat_limit['allowed']
            },
            'design': {
                'current': stats['design_count'],
                'max': stats['design_max'],
                'allowed': design_limit['allowed']
            },
            'is_registered': stats['is_registered']
        }), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== Favorites Endpoints ====================

@app.route('/api/favorites', methods=['POST'])
@require_auth
def add_favorite():
    """Add a design to favorites (requires authentication)

    Headers:
        Authorization: Bearer <access_token>

    Request Body:
        {
            "design_data": {...},  // Complete design object
            "result_id": "uuid",   // Optional
            "notes": "My note"     // Optional
        }

    Response:
        {
            "success": true,
            "data": {
                "id": "uuid",
                "user_id": "uuid",
                "design_data": {...},
                "created_at": "..."
            }
        }
    """
    try:
        data = request.get_json()
        user_id = request.user_id

        design_data = data.get('design_data')
        result_id = data.get('result_id')
        notes = data.get('notes')

        if not design_data:
            return jsonify({
                'success': False,
                'error': 'design_data is required'
            }), 400

        favorites_service = FavoritesService()
        result = favorites_service.add_favorite(
            user_id=user_id,
            design_data=design_data,
            result_id=result_id,
            notes=notes
        )

        if result['success']:
            return jsonify(result), 201
        else:
            return jsonify(result), 400

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/favorites', methods=['GET'])
@require_auth
def get_favorites():
    """Get user's favorite designs

    Headers:
        Authorization: Bearer <access_token>

    Query Params:
        limit: int (default 50)
        offset: int (default 0)

    Response:
        {
            "success": true,
            "data": [{...}, {...}],
            "count": 10
        }
    """
    try:
        user_id = request.user_id
        limit = request.args.get('limit', 50, type=int)
        offset = request.args.get('offset', 0, type=int)

        favorites_service = FavoritesService()
        result = favorites_service.get_favorites(
            user_id=user_id,
            limit=limit,
            offset=offset
        )

        return jsonify(result), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/favorites/<favorite_id>', methods=['DELETE'])
@require_auth
def remove_favorite(favorite_id: str):
    """Remove a design from favorites

    Headers:
        Authorization: Bearer <access_token>

    Response:
        {
            "success": true,
            "deleted_count": 1
        }
    """
    try:
        user_id = request.user_id

        favorites_service = FavoritesService()
        result = favorites_service.remove_favorite(user_id=user_id, favorite_id=favorite_id)

        return jsonify(result), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/favorites/<favorite_id>/notes', methods=['PUT'])
@require_auth
def update_favorite_notes(favorite_id: str):
    """Update notes for a favorite

    Headers:
        Authorization: Bearer <access_token>

    Request Body:
        {
            "notes": "Updated notes"
        }

    Response:
        {
            "success": true,
            "data": {...}
        }
    """
    try:
        data = request.get_json()
        user_id = request.user_id
        notes = data.get('notes', '')

        favorites_service = FavoritesService()
        result = favorites_service.update_notes(
            user_id=user_id,
            favorite_id=favorite_id,
            notes=notes
        )

        return jsonify(result), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== Update existing endpoints ====================

# Modify the /api/chat endpoint to check and increment usage:
# Add this at the beginning of the chat() function after getting session_id:

        # Check usage limits
        user_id = getattr(request, 'user_id', None)
        limits_service = UsageLimitsService()
        chat_limit = limits_service.check_chat_limit(user_id=user_id, session_id=session_id)

        if not chat_limit['allowed']:
            return jsonify({
                'success': False,
                'error': f'您已达到聊天次数限制({chat_limit["max_count"]}次)。请注册以解锁无限使用。',
                'limit_reached': True,
                'current_count': chat_limit['current_count'],
                'max_count': chat_limit['max_count']
            }), 429

        # Increment usage (after successful response)
        # Add this before returning the response in chat():
        limits_service.increment_chat_count(user_id=user_id, session_id=session_id)


# Modify the /api/optimize endpoint to check and increment usage:
# Add this after getting the request data:

        # Check usage limits
        user_id = getattr(request, 'user_id', None)
        session_id = data.get('session_id')  # Frontend should provide session_id

        limits_service = UsageLimitsService()
        design_limit = limits_service.check_design_limit(user_id=user_id, session_id=session_id)

        if not design_limit['allowed']:
            return jsonify({
                'success': False,
                'error': f'您已达到设计次数限制({design_limit["max_count"]}次)。请注册以解锁无限使用。',
                'limit_reached': True,
                'current_count': design_limit['current_count'],
                'max_count': design_limit['max_count']
            }), 429

        # Increment usage (before starting optimization)
        # Add this before starting the background thread:
        limits_service.increment_design_count(user_id=user_id, session_id=session_id)
