"""Atomic PD instrument report ingestion and authenticated ERP inspection.

The document includes original method parameters, every sample, events and final
instrument fields. Identical retries return the same receipt; conflicting data
cannot silently replace a previous test. No PD rows enter loadtest or FQC tables.
"""
import csv
import hashlib
import hmac
import io
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from flask import Blueprint, Response, jsonify, request

pdtest_bp = Blueprint('pdtest', __name__)
MAX_BODY = 16 * 1024 * 1024
MAX_SAMPLES = 20000
TERMINAL = {'complete', 'stopped', 'error', 'stop_unknown', 'interrupted'}
SAMPLE_KEYS = ('elapsed_s', 'wall_elapsed_s', 'voltage_v', 'current_a', 'pd_max_pc', 'pd_average_pc')
META = ('run_id,digest,serial,product_code,company,line,station,deployment_id,started_at,'
        'ended_at,status,judgment,method,pd_max_pc,sample_count,demo,ingested_at')


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _ingest_auth():
    """局放工位令牌 PDTEST_INGEST_TOKEN、本工位同步码,或员工登录。口径见 station_auth。"""
    from station_auth import allowed
    return allowed('PDTEST_INGEST_TOKEN', pd_channel=True)


def _reader_auth():
    # Reuse existing ERP agent read-access token; it is never sent to browsers or the workstation.
    agent = os.getenv('AI_ACCESS_TOKEN', '')
    if agent and hmac.compare_digest(request.headers.get('X-SOAI-Token', ''), agent):
        return True
    auth = request.headers.get('Authorization', '')
    if not auth.lower().startswith('bearer '):
        return False
    try:
        from services.auth_service import AuthService
        return bool(AuthService().get_user_from_token(auth.split(' ', 1)[1]))
    except Exception:
        return False


def _bad(error, status=400):
    return jsonify(ok=False, error=str(error)), status


def _iso(value, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > 80:
        raise ValueError('测试时间必须为带时区的 ISO 时间。')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('测试时间缺少时区。')
    if not datetime(2020, 1, 1, tzinfo=timezone.utc) <= parsed <= datetime.now(timezone.utc) + timedelta(days=1):
        raise ValueError('测试时间超出有效范围。')
    return parsed.isoformat()


def _number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and abs(value) < 9e36)


def _text(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 200 or '\x00' in value:
        raise ValueError('归属字段必须为200字符以内的文本。')
    return value.strip() or None


def validate_new_serial(value):
    """Check new finished-code assignments using ERP's authoritative parser; retain engineering IDs."""
    if re.match(r'[0-9]{2}[A-Za-z]{2}', value):
        from ww_order_api import parse_finished_code
        code = parse_finished_code(value)
        if code is None:
            raise ValueError('成品码格式或校验位不对，请重新扫码核对。')
        return code
    return value


def validate(envelope):
    if not isinstance(envelope, dict):
        raise ValueError('请求体必须为 JSON 对象。')
    doc = envelope.get('document')
    if not isinstance(doc, dict) or doc.get('schema_version') != 1:
        raise ValueError('不支持的 PD 文档版本。')
    canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':')).encode('utf-8')
    digest = hashlib.sha256(canonical).hexdigest()
    if envelope.get('sha256') != digest:
        raise ValueError('数据校验值不一致。')
    record, samples = doc.get('record'), doc.get('samples')
    if not isinstance(record, dict) or not isinstance(samples, list) or len(samples) > MAX_SAMPLES:
        raise ValueError('测试记录或采样点格式无效。')
    run_id = record.get('id')
    if not isinstance(run_id, str) or not re.fullmatch('[a-f0-9]{32}', run_id):
        raise ValueError('无效任务 ID。')
    serial = record.get('serial')
    if not isinstance(serial, str) or not re.fullmatch('[A-Za-z0-9._-]{1,64}', serial):
        raise ValueError('无效产品序号。')
    if record.get('status') not in TERMINAL:
        raise ValueError('只能上传已结束或已标记中断的任务。')
    if not isinstance(record.get('demo'), bool):
        raise ValueError('必须明确标识是否为演示数据。')
    recipe = record.get('recipe')
    if not isinstance(recipe, dict) or type(recipe.get('method')) is not int or recipe['method'] not in range(1, 6):
        raise ValueError('缺少有效 Method 配方。')
    if not isinstance(recipe.get('stages'), list) or not 1 <= len(recipe['stages']) <= 3:
        raise ValueError('缺少各 Stage 参数。')
    for sample in samples:
        if not isinstance(sample, dict):
            raise ValueError('采样点必须为对象。')
        _iso(sample.get('time'), True)
        for key in SAMPLE_KEYS:
            if sample.get(key) is not None and not _number(sample[key]):
                raise ValueError('采样点 %s 不是有效数值。' % key)
    report = record.get('report') or {}
    if not isinstance(report, dict):
        raise ValueError('仪器报告必须为对象。')
    fields = report.get('fields', [])
    if not isinstance(fields, list) or len(fields) > 1000:
        raise ValueError('仪器报告字段格式无效。')
    if record['status'] == 'complete' and not fields:
        raise ValueError('完成任务缺少仪器最终报告。')
    judgment = 'UNKNOWN'
    peaks = []
    for field in fields:
        if not isinstance(field, dict) or not isinstance(field.get('name'), str) or not isinstance(field.get('value'), str) or not isinstance(field.get('valid'), bool):
            raise ValueError('仪器报告必须保留字段名称、原始文本和有效标记。')
        if not field['valid']:
            continue
        name = field['name'].strip().lower()
        if record['status'] == 'complete' and name in ('judgment', 'judgement'):
            judgment = verdict(field['value'])
        if name == 'pd maximum':
            try:
                v = float(field['value'])
                if _number(v) and v >= 0:
                    peaks.append(v * 1e12)
            except ValueError:
                pass
    if not peaks:
        peaks = [s['pd_max_pc'] for s in samples if _number(s.get('pd_max_pc')) and s['pd_max_pc'] >= 0]
    context = record.get('context') or {}
    if not isinstance(context, dict):
        raise ValueError('工位归属格式无效。')
    product_code = _text(context.get('product_code'))
    if not product_code:
        configuration = record.get('configuration')
        if isinstance(configuration, dict):
            cloud = configuration.get('cloud')
            if isinstance(cloud, dict):
                product_code = _text(cloud.get('product_code'))
    return {'run_id': run_id, 'digest': digest, 'serial': serial, 'document': doc,
            'started_at': _iso(record.get('started_at'), True), 'ended_at': _iso(record.get('ended_at')),
            'status': record['status'], 'judgment': judgment, 'method': recipe['method'],
            'pd_max_pc': max(peaks) if peaks else None, 'sample_count': len(samples),
            'demo': record['demo'], 'product_code': product_code,
            **{key: _text(context.get(key)) for key in ('company', 'line', 'station', 'deployment_id')}}


def verdict(value):
    """仪器总判定文本 → PASS / FAIL / UNKNOWN。
    客户的测试机报的不合格不是单写 "Fail",而是 "PD High Fail"、"Current High Fail" 这类;
    原来只认恰好等于 fail,局放超限被记成「未形成合格判定」(2026-10-25 查出 10 条)。"""
    v = (value or '').strip().lower()
    if v == 'pass':
        return 'PASS'
    if 'fail' in v:
        return 'FAIL'
    return 'UNKNOWN'


def judgment_of(document):
    """按已存的原始报告重算总判定(和入库时同一口径),给修正历史记录用。"""
    record = (document or {}).get('record') or {}
    if record.get('status') != 'complete':
        return 'UNKNOWN'
    for field in ((record.get('report') or {}).get('fields') or []):
        if (isinstance(field, dict) and field.get('valid') and isinstance(field.get('name'), str)
                and field['name'].strip().lower() in ('judgment', 'judgement')):
            return verdict(field.get('value'))
    return 'UNKNOWN'


def _receipt(row):
    return {'ok': True, 'run_id': row['run_id'], 'sha256': row['digest'],
            'sample_count': row['sample_count'], 'stored': True}


@pdtest_bp.route('/api/pdtest/ping')
def ping():
    return jsonify(ok=True, service='pdtest', schema_version=1, max_samples=MAX_SAMPLES,
                   auth_required=bool(os.getenv('PDTEST_INGEST_TOKEN')))


@pdtest_bp.route('/api/pdtest/ingest', methods=['POST'])
def ingest():
    if not _ingest_auth():
        return _bad('上传令牌不匹配。', 401)
    if request.content_length is not None and request.content_length > MAX_BODY:
        return _bad('PD 数据超过16MB。', 413)
    raw = request.stream.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        return _bad('PD 数据超过16MB。', 413)
    try:
        row = validate(json.loads(raw))
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        return _bad(exc)
    try:
        sb = _sb()
        existing = sb.table('pdtest_runs').select('run_id,digest,sample_count').eq('run_id', row['run_id']).limit(1).execute().data
        if existing:
            if existing[0]['digest'] != row['digest']:
                return _bad('该任务ID已保存不同内容，禁止覆盖。', 409)
            return jsonify(_receipt(existing[0]))
        # Identical historical receipts remain valid, including corrected serial metadata.
        # Only a new assignment is checked; the original document and digest stay immutable.
        try:
            row['serial'] = validate_new_serial(row['serial'])
        except ValueError as exc:
            return _bad(exc)
        try:
            sb.table('pdtest_runs').insert(row).execute()
        except Exception:
            # Two retrying clients can race on INSERT. Only acknowledge an exact stored match.
            check = sb.table('pdtest_runs').select('run_id,digest,sample_count').eq('run_id', row['run_id']).limit(1).execute().data
            if not check or check[0]['digest'] != row['digest']:
                raise
        if not row.get('demo'):
            try:
                from coo_impulse import emit_ops_event
                is_fail = str(row.get('judgment') or '').upper() != 'PASS'
                emit_ops_event('pdtest_runs', 'insert', {
                    'serial': row.get('serial'),
                    'judgment': row.get('judgment'),
                    'pd_max_pc': row.get('pd_max_pc'),
                    'urgent': is_fail,
                }, min_interval_sec=0.5 if is_fail else 3.0)
            except Exception:
                pass
        return jsonify(_receipt(row))
    except Exception:
        return _bad('PD 存储服务暂不可用，请保留本地数据后重试。', 503)


@pdtest_bp.route('/api/pdtest/receipt/<run_id>')
def receipt(run_id):
    if not re.fullmatch('[a-f0-9]{32}', run_id):
        return _bad('无效任务ID。')
    if not _ingest_auth():
        return _bad('工位凭据无效。', 401)
    try:
        rows = _sb().table('pdtest_runs').select('run_id,digest,sample_count').eq('run_id', run_id).limit(1).execute().data
        return jsonify(_receipt(rows[0])) if rows else _bad('尚未收到该任务。', 404)
    except Exception:
        return _bad('PD 回执服务暂不可用。', 503)


@pdtest_bp.route('/api/erp/pdtest/runs')
def runs():
    if not _reader_auth():
        return _bad('请登录 ERP。', 401)
    try:
        page = max(0, int(request.args.get('page', 0)))
        limit = min(200, max(1, int(request.args.get('limit', 100))))
        demo = request.args.get('demo') == '1'
        q = _sb().table('pdtest_runs').select(META, count='exact').eq('demo', demo)
        keyword = request.args.get('q', '').strip()[:64]
        if keyword:
            keyword = re.sub(r'[^A-Za-z0-9._-]', '', keyword)
            q = q.ilike('serial', '%' + keyword + '%')
        days = request.args.get('days', '30')
        if days != 'all':
            days = min(3650, max(1, int(days)))
            q = q.gte('started_at', (datetime.now(timezone.utc) - timedelta(days=days)).isoformat())
        result = q.order('started_at', desc=True).range(page * limit, (page + 1) * limit - 1).execute()
        return jsonify(ok=True, items=result.data or [], total=result.count or 0, page=page, limit=limit,
                       has_more=(page + 1) * limit < (result.count or 0), demo=demo)
    except (TypeError, ValueError):
        return _bad('查询参数无效。')
    except Exception:
        return _bad('PD 查询暂不可用。', 503)


MAX_UNIT_RUNS = 20000


def unit_summary(serial, runs):
    """一个产品序号的汇总。最终判定以最后一次测试为准,全部测试记录(新的在前)都保留。"""
    runs = sorted(runs, key=lambda r: (r.get('started_at') or '', r.get('run_id') or ''), reverse=True)
    latest = runs[0]
    final = latest.get('judgment') or 'UNKNOWN'
    earlier = [r.get('judgment') for r in runs[1:]]
    count = lambda j: sum(1 for r in runs if r.get('judgment') == j)
    product = next((r.get('product_code') for r in runs if r.get('product_code')), None)
    return {'serial': serial, 'product_code': product, 'final_judgment': final,
            'last_tested_at': latest.get('started_at'), 'first_tested_at': runs[-1].get('started_at'),
            'latest': latest, 'tests': len(runs), 'pass_count': count('PASS'), 'fail_count': count('FAIL'),
            'unknown_count': count('UNKNOWN'),
            # 曾经合格、最后一次不合格:要重点看(比如烘烤后局放变大)
            'passed_then_failed': final == 'FAIL' and 'PASS' in earlier,
            # 不合格后复测合格:结论以最后一次为准,但前面的不合格要能看见
            'failed_then_passed': final == 'PASS' and 'FAIL' in earlier,
            'runs': runs}


@pdtest_bp.route('/api/erp/pdtest/units')
def units():
    """按产品序号汇总 PD 测试:每个序号一行,最终判定以最后一次测试为准,附全部测试记录(新的在前)。
    query: ?q=序号片段&days=1|7|30|all&demo=0|1&page=0&limit=50"""
    if not _reader_auth():
        return _bad('请登录 ERP。', 401)
    try:
        page = max(0, int(request.args.get('page', 0)))
        limit = min(200, max(1, int(request.args.get('limit', 50))))
        demo = request.args.get('demo') == '1'
        keyword = re.sub(r'[^A-Za-z0-9._-]', '', request.args.get('q', '').strip()[:64])
        days = request.args.get('days', '30')
        since = None if days == 'all' else (
            datetime.now(timezone.utc) - timedelta(days=min(3650, max(1, int(days))))).isoformat()
        rows = []
        while len(rows) < MAX_UNIT_RUNS:
            q = _sb().table('pdtest_runs').select(META).eq('demo', demo)
            if keyword:
                q = q.ilike('serial', '%' + keyword + '%')
            if since:
                q = q.gte('started_at', since)
            chunk = q.order('started_at', desc=True).order('run_id').range(len(rows), len(rows) + 999).execute().data or []
            rows += chunk
            if len(chunk) < 1000:
                break
        groups = {}
        for r in rows:
            groups.setdefault(r['serial'], []).append(r)
        items = sorted((unit_summary(s, rs) for s, rs in groups.items()),
                       key=lambda u: u['last_tested_at'] or '', reverse=True)
        summary = {'units': len(items), 'runs': len(rows),
                   'final_pass': sum(1 for u in items if u['final_judgment'] == 'PASS'),
                   'final_fail': sum(1 for u in items if u['final_judgment'] == 'FAIL'),
                   'final_unknown': sum(1 for u in items if u['final_judgment'] == 'UNKNOWN'),
                   'passed_then_failed': sum(1 for u in items if u['passed_then_failed']),
                   'failed_then_passed': sum(1 for u in items if u['failed_then_passed'])}
        return jsonify(ok=True, items=items[page * limit:(page + 1) * limit], total=len(items), page=page, limit=limit,
                       has_more=(page + 1) * limit < len(items), demo=demo, summary=summary,
                       truncated=len(rows) >= MAX_UNIT_RUNS)
    except (TypeError, ValueError):
        return _bad('查询参数无效。')
    except Exception:
        return _bad('PD 查询暂不可用。', 503)


@pdtest_bp.route('/api/erp/pdtest/run/<run_id>')
def detail(run_id):
    if not _reader_auth():
        return _bad('请登录 ERP。', 401)
    if not re.fullmatch('[a-f0-9]{32}', run_id):
        return _bad('无效任务ID。')
    try:
        rows = _sb().table('pdtest_runs').select('*').eq('run_id', run_id).limit(1).execute().data
        return jsonify(ok=True, run=rows[0]) if rows else _bad('PD 记录不存在。', 404)
    except Exception:
        return _bad('PD 记录读取失败。', 503)
