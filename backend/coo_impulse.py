# -*- coding: utf-8 -*-
"""Fire-and-forget write-time event impulse from ERP ingestion endpoints to AI COO."""
from __future__ import annotations
import os
import threading
import time
import requests

_LAST_POKE = {}
_LOCK = threading.Lock()


def emit_ops_event(table: str, event: str = 'write', meta: dict | None = None, min_interval_sec: float = 2.0) -> None:
    """Push a real-time wake impulse to soai-coo without blocking shop-floor ingestion."""
    key = (os.getenv('COO_KEY') or '').strip()
    base = (os.getenv('COO_BASE') or os.getenv('COO_URL') or '').rstrip('/')
    if not key or not base:
        return
    now = time.monotonic()
    force = bool((meta or {}).get('urgent'))
    with _LOCK:
        last = _LAST_POKE.get(table, 0.0)
        if not force and (now - last) < min_interval_sec:
            return
        _LAST_POKE[table] = now

    payload = {'table': table, 'event': event, 'meta': meta or {}}

    def _send():
        try:
            requests.post(
                f'{base}/events/ops',
                headers={'X-COO-Key': key, 'Content-Type': 'application/json'},
                json=payload,
                timeout=3.5,
            )
        except Exception:
            pass

    threading.Thread(target=_send, daemon=True).start()
