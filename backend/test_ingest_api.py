# -*- coding: utf-8 -*-
"""工位测试记录直推接收端(autotest 1.7.5 起,新成品码记录不再经飞书)。

产线软件 → https://www.erp.example.com/api/erp/production/ingest  (Vercel 域名,产线无VPN可达)
          → Vercel rewrite → 本服务(Railway) → Supabase test_records

业主决定(2026-09-17):新码直接推,旧码仍推飞书;一条记录只走一条路,不双写。
规格见 autotest 仓库 doc/v1.7.5-direct-push.md §3。

设计要点
  · 不鉴权(与 loadtest 一致,先跑通)
  · 幂等:feishu_record_id = 'up_' + upload_id(工位入队时生成一次,重试不变),
    upsert on_conflict='feishu_record_id';飞书同步产生的 id 都以 rec 开头,不会撞
  · feishu_table_id 写 '':补序号(backfill-numbers)的 `if ftid and frid` 为假,不会去回写飞书
  · 逐条校验:不合格的放 rejected(工位不再重试),合格的一次 upsert;
    写库异常整批 500,工位整批保留重试
  · 不写生成列 identifier / is_valid / is_core_inspection,也不写 id / inserted_at;
    calibration_id、app_version 表里没有列,暂不入库
"""
from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timezone

from station_auth import station_guard
from flask import Blueprint, jsonify, request

test_ingest_bp = Blueprint('test_ingest', __name__)

MAX_RECORDS = 200                  # 单次请求最多条数
MAX_ITEMS = 300                    # 单条记录最多测试项
MAX_TEXT = 200                     # 文本字段上限(字符)
MAX_ITEM_KEY = 100                 # 测试项名上限(字符)
MIN_TEST_TIME_MS = 1577836800000   # 2020-01-01T00:00:00Z
FUTURE_SLACK_MS = 86400 * 1000     # 测试时间最多比服务器快 1 天(工位时钟偏差)
MAX_BODY_BYTES = 16 * 1024 * 1024  # 请求体上限:正常最大约 200 条×300 项≈7 MB,工位每批 50 条

_UPLOAD_ID_RE = re.compile(r'[0-9a-f]{32}')          # 用 fullmatch,防 `$` 放过结尾换行
# 过得了类型/长度校验却进不了库的字符:NUL(Postgres text/jsonb 存不了,22P05)、
# 孤立 UTF-16 代理项(编码不成 UTF-8)。不挡的话整批 upsert 500,工位整批重发,队列卡死
_UNSTORABLE_RE = re.compile(r'[\x00\ud800-\udfff]')
_UNSTORABLE_MSG = '含有无法入库的字符(NUL 或孤立代理项)'
_ID_FIELDS = ('serial_code', 'record_number', 'core_number')
_STATION_FIELDS = ('company', 'line', 'station', 'deployment_id')
# test_records 里未经核实的列:PostgREST 报「列不存在」(PGRST204)时去掉该列重写一次,
# 不因为缺一列把整批测试数据挡在门外(同 po_draft_api._write_drop_missing 的做法)
_OPTIONAL_COLS = ('deployment_id',)


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _now_ms() -> int:
    return int(time.time() * 1000)


def _bad(msg, status=400):
    return jsonify({'ok': False, 'error': msg}), status


def _read_json_body():
    """读请求体并解析 JSON → (body, 过大时的错误响应)。
    先看长度,超限不读进内存;没有 Content-Length(分块传输)时最多读 上限+1 字节。
    不是 JSON / 不是 UTF-8 / 嵌套过深(RecursionError,get_json 的 silent 兜不住)一律 body=None。"""
    cl = request.content_length
    if cl is None:
        raw = request.stream.read(MAX_BODY_BYTES + 1)
    elif cl <= MAX_BODY_BYTES:
        raw = request.get_data()
    else:
        raw = None
    if raw is None or len(raw) > MAX_BODY_BYTES:
        return None, _bad(f'请求体超过 {MAX_BODY_BYTES // (1024 * 1024)} MB,请分批上传', 413)
    try:
        return json.loads(raw), None
    except (ValueError, RecursionError):
        return None, None


def _is_number(v) -> bool:
    """int/float(不是 bool)且有限"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:          # 超出 float 范围的大整数
        return False


def _opt_text_error(rec: dict, key: str):
    """字段须为 null 或 ≤200 字符的字符串;不合格返回原因"""
    v = rec.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        return f'{key} 必须是字符串或 null'
    if len(v) > MAX_TEXT:
        return f'{key} 超过 {MAX_TEXT} 字符'
    if _UNSTORABLE_RE.search(v):
        return f'{key} {_UNSTORABLE_MSG}'
    return None


def _validate(rec: dict, now_ms: int):
    """校验单条记录(upload_id 已由调用方校验)。合格返回 None,否则返回中文原因。"""
    pc = rec.get('product_code')
    if not isinstance(pc, str) or not pc.strip():
        return 'product_code 必须是非空字符串'
    if len(pc) > MAX_TEXT:
        return f'product_code 超过 {MAX_TEXT} 字符'
    if _UNSTORABLE_RE.search(pc):
        return f'product_code {_UNSTORABLE_MSG}'

    t = rec.get('test_time_ms')
    if isinstance(t, bool) or not isinstance(t, int):
        return 'test_time_ms 必须是整数毫秒时间戳'
    if t < MIN_TEST_TIME_MS or t > now_ms + FUTURE_SLACK_MS:
        return 'test_time_ms 超出范围(2020-01-01 至 当前时间+1天)'

    if rec.get('overall') not in ('PASS', 'FAIL'):
        return 'overall 必须是 PASS 或 FAIL'

    items = rec.get('items')
    if not isinstance(items, dict):
        return 'items 必须是对象'
    if len(items) > MAX_ITEMS:
        return f'items 超过 {MAX_ITEMS} 项'
    for k, v in items.items():
        if not isinstance(k, str) or not k.strip():
            return 'items 的键必须是非空字符串'
        if len(k) > MAX_ITEM_KEY:
            return f'items 的键超过 {MAX_ITEM_KEY} 字符'
        if _UNSTORABLE_RE.search(k):
            return f'items 的键{_UNSTORABLE_MSG}'
        if not _is_number(v):
            return f'items[{k}] 必须是有限数值'

    for key in _ID_FIELDS + _STATION_FIELDS + ('calibration_id',):
        err = _opt_text_error(rec, key)
        if err:
            return err
    if not any(isinstance(rec.get(k), str) and rec.get(k).strip() for k in _ID_FIELDS):
        return 'serial_code / record_number / core_number 至少要有一个非空'
    return None


def _row(rec: dict) -> dict:
    """合格记录 → test_records 行"""
    row = {
        'feishu_record_id': 'up_' + rec['upload_id'],
        'feishu_table_id': '',
        # 精确到秒的 UTC ISO 8601
        'timestamp': datetime.fromtimestamp(rec['test_time_ms'] // 1000, tz=timezone.utc).isoformat(),
        'product_code': rec['product_code'],
        'overall': rec['overall'],
        'items': rec['items'],
    }
    for k in _ID_FIELDS:            # 空串/全空格/纯0占位(如"00")转 null,其余原样
        v = rec.get(k)
        s = v.strip() if isinstance(v, str) else ''
        row[k] = v if s and not re.fullmatch(r'0+', s) else None
    for k in _STATION_FIELDS:       # 去首尾空格,空串转 null
        row[k] = (rec.get(k) or '').strip() or None
    return row


def _upsert(sb, rows: list):
    """合格记录一次 upsert;仅当 _OPTIONAL_COLS 里的列还没建时去掉该列再写"""
    rows = [dict(r) for r in rows]
    dropped = set()
    while True:
        try:
            return sb.table('test_records').upsert(rows, on_conflict='feishu_record_id').execute()
        except Exception as e:
            m = re.search(r"Could not find the '(\w+)' column", str(e))
            col = m.group(1) if m else None
            if col in _OPTIONAL_COLS and col not in dropped:
                dropped.add(col)
                print(f'[test-ingest] test_records 没有 {col} 列,本批去掉该列重写', flush=True)
                for r in rows:
                    r.pop(col, None)
                continue
            raise


@test_ingest_bp.route('/api/erp/production/ingest/ping', methods=['GET'])
def ingest_ping():
    """工位开机自检:确认直推链路通"""
    return jsonify({'ok': True, 'service': 'test-ingest', 'auth_required': False})


@test_ingest_bp.route('/api/erp/production/ingest', methods=['POST'])
def ingest_records():
    """Body: {"source":"autotest","app_version":"1.7.5","records":[R, ...]}
    → 200 {"ok":true,"accepted":[upload_id...],"rejected":[{"upload_id","error"}]}
    信封错误 400;请求体超过 16 MB 413;写库异常 500(工位整批保留重试)。"""
    denied = station_guard('PRODUCTION_INGEST_TOKEN')
    if denied:
        return denied
    body, too_large = _read_json_body()
    if too_large:
        return too_large
    if not isinstance(body, dict):
        return _bad('请求体必须是 JSON 对象')
    records = body.get('records')
    if not isinstance(records, list):
        return _bad('records 必须是列表')
    if not records:
        return _bad('records 为空')
    if len(records) > MAX_RECORDS:
        return _bad(f'records 超过 {MAX_RECORDS} 条,请分批上传')

    now_ms = _now_ms()
    accepted, rejected, rows, seen = [], [], [], set()
    for rec in records:
        if not isinstance(rec, dict):
            rejected.append({'upload_id': None, 'error': '记录必须是 JSON 对象'})
            continue
        uid = rec.get('upload_id')
        if not isinstance(uid, str) or not _UPLOAD_ID_RE.fullmatch(uid):
            rejected.append({'upload_id': uid[:MAX_TEXT] if isinstance(uid, str) else None,
                             'error': 'upload_id 必须是 32 位小写十六进制'})
            continue
        if uid in seen:             # 同一请求里重复:先到的算数,后面的退回
            rejected.append({'upload_id': uid, 'error': 'upload_id 在本次请求中重复'})
            continue
        seen.add(uid)
        err = _validate(rec, now_ms)
        if err:
            rejected.append({'upload_id': uid, 'error': err})
            continue
        accepted.append(uid)
        rows.append(_row(rec))

    tag = f"source={str(body.get('source'))[:40]!r} v={str(body.get('app_version'))[:20]!r}"
    if rows:
        try:
            _upsert(_sb(), rows)
        except Exception as e:
            print(f'[test-ingest] {tag} 写库失败 {len(rows)} 条: {e}', flush=True)
            return jsonify({'ok': False, 'error': f'写库失败: {e}'}), 500
    print(f'[test-ingest] {tag} 收到 {len(records)} 条,写入 {len(accepted)},退回 {len(rejected)}', flush=True)
    return jsonify({'ok': True, 'accepted': accepted, 'rejected': rejected})
