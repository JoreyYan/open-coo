"""测试数据同步 API

把测试系统写到「测试数据 base」里的最新测试结果同步到「主表 base」对应的产品台账行。

业务流程：
  1. 用户在 UI 选目标主表（哪批，比如 20260203MFGR）
  2. POST /preview 拉取测试数据，按序列码分 A/B 堆
       A 堆：序列码已存在且命中目标主表 → 可一键同步
       B 堆：序列码缺失或不命中目标主表 → 需用户输入序号反查
  3. POST /sync-a-pile 批量 PUT
  4. POST /link-b-row 单行：按序号反查 record_id → PUT + 回写序列码到测试数据
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import requests
from datetime import datetime, timedelta
from flask import Blueprint, request, jsonify

test_sync_bp = Blueprint('test_sync', __name__)

# 两个 base 的 app_token（与 ERP base 不同）
_TEST_DATA_BASE  = os.getenv('TEST_DATA_BASE_TOKEN', site_config.get('TEST_BASE_TOKEN'))
_MAIN_BASE       = os.getenv('TEST_MAIN_BASE_TOKEN', site_config.get('LABEL_BASE_TOKEN'))

# 测试数据表里要跳过的辅助表（非产品测试表）
_TEST_SKIP_TABLES = {'数据表', '_产品配置'}

# 字段映射：测试数据表字段名 → 主表字段名
# 大多数同名，少数需要改名
_FIELD_MAP = {
    'Turn_2-3':       'Turn_2-3',
    'Turn_6-5':       'Turn_6-5',
    'Lx_2-3(uH)':     'Lx_2-3(uH)',
    'Lx_6-5(uH)':     'Lx_6-5(uH)',
    'Q_2-3':          'Q_2-3',
    'Q_6-5':          'Q_6-5',
    'Lk_2-3(uH)':     'Lk_2-3(uH)',
    'Lk_6-5(uH)':     'Lk_6-5(uH)',
    'Cx_2-6(nF)':     'Cx_2-6(nF)',
    'Cx_3-5(nF)':     'Cx_3-5(nF)',
    'Dcr_2-3(mOhm)':  'Dcr_2-3(mOhm)',
    'Dcr_6-5(mOhm)':  'Dcr_6-5(mOhm)',
    '等效n':           'EqN_-',         # 唯一名称差异
    '产品结果':         '产品结果',       # PASS / FAIL 字符串
}

# 识别"产品测试表"必须包含的字段
_REQUIRED_TEST_FIELDS = {'序列码', '测试时间'}

# 同步追踪字段（写到每条测试记录上）
_SYNC_TIME_FIELD = '最近同步时间'


# ============ 工具函数 ============

def _get_token():
    app_id = os.getenv('FEISHU_APP_ID')
    app_secret = os.getenv('FEISHU_APP_SECRET')
    if not app_id or not app_secret:
        return None
    r = requests.post(
        'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        json={'app_id': app_id, 'app_secret': app_secret},
        timeout=15,
    )
    return r.json().get('tenant_access_token')


def _list_tables(app_token, token):
    """列出某 base 下所有表"""
    out = []
    page_token = None
    while True:
        params = {'page_size': 100}
        if page_token:
            params['page_token'] = page_token
        r = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables',
            headers={'Authorization': f'Bearer {token}'},
            params=params, timeout=30,
        )
        d = r.json().get('data', {})
        out.extend(d.get('items') or [])
        if not d.get('has_more'):
            break
        page_token = d.get('page_token')
    return out


def _list_fields(app_token, table_id, token):
    r = requests.get(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields',
        headers={'Authorization': f'Bearer {token}'}, timeout=30,
    )
    return r.json().get('data', {}).get('items') or []


def _ensure_sync_field(app_token, table_id, token):
    """确保测试数据表里有「最近同步时间」DateTime 字段。没有就自动建。
    返回 True 表示字段存在（或建成功）。
    """
    try:
        fields = _list_fields(app_token, table_id, token)
        for f in fields:
            if f.get('field_name') == _SYNC_TIME_FIELD:
                return True
        # 不存在 → 建一个 DateTime 字段
        r = requests.post(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json={'field_name': _SYNC_TIME_FIELD, 'type': 5},  # 5 = DateTime
            timeout=30,
        )
        d = r.json()
        if d.get('code') == 0:
            return True
        print(f'[test_sync] 建字段 {_SYNC_TIME_FIELD} 失败: {d.get("msg")}')
        return False
    except Exception as e:
        print(f'[test_sync] _ensure_sync_field 异常: {e}')
        return False


def _mark_test_synced(app_token, table_id, record_id, token, extra_fields=None):
    """给一条测试记录写「最近同步时间 = now」。可附加其它要回写的字段（如序列码）。"""
    import time
    fields = {_SYNC_TIME_FIELD: int(time.time() * 1000)}
    if extra_fields:
        fields.update(extra_fields)
    return _update_record(app_token, table_id, record_id, fields, token)


def _list_records(app_token, table_id, token, page_size=500):
    """拉某张表的所有 records（自动翻页）"""
    out = []
    page_token = None
    while True:
        params = {'page_size': page_size}
        if page_token:
            params['page_token'] = page_token
        r = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records',
            headers={'Authorization': f'Bearer {token}'},
            params=params, timeout=60,
        )
        d = r.json().get('data', {})
        out.extend(d.get('items') or [])
        if not d.get('has_more'):
            break
        page_token = d.get('page_token')
    return out


def _build_share_token_map(app_token, table_id, token):
    """对一张主表所有记录批量取 shared_url，建立 {share_token → {record_id, 序号}} 映射。

    序列码（测试数据扫码扫到的）= shared_url 末尾的 27 字符 token
    （格式：https://example.feishu.cn/record/<token>）
    """
    # 先拉所有 record_ids
    list_records = _list_records(app_token, table_id, token)
    all_ids = [r['record_id'] for r in list_records]
    token_map = {}
    # batch_get 每批最多 100
    for i in range(0, len(all_ids), 100):
        chunk = all_ids[i:i+100]
        r = requests.post(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_get',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json={'record_ids': chunk, 'with_shared_url': True},
            timeout=60,
        )
        d = r.json()
        if d.get('code') != 0:
            continue
        for rec in d.get('data', {}).get('records', []):
            url = rec.get('shared_url') or ''
            if not url:
                continue
            try:
                tk = url.split('/record/', 1)[1].split('?', 1)[0].strip()
            except (IndexError, AttributeError):
                continue
            if tk:
                token_map[tk] = {
                    'record_id': rec['record_id'],
                    '序号': _extract_text((rec.get('fields') or {}).get('序号', '')),
                }
    return token_map


def _update_record(app_token, table_id, record_id, fields, token):
    r = requests.put(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}',
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
        json={'fields': fields}, timeout=30,
    )
    return r.json()


def _search_by_field(app_token, table_id, field_name, value, token):
    """用 Feishu search API 按字段值精确查询"""
    r = requests.post(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/search',
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
        json={
            'filter': {
                'conjunction': 'and',
                'conditions': [
                    {'field_name': field_name, 'operator': 'is', 'value': [value]}
                ],
            }
        },
        params={'page_size': 10}, timeout=30,
    )
    d = r.json()
    if d.get('code') != 0:
        return None, d.get('msg', 'search failed')
    return d.get('data', {}).get('items') or [], None


def _extract_text(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return ''.join(
            (it.get('text') or it.get('name') or '') if isinstance(it, dict) else str(it)
            for it in v
        )
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    return str(v)


def _pnum(v):
    """把字段值转成 float，否则 None。Feishu Number 字段返回的可能是 str。"""
    if v in (None, ''):
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        try:
            return float(_extract_text(v))
        except (ValueError, TypeError):
            return None


def _identify_test_tables(tables, token):
    """从测试数据 base 里识别产品测试表（含序列码+测试时间字段）"""
    result = []
    for t in tables:
        name = t.get('name', '')
        if name in _TEST_SKIP_TABLES:
            continue
        try:
            fields = _list_fields(_TEST_DATA_BASE, t['table_id'], token)
        except Exception:
            continue
        field_names = {f.get('field_name') for f in fields}
        if _REQUIRED_TEST_FIELDS.issubset(field_names):
            result.append({
                'table_id': t['table_id'],
                'name': name,
            })
    return result


_PROD_YM_FIELD = '生产年月'  # 主表里存生产年月的字段（仅新永久表有；老表没有就不写）


def _ym_from_ms(ms):
    """测试时间(ms, UTC) → 生产年月 'YYYY-MM'（按中国时区 UTC+8）。取不到返回 ''。"""
    try:
        ms = int(ms)
    except (ValueError, TypeError):
        return ''
    if ms <= 0:
        return ''
    dt = datetime.utcfromtimestamp(ms / 1000) + timedelta(hours=8)
    return dt.strftime('%Y-%m')


def _table_has_field(app_token, table_id, field_name, token, _cache={}):
    """判断某表是否有某字段（带进程内缓存，避免重复拉字段）"""
    key = (app_token, table_id)
    names = _cache.get(key)
    if names is None:
        try:
            names = {f.get('field_name') for f in _list_fields(app_token, table_id, token)}
        except Exception:
            names = set()
        _cache[key] = names
    return field_name in names


def _build_payload(test_fields):
    """根据字段映射，从测试数据 fields 提取要写入主表的 payload"""
    payload = {}
    for src, dst in _FIELD_MAP.items():
        if src not in test_fields:
            continue
        v = test_fields[src]
        if v in (None, ''):
            continue
        # 测试数据里 Number 字段经常是字符串，把能转 float 的统一转
        if src == '产品结果':
            payload[dst] = _extract_text(v)  # PASS / FAIL
        else:
            num = _pnum(v)
            if num is not None:
                payload[dst] = num
    return payload


# ============ 端点 ============

@test_sync_bp.route('/api/erp/test-sync/main-tables', methods=['GET'])
def list_main_tables():
    """列出主表 base 的所有表，给 UI 下拉用"""
    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        tables = _list_tables(_MAIN_BASE, token)
        return jsonify({
            'success': True,
            'tables': [{'table_id': t['table_id'], 'name': t['name']} for t in tables],
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@test_sync_bp.route('/api/erp/test-sync/preview', methods=['POST'])
def preview():
    """
    Body: { target_main_table_id, include_synced (默认 False) }
    Returns: { a_pile, b_pile, skipped_other_table, stats }
    """
    data = request.get_json() or {}
    target_tid = data.get('target_main_table_id')
    include_synced = bool(data.get('include_synced', False))
    if not target_tid:
        return jsonify({'success': False, 'error': '缺少 target_main_table_id'}), 400

    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        # 1. 拉目标主表所有 shared_url，建立 {share_token → {record_id, 序号}} 映射
        token_map = _build_share_token_map(_MAIN_BASE, target_tid, token)
        main_records = _list_records(_MAIN_BASE, target_tid, token)

        # 主表名（给 UI 显示用）
        all_main_tables = _list_tables(_MAIN_BASE, token)
        target_name = next((t['name'] for t in all_main_tables if t['table_id'] == target_tid), '')

        # 2. 扫测试数据 base 全部产品测试表
        test_tables = _list_tables(_TEST_DATA_BASE, token)
        product_tables = _identify_test_tables(test_tables, token)

        # 3. 对每张产品测试表确保「最近同步时间」字段存在（自动建），然后拉全部记录
        all_test_records = []  # [{table_id, table_name, record}]
        synced_hidden_count = 0
        for pt in product_tables:
            _ensure_sync_field(_TEST_DATA_BASE, pt['table_id'], token)
            try:
                recs = _list_records(_TEST_DATA_BASE, pt['table_id'], token)
            except Exception:
                continue
            for r in recs:
                f = r.get('fields', {}) or {}
                # 已同步过滤：最近同步时间 >= 测试时间 → 隐藏（除非 include_synced）
                if not include_synced:
                    try:
                        last_sync = int(f.get(_SYNC_TIME_FIELD) or 0)
                        t_test = int(f.get('测试时间') or 0)
                    except (ValueError, TypeError):
                        last_sync, t_test = 0, 0
                    if last_sync and t_test and last_sync >= t_test:
                        synced_hidden_count += 1
                        continue
                all_test_records.append({
                    'table_id': pt['table_id'],
                    'table_name': pt['name'],
                    'record': r,
                })

        # 4. 按序列码分组 → 保留测试时间最大的那条
        by_serial = {}   # serial_code → entry
        no_serial = []   # records 无序列码
        for entry in all_test_records:
            f = entry['record'].get('fields', {})
            serial = _extract_text(f.get('序列码', ''))
            if not serial:
                no_serial.append(entry)
                continue
            t_ms = f.get('测试时间') or 0
            try:
                t_ms = int(t_ms) if t_ms else 0
            except (ValueError, TypeError):
                t_ms = 0
            existing = by_serial.get(serial)
            if not existing or t_ms > existing['t_ms']:
                by_serial[serial] = {'t_ms': t_ms, 'entry': entry}

        # 5. 三类分堆：序列码（share token）→ 主表 record_id
        a_pile = []
        skipped_other = []
        for serial, item in by_serial.items():
            entry = item['entry']
            f = entry['record'].get('fields', {})
            hit = token_map.get(serial)
            target_record_id = hit['record_id'] if hit else None
            # 序号显示主表那行的（如 2602N0086），测试数据自己的 序号 字段通常空
            target_序号 = hit['序号'] if hit else ''
            slim = {
                'test_record_id': entry['record']['record_id'],
                'test_table_id':  entry['table_id'],
                'test_table_name': entry['table_name'],
                'serial_code':    serial,
                'target_record_id': target_record_id,
                '序号':            target_序号 or _extract_text(f.get('序号', '')),
                '测试时间':         item['t_ms'],
                '产品':            _extract_text(f.get('产品', '')),
                '产品结果':         _extract_text(f.get('产品结果', '')),
                'metrics_preview': {
                    'Lx_2-3': _pnum(f.get('Lx_2-3(uH)')),
                    'Q_2-3':  _pnum(f.get('Q_2-3')),
                    'Lx_6-5': _pnum(f.get('Lx_6-5(uH)')),
                    'Q_6-5':  _pnum(f.get('Q_6-5')),
                },
            }
            if target_record_id:
                a_pile.append(slim)
            else:
                skipped_other.append(slim)

        b_pile = []
        for entry in no_serial:
            f = entry['record'].get('fields', {})
            try:
                t_ms = int(f.get('测试时间') or 0)
            except (ValueError, TypeError):
                t_ms = 0
            b_pile.append({
                'test_record_id': entry['record']['record_id'],
                'test_table_id':  entry['table_id'],
                'test_table_name': entry['table_name'],
                '测试时间':         t_ms,
                '产品':            _extract_text(f.get('产品', '')),
                '产品结果':         _extract_text(f.get('产品结果', '')),
                'metrics_preview': {
                    'Lx_2-3': _pnum(f.get('Lx_2-3(uH)')),
                    'Q_2-3':  _pnum(f.get('Q_2-3')),
                    'Lx_6-5': _pnum(f.get('Lx_6-5(uH)')),
                    'Q_6-5':  _pnum(f.get('Q_6-5')),
                },
            })

        return jsonify({
            'success': True,
            'target_main_table_id': target_tid,
            'target_main_table_name': target_name,
            'a_pile': sorted(a_pile, key=lambda x: x['测试时间'], reverse=True),
            'b_pile': sorted(b_pile, key=lambda x: x['测试时间'], reverse=True),
            'skipped_other_table': sorted(skipped_other, key=lambda x: x['测试时间'], reverse=True),
            'stats': {
                'a_count': len(a_pile),
                'b_count': len(b_pile),
                'skipped_count': len(skipped_other),
                'synced_hidden_count': synced_hidden_count,
                'total_main_records': len(main_records),
                'include_synced': include_synced,
            },
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@test_sync_bp.route('/api/erp/test-sync/sync-a-pile', methods=['POST'])
def sync_a_pile():
    """
    Body: { target_main_table_id, items: [{test_record_id, test_table_id, serial_code}] }
    对每条：从测试数据读取最新值 → PUT 主表
    """
    data = request.get_json() or {}
    target_tid = data.get('target_main_table_id')
    items = data.get('items') or []
    if not target_tid or not items:
        return jsonify({'success': False, 'error': '缺少 target_main_table_id 或 items'}), 400

    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    written = []
    failed = []
    for it in items:
        try:
            test_tid = it.get('test_table_id')
            test_rid = it.get('test_record_id')
            serial   = it.get('serial_code')
            target_record_id = it.get('target_record_id')
            if not (test_tid and test_rid and target_record_id):
                failed.append({'test_record_id': test_rid, 'error': '参数缺失（缺 target_record_id）'})
                continue

            # 拉测试记录
            r = requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_TEST_DATA_BASE}/tables/{test_tid}/records/{test_rid}',
                headers={'Authorization': f'Bearer {token}'}, timeout=30,
            )
            d = r.json()
            if d.get('code') != 0:
                failed.append({'test_record_id': test_rid, 'error': f'读测试记录失败: {d.get("msg")}'})
                continue
            test_fields = d.get('data', {}).get('record', {}).get('fields', {})

            payload = _build_payload(test_fields)
            if not payload:
                failed.append({'test_record_id': test_rid, 'error': '没有可同步的字段'})
                continue

            # 生产年月：按产线测试时间自动回填（仅当主表有该字段；老表没有则跳过，不影响其同步）
            if _table_has_field(_MAIN_BASE, target_tid, _PROD_YM_FIELD, token):
                ym = _ym_from_ms(test_fields.get('测试时间'))
                if ym:
                    payload[_PROD_YM_FIELD] = ym

            upd = _update_record(_MAIN_BASE, target_tid, target_record_id, payload, token)
            if upd.get('code') != 0:
                failed.append({
                    'test_record_id': test_rid,
                    'serial_code': serial,
                    'target_record_id': target_record_id,
                    'error': f'写主表失败: {upd.get("msg")}',
                    'payload_keys': list(payload.keys()),
                })
                continue

            # 标记测试记录"已同步"（next preview 自动隐藏）
            _mark_test_synced(_TEST_DATA_BASE, test_tid, test_rid, token)

            written.append({
                'test_record_id': test_rid,
                'serial_code': serial,
                'target_record_id': target_record_id,
                'fields_written': list(payload.keys()),
            })
        except Exception as e:
            failed.append({'test_record_id': it.get('test_record_id'), 'error': str(e)})

    return jsonify({
        'success': True,
        'written_count': len(written),
        'failed_count': len(failed),
        'written': written,
        'failed': failed,
    })


@test_sync_bp.route('/api/erp/test-sync/link-b-row', methods=['POST'])
def link_b_row():
    """
    Body: { target_main_table_id, test_record_id, test_table_id, 序号 }
    1. 在目标主表按"序号"查 record_id
    2. PUT 测试值到主表那行
    3. 回写序列码到测试数据表那行
    """
    data = request.get_json() or {}
    target_tid = data.get('target_main_table_id')
    test_tid   = data.get('test_table_id')
    test_rid   = data.get('test_record_id')
    seq_no     = str(data.get('序号') or '').strip()
    if not (target_tid and test_tid and test_rid and seq_no):
        return jsonify({'success': False, 'error': '参数缺失'}), 400

    token = _get_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        # 1. 按序号搜目标主表
        hits, err = _search_by_field(_MAIN_BASE, target_tid, '序号', seq_no, token)
        if err:
            return jsonify({'success': False, 'error': f'查询主表失败: {err}'}), 500
        if not hits:
            return jsonify({'success': False, 'error': f'目标主表中找不到序号 {seq_no}'}), 404
        target_rid = hits[0]['record_id']

        # 2. 拉测试记录的所有字段
        r = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_TEST_DATA_BASE}/tables/{test_tid}/records/{test_rid}',
            headers={'Authorization': f'Bearer {token}'}, timeout=30,
        )
        d = r.json()
        if d.get('code') != 0:
            return jsonify({'success': False, 'error': f'读测试记录失败: {d.get("msg")}'}), 500
        test_fields = d.get('data', {}).get('record', {}).get('fields', {})

        # 3. PUT 写主表
        payload = _build_payload(test_fields)
        if not payload:
            return jsonify({'success': False, 'error': '测试记录里没有可同步字段'}), 400
        # 生产年月：按产线测试时间自动回填（仅当主表有该字段；老表没有则跳过）
        if _table_has_field(_MAIN_BASE, target_tid, _PROD_YM_FIELD, token):
            ym = _ym_from_ms(test_fields.get('测试时间'))
            if ym:
                payload[_PROD_YM_FIELD] = ym
        upd = _update_record(_MAIN_BASE, target_tid, target_rid, payload, token)
        if upd.get('code') != 0:
            return jsonify({'success': False, 'error': f'写主表失败: {upd.get("msg")}'}), 500

        # 4. 回写序列码（= shared_url 的 token，不是 record_id 本身）到测试数据那行，闭环
        #    这样下次同步这条就能自动进 A 堆
        writeback_warning = ''
        share_token = ''
        try:
            bg = requests.post(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_MAIN_BASE}/tables/{target_tid}/records/batch_get',
                headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                json={'record_ids': [target_rid], 'with_shared_url': True},
                timeout=30,
            ).json()
            if bg.get('code') == 0:
                recs = bg.get('data', {}).get('records', [])
                if recs:
                    url = recs[0].get('shared_url') or ''
                    if '/record/' in url:
                        share_token = url.split('/record/', 1)[1].split('?', 1)[0].strip()
            # 同时回写：序列码（share_token）+ 最近同步时间（标记已同步）
            extra = {}
            if share_token:
                extra['序列码'] = share_token
            wb = _mark_test_synced(_TEST_DATA_BASE, test_tid, test_rid, token, extra_fields=extra)
            if wb.get('code') != 0:
                writeback_warning = f'回写测试记录失败: {wb.get("msg")}'
            elif not share_token:
                writeback_warning = '未能取到 shared_url，已标记同步但未回写序列码'
        except Exception as we:
            writeback_warning = f'回写序列码异常: {we}'

        return jsonify({
            'success': True,
            'target_record_id': target_rid,
            'fields_written': list(payload.keys()),
            'writeback_warning': writeback_warning,
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
