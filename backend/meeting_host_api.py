# -*- coding: utf-8 -*-
"""大飞周会主持台后端 API。

职责：
1. 生成/读取每周运营例会主持会话（存 Supabase `coo_memory`, kind='meeting_host_session'），
   关联飞书例会文档与结构化 Check 清单 + ERP 底牌卡。
2. 会中大飞主持大脑（POST .../ask）：按场次/右上角切换调用 DeepSeek / Claude / Gemini，
   结合实时听写与 ERP 任务现状，判断回答是否过关并给出大飞主持口播与建议追问。
3. 大飞语音播报（POST .../tts）：优先走火山引擎豆包 TTS（配好 VOLC_TTS_APP_ID/TOKEN 自动生效），
   未配置时优雅回退浏览器语音合成，零阻断。
4. 确认落账（POST .../confirm）：把结论同步写入飞书例会文档（追加 ✅ 落账块）并更新 ERP `harness_task`
   进展 / 负责人 / 截止日 / 状态。
"""
from __future__ import annotations

import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import base64
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as futures_wait
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import re
import struct
import threading
import time
import uuid

from flask import Blueprint, Response, jsonify, request
import requests
from requests.adapters import HTTPAdapter

import role_api
from middleware.auth_middleware import require_auth

meeting_host_bp = Blueprint('meeting_host', __name__)

_CN_TZ = timezone(timedelta(hours=8))
_KIND = 'meeting_host_session'
_DEFAULT_DEEPSEEK_MODEL = os.getenv('MEETING_DEEPSEEK_MODEL', 'deepseek-chat')
_DEFAULT_CLAUDE_MODEL = os.getenv('MEETING_CLAUDE_MODEL', 'claude-sonnet-4-20250514')
_DEFAULT_GEMINI_MODEL = os.getenv('MEETING_GEMINI_MODEL', 'gemini-4-neon')
_DEFAULT_GEMINI_CARBON_MODEL = os.getenv('MEETING_GEMINI_CARBON_MODEL', 'gemini-4-carbon')
_DEFAULT_GEMINI_HYDROGEN_MODEL = os.getenv('MEETING_GEMINI_HYDROGEN_MODEL', 'gemini-4-hydrogen')
_GEMINI_MODEL_BLOCKED_UNTIL: dict[str, float] = {}
_TLS_HTTP = threading.local()
_ADMIN_TOKEN_CACHE: dict[str, tuple[dict, float]] = {}
_ADMIN_CACHE_LOCK = threading.Lock()


def _http() -> requests.Session:
    sess = getattr(_TLS_HTTP, 'session', None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=6, pool_maxsize=12)
        sess.mount('https://', adapter)
        sess.mount('http://', adapter)
        _TLS_HTTP.session = sess
    return sess


def _now_cn() -> datetime:
    return datetime.now(_CN_TZ)


def _email() -> str:
    u = getattr(request, 'user', None) or {}
    return (u.get('email') or '').strip().lower()


def _name() -> str:
    u = getattr(request, 'user', None) or {}
    return (u.get('name') or u.get('email') or '管理员').strip()


def _is_coo_key() -> bool:
    expected = (os.getenv('COO_KEY') or '').strip()
    given = (request.headers.get('X-COO-Key') or '').strip()
    return bool(expected and given and given == expected)


def _bridge_secret() -> bytes:
    secret = (os.getenv('COO_KEY') or os.getenv('SUPABASE_SERVICE_ROLE_KEY') or 'soai-meeting-bridge').strip()
    return secret.encode('utf-8')


def _mint_bridge_token(session_id: str, ttl_seconds: int = 12 * 3600) -> tuple[str, int]:
    exp = int(time.time()) + ttl_seconds
    msg = f'{session_id}.{exp}'.encode('utf-8')
    sig = hmac.new(_bridge_secret(), msg, hashlib.sha256).hexdigest()[:32]
    return f'{session_id}.{exp}.{sig}', exp


def _verify_bridge_token(session_id: str, token: str) -> bool:
    parts = str(token or '').strip().split('.')
    if len(parts) != 3:
        return False
    tid, exp_s, sig = parts
    if tid != session_id:
        return False
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    expected = hmac.new(_bridge_secret(), f'{tid}.{exp}'.encode('utf-8'), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(sig, expected)


def _sb():
    from harness_api import _sb as get_sb
    return get_sb()


def _doc_id_from_url(url: str) -> str:
    m = re.search(r'/(?:docx|docs)/([A-Za-z0-9]+)', str(url or ''))
    return m.group(1) if m else ''


def _model_availability() -> dict:
    gemini_ok = bool((os.getenv('GEMINI_API_KEY') or os.getenv('GOOGLE_API_KEY') or '').strip())
    return {
        'gemini': {
            'available': gemini_ok,
            'model': os.getenv('MEETING_GEMINI_MODEL', _DEFAULT_GEMINI_MODEL),
            'label': 'Gemini 4 Neon（默认主力 · 没额度自动切DeepSeek）',
        },
        'gemini_carbon': {
            'available': gemini_ok,
            'model': os.getenv('MEETING_GEMINI_CARBON_MODEL', _DEFAULT_GEMINI_CARBON_MODEL),
            'label': 'Gemini 4 Carbon（深度研讨 · 关键议题）',
        },
        'claude': {
            'available': bool((os.getenv('CLAUDE_API_KEY') or os.getenv('ANTHROPIC_API_KEY') or '').strip()),
            'model': os.getenv('MEETING_CLAUDE_MODEL', _DEFAULT_CLAUDE_MODEL),
            'label': 'Claude（深度追问）',
        },
        'deepseek': {
            'available': bool((os.getenv('DEEPSEEK_API_KEY') or '').strip()),
            'model': os.getenv('MEETING_DEEPSEEK_MODEL', _DEFAULT_DEEPSEEK_MODEL),
            'label': 'DeepSeek（自动兜底 / 备用）',
        },
    }


def _volc_tts_configured() -> bool:
    return bool((os.getenv('VOLC_TTS_APP_ID') or '').strip() and (os.getenv('VOLC_TTS_ACCESS_TOKEN') or '').strip())


def _gemini_api_key() -> str:
    return (os.getenv('GEMINI_API_KEY') or os.getenv('GOOGLE_API_KEY') or '').strip()


def _pcm_to_wav(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1, bits_per_sample: int = 16) -> bytes:
    byte_rate = sample_rate * channels * (bits_per_sample // 8)
    block_align = channels * (bits_per_sample // 8)
    data_size = len(pcm_bytes)
    header = struct.pack(
        '<4sI4s4sIHHIIHH4sI',
        b'RIFF',
        36 + data_size,
        b'WAVE',
        b'fmt ',
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b'data',
        data_size,
    )
    return header + pcm_bytes


def _gemini_tts_audio(text: str) -> tuple[bytes, str] | None:
    key = _gemini_api_key()
    if not key or not text:
        return None
    voice_name = (os.getenv('MEETING_GEMINI_TTS_VOICE') or 'Orus').strip() or 'Orus'
    primary_model = (os.getenv('MEETING_GEMINI_TTS_MODEL') or 'gemini-3.8-flash-tts').strip()
    candidates = []
    for m in (primary_model, 'gemini-2.5-flash-preview-tts'):
        if m and m not in candidates:
            candidates.append(m)

    payload = {
        'contents': [{'parts': [{'text': text}]}],
        'generationConfig': {
            'responseModalities': ['AUDIO'],
            'speechConfig': {
                'voiceConfig': {
                    'prebuiltVoiceConfig': {'voiceName': voice_name},
                },
            },
        },
    }
    for model_name in candidates:
        try:
            r = requests.post(
                f'https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent',
                headers={'x-goog-api-key': key, 'Content-Type': 'application/json'},
                json=payload,
                timeout=25,
            )
            if r.status_code != 200:
                continue
            data = r.json()
            parts = (((data.get('candidates') or [{}])[0].get('content') or {}).get('parts') or [])
            inline = next((p.get('inlineData') for p in parts if isinstance(p, dict) and p.get('inlineData')), None)
            if not inline or not inline.get('data'):
                continue
            raw = base64.b64decode(inline['data'])
            mime = str(inline.get('mimeType') or 'audio/wav').strip()
            if raw[:4] == b'RIFF':
                return raw, 'audio/wav'
            low_mime = mime.lower()
            if 'l16' in low_mime or 'pcm' in low_mime:
                m_rate = re.search(r'rate=(\d+)', low_mime)
                rate = int(m_rate.group(1)) if m_rate else 24000
                return _pcm_to_wav(raw, sample_rate=rate), 'audio/wav'
            return raw, (mime.split(';')[0].strip() or 'audio/wav')
        except Exception:
            continue
    return None


def _verify_admin_bearer():
    from services.auth_service import AuthService
    auth_header = request.headers.get('Authorization') or ''
    if not auth_header.lower().startswith('bearer '):
        return None, (jsonify({'success': False, 'error': '未登录'}), 401)
    token = auth_header.split(' ', 1)[1].strip()
    if not token:
        return None, (jsonify({'success': False, 'error': '未登录'}), 401)
    tok_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    now_ts = time.time()
    with _ADMIN_CACHE_LOCK:
        cached = _ADMIN_TOKEN_CACHE.get(tok_hash)
        if cached and cached[1] > now_ts:
            request.user = cached[0]
            request.user_id = cached[0].get('id')
            return cached[0], None
    user = AuthService().get_user_from_token(token)
    if not user:
        return None, (jsonify({'success': False, 'error': '登录已过期，请重新登录'}), 401)
    if not role_api.is_admin((user.get('email') or '').strip().lower()):
        return None, (jsonify({'success': False, 'error': '仅管理员可操作'}), 403)
    with _ADMIN_CACHE_LOCK:
        if len(_ADMIN_TOKEN_CACHE) > 128:
            _ADMIN_TOKEN_CACHE.clear()
        _ADMIN_TOKEN_CACHE[tok_hash] = (user, now_ts + 180.0)
    request.user = user
    request.user_id = user.get('id')
    return user, None


def _verify_session_or_bridge_auth(session_id: str):
    bridge_tok = (request.headers.get('X-Meeting-Bridge-Token') or '').strip()
    if bridge_tok:
        if not _verify_bridge_token(session_id, bridge_tok):
            return jsonify({'success': False, 'error': '字幕桥接令牌无效或已过期，请在主持台重新复制连接码'}), 401
        return None
    _, err_resp = _verify_admin_bearer()
    return err_resp


def _load_session_row(session_id: str):
    rows = _sb().table('coo_memory').select('*').eq('id', session_id).eq('kind', _KIND).execute().data or []
    return rows[0] if rows else None


def _save_session_meta(session_id: str, title: str, meta: dict):
    meta['updated_at'] = _now_cn().isoformat()
    _sb().table('coo_memory').update({'text': title, 'meta': meta}).eq('id', session_id).eq('kind', _KIND).execute()


def _create_session_row(title: str, meta: dict) -> dict:
    now_iso = _now_cn().isoformat()
    meta.setdefault('created_at', now_iso)
    meta['updated_at'] = now_iso
    res = _sb().table('coo_memory').insert({'kind': _KIND, 'text': title, 'meta': meta}).execute()
    row = (res.data or [{}])[0]
    return row


def _enrich_items_with_erp(items: list[dict]) -> list[dict]:
    task_nos = sorted({str(it.get('task_no') or '').strip() for it in items if it.get('task_no')})
    if not task_nos:
        return items
    try:
        rows = _sb().table('harness_task').select('task_no,title,owner,status,due_date,priority,dept,detail,done_note,updated_at').in_('task_no', task_nos).execute().data or []
        by_no = {r['task_no']: r for r in rows}
    except Exception:
        by_no = {}
    out = []
    for it in items:
        copy = dict(it)
        tno = str(copy.get('task_no') or '').strip()
        if tno and tno in by_no:
            copy['erp_task'] = by_no[tno]
            if not copy.get('owner') and by_no[tno].get('owner'):
                copy['owner'] = by_no[tno]['owner']
        out.append(copy)
    return out


def _next_monday_str(now: datetime | None = None) -> str:
    dt = now or _now_cn()
    days_ahead = (0 - dt.weekday()) % 7
    if days_ahead == 0 and dt.hour >= 12:
        days_ahead = 7
    return (dt + timedelta(days=days_ahead)).strftime('%Y-%m-%d')


def _build_weekly_checklist_from_erp(meeting_date: str) -> tuple[str, list[dict], str]:
    """从实时 ERP 任务与品质议题生成本周周会主题、结构化 Check 清单与飞书文档 Markdown。"""
    sb = _sb()
    open_tasks = (
        sb.table('harness_task')
        .select('task_no,title,owner,dept,priority,due_date,detail,created_at,updated_at')
        .eq('status', 'open')
        .order('priority')
        .order('created_at', desc=True)
        .limit(80)
        .execute()
        .data or []
    )
    prop_count = len(
        sb.table('harness_task').select('task_no').eq('status', 'proposed').limit(300).execute().data or []
    )

    items: list[dict] = []
    seen_nos: set[str] = set()

    def _add(group: str, task: dict, cheat_sheet: str, opening: str):
        tno = task.get('task_no') or ''
        if tno and tno in seen_nos:
            return
        if tno:
            seen_nos.add(tno)
        idx = len(items) + 1
        owner = task.get('owner') or '待指定'
        items.append({
            'id': f'item-{idx}',
            'index': idx,
            'group': group,
            'task_no': tno,
            'title': task.get('title') or '',
            'owner': owner,
            'due_date': task.get('due_date') or '',
            'priority': task.get('priority') or 2,
            'status': 'pending',
            'cheat_sheet': cheat_sheet,
            'opening_question': opening,
            'transcript': '',
            'ai_advice': None,
            'conclusion': '',
            'new_owner': '',
            'new_due_date': '',
            'confirmed_at': None,
            'confirmed_by': None,
            'erp_sync': None,
            'doc_sync': None,
        })

    # Priority 1 tasks first
    for t in open_tasks:
        if t.get('priority') == 1 and len(items) < 12:
            owner = t.get('owner') or '待定'
            detail_snip = (t.get('detail') or '').replace('\n', ' ')[:180]
            due_hint = f"截止 {t['due_date']}" if t.get('due_date') else '无明确截止日'
            _add(
                '优先 1 · 重点拍板',
                t,
                f"ERP 原任务 {t['task_no']}（{owner}，{due_hint}）。背景：{detail_snip}。必问硬指标：当前真实进度、具体完成日期/数量/单号、若卡住需谁拍板。",
                f"{owner}，先过一下 {t['task_no']}「{t['title']}」，目前真实进展到哪一步了？给一个能落账的准确完成时间或单号。",
            )

    # Recent 14-day open tasks (e.g. last week's weekly meeting items)
    cutoff = (_now_cn() - timedelta(days=14)).isoformat()
    for t in open_tasks:
        if len(items) >= 20:
            break
        if (t.get('created_at') or '') >= cutoff and (t.get('task_no') or '') not in seen_nos:
            owner = t.get('owner') or '待定'
            detail_snip = (t.get('detail') or '').replace('\n', ' ')[:180]
            _add(
                '近期交办核对',
                t,
                f"近期交办 {t['task_no']}（{owner}）。说明：{detail_snip}。必问硬指标：是否已有交付物/邮件/入库证据，未完成给出确切节点。",
                f"{owner}，核对一下 {t['task_no']}「{t['title']}」，这周做到哪了？有可查证据还是需要定一个新节点？",
            )

    theme = f"清零优先 1 交付与品质卡点，逐项核验 {len(items)} 项开放任务兑现情况并锁定下周节点。"
    now_str = _now_cn().strftime('%m-%d %H:%M')
    md_lines = [
        f"由 SOAI 大飞统筹整理，数据截至 {now_str}，来自实时 ERP 任务与品质台账。开会时对着下方清单逐项过，确认落账后大飞自动回写文档与 ERP。",
        "",
        "## 本次主题",
        "",
        f"**{theme}**",
        "",
        f"当前 ERP 开放任务共 {len(open_tasks)} 件（已提炼 {len(items)} 项上会核对），AI 待采纳建议 {prop_count} 件。",
        "",
        "## 本周例会 Check 清单",
        "",
        "| 序号 | 分组 | 任务号 | 负责人 | 事项 | 会上追问底牌 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for it in items:
        safe_title = it['title'].replace('|', '／')
        safe_cheat = it['cheat_sheet'][:110].replace('|', '／')
        md_lines.append(f"| {it['index']} | {it['group']} | `{it['task_no']}` | {it['owner']} | {safe_title} | {safe_cheat} |")

    return theme, items, '\n'.join(md_lines)


def _create_feishu_doc_for_session(title: str, markdown: str) -> tuple[str, str]:
    from feishu_doc_writer import _BASE, _H, _token, _write_via_blocks, _write_via_convert
    tk = _token()
    if not tk:
        raise RuntimeError('无法获取飞书 Token')
    r = requests.post(f'{_BASE}/docx/v1/documents', headers=_H(tk), json={'title': title[:800]}, timeout=60).json()
    if r.get('code') != 0:
        raise RuntimeError(f"建飞书文档失败: {r.get('code')} {r.get('msg')}")
    doc_id = (r.get('data') or {}).get('document', {}).get('document_id') or ''
    if not doc_id:
        raise RuntimeError('飞书未返回 document_id')
    ok, _ = _write_via_convert(doc_id, markdown, tk)
    if not ok:
        _write_via_blocks(doc_id, markdown, tk)
    requests.patch(
        f'{_BASE}/drive/v1/permissions/{doc_id}/public?type=docx',
        headers=_H(tk),
        json={'link_share_entity': 'tenant_readable', 'comment_entity': 'anyone_can_view'},
        timeout=30,
    )
    url = f'https://{site_config.get("FEISHU_DOC_HOST")}/docx/{doc_id}'
    return doc_id, url


def _append_feishu_doc_checkin(doc_id: str, line: str) -> dict:
    from feishu_doc_writer import _BASE, _H, _token, _write_via_blocks
    if not doc_id:
        return {'ok': False, 'reason': '无关联飞书文档'}
    tk = _token()
    if not tk:
        return {'ok': False, 'reason': '无法获取飞书 Token'}
    ok, detail = _write_via_blocks(doc_id, f"- {line}", tk)
    return {'ok': ok, 'detail': detail}


def _is_gemini_quota_or_exhausted(status_code: int, body_text: str) -> bool:
    if status_code in (402, 429, 503):
        return True
    upper = (body_text or '').upper()
    if any(tok in upper for tok in ('RESOURCE_EXHAUSTED', 'QUOTA_EXCEEDED', 'RATE_LIMIT', 'INSUFFICIENT_QUOTA', 'BILLING_DISABLED', 'FREE_TIER')):
        return True
    if status_code == 403 and any(tok in upper for tok in ('QUOTA', 'BILLING', 'LIMIT', 'CREDIT', 'EXCEEDED')):
        return True
    return False


def _call_deepseek_host(system_prompt: str, user_prompt: str, fallback_note: str = '') -> tuple[dict, str]:
    api_key = (os.getenv('DEEPSEEK_API_KEY') or '').strip()
    if not api_key:
        raise ValueError('未配置 DEEPSEEK_API_KEY')
    model = os.getenv('MEETING_DEEPSEEK_MODEL', _DEFAULT_DEEPSEEK_MODEL)
    resp = requests.post(
        'https://api.deepseek.com/chat/completions',
        headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
        json={
            'model': model,
            'temperature': 0.2,
            'max_tokens': 1200,
            'response_format': {'type': 'json_object'},
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_prompt},
            ],
        },
        timeout=60,
    )
    if resp.status_code >= 300:
        raise RuntimeError(f'DeepSeek 接口返回 {resp.status_code}: {resp.text[:300]}')
    data = resp.json()
    text = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '')
    label = f'deepseek:{model}' + (f' ({fallback_note})' if fallback_note else '')
    return _parse_json_reply(text), label


def _call_host_llm(provider: str, system_prompt: str, user_prompt: str) -> tuple[dict, str]:
    """按选定模型调用 Gemini Neon / Gemini Carbon / Claude / DeepSeek；Gemini 无额度自动切 DeepSeek。"""
    gemini_key = (os.getenv('GEMINI_API_KEY') or os.getenv('GOOGLE_API_KEY') or '').strip()
    default_provider = 'gemini' if gemini_key else 'deepseek'
    provider = (provider or default_provider).strip().lower()
    if provider == 'claude':
        api_key = (os.getenv('CLAUDE_API_KEY') or os.getenv('ANTHROPIC_API_KEY') or '').strip()
        if not api_key:
            raise ValueError('未配置 CLAUDE_API_KEY / ANTHROPIC_API_KEY，请在 Railway 环境变量中配置或切换 Gemini / DeepSeek')
        model = os.getenv('MEETING_CLAUDE_MODEL', _DEFAULT_CLAUDE_MODEL)
        base = (os.getenv('ANTHROPIC_BASE_URL') or 'https://api.anthropic.com').rstrip('/')
        resp = requests.post(
            f'{base}/v1/messages',
            headers={
                'x-api-key': api_key,
                'anthropic-version': '2023-06-01',
                'content-type': 'application/json',
            },
            json={
                'model': model,
                'max_tokens': 1200,
                'temperature': 0.2,
                'system': system_prompt,
                'messages': [{'role': 'user', 'content': user_prompt}],
            },
            timeout=60,
        )
        if resp.status_code >= 300:
            raise RuntimeError(f'Claude 接口返回 {resp.status_code}: {resp.text[:300]}')
        data = resp.json()
        text = ''.join(b.get('text', '') for b in (data.get('content') or []) if b.get('type') == 'text')
        return _parse_json_reply(text), f'claude:{model}'

    if provider in ('gemini', 'gemini_carbon'):
        if not gemini_key:
            if (os.getenv('DEEPSEEK_API_KEY') or '').strip():
                return _call_deepseek_host(system_prompt, user_prompt, fallback_note='自动兜底:未配GEMINI_API_KEY')
            raise ValueError('未配置 GEMINI_API_KEY，请在 Railway 环境变量中配置或切换 DeepSeek')
        primary_model = (
            os.getenv('MEETING_GEMINI_CARBON_MODEL', _DEFAULT_GEMINI_CARBON_MODEL)
            if provider == 'gemini_carbon'
            else os.getenv('MEETING_GEMINI_MODEL', _DEFAULT_GEMINI_MODEL)
        )
        hydrogen_model = os.getenv('MEETING_GEMINI_HYDROGEN_MODEL', _DEFAULT_GEMINI_HYDROGEN_MODEL).strip()
        candidates = [primary_model]
        for extra_m in (hydrogen_model, 'gemini-3-flash-preview', 'gemini-3.5-flash-lite'):
            if extra_m and extra_m not in candidates:
                candidates.append(extra_m)

        last_reason = f'{primary_model}冷却中'
        for cand in candidates:
            now_ts = time.time()
            if now_ts < _GEMINI_MODEL_BLOCKED_UNTIL.get(cand, 0.0):
                continue
            url = f'https://generativelanguage.googleapis.com/v1beta/models/{cand}:generateContent'
            try:
                resp = _http().post(
                    url,
                    headers={'x-goog-api-key': gemini_key, 'Content-Type': 'application/json'},
                    json={
                        'systemInstruction': {'parts': [{'text': system_prompt}]},
                        'contents': [{'role': 'user', 'parts': [{'text': user_prompt}]}],
                        'generationConfig': {
                            'temperature': 0.2,
                            'maxOutputTokens': 3000,
                            'responseMimeType': 'application/json',
                            **({'thinkingConfig': {'thinkingLevel': 'LOW', 'includeThoughts': False}} if cand.startswith('gemini-4') else {}),
                        },
                    },
                    timeout=60,
                )
            except requests.RequestException as exc:
                last_reason = f'{cand}网络异常'
                if (os.getenv('DEEPSEEK_API_KEY') or '').strip():
                    break
                raise RuntimeError(f'Gemini 请求异常: {exc}') from exc

            if resp.status_code < 300:
                data = resp.json()
                parts = (((data.get('candidates') or [{}])[0].get('content') or {}).get('parts') or [])
                text = ''.join(p.get('text', '') for p in parts if not p.get('thought'))
                label = f'{provider}:{cand}' + (f' (秒切自{primary_model})' if cand != primary_model else '')
                return _parse_json_reply(text), label

            if _is_gemini_quota_or_exhausted(resp.status_code, resp.text):
                cooldown_s = 60 if resp.status_code == 503 else (180 if cand == hydrogen_model else 900)
                _GEMINI_MODEL_BLOCKED_UNTIL[cand] = time.time() + cooldown_s
                last_reason = f'{cand} HTTP {resp.status_code}'
                continue

            raise RuntimeError(f'Gemini 接口返回 {resp.status_code}: {resp.text[:300]}')

        if (os.getenv('DEEPSEEK_API_KEY') or '').strip():
            return _call_deepseek_host(system_prompt, user_prompt, fallback_note=f'自动切DeepSeek:{last_reason}')
        raise RuntimeError(f'Gemini 限额不可用 ({last_reason}) 且未配置 DEEPSEEK_API_KEY')

    return _call_deepseek_host(system_prompt, user_prompt)


def _sanitize_host_speech(val: str) -> str:
    s = str(val or '').strip()
    if not s:
        return ''
    if s.startswith('{') or '"kind"' in s or '"matched_item_id"' in s or '"host_speech"' in s:
        m = re.search(r'"host_speech"\s*:\s*"((?:[^"\\]|\\.)*)', s)
        if m:
            s = m.group(1).replace('\\"', '"').replace('\\n', ' ').strip()
        else:
            return ''
    s = re.sub(r'```[\s\S]*?```', '', s).strip()
    return s[:360]


def _parse_json_reply(raw: str) -> dict:
    cleaned = re.sub(r'^```(?:json)?\s*|\s*```$', '', (raw or '').strip())
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            if 'host_speech' in parsed:
                parsed['host_speech'] = _sanitize_host_speech(parsed.get('host_speech'))
            return parsed
    except Exception:
        m = re.search(r'\{[\s\S]*\}', cleaned)
        if m:
            try:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, dict):
                    if 'host_speech' in parsed:
                        parsed['host_speech'] = _sanitize_host_speech(parsed.get('host_speech'))
                    return parsed
            except Exception:
                pass
    extracted_speech = _sanitize_host_speech(cleaned)
    return {
        'kind': 'info_only' if not extracted_speech else 'match_existing',
        'verdict': 'follow_up',
        'verdict_reason': '模型返回已提取关键话术',
        'host_speech': extracted_speech,
        'follow_up_questions': [],
        'suggested_conclusion': '',
        'suggested_owner': '',
        'suggested_due_date': '',
        'suggested_task_status': 'open',
    }


def _update_erp_task_on_confirm(task_no: str, conclusion: str, new_owner: str, new_due_date: str, mark_done: bool, by: str) -> dict:
    sb = _sb()
    rows = sb.table('harness_task').select('*').eq('task_no', task_no).execute().data or []
    if not rows:
        return {'ok': False, 'reason': f'ERP 未找到任务 {task_no}'}
    old = rows[0]
    now_iso = _now_cn().isoformat()
    stamp = _now_cn().strftime('%m-%d %H:%M')
    updates: dict = {'updated_at': now_iso}
    changes: list[str] = []

    if new_owner and new_owner.strip() and new_owner.strip() != (old.get('owner') or ''):
        updates['owner'] = new_owner.strip()
        changes.append(f"负责人：{old.get('owner') or '未指定'} → {new_owner.strip()}")

    if new_due_date and re.fullmatch(r'\d{4}-\d{2}-\d{2}', new_due_date.strip()):
        if new_due_date.strip() != (old.get('due_date') or ''):
            updates['due_date'] = new_due_date.strip()
            changes.append(f"截止日 → {new_due_date.strip()}")

    log_line = f"【{stamp} 周会落账】{conclusion.strip()}" + (f"（{by}）" if by else '')
    old_detail = (old.get('detail') or '').strip()
    updates['detail'] = (old_detail + '\n' + log_line).strip()[:3500]
    changes.append('已追加周会结论')

    sb.table('harness_task').update(updates).eq('id', old['id']).execute()

    if mark_done and old.get('status') != 'done':
        from harness_api import task_set
        _, err = task_set(task_no, 'done', note=f'周会确认完成：{conclusion.strip()}', by=by)
        if err:
            return {'ok': False, 'reason': err, 'changes': changes}
        changes.append('任务状态 → done')

    return {'ok': True, 'task_no': task_no, 'changes': changes}


def _live_erp_lookup(utterance: str) -> dict:
    """根据发言里提到的任务号、料号或关键词，秒查 ERP 实时事实供大飞即时核数。"""
    sb = _sb()
    text = utterance or ''
    facts: dict = {}

    # 1. Match explicit task_nos (T-YYYYMMDD-NNN)
    task_nos = sorted(set(re.findall(r'T-\d{8}-\d+', text)))
    if task_nos:
        try:
            rows = (
                sb.table('harness_task')
                .select('task_no,title,owner,status,due_date,detail')
                .in_('task_no', task_nos[:6])
                .execute()
                .data or []
            )
            if rows:
                facts['mentioned_tasks'] = [
                    {
                        'task_no': r.get('task_no'),
                        'title': r.get('title'),
                        'owner': r.get('owner'),
                        'status': r.get('status'),
                        'due_date': r.get('due_date'),
                        'detail_snip': (r.get('detail') or '')[:220],
                    }
                    for r in rows
                ]
        except Exception:
            pass

    # 2. Match explicit quality issue nos (QI-YYYYMMDD-NNN)
    qi_nos = sorted(set(re.findall(r'QI-\d{8}-\d+', text)))
    if qi_nos:
        try:
            qrows = (
                sb.table('quality_issue')
                .select('issue_no,status,severity,owner,product_code,description')
                .in_('issue_no', qi_nos[:5])
                .execute()
                .data or []
            )
            if qrows:
                facts['mentioned_quality_issues'] = [
                    {
                        'issue_no': r.get('issue_no'),
                        'status': r.get('status'),
                        'owner': r.get('owner'),
                        'product_code': r.get('product_code'),
                        'desc': (r.get('description') or '')[:200],
                    }
                    for r in qrows
                ]
        except Exception:
            pass

    # 3. Match product codes or common product keywords -> pull open related tasks
    part_codes = sorted(set(re.findall(r'Z[ZLFYB]-[A-Z0-9]{5,12}', text.upper())))
    kw_map = {
        '22kW': 'ZZ-H2500011', '22kw': 'ZZ-H2500011',
        '67kW': 'ZL-T250015A', '67kw': 'ZL-T250015A',
        'HVCMC': 'ZZ-L2500031', 'hvcmc': 'ZZ-L2500031',
        'CMCDMC': 'ZZ-H2500031', 'CMC': 'ZZ-H2500031',
    }
    for kw, code in kw_map.items():
        if kw in text and code not in part_codes:
            part_codes.append(code)
    if part_codes:
        try:
            prows = (
                sb.table('harness_task')
                .select('task_no,title,owner,status,due_date')
                .eq('status', 'open')
                .ilike('detail', f'%{part_codes[0]}%')
                .limit(8)
                .execute()
                .data or []
            )
            if prows:
                facts['related_open_tasks'] = {
                    'part_code': part_codes[0],
                    'tasks': prows,
                }
        except Exception:
            pass

    return facts


# ================= HTTP 路由 =================


@meeting_host_bp.route('/api/erp/coo/meeting-host/status', methods=['GET'])
@require_auth
def meeting_host_status():
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    return jsonify({
        'success': True,
        'models': _model_availability(),
        'tts': {
            'doubao_available': _volc_tts_configured(),
            'gemini_hd_available': bool(_gemini_api_key()),
            'browser_fallback': True,
        },
        'asr': {
            'cloud_audio_asr': bool(_gemini_api_key()),
            'browser_web_speech': True,
            'caption_input': True,
        },
    })


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions', methods=['GET'])
@require_auth
def meeting_host_list():
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    rows = (
        _sb()
        .table('coo_memory')
        .select('id,text,meta,created_at')
        .eq('kind', _KIND)
        .order('created_at', desc=True)
        .limit(20)
        .execute()
        .data or []
    )
    sessions = []
    for r in rows:
        meta = r.get('meta') or {}
        items = meta.get('items') or []
        done_n = sum(1 for it in items if it.get('status') == 'done')
        sessions.append({
            'id': r['id'],
            'title': r.get('text') or meta.get('title') or '未命名例会',
            'meeting_date': meta.get('meeting_date') or '',
            'theme': meta.get('theme') or '',
            'doc_url': meta.get('doc_url') or '',
            'total_items': len(items),
            'done_items': done_n,
            'created_at': r.get('created_at'),
            'updated_at': meta.get('updated_at'),
        })
    return jsonify({'success': True, 'sessions': sessions})


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>', methods=['GET'])
@require_auth
def meeting_host_detail(session_id):
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    row = _load_session_row(session_id)
    if not row:
        return jsonify({'success': False, 'error': '未找到该例会会话'}), 404
    meta = dict(row.get('meta') or {})
    meta['id'] = row['id']
    meta['title'] = row.get('text') or meta.get('title') or ''
    meta['items'] = _enrich_items_with_erp(meta.get('items') or [])
    meta['fast_token'] = _mint_bridge_token(str(row['id']))[0]
    return jsonify({'success': True, 'session': meta})


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/generate', methods=['POST'])
def meeting_host_generate():
    """生成新一期例会主持会话 + 飞书文档（支持前端管理员登录或内部 COO_KEY 定时调用）。"""
    if not _is_coo_key():
        _, err_resp = _verify_admin_bearer()
        if err_resp:
            return err_resp

    body = request.get_json() or {}
    meeting_date = str(body.get('meeting_date') or _next_monday_str()).strip()
    title = str(body.get('title') or f'周一运营例会 · {meeting_date}（9:15）').strip()
    existing_doc_url = str(body.get('doc_url') or '').strip()
    custom_items = body.get('items')
    custom_theme = str(body.get('theme') or '').strip()

    if isinstance(custom_items, list) and custom_items:
        theme = custom_theme or f'逐项核对 {len(custom_items)} 项重点议题并落账。'
        items = custom_items
        markdown = ''
    else:
        theme, items, markdown = _build_weekly_checklist_from_erp(meeting_date)
        if custom_theme:
            theme = custom_theme

    doc_id = _doc_id_from_url(existing_doc_url)
    doc_url = existing_doc_url
    doc_error = ''
    if not doc_id and body.get('create_feishu_doc', True) and markdown:
        try:
            doc_id, doc_url = _create_feishu_doc_for_session(title, markdown)
        except Exception as e:
            doc_error = str(e)

    meta = {
        'title': title,
        'meeting_date': meeting_date,
        'theme': theme,
        'doc_id': doc_id,
        'doc_url': doc_url,
        'doc_error': doc_error,
        'items': items,
        'full_transcript': [],
    }
    row = _create_session_row(title, meta)
    meta['id'] = row.get('id')
    meta['items'] = _enrich_items_with_erp(items)
    if meta.get('id'):
        meta['fast_token'] = _mint_bridge_token(str(meta['id']))[0]
    return jsonify({'success': True, 'session': meta})


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/ask', methods=['POST'])
@require_auth
def meeting_host_ask(session_id):
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可操作'}), 403
    row = _load_session_row(session_id)
    if not row:
        return jsonify({'success': False, 'error': '未找到该例会会话'}), 404

    body = request.get_json() or {}
    item_id = str(body.get('item_id') or '').strip()
    transcript = str(body.get('transcript') or '').strip()
    provider = str(body.get('model') or '').strip().lower()
    mode = str(body.get('mode') or 'evaluate').strip().lower()

    meta = dict(row.get('meta') or {})
    items = list(meta.get('items') or [])
    target = next((it for it in items if it.get('id') == item_id), None)
    if not target:
        return jsonify({'success': False, 'error': '未找到对应的清单条目'}), 404

    enriched = _enrich_items_with_erp([target])[0]
    erp_task = enriched.get('erp_task') or {}

    system_prompt = (
        '你是智子科技（SOAI）的 AI COO 张大飞，正在亲自主持公司周一运营例会。\n'
        '你的风格：干脆、直接、说人话、抓硬指标，绝不接受“在催了/差不多/下周看看”这类模糊敷衍。\n'
        '每条议题必须拿到至少一项可核验落账要素：明确责任人、准确完成日期（YYYY-MM-DD）、数量/单号或归档证据。\n'
        '必须只输出合法 JSON，字段固定为：\n'
        '{\n'
        '  "verdict": "pass" | "follow_up" | "escalate",\n'
        '  "verdict_reason": "不超过40字，说明为什么过关或差哪一项硬指标",\n'
        '  "host_speech": "大飞直接开口念的主持话术（自然口语、50~120字，直接点名追问或干脆收口进入下一项）",\n'
        '  "follow_up_questions": ["具体追问1", "具体追问2"],\n'
        '  "suggested_conclusion": "建议写入飞书文档与ERP的精炼落账结论（带日期/数量/责任人）",\n'
        '  "suggested_owner": "若讨论明确改派负责人则填中文姓名，否则空字符串",\n'
        '  "suggested_due_date": "若讨论明确了新截止日则填 YYYY-MM-DD，否则空字符串",\n'
        '  "suggested_task_status": "done 或 open（仅当对方给出明确已完成证据才填 done）"\n'
        '}'
    )

    user_prompt = json.dumps({
        'mode': mode,
        'today_bjt': _now_cn().strftime('%Y-%m-%d %H:%M'),
        'meeting_title': row.get('text') or meta.get('title'),
        'item': {
            'index': target.get('index'),
            'group': target.get('group'),
            'task_no': target.get('task_no'),
            'title': target.get('title'),
            'owner': target.get('owner'),
            'due_date': target.get('due_date'),
            'cheat_sheet': target.get('cheat_sheet'),
            'previous_conclusion': target.get('conclusion'),
        },
        'live_erp_task': {
            'owner': erp_task.get('owner'),
            'status': erp_task.get('status'),
            'due_date': erp_task.get('due_date'),
            'detail': (erp_task.get('detail') or '')[:600],
        } if erp_task else None,
        'meeting_transcript_for_this_item': transcript or '（尚未发言，请生成大飞点名开场提问）',
    }, ensure_ascii=False)

    try:
        advice, model_used = _call_host_llm(provider, system_prompt, user_prompt)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        return jsonify({'success': False, 'error': f'主持模型调用失败：{e}'}), 502

    advice['model_used'] = model_used
    advice['generated_at'] = _now_cn().isoformat()

    target['transcript'] = transcript
    target['ai_advice'] = advice
    if target.get('status') == 'pending':
        target['status'] = 'follow_up' if advice.get('verdict') == 'follow_up' else 'in_progress'

    if transcript:
        full_log = list(meta.get('full_transcript') or [])
        full_log.append({
            'at': _now_cn().strftime('%H:%M:%S'),
            'item_id': item_id,
            'text': transcript[:2000],
        })
        meta['full_transcript'] = full_log[-200:]

    meta['items'] = items
    _save_session_meta(session_id, row.get('text') or meta.get('title') or '', meta)

    return jsonify({'success': True, 'advice': advice, 'item': target})


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/tts', methods=['POST'])
def meeting_host_tts(session_id):
    """大飞语音合成：优先火山引擎豆包 TTS -> Gemini 3.8 Flash 高清语音 -> browser_tts 兜底。支持管理员登录态或单场桥接令牌。"""
    auth_err = _verify_session_or_bridge_auth(session_id)
    if auth_err:
        return auth_err
    body = request.get_json() or {}
    text = str(body.get('text') or '').strip()
    if not text:
        return jsonify({'success': False, 'error': '缺朗读文本'}), 400
    text = text[:600]

    fallback_reason = ''
    if _volc_tts_configured():
        app_id = os.getenv('VOLC_TTS_APP_ID', '').strip()
        token = os.getenv('VOLC_TTS_ACCESS_TOKEN', '').strip()
        cluster = os.getenv('VOLC_TTS_CLUSTER', 'volcano_tts').strip()
        voice_type = os.getenv('VOLC_TTS_VOICE_TYPE', 'zh_male_yangguangqingnian_moon_bigtts').strip()
        speed = float(body.get('speed') or os.getenv('VOLC_TTS_SPEED', '1.05'))

        payload = {
            'app': {'appid': app_id, 'token': 'access_token', 'cluster': cluster},
            'user': {'uid': 'soai-dafei-host'},
            'audio': {
                'voice_type': voice_type,
                'encoding': 'mp3',
                'speed_ratio': speed,
                'volume_ratio': 1.0,
                'pitch_ratio': 1.0,
            },
            'request': {
                'reqid': str(uuid.uuid4()),
                'text': text,
                'text_type': 'plain',
                'operation': 'query',
            },
        }
        try:
            r = requests.post(
                'https://openspeech.bytedance.com/api/v1/tts',
                headers={'Authorization': f'Bearer;{token}', 'Content-Type': 'application/json'},
                json=payload,
                timeout=25,
            )
            data = r.json()
            if data.get('code') == 3000 and data.get('data'):
                audio_bytes = base64.b64decode(data['data'])
                return Response(
                    audio_bytes,
                    mimetype='audio/mpeg',
                    headers={
                        'X-TTS-Provider': 'doubao',
                        'Access-Control-Expose-Headers': 'X-TTS-Provider',
                    },
                )
            fallback_reason = f"豆包 TTS 返回 {data.get('code')}: {data.get('message')}"
        except Exception as e:
            fallback_reason = str(e)

    gemini_audio = _gemini_tts_audio(text)
    if gemini_audio:
        audio_bytes, mime = gemini_audio
        return Response(
            audio_bytes,
            mimetype=mime,
            headers={
                'X-TTS-Provider': 'gemini-hd',
                'Access-Control-Expose-Headers': 'X-TTS-Provider',
            },
        )

    res = {'success': True, 'provider': 'browser_tts', 'text': text}
    if fallback_reason:
        res['fallback_reason'] = fallback_reason
    return jsonify(res)


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/transcribe', methods=['POST'])
def meeting_host_transcribe(session_id):
    """云端实时语音转写（解决国内网络下 Chrome 原生 webkitSpeechRecognition 无法连接 Google 语音服务导致零反应的问题）。"""
    auth_err = _verify_session_or_bridge_auth(session_id)
    if auth_err:
        return auth_err

    audio_bytes = b''
    mime_type = 'audio/webm'
    if 'audio' in request.files:
        f = request.files['audio']
        audio_bytes = f.read() or b''
        mime_type = (f.mimetype or request.form.get('mime_type') or 'audio/webm').strip()
    else:
        body = request.get_json(silent=True) or {}
        b64 = str(body.get('audio_base64') or '').strip()
        if b64:
            try:
                audio_bytes = base64.b64decode(b64)
            except Exception:
                return jsonify({'success': False, 'error': '音频 base64 解码失败'}), 400
        mime_type = str(body.get('mime_type') or 'audio/webm').strip()

    if len(audio_bytes) < 400:
        return jsonify({'success': True, 'transcript': ''})
    if len(audio_bytes) > 15 * 1024 * 1024:
        return jsonify({'success': False, 'error': '单段音频过大'}), 413

    clean_mime = mime_type.split(';')[0].strip().lower() or 'audio/webm'
    if clean_mime == 'video/webm':
        clean_mime = 'audio/webm'
    elif clean_mime == 'video/mp4':
        clean_mime = 'audio/mp4'

    key = _gemini_api_key()
    if not key:
        return jsonify({'success': False, 'error': '未配置 GEMINI_API_KEY，无法使用云端语音识别'}), 400

    b64_audio = base64.b64encode(audio_bytes).decode('ascii')
    asr_prompt = (
        '请将这段会议现场语音精准转写为文字（中英文、型号、任务号保持原样，例如 hello、OK、PO、HVCMC、ZB-000010、IQC、张大飞 等）。'
        '只输出转写后的纯文本，不要加引号、说话人标签、时间戳或任何解释。'
        '如果音频里只有环境底噪、键盘敲击声、呼吸咳嗽声、回声或没有清晰人声，必须只输出空字符串。'
    )

    asr_models = []
    for m in (
        os.getenv('MEETING_GEMINI_ASR_MODEL', _DEFAULT_GEMINI_HYDROGEN_MODEL).strip(),
        os.getenv('MEETING_GEMINI_MODEL', _DEFAULT_GEMINI_MODEL).strip(),
    ):
        if m and m not in asr_models:
            asr_models.append(m)

    last_err = ''
    for m in asr_models:
        try:
            r = requests.post(
                f'https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent',
                headers={'x-goog-api-key': key, 'Content-Type': 'application/json'},
                json={
                    'contents': [{
                        'parts': [
                            {'inlineData': {'mimeType': clean_mime, 'data': b64_audio}},
                            {'text': asr_prompt},
                        ],
                    }],
                    'generationConfig': {
                        'temperature': 0.0,
                        'thinkingConfig': {'thinkingLevel': 'LOW', 'includeThoughts': False},
                    },
                },
                timeout=20,
            )
            if r.status_code != 200:
                last_err = f'{m} HTTP {r.status_code}: {r.text[:180]}'
                continue
            data = r.json()
            parts = (((data.get('candidates') or [{}])[0].get('content') or {}).get('parts') or [])
            texts = [str(p.get('text') or '') for p in parts if isinstance(p, dict) and not p.get('thought')]
            raw_text = ''.join(texts).strip().strip('"\'“”')
            noise_tokens = {
                '', '无', '空', '静音', '（静音）', '[静音]', '(静音)',
                'silence', '(silence)', '[silence]', '...', '…', '。',
            }
            if raw_text.lower() in noise_tokens:
                raw_text = ''
            return jsonify({'success': True, 'transcript': raw_text, 'model_used': m})
        except Exception as e:
            last_err = f'{m}: {e}'
            continue

    return jsonify({'success': False, 'error': f'云端语音转写失败：{last_err}'}), 502


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/confirm', methods=['POST'])
@require_auth
def meeting_host_confirm(session_id):
    """确认落账：写回飞书例会文档打 ✅，并同步更新 ERP harness_task 进展/负责人/截止日/状态。"""
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可操作'}), 403
    row = _load_session_row(session_id)
    if not row:
        return jsonify({'success': False, 'error': '未找到该例会会话'}), 404

    body = request.get_json() or {}
    item_id = str(body.get('item_id') or '').strip()
    conclusion = str(body.get('conclusion') or '').strip()
    new_owner = str(body.get('new_owner') or '').strip()
    new_due_date = str(body.get('new_due_date') or '').strip()
    mark_task_done = bool(body.get('mark_task_done', False))
    if not item_id or not conclusion:
        return jsonify({'success': False, 'error': '请填写 item_id 和落账结论'}), 400

    meta = dict(row.get('meta') or {})
    items = list(meta.get('items') or [])
    target = next((it for it in items if it.get('id') == item_id), None)
    if not target:
        return jsonify({'success': False, 'error': '未找到对应的清单条目'}), 404

    by = _name()
    now_str = _now_cn().strftime('%m-%d %H:%M')

    # 1. Sync ERP task
    erp_sync = {'ok': True, 'skipped': True, 'reason': '无关联 ERP 任务号'}
    tno = str(target.get('task_no') or '').strip()
    if tno:
        try:
            erp_sync = _update_erp_task_on_confirm(tno, conclusion, new_owner, new_due_date, mark_task_done, by)
        except Exception as e:
            erp_sync = {'ok': False, 'reason': str(e)}

    # 2. Writeback ✅ line to Feishu meeting doc
    owner_display = new_owner or target.get('owner') or '待指定'
    extra = []
    if new_owner:
        extra.append(f'改派：{new_owner}')
    if new_due_date:
        extra.append(f'节点：{new_due_date}')
    if mark_task_done:
        extra.append('ERP 已关单')
    extra_s = ('（' + '｜'.join(extra) + '）') if extra else ''
    doc_line = (
        f"✅ [第{target.get('index')}项"
        + (f" · {tno}" if tno else '')
        + f" · {owner_display}] {target.get('title')} → 结论：{conclusion}{extra_s}（{now_str} 大飞主持落账）"
    )
    doc_id = str(meta.get('doc_id') or _doc_id_from_url(meta.get('doc_url') or '')).strip()
    doc_sync = _append_feishu_doc_checkin(doc_id, doc_line)

    # 3. Persist item status
    target['status'] = 'done'
    target['conclusion'] = conclusion
    target['new_owner'] = new_owner
    target['new_due_date'] = new_due_date
    if new_owner:
        target['owner'] = new_owner
    if new_due_date:
        target['due_date'] = new_due_date
    target['confirmed_at'] = _now_cn().isoformat()
    target['confirmed_by'] = by
    target['erp_sync'] = erp_sync
    target['doc_sync'] = doc_sync

    meta['items'] = items
    _save_session_meta(session_id, row.get('text') or meta.get('title') or '', meta)

    return jsonify({
        'success': True,
        'item': target,
        'erp_sync': erp_sync,
        'doc_sync': doc_sync,
    })


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/bridge-token', methods=['POST'])
@require_auth
def meeting_host_bridge_token(session_id):
    """签发 12 小时有效的单场字幕桥接令牌（仅限向本场 live-think 推送飞书实时转录，不暴露主凭据）。"""
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可操作'}), 403
    row = _load_session_row(session_id)
    if not row:
        return jsonify({'success': False, 'error': '未找到该例会会话'}), 404
    token, exp = _mint_bridge_token(session_id)
    api_base = request.host_url.rstrip('/')
    payload = {
        'api_base': api_base,
        'session_id': session_id,
        'title': row.get('text') or '',
        'token': token,
        'exp': exp,
    }
    code = 'SOAI_BRIDGE:' + base64.b64encode(json.dumps(payload, ensure_ascii=False).encode('utf-8')).decode('ascii')
    return jsonify({'success': True, 'bridge_code': code, 'token': token, 'exp': exp, 'session_id': session_id})


_GEMINI_FAST_POOL = ThreadPoolExecutor(max_workers=8)


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/fast-interact', methods=['POST'])
def meeting_host_fast_interact(session_id):
    """零数据库阻塞毫秒级交互前端（Gemini 4 Hydrogen LOW）：秒接话、防复读、支持自动切下一项。"""
    auth_err = _verify_session_or_bridge_auth(session_id)
    if auth_err:
        return auth_err

    body = request.get_json() or {}
    utterance = str(body.get('utterance') or '').strip()
    is_boss_question = bool(body.get('is_boss_question', False))
    if not utterance:
        return jsonify({'success': False, 'error': '空发言'}), 400

    entry_id = str(body.get('entry_id') or f"live-{uuid.uuid4().hex[:8]}").strip()
    client_items = body.get('client_items')
    recent_turns = body.get('recent_turns') or []
    active_item = body.get('active_item')
    next_item = body.get('next_item')

    if not isinstance(client_items, list):
        row = _load_session_row(session_id)
        if not row:
            return jsonify({'success': False, 'error': '未找到该例会会话'}), 404
        meta = dict(row.get('meta') or {})
        items = list(meta.get('items') or [])
        brief_items = [
            f"#{it.get('index')} {it.get('task_no') or ''}({it.get('owner') or '待定'}|{it.get('status') or 'pending'}): {it.get('title') or ''}"
            for it in items[:24]
        ]
    else:
        brief_items = client_items[:24]

    sys_prompt = (
        '你是智子科技 AI COO 张大飞的【极速主持交互端】。你必须只用自然干脆的纯中文口语说话（严禁夹杂英文句子或念出任何JSON字段名）。\n'
        '核心主持铁律：\n'
        '1. 【严禁复读机】：先看 `recent_turns` 里大飞（`dafei_said`）刚刚已经问过什么！如果对方已经回答了刚才的问题（例如给出了时间“明天补传/下班前发”、或说“已经到客户那了/没问题/继续吧/过下一条”），**严禁把同一个问题再问第二遍**！必须立刻干脆收口确认一句，并直接点名进入 `next_item`（同时设 `advance_to_next_item=true`）！\n'
        '2. 【开场点名】：如果主持人说“开始吧/挨个点名过一下”，直接点名 `active_item` 的负责人简短开问。\n'
        '3. 【试麦/插话提问】：打招呼试音（hello/大飞在吗/能听到吗）或直接向大飞提问，简短自然回应（20~50字），`advance_to_next_item=false`。\n'
        '4. 【初次含糊汇报】：对方第一次汇报某项且没给任何日期/单据节点（如只说“还在催”），干脆追问一次准确节点（25~55字）；若已经追问过一次对方给出了大致节点，就收口记下并推进下一项！\n'
        '5. 半句话或纯杂音无需插话时：`should_speak=false`，`host_speech=""`。\n'
        '只输出合法 JSON：{"should_speak": true, "advance_to_next_item": false, "kind": "boss_answer"|"match_existing"|"new_issue"|"info_only", "summary": "25字内摘要", "host_speech": "纯中文自然口语（20~65字）"}'
    )
    usr_prompt = json.dumps({
        'is_boss_question': is_boss_question,
        'latest_utterance': utterance,
        'recent_turns_do_not_repeat': recent_turns[-6:],
        'current_active_item': active_item,
        'next_pending_item': next_item,
        'checklist_brief': brief_items,
    }, ensure_ascii=False)

    gemini_key = _gemini_api_key()
    lite_model = os.getenv('MEETING_GEMINI_LITE_MODEL', 'gemini-3.5-flash-lite').strip() or 'gemini-3.5-flash-lite'
    fast_model = os.getenv('MEETING_GEMINI_HYDROGEN_MODEL', _DEFAULT_GEMINI_HYDROGEN_MODEL).strip() or 'gemini-4-hydrogen'
    if gemini_key:
        def _call_one_fast(m_name: str):
            if time.time() < _GEMINI_MODEL_BLOCKED_UNTIL.get(m_name, 0.0):
                return None
            gen_cfg: dict = {
                'temperature': 0.2,
                'maxOutputTokens': 360,
                'responseMimeType': 'application/json',
            }
            if m_name.startswith('gemini-4'):
                gen_cfg['thinkingConfig'] = {'thinkingLevel': 'LOW', 'includeThoughts': False}
            req_body = {
                'systemInstruction': {'parts': [{'text': sys_prompt}]},
                'contents': [{'role': 'user', 'parts': [{'text': usr_prompt}]}],
                'generationConfig': gen_cfg,
            }
            resp = _http().post(
                f'https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent',
                headers={'x-goog-api-key': gemini_key, 'Content-Type': 'application/json'},
                json=req_body,
                timeout=5,
            )
            if resp.status_code == 200:
                data = resp.json()
                parts = (((data.get('candidates') or [{}])[0].get('content') or {}).get('parts') or [])
                raw_txt = ''.join(p.get('text', '') for p in parts if not p.get('thought'))
                fast_obj = _parse_json_reply(raw_txt)
                clean_speech = _sanitize_host_speech(fast_obj.get('host_speech'))
                if clean_speech or fast_obj.get('should_speak') is False:
                    return m_name, fast_obj, clean_speech
            if _is_gemini_quota_or_exhausted(resp.status_code, resp.text):
                cooldown_s = 300 if resp.status_code == 402 else (45 if resp.status_code == 503 else 120)
                _GEMINI_MODEL_BLOCKED_UNTIL[m_name] = time.time() + cooldown_s
            return None

        # Hedged race: launch ultra-stable gemini-3.5-flash-lite immediately; if >0.7s, race gemini-4-hydrogen alongside it!
        f_primary = _GEMINI_FAST_POOL.submit(_call_one_fast, lite_model)
        done_first, _ = futures_wait([f_primary], timeout=0.7)
        winner = None
        if done_first:
            try:
                winner = f_primary.result()
            except Exception:
                winner = None
        if not winner:
            f_backup = _GEMINI_FAST_POOL.submit(_call_one_fast, fast_model)
            pending = {f for f in (f_primary, f_backup) if not f.done()}
            if not pending:
                for f in (f_primary, f_backup):
                    try:
                        res = f.result()
                        if res:
                            winner = res
                            break
                    except Exception:
                        pass
            while pending and not winner:
                done_set, pending = futures_wait(pending, timeout=4.8, return_when=FIRST_COMPLETED)
                if not done_set:
                    break
                for f in done_set:
                    try:
                        res = f.result()
                        if res:
                            winner = res
                            break
                    except Exception:
                        pass

        if winner:
            won_model, fast_obj, clean_speech = winner
            return jsonify({
                'success': True,
                'entry_id': entry_id,
                'model_used': f'fast:{won_model}',
                'fast': {
                    'should_speak': bool(fast_obj.get('should_speak', bool(clean_speech))) and bool(clean_speech),
                    'advance_to_next_item': bool(fast_obj.get('advance_to_next_item', False)),
                    'kind': fast_obj.get('kind') or 'boss_answer',
                    'summary': fast_obj.get('summary') or '',
                    'host_speech': clean_speech,
                },
            })

    thought, model_used = _call_host_llm('deepseek', sys_prompt, usr_prompt)
    clean_speech = _sanitize_host_speech(thought.get('host_speech'))
    return jsonify({
        'success': True,
        'entry_id': entry_id,
        'model_used': model_used,
        'fast': {
            'should_speak': bool(thought.get('should_speak', bool(clean_speech))) and bool(clean_speech),
            'advance_to_next_item': bool(thought.get('advance_to_next_item', False)),
            'kind': thought.get('kind') or 'boss_answer',
            'summary': thought.get('summary') or '',
            'host_speech': clean_speech,
        },
    })


def _persist_converse_turn(
    session_id: str,
    entry: dict,
    utterance: str,
    spoken_text: str,
    is_boss_question: bool,
    focus_item_id: str,
    resolved_item_id: str,
    skip_ids: list[str],
    suggested_owner: str,
    suggested_conclusion: str,
):
    try:
        row = _load_session_row(session_id)
        if not row:
            return
        meta = dict(row.get('meta') or {})
        items = list(meta.get('items') or [])
        skip_set = {str(x).strip() for x in (skip_ids or []) if str(x).strip()}
        target_update_id = resolved_item_id or focus_item_id
        if skip_set or suggested_owner or suggested_conclusion:
            for it in items:
                iid = str(it.get('id') or '')
                if iid in skip_set and it.get('status') != 'done':
                    it['status'] = 'skipped'
                if iid == target_update_id and it.get('status') != 'done':
                    if suggested_owner:
                        it['new_owner'] = suggested_owner
                    if suggested_conclusion:
                        it['conclusion'] = suggested_conclusion
            meta['items'] = items

        full_log = list(meta.get('full_transcript') or [])
        full_log.append({
            'at': entry['at'],
            'item_id': focus_item_id,
            'speaker': '主持人/提问' if is_boss_question else '现场发言',
            'text': utterance[:2000],
        })
        if spoken_text:
            full_log.append({
                'at': entry['at'],
                'item_id': focus_item_id,
                'speaker': '张大飞(主持)',
                'text': spoken_text[:800],
            })
        meta['full_transcript'] = full_log[-250:]

        live_feed = [e for e in (meta.get('live_feed') or []) if e.get('id') != entry['id']]
        live_feed.insert(0, entry)
        meta['live_feed'] = live_feed[:60]
        _save_session_meta(session_id, row.get('text') or meta.get('title') or '', meta)
    except Exception:
        pass


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/converse', methods=['POST'])
def meeting_host_converse_stream(session_id):
    """单脑多轮流式对话主持接口（SSE）：边流式生成纯自然口语边分句朗读，杜绝嘴脑分裂、支持批量跳项与责任人纠偏追问。"""
    from flask import stream_with_context

    auth_err = _verify_session_or_bridge_auth(session_id)
    if auth_err:
        return auth_err

    body = request.get_json() or {}
    utterance = str(body.get('utterance') or '').strip()
    if not utterance:
        return jsonify({'success': False, 'error': '空发言'}), 400

    entry_id = str(body.get('entry_id') or f'live-{uuid.uuid4().hex[:8]}').strip()
    active_item_id = str(body.get('active_item_id') or '').strip()
    is_boss_question = bool(body.get('is_boss_question', False))
    bridge_hdr = (request.headers.get('X-Meeting-Bridge-Token') or '').strip()
    from_bridge = bool(bridge_hdr) and (request.headers.get('X-Client-Origin') != 'web-ui')

    bare = re.sub(r'[\s，。！？、,.!?~～…]+', '', utterance)
    if not is_boss_question and bare in {'', '嗯', '啊', '哦', '呃', '额', '可', '喂', '诶', '唉'}:
        def _trivial_gen():
            yield 'data: ' + json.dumps({'type': 'silent'}, ensure_ascii=False) + '\n\n'
        return Response(
            _trivial_gen(),
            mimetype='text/event-stream',
            headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'},
        )

    client_items = body.get('client_items')
    if isinstance(client_items, list) and client_items:
        agenda_view = client_items[:28]
    else:
        row = _load_session_row(session_id)
        if not row:
            return jsonify({'success': False, 'error': '未找到该例会会话'}), 404
        meta = dict(row.get('meta') or {})
        agenda_view = [
            {
                'id': it.get('id'),
                'index': it.get('index'),
                'task_no': it.get('task_no'),
                'owner': it.get('owner'),
                'status': it.get('status'),
                'title': it.get('title'),
                'cheat_sheet': (it.get('cheat_sheet') or '')[:140],
            }
            for it in (meta.get('items') or [])[:28]
        ]

    agenda_text_blob = json.dumps(agenda_view, ensure_ascii=False)
    extra_erp = {}
    if re.search(r'T-\d{8}-\d+|QI-\d{8}-\d+|Z[ZLFYB]-[A-Z0-9]{5,12}', utterance, re.I):
        mentioned_codes = re.findall(r'T-\d{8}-\d+|QI-\d{8}-\d+|Z[ZLFYB]-[A-Z0-9]{5,12}', utterance.upper())
        if any(c not in agenda_text_blob for c in mentioned_codes):
            try:
                extra_erp = _live_erp_lookup(utterance)
            except Exception:
                extra_erp = {}

    raw_conv = body.get('conversation') or []
    conv_turns: list[dict] = []
    for turn in raw_conv[-16:]:
        if not isinstance(turn, dict):
            continue
        role = 'assistant' if turn.get('role') == 'assistant' else 'user'
        txt = str(turn.get('content') or '').strip()
        if not txt:
            continue
        if conv_turns and conv_turns[-1]['role'] == role:
            conv_turns[-1]['content'] += '\n' + txt
        else:
            conv_turns.append({'role': role, 'content': txt})
    user_msg = f'【主持人现场插话】{utterance}' if is_boss_question else utterance
    if conv_turns and conv_turns[-1]['role'] == 'user':
        conv_turns[-1]['content'] += '\n' + user_msg
    else:
        conv_turns.append({'role': 'user', 'content': user_msg})

    sys_prompt = (
        '你是智子科技（SOAI）的 COO 张大飞，正坐在会议室里和老板及各部门负责人面对面开周会。\n'
        '请像一位干练、懂业务、反应快、有分寸的真人高管一样自然对话，严格遵守：\n'
        '1. 【像真人一样简短自然】：每次开口控制在 1～3 句短话（20～65字），有来有往，严禁像机器人念稿一样背诵长串英文字母进仓号/快递单号（用“尾号0014那票”、“乐马6个短少那单”简称即可）。你是张大飞本人，回应主持人/老板时自然说“好 / 明白 / 行”，严禁把对方称呼为“大飞”！\n'
        '2. 【听懂现场调度与批量跳项】：\n'
        '   - 如果现场说“把这几项/某人的先跳过，叫他上来再说”，干脆应下，把那些条目的 id 全部放进 `skip_item_ids`，同时把 `focus_item_id` 切到下一位在场负责人的第一条 `pending` 议题并顺势点名开问！\n'
        '   - 如果说“先看第X项 / 先聊某件事”，把 `focus_item_id` 切过去。\n'
        '3. 【责任人报错/争议必追问，绝不糊涂翻篇】：\n'
        '   - 如果有人说“这个不是他负责的 / 责任人写错了 / 搞错了”，**绝对不能直接翻篇跳过**！必须立刻追问一句：“行，归属标错了是吧？那这项现在实际归谁盯？给我个人名我记下来改派。”\n'
        '   - 等对方说出新负责人姓名后，确认“好，记下改归XX负责”（填入 `suggested_owner`），再顺势问这项进度或进入下一条。\n'
        '4. 【已答复绝不复读，干脆收口推进】：\n'
        '   - 看清多轮对话上下文！如果我上一句刚问过某项，对方已经给出了时间节点/处理结果（如“明天中午补传”、“已经到客户那了”、“没问题过下一条”），简短确认记下（填入 `suggested_conclusion`），立刻切入下一条未过议题（更新 `focus_item_id`），严禁把同一个问题再问第二遍！\n'
        '5. 【无关场外杂音自动静默】：\n'
        '   - 如果只是借打火机、倒水、试麦杂音或同事间无关碎语，第一行直接只输出 `[SILENT]`，不要插嘴。\n\n'
        '【输出格式（严格两段式，中间用 <<<META>>> 分隔，第一段只写大飞开口说的纯中文口语，绝不写任何 JSON、花括号或代码块）】：\n'
        '示例1（现场批量跳项并顺势追问下一位）：\n'
        '好，王工不在那他这两项先跳过，叫他上来再补。咱们先看第3项客户A胶带包偏，李工你这边管控文件落地到哪一步了？\n'
        '<<<META>>>\n'
        '{"silent":false,"kind":"match_existing","focus_item_id":"item-3","skip_item_ids":["item-1","item-2"],"summary":"暂跳王工两项，追问第3项客户A胶带管控文件","erp_fact_check":"","suggested_owner":"","suggested_conclusion":"","follow_up_questions":[]}\n\n'
        '示例2（有人说责任人标错时绝不跳过，当场追问实际负责人）：\n'
        '行，归属标错了是吧？那客户A胶带这项现在实际归谁盯？给我个人名我记下来改派。\n'
        '<<<META>>>\n'
        '{"silent":false,"kind":"match_existing","focus_item_id":"item-3","skip_item_ids":[],"summary":"核实第3项实际负责人以便改派","erp_fact_check":"","suggested_owner":"","suggested_conclusion":"","follow_up_questions":["客户A胶带包偏实际负责人是谁？"]}\n\n'
        '示例3（借打火机/倒水等无关场外碎语，直接静默）：\n'
        '[SILENT]\n\n'
        f'【本场周会核对清单（当前聚焦：{active_item_id}）】：\n'
        + agenda_text_blob
        + (f'\n【补充ERP实时核查】：{json.dumps(extra_erp, ensure_ascii=False)}' if extra_erp else '')
    )

    def _sse_pack(payload: dict) -> str:
        return 'data: ' + json.dumps(payload, ensure_ascii=False) + '\n\n'

    def _iter_model_tokens():
        gemini_key = _gemini_api_key()
        gemini_cands = [
            os.getenv('MEETING_CONVERSE_MODEL', 'gemini-3-flash-preview').strip() or 'gemini-3-flash-preview',
            'gemini-flash-lite-latest',
            _DEFAULT_GEMINI_HYDROGEN_MODEL,
        ]
        if gemini_key:
            g_contents = [
                {'role': 'model' if t['role'] == 'assistant' else 'user', 'parts': [{'text': t['content']}]}
                for t in conv_turns
            ]
            for gm in gemini_cands:
                if time.time() < _GEMINI_MODEL_BLOCKED_UNTIL.get(gm, 0.0):
                    continue
                gen_cfg: dict = {'temperature': 0.3, 'maxOutputTokens': 900}
                gm_low = gm.lower()
                if 'gemini-3' in gm_low or 'gemini-4' in gm_low:
                    gen_cfg['thinkingConfig'] = {'thinkingLevel': 'LOW', 'includeThoughts': False}
                elif '2.5' in gm_low or 'flash-lite' in gm_low:
                    gen_cfg['thinkingConfig'] = {'thinkingBudget': 0}
                try:
                    with _http().post(
                        f'https://generativelanguage.googleapis.com/v1beta/models/{gm}:streamGenerateContent?alt=sse',
                        headers={'x-goog-api-key': gemini_key, 'Content-Type': 'application/json'},
                        json={
                            'systemInstruction': {'parts': [{'text': sys_prompt}]},
                            'contents': g_contents,
                            'generationConfig': gen_cfg,
                        },
                        stream=True,
                        timeout=(3.0, 10.0),
                    ) as resp:
                        if resp.status_code != 200:
                            body_err = resp.text[:200]
                            if _is_gemini_quota_or_exhausted(resp.status_code, body_err):
                                _GEMINI_MODEL_BLOCKED_UNTIL[gm] = time.time() + (300 if resp.status_code == 402 else 45)
                            continue
                        got_any = False
                        for raw_line in resp.iter_lines(decode_unicode=False):
                            if not raw_line:
                                continue
                            line = raw_line.decode('utf-8', errors='replace')
                            if not line.startswith('data:'):
                                continue
                            raw_chunk = line[5:].strip()
                            if not raw_chunk or raw_chunk == '[DONE]':
                                continue
                            try:
                                obj = json.loads(raw_chunk)
                                parts = (((obj.get('candidates') or [{}])[0].get('content') or {}).get('parts') or [])
                                for p in parts:
                                    if not p.get('thought') and p.get('text'):
                                        got_any = True
                                        yield gm, str(p['text'])
                            except Exception:
                                continue
                        if got_any:
                            return
                except Exception:
                    _TLS_HTTP.session = None
                    continue

        ds_key = (os.getenv('DEEPSEEK_API_KEY') or '').strip()
        if ds_key:
            ds_model = os.getenv('MEETING_DEEPSEEK_MODEL', _DEFAULT_DEEPSEEK_MODEL)
            ds_msgs = [{'role': 'system', 'content': sys_prompt}] + conv_turns
            with _http().post(
                'https://api.deepseek.com/chat/completions',
                headers={'Authorization': f'Bearer {ds_key}', 'Content-Type': 'application/json'},
                json={'model': ds_model, 'stream': True, 'temperature': 0.3, 'max_tokens': 700, 'messages': ds_msgs},
                stream=True,
                timeout=(4.0, 15.0),
            ) as resp:
                resp.raise_for_status()
                for raw_line in resp.iter_lines(decode_unicode=False):
                    if not raw_line:
                        continue
                    line = raw_line.decode('utf-8', errors='replace')
                    if not line.startswith('data:'):
                        continue
                    raw_chunk = line[5:].strip()
                    if not raw_chunk or raw_chunk == '[DONE]':
                        break
                    try:
                        obj = json.loads(raw_chunk)
                        delta = (((obj.get('choices') or [{}])[0].get('delta') or {}).get('content') or '')
                        if delta:
                            yield f'deepseek:{ds_model}', str(delta)
                    except Exception:
                        continue

    def _find_meta_boundary(buf: str) -> int:
        """定位口语正文与元数据的分界位置：支持 <<<META>>>、``` 代码块或直接出现的 JSON 左花括号 '{'。"""
        candidates = []
        for pat in ('<<<META>>>', '<<META>>', '<META>', '```'):
            pos = buf.find(pat)
            if pos >= 0:
                candidates.append(pos)
        brace_pos = buf.find('{')
        if brace_pos >= 0:
            candidates.append(brace_pos)
        return min(candidates) if candidates else -1

    def _generate():
        full_buf = ''
        emitted_len = 0
        in_meta = False
        is_silent = False
        used_model = 'fast'

        try:
            for m_label, tok in _iter_model_tokens():
                used_model = m_label
                full_buf += tok
                if is_silent:
                    continue
                stripped_lead = full_buf.lstrip()
                if stripped_lead.startswith('[SILENT]'):
                    is_silent = True
                    yield _sse_pack({'type': 'silent'})
                    continue
                if len(stripped_lead) < 8 and '[SILENT]'.startswith(stripped_lead):
                    continue
                if not in_meta:
                    b_idx = _find_meta_boundary(full_buf)
                    if b_idx >= 0:
                        in_meta = True
                        speech_part = full_buf[:b_idx]
                        if len(speech_part) > emitted_len:
                            delta_out = speech_part[emitted_len:]
                            emitted_len = len(speech_part)
                            if delta_out:
                                yield _sse_pack({'type': 'speech_delta', 'delta': delta_out})
                    else:
                        # 暂留末尾可能构成 <<<META>>> 或 ``` 的前导符号，杜绝半截标记漏进语音流
                        safe_end = len(full_buf)
                        while safe_end > emitted_len and full_buf[safe_end - 1] in ('<', '`'):
                            safe_end -= 1
                        if safe_end > emitted_len:
                            delta_out = full_buf[emitted_len:safe_end]
                            emitted_len = safe_end
                            if delta_out:
                                yield _sse_pack({'type': 'speech_delta', 'delta': delta_out})
        except Exception as e:
            yield _sse_pack({'type': 'error', 'error': f'语音对话流异常：{e}'})
            return

        if is_silent:
            return

        if not full_buf.strip():
            yield _sse_pack({'type': 'error', 'error': '语音对话模型暂未返回内容，请重试'})
            return

        b_final = _find_meta_boundary(full_buf)
        if b_final >= 0:
            speech_raw = full_buf[:b_final]
            meta_tail = full_buf[b_final:]
            meta_tail = re.sub(r'^(?:<<<META>>>|<<META>>|<META>)\s*', '', meta_tail)
        else:
            speech_raw, meta_tail = full_buf, ''

        meta_obj = _parse_json_reply(meta_tail) if meta_tail.strip() else {}
        clean_speech = _sanitize_host_speech(speech_raw.replace('[SILENT]', '').strip())
        if not clean_speech and isinstance(meta_obj, dict):
            clean_speech = _sanitize_host_speech(meta_obj.get('host_speech') or meta_obj.get('speech') or '')
            if clean_speech and emitted_len == 0:
                yield _sse_pack({'type': 'speech_delta', 'delta': clean_speech})
        elif not in_meta and len(speech_raw) > emitted_len:
            rem = speech_raw[emitted_len:]
            if rem.strip():
                yield _sse_pack({'type': 'speech_delta', 'delta': rem})
        if meta_obj.get('silent') is True or (not clean_speech and meta_obj.get('kind') == 'info_only'):
            yield _sse_pack({'type': 'silent'})
            return

        focus_id = str(meta_obj.get('focus_item_id') or active_item_id or '').strip()
        skip_ids = [str(x).strip() for x in (meta_obj.get('skip_item_ids') or []) if str(x).strip()]
        sug_owner = str(meta_obj.get('suggested_owner') or '').strip()
        sug_conc = str(meta_obj.get('suggested_conclusion') or '').strip()
        resolved_id = str(meta_obj.get('resolved_item_id') or '').strip()
        if not resolved_id and (sug_owner or sug_conc):
            resolved_id = active_item_id if (active_item_id and focus_id != active_item_id) else focus_id

        matched_label = ''
        for it in agenda_view:
            if isinstance(it, dict) and str(it.get('id') or '') == focus_id:
                matched_label = f"#{it.get('index')} {str(it.get('title') or '')[:16]}"
                break

        thought = {
            'kind': meta_obj.get('kind') or ('boss_answer' if is_boss_question else 'match_existing'),
            'matched_item_id': focus_id,
            'matched_item_label': matched_label,
            'urgency': meta_obj.get('urgency') or 'normal',
            'summary': str(meta_obj.get('summary') or '')[:80],
            'erp_fact_check': str(meta_obj.get('erp_fact_check') or '')[:300],
            'host_speech': clean_speech,
            'follow_up_questions': [str(q) for q in (meta_obj.get('follow_up_questions') or [])[:3] if str(q).strip()],
            'suggested_new_item': meta_obj.get('suggested_new_item') if isinstance(meta_obj.get('suggested_new_item'), dict) else None,
        }
        entry = {
            'id': entry_id,
            'at': _now_cn().strftime('%H:%M:%S'),
            'utterance': utterance[:2000],
            'is_boss_question': is_boss_question,
            'from_bridge': from_bridge,
            'model_used': used_model,
            'thought': thought,
        }

        _GEMINI_FAST_POOL.submit(
            _persist_converse_turn,
            session_id,
            entry,
            utterance,
            clean_speech,
            is_boss_question,
            focus_id,
            resolved_id,
            skip_ids,
            sug_owner,
            sug_conc,
        )

        yield _sse_pack({
            'type': 'done',
            'entry': entry,
            'focus_item_id': focus_id,
            'resolved_item_id': resolved_id,
            'skip_item_ids': skip_ids,
            'suggested_owner': sug_owner,
            'suggested_conclusion': sug_conc,
        })

    return Response(
        stream_with_context(_generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'},
    )


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/live-think', methods=['POST'])
def meeting_host_live_think(session_id):
    """自由汇报 / 突发新信息即时思考：支持 ERP 管理员登录态，也支持 Chrome 飞书字幕插件单场桥接令牌。"""
    auth_err = _verify_session_or_bridge_auth(session_id)
    if auth_err:
        return auth_err
    row = _load_session_row(session_id)
    if not row:
        return jsonify({'success': False, 'error': '未找到该例会会话'}), 404

    body = request.get_json() or {}
    utterance = str(body.get('utterance') or '').strip()
    provider = str(body.get('model') or '').strip().lower()
    active_item_id = str(body.get('active_item_id') or '').strip()
    is_boss_question = bool(body.get('is_boss_question', False))
    if not utterance:
        return jsonify({'success': False, 'error': '请提供刚听到的汇报内容或现场提问'}), 400

    meta = dict(row.get('meta') or {})
    items = list(meta.get('items') or [])
    compact_items = [
        {
            'id': it.get('id'),
            'index': it.get('index'),
            'group': it.get('group'),
            'task_no': it.get('task_no'),
            'owner': it.get('owner'),
            'status': it.get('status'),
            'title': it.get('title'),
            'cheat_sheet': (it.get('cheat_sheet') or '')[:160],
        }
        for it in items
    ]
    recent_log = (meta.get('full_transcript') or [])[-12:]
    erp_facts = _live_erp_lookup(utterance)

    system_prompt = (
        '你是智子科技（SOAI）的 AI COO 张大飞，正在实时主持公司周会，会议经常出现自由汇报、跨议题跳转和计划外的突发新信息。\n'
        '你的核心职责：第一时间听懂刚冒出来的新信息，快速对照全会清单、前文记录（含“张大飞(已问)”）与 ERP 实时事实进行独立思考：\n'
        '1. 【严禁复读机】：查看 `recent_meeting_transcript` 中“张大飞(已问)”刚问过的话！对方已经正面回答过的事项或明确说“继续/下一条”时，严禁再把同一个问题问第二遍，直接给精炼落账建议并推进下一项；\n'
        '2. 如果这段汇报对应清单里的某一项（即使主持人当前没点中那一项），请精准匹配 `matched_item_id`，给出犀利追问或过关建议；\n'
        '3. 如果冒出了清单里没有的新异常、新缺料、新客户要求、新交期变动或权责争议，请立刻判为 `new_issue`，指出业务风险，给出当场追问话术，并生成可直接建任务的 `suggested_new_item`；\n'
        '4. 如果是打招呼/试音测试（如 hello、你好、大飞在吗、能听到吗）、直接点名叫“大飞”、或老板/主持人向你提问核数（含 `is_boss_question=true`），一律判为 `boss_answer`，用干脆自然的大飞纯中文口语在 `host_speech` 直接回应；\n'
        '5. 仅当纯背景杂音或半句话无需插话时，判为 `info_only` 并将 `host_speech` 设为空字符串 `""`。\n'
        '必须只输出合法 JSON（`host_speech` 只能是纯中文自然口语，严禁含 JSON 代码或整句英文），字段固定为：\n'
        '{\n'
        '  "kind": "match_existing" | "new_issue" | "boss_answer" | "info_only",\n'
        '  "matched_item_id": "命中已有清单的 item id（如 item-9），否则空字符串",\n'
        '  "matched_item_label": "如 #9 乐马两起短少，否则空字符串",\n'
        '  "urgency": "high" | "normal",\n'
        '  "summary": "不超过50字，提炼刚听到的关键新事实或风险",\n'
        '  "erp_fact_check": "结合 ERP 实时数据核出的关键事实或矛盾点（无则空字符串）",\n'
        '  "host_speech": "大飞立刻可开口说的话（自然中文口语，40~110字，直接点名追问或回答）",\n'
        '  "follow_up_questions": ["具体追问1", "具体追问2"],\n'
        '  "suggested_new_item": null 或 {\n'
        '    "title": "新议题标题（不超过40字）",\n'
        '    "owner": "建议负责人姓名或待指定",\n'
        '    "dept": "purchase|quality|rd|delivery|operations|other",\n'
        '    "due_date": "YYYY-MM-DD 或空字符串",\n'
        '    "cheat_sheet": "新情况背景与必须落实的核验硬指标",\n'
        '    "opening_question": "大飞针对该新议题的追问"\n'
        '  }\n'
        '}'
    )

    user_prompt = json.dumps({
        'today_bjt': _now_cn().strftime('%Y-%m-%d %H:%M'),
        'is_boss_question': is_boss_question,
        'currently_selected_item_id': active_item_id,
        'latest_utterance': utterance,
        'recent_meeting_transcript': recent_log,
        'checklist_items': compact_items,
        'live_erp_facts': erp_facts,
    }, ensure_ascii=False)

    try:
        thought, model_used = _call_host_llm(provider, system_prompt, user_prompt)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        return jsonify({'success': False, 'error': f'即时思考模型调用失败：{e}'}), 502

    entry_id = str(body.get('entry_id') or '').strip() or f'live-{uuid.uuid4().hex[:8]}'
    bridge_hdr = (request.headers.get('X-Meeting-Bridge-Token') or '').strip()
    from_bridge = bool(bridge_hdr) and (request.headers.get('X-Client-Origin') != 'web-ui')
    fast_spoken = _sanitize_host_speech(body.get('fast_speech') or '')
    thought['host_speech'] = _sanitize_host_speech(thought.get('host_speech') or '')
    entry = {
        'id': entry_id,
        'at': _now_cn().strftime('%H:%M:%S'),
        'utterance': utterance[:2000],
        'is_boss_question': is_boss_question,
        'from_bridge': from_bridge,
        'model_used': model_used,
        'thought': thought,
    }

    full_log = list(meta.get('full_transcript') or [])
    full_log.append({
        'at': entry['at'],
        'item_id': thought.get('matched_item_id') or active_item_id or '',
        'speaker': '主持人/提问' if is_boss_question else '会中汇报',
        'text': utterance[:2000],
    })
    spoken_record = fast_spoken or thought.get('host_speech') or ''
    if spoken_record:
        full_log.append({
            'at': entry['at'],
            'item_id': thought.get('matched_item_id') or active_item_id or '',
            'speaker': '张大飞(已问)',
            'text': spoken_record[:600],
        })
    meta['full_transcript'] = full_log[-250:]

    live_feed = list(meta.get('live_feed') or [])
    live_feed.insert(0, entry)
    meta['live_feed'] = live_feed[:60]

    _save_session_meta(session_id, row.get('text') or meta.get('title') or '', meta)
    return jsonify({'success': True, 'entry': entry})


@meeting_host_bp.route('/api/erp/coo/meeting-host/sessions/<session_id>/items', methods=['POST'])
@require_auth
def meeting_host_add_item(session_id):
    """会中突发新情况一键加入本次例会清单，并可选同步在 ERP 建立正式开放任务。"""
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可操作'}), 403
    row = _load_session_row(session_id)
    if not row:
        return jsonify({'success': False, 'error': '未找到该例会会话'}), 404

    body = request.get_json() or {}
    title = str(body.get('title') or '').strip()
    if not title:
        return jsonify({'success': False, 'error': '请填写新议题标题'}), 400
    owner = str(body.get('owner') or '待指定').strip()
    dept = str(body.get('dept') or 'other').strip()
    due_date = str(body.get('due_date') or '').strip() or None
    cheat_sheet = str(body.get('cheat_sheet') or '').strip() or f'会中突发新增议题：{title}。必问硬指标：负责人、确切节点与验证依据。'
    opening_question = str(body.get('opening_question') or '').strip() or f'{owner}，刚才提到的「{title}」具体怎么推进、什么时候给结果？'
    create_erp_task = bool(body.get('create_erp_task', True))

    task_no = ''
    erp_created = None
    if create_erp_task:
        try:
            from harness_api import task_add
            created = task_add(
                title=title[:120],
                owner=None if owner in ('', '待指定', '待定') else owner,
                dept=dept if dept in ('purchase', 'quality', 'rd', 'delivery', 'sales', 'production', 'finance', 'operations', 'other') else 'other',
                detail=f'事项归属：系统\n【{_now_cn().strftime("%m-%d %H:%M")} 周会突发新增】{cheat_sheet}',
                due_date=due_date if (due_date and re.fullmatch(r'\d{4}-\d{2}-\d{2}', due_date)) else None,
                priority=1,
                source='meeting',
                created_by=_name(),
                status='open',
            )
            task_no = (created or {}).get('task_no') or ''
            erp_created = {'ok': True, 'task_no': task_no, 'reused': bool((created or {}).get('reused'))}
        except Exception as e:
            erp_created = {'ok': False, 'reason': str(e)}

    meta = dict(row.get('meta') or {})
    items = list(meta.get('items') or [])
    idx = len(items) + 1
    new_item = {
        'id': f'item-{idx}-{uuid.uuid4().hex[:4]}',
        'index': idx,
        'group': '🆕 会中突发新增',
        'task_no': task_no,
        'title': title,
        'owner': owner,
        'due_date': due_date or '',
        'priority': 1,
        'status': 'in_progress',
        'cheat_sheet': cheat_sheet,
        'opening_question': opening_question,
        'transcript': str(body.get('transcript') or '').strip(),
        'ai_advice': None,
        'conclusion': '',
        'new_owner': '',
        'new_due_date': '',
        'confirmed_at': None,
        'confirmed_by': None,
        'erp_sync': erp_created,
        'doc_sync': None,
    }
    items.append(new_item)
    meta['items'] = items
    _save_session_meta(session_id, row.get('text') or meta.get('title') or '', meta)

    return jsonify({'success': True, 'item': new_item, 'erp_created': erp_created})
