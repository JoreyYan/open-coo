"""
Authentication Middleware for Flask
"""
from functools import wraps
from flask import request, jsonify
from services.auth_service import AuthService


def require_auth(f):
    """
    Decorator to require authentication for API endpoints

    Usage:
        @app.route('/api/protected')
        @require_auth
        def protected_endpoint():
            user = request.user  # Access user info
            return {"message": "Protected data"}
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # Get token from Authorization header
        auth_header = request.headers.get('Authorization')


        if not auth_header:
            return jsonify({
                "success": False,
                "error": "未登录，请先登录"
            }), 401

        # Extract token (format: "Bearer <token>")
        try:
            token_type, token = auth_header.split(' ')
            if token_type.lower() != 'bearer':
                return jsonify({
                    "success": False,
                    "error": "登录信息格式错误，请重新登录"
                }), 401
        except ValueError:
            return jsonify({
                "success": False,
                "error": "登录信息格式错误，请重新登录"
            }), 401


        # Verify token and get user
        auth_service = AuthService()
        user = auth_service.get_user_from_token(token)

        if not user:
            return jsonify({
                "success": False,
                "error": "登录已过期，请重新登录"
            }), 401


        # Attach user to request object
        request.user = user
        request.user_id = user['id']

        return f(*args, **kwargs)

    return decorated_function


def optional_auth(f):
    """
    Decorator for optional authentication
    If token is provided, validate it. Otherwise, continue without user.

    Supports token from:
    1. Authorization header (Bearer token)
    2. URL parameter (?access_token=...)
    3. Request body ({"access_token": "..."})

    Usage:
        @app.route('/api/optional')
        @optional_auth
        def optional_endpoint():
            user = getattr(request, 'user', None)
            user_id = getattr(request, 'user_id', None)
            if user:
                return {"message": f"Hello {user['email']}"}
            else:
                return {"message": "Hello anonymous"}
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        token = None

        # Try to get token from Authorization header
        auth_header = request.headers.get('Authorization')
        if auth_header:
            try:
                token_type, token_value = auth_header.split(' ', 1)
                if token_type.lower() == 'bearer':
                    token = token_value
            except ValueError:
                pass

        # Try to get token from URL parameter
        if not token:
            token = request.args.get('access_token')

        # Try to get token from request body
        if not token and request.is_json:
            try:
                data = request.get_json()
                if data:
                    token = data.get('access_token')
            except Exception:
                pass

        # If token found, validate it
        if token:
            try:
                auth_service = AuthService()
                user = auth_service.get_user_from_token(token)

                if user:
                    request.user = user
                    request.user_id = user['id']
                    print(f"[optional_auth] Authenticated user: {user.get('email')} (ID: {user['id']})")
            except Exception as e:
                # If token is invalid, just continue without user
                print(f"[optional_auth] Token validation failed: {e}")
                pass

        return f(*args, **kwargs)

    return decorated_function
