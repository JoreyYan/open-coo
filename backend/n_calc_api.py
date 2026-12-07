"""等效 n 计算记录 API

接收前端发送的通过记录，异步写入 Supabase 的 n_calc_records 表。
"""
import os
import threading
from flask import Blueprint, request, jsonify
from infrastructure.supabase_client import SupabaseManager

n_calc_bp = Blueprint('n_calc', __name__)

# 尝试初始化 Supabase（如果失败不影响其它功能）
try:
    _supabase = SupabaseManager()
    print("[OK] n_calc_api: Supabase connected")
except Exception as e:
    _supabase = None
    print(f"[WARNING] n_calc_api: Supabase init failed: {e}")


def _insert_record_async(payload: dict):
    """后台线程插入 Supabase，避免阻塞请求"""
    try:
        if _supabase is None:
            print("[n_calc_api] Supabase unavailable, skip insert")
            return
        _supabase.client.table('n_calc_records').insert(payload).execute()
        print(f"[n_calc_api] inserted: {payload.get('serial_no')} / {payload.get('stage')}")
    except Exception as e:
        print(f"[n_calc_api] insert failed: {e}")


@n_calc_bp.route('/api/n-calc/record', methods=['POST'])
def record_n_calc():
    """POST /api/n-calc/record

    body:
      serial_no: str
      stage: str (assemble | combine | glue | bake)
      stage_label: str
      lp: float
      ls: float
      lk: float
      n: float
    """
    data = request.get_json() or {}

    required = ['serial_no', 'stage', 'stage_label', 'lp', 'ls', 'lk', 'n']
    for field in required:
        if field not in data:
            return jsonify({'success': False, 'error': f'缺少字段: {field}'}), 400

    payload = {
        'serial_no': str(data['serial_no']).strip(),
        'stage': str(data['stage']),
        'stage_label': str(data['stage_label']),
        'lp': float(data['lp']),
        'ls': float(data['ls']),
        'lk': float(data['lk']),
        'n': float(data['n']),
    }

    # 异步写入，立即返回
    threading.Thread(target=_insert_record_async, args=(payload,), daemon=True).start()

    return jsonify({'success': True, 'message': '已接收，后台写入中'}), 202
