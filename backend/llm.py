# -*- coding: utf-8 -*-
"""后端调大模型的唯一入口:DeepSeek(OpenAI 兼容接口)。Anthropic 已不再使用。

和 coo/llm.py 同一套约定(那边注释里有实测结论):
- 模型名不写死,用环境变量覆盖:
    DEEPSEEK_MODEL         默认 deepseek-v4-pro   (日报、提炼、对话)
    DEEPSEEK_FAST_MODEL    默认 deepseek-flash
    DEEPSEEK_VISION_MODEL  默认 deepseek-flash    (看图)
  老名字 deepseek-chat 已不在模型列表里,随时可能停,别再用。
- 生成类任务(日报/摘要/JSON 提炼/看图/单轮工具调用)一律关掉 thinking:
  thinking 会吃掉 max_tokens 预算,输出可能是空的。开关只认 {"thinking": {"type": "disabled"}}。
- 密钥 DEEPSEEK_API_KEY(兼容 DEEPSEEK_KEY),地址 DEEPSEEK_BASE(默认 https://api.deepseek.com)。
- 报错只带分类和 HTTP 状态码,不带供应商返回的正文(可能含账户信息)。
"""
import base64
import json
import os
import time
from types import SimpleNamespace

import requests

DEFAULT_MODEL = 'deepseek-v4-pro'
DEFAULT_FAST_MODEL = 'deepseek-flash'
DEFAULT_VISION_MODEL = 'deepseek-flash'


class LLMError(RuntimeError):
    """kind: config / auth / balance / rate / network / error"""

    def __init__(self, message, kind='error', status=None):
        super().__init__(message)
        self.kind = kind
        self.status = status


def api_key(required=True):
    k = (os.getenv('DEEPSEEK_API_KEY') or os.getenv('DEEPSEEK_KEY') or '').strip()
    if not k and required:
        raise LLMError('DEEPSEEK_API_KEY 未配置', kind='config')
    return k


def configured():
    return bool(api_key(required=False))


def model_name(kind='main'):
    if kind == 'vision':
        return os.getenv('DEEPSEEK_VISION_MODEL') or DEFAULT_VISION_MODEL
    if kind == 'fast':
        return os.getenv('DEEPSEEK_FAST_MODEL') or DEFAULT_FAST_MODEL
    return os.getenv('DEEPSEEK_MODEL') or DEFAULT_MODEL


def _base():
    return (os.getenv('DEEPSEEK_BASE') or 'https://api.deepseek.com').rstrip('/')


def _tool(t):
    """Anthropic 风格 {'name','description','input_schema'} → OpenAI/DeepSeek 风格;已是新格式的原样返回"""
    if t.get('type') == 'function':
        return t
    return {'type': 'function', 'function': {'name': t['name'], 'description': t.get('description', ''),
                                             'parameters': t.get('input_schema') or {'type': 'object', 'properties': {}}}}


def _post(body, timeout, retries):
    key = api_key()
    last = None
    for i in range(retries + 1):
        try:
            r = requests.post(_base() + '/chat/completions',
                              headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'},
                              data=json.dumps(body, ensure_ascii=False).encode('utf-8'), timeout=timeout)
        except requests.RequestException as e:
            last = LLMError(f'DeepSeek 连接失败: {type(e).__name__}', kind='network')
        else:
            if r.status_code == 200:
                try:
                    j = r.json()
                except ValueError:
                    raise LLMError('DeepSeek 返回的不是 JSON', kind='error', status=200)
                if j.get('choices'):
                    return j
                raise LLMError('DeepSeek 返回里没有结果', kind='error', status=200)
            kind = {401: 'auth', 402: 'balance', 429: 'rate'}.get(r.status_code, 'error')
            last = LLMError(f'DeepSeek HTTP {r.status_code}', kind=kind, status=r.status_code)
            if r.status_code not in (429, 500, 502, 503, 504):
                raise last
        if i < retries:
            time.sleep(min(2 ** i, 8))
    raise last


def _normalize(messages):
    """丢掉空消息,把连续同角色的纯文本消息合并成一条(历史里只调了工具、没回文字的轮次会留下连续的 user)"""
    out = []
    for m in messages:
        c = m.get('content')
        if c is None or (isinstance(c, str) and not c.strip()):
            continue
        if out and out[-1]['role'] == m['role'] and isinstance(c, str) and isinstance(out[-1]['content'], str):
            out[-1] = {'role': m['role'], 'content': out[-1]['content'] + '\n\n' + c}
        else:
            out.append({'role': m['role'], 'content': c})
    return out


def chat(messages, *, system=None, model=None, max_tokens=1500, tools=None, temperature=None,
         json_mode=False, thinking=False, timeout=120, retries=2):
    """一次对话补全。
    messages:[{'role': 'user'|'assistant', 'content': str 或 [内容块]}](不含 system)
    tools:Anthropic 或 OpenAI 格式都行,自动转换
    返回 {'text', 'tool_calls': [{'name', 'input'}], 'model', 'finish_reason', 'usage': {...}}"""
    body = {'model': model or model_name(), 'max_tokens': max_tokens,
            'messages': ([{'role': 'system', 'content': system}] if system else []) + _normalize(messages),
            'thinking': {'type': 'enabled' if thinking else 'disabled'}}
    if temperature is not None:
        body['temperature'] = temperature
    if json_mode:
        body['response_format'] = {'type': 'json_object'}
    if tools:
        body['tools'] = [_tool(t) for t in tools]
    j = _post(body, timeout, retries)
    choice = j['choices'][0]
    msg = choice.get('message') or {}
    calls = []
    for c in msg.get('tool_calls') or []:
        fn = c.get('function') or {}
        try:
            args = json.loads(fn.get('arguments') or '{}')
        except ValueError:
            args = {}
        calls.append({'name': fn.get('name'), 'input': args if isinstance(args, dict) else {}})
    u = j.get('usage') or {}
    return {'text': msg.get('content') or '', 'tool_calls': calls, 'model': j.get('model') or body['model'],
            'finish_reason': choice.get('finish_reason'),
            'usage': {'input_tokens': u.get('prompt_tokens', 0), 'output_tokens': u.get('completion_tokens', 0),
                      'cache_read_input_tokens': u.get('prompt_cache_hit_tokens', 0)}}


def complete(prompt, *, system=None, **kw):
    """单轮:给一段话,拿回文本"""
    return chat([{'role': 'user', 'content': prompt}], system=system, **kw)['text']


def vision(prompt, image_bytes, *, system=None, mime='image/jpeg', max_tokens=1800, model=None,
           timeout=110, retries=0, **kw):
    """看一张图。返回同 chat()。"""
    url = f"data:{mime};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    content = [{'type': 'text', 'text': prompt}, {'type': 'image_url', 'image_url': {'url': url}}]
    return chat([{'role': 'user', 'content': content}], system=system, model=model or model_name('vision'),
                max_tokens=max_tokens, timeout=timeout, retries=retries, **kw)


def claude_shape(result):
    """把 chat() 的结果包成原来 Anthropic 响应的样子(response.content[].type/text/name/input、
    response.usage.input_tokens…),给原来按那个结构写的解析代码用,免得大段改写。"""
    blocks = []
    if result.get('text'):
        blocks.append(SimpleNamespace(type='text', text=result['text']))
    for c in result.get('tool_calls') or []:
        blocks.append(SimpleNamespace(type='tool_use', name=c['name'], input=c['input']))
    return SimpleNamespace(content=blocks, model=result.get('model'), stop_reason=result.get('finish_reason'),
                           usage=SimpleNamespace(**(result.get('usage') or {})))
