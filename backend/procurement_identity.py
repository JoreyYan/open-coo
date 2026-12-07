"""Authenticate procurement edits from ERP sessions or the existing SOAI service."""
import hmac
import os

from flask import request


def procurement_actor():
    """Return an authenticated audit identity without accepting client display names."""
    from erp_write_context import delegated_actor
    delegated = delegated_actor()
    if delegated:
        return delegated['email']
    expected = os.getenv('AI_ACCESS_TOKEN', '')
    supplied = request.headers.get('X-SOAI-Token', '')
    if expected and supplied and hmac.compare_digest(expected, supplied):
        return 'soai-service'
    from ww_kitting_api import actor
    return actor()
