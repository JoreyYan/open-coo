"""llm.py: every backend model call goes to DeepSeek with thinking off, and failures are classified, not leaked."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
import requests

sys.path.insert(0, str(Path(__file__).parents[1]))
import llm  # noqa: E402


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


@pytest.fixture
def sent(monkeypatch):
    calls, replies = [], []
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'test-key')
    monkeypatch.delenv('DEEPSEEK_MODEL', raising=False)
    monkeypatch.setattr(llm.time, 'sleep', lambda s: None)

    def post(url, headers=None, data=None, timeout=None):
        calls.append({'url': url, 'headers': headers, 'body': json.loads(data.decode('utf-8')), 'timeout': timeout})
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(llm.requests, 'post', post)
    return SimpleNamespace(calls=calls, replies=replies)


def ok(content='好', tool_calls=None, usage=None):
    return Resp(200, {'model': 'deepseek-v4-pro', 'choices': [{'finish_reason': 'stop', 'message': {
        'content': content, **({'tool_calls': tool_calls} if tool_calls else {})}}],
        'usage': usage or {'prompt_tokens': 10, 'completion_tokens': 5, 'prompt_cache_hit_tokens': 8}})


def test_complete_sends_deepseek_request_with_thinking_off(sent):
    sent.replies.append(ok('日报正文'))
    assert llm.complete('写日报', system='你是分析师', max_tokens=1500) == '日报正文'
    c = sent.calls[0]
    assert c['url'] == 'https://api.deepseek.com/chat/completions' and c['headers']['Authorization'] == 'Bearer test-key'
    assert c['body']['model'] == 'deepseek-v4-pro' and c['body']['thinking'] == {'type': 'disabled'}
    assert c['body']['messages'] == [{'role': 'system', 'content': '你是分析师'}, {'role': 'user', 'content': '写日报'}]
    assert 'response_format' not in c['body'] and 'tools' not in c['body']


def test_json_mode_and_model_override(sent, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_MODEL', 'deepseek-flash')
    sent.replies.append(ok('{"a": 1}'))
    llm.complete('输出 JSON', json_mode=True)
    assert sent.calls[0]['body']['response_format'] == {'type': 'json_object'}
    assert sent.calls[0]['body']['model'] == 'deepseek-flash'


def test_anthropic_style_tools_are_converted_and_calls_parsed(sent):
    tools = [{'name': 'update_parameters', 'description': '改参数',
              'input_schema': {'type': 'object', 'properties': {'n': {'type': 'number'}}}}]
    sent.replies.append(ok(None, tool_calls=[{'id': 'c1', 'type': 'function', 'function': {
        'name': 'update_parameters', 'arguments': '{"n": 3}'}}, {'id': 'c2', 'type': 'function', 'function': {
        'name': 'submit_feedback', 'arguments': 'not json'}}]))
    r = llm.chat([{'role': 'user', 'content': '把匝数改成3'}], tools=tools)
    assert sent.calls[0]['body']['tools'] == [{'type': 'function', 'function': {
        'name': 'update_parameters', 'description': '改参数',
        'parameters': {'type': 'object', 'properties': {'n': {'type': 'number'}}}}}]
    assert r['text'] == '' and r['tool_calls'] == [{'name': 'update_parameters', 'input': {'n': 3}},
                                                   {'name': 'submit_feedback', 'input': {}}]
    shaped = llm.claude_shape(r)
    assert [(b.type, b.name, b.input) for b in shaped.content] == [('tool_use', 'update_parameters', {'n': 3}),
                                                                    ('tool_use', 'submit_feedback', {})]
    assert shaped.usage.input_tokens == 10 and shaped.usage.output_tokens == 5 and shaped.usage.cache_read_input_tokens == 8


def test_history_is_normalised(sent):
    sent.replies.append(ok())
    llm.chat([{'role': 'user', 'content': '第一句'}, {'role': 'user', 'content': '第二句'},
              {'role': 'assistant', 'content': ''}, {'role': 'assistant', 'content': '回答'},
              {'role': 'user', 'content': '追问'}])
    assert sent.calls[0]['body']['messages'] == [{'role': 'user', 'content': '第一句\n\n第二句'},
                                                 {'role': 'assistant', 'content': '回答'},
                                                 {'role': 'user', 'content': '追问'}]


def test_vision_sends_an_image_block(sent, monkeypatch):
    monkeypatch.delenv('DEEPSEEK_VISION_MODEL', raising=False)
    sent.replies.append(ok('可见PCB'))
    r = llm.vision('看图', b'\xff\xd8jpeg', system='品质助手', mime='image/jpeg')
    body = sent.calls[0]['body']
    assert body['model'] == 'deepseek-flash' and body['thinking'] == {'type': 'disabled'}
    content = body['messages'][1]['content']
    assert content[0] == {'type': 'text', 'text': '看图'}
    assert content[1]['type'] == 'image_url' and content[1]['image_url']['url'] == 'data:image/jpeg;base64,/9hqcGVn'
    assert r['text'] == '可见PCB'


@pytest.mark.parametrize('status,kind,attempts', [(402, 'balance', 1), (401, 'auth', 1), (400, 'error', 1),
                                                  (429, 'rate', 3), (503, 'error', 3)])
def test_errors_are_classified_and_only_transient_ones_retried(sent, status, kind, attempts):
    sent.replies.extend([Resp(status, {'error': {'message': 'account 123 details'}})] * 3)
    with pytest.raises(llm.LLMError) as e:
        llm.complete('x')
    assert e.value.kind == kind and e.value.status == status and len(sent.calls) == attempts
    assert 'account' not in str(e.value)                     # provider body never leaks


def test_network_error_then_success(sent):
    sent.replies.extend([requests.ConnectionError('reset'), ok('终于好了')])
    assert llm.complete('x') == '终于好了' and len(sent.calls) == 2


def test_missing_key_is_a_config_error(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('DEEPSEEK_KEY', raising=False)
    assert llm.configured() is False
    with pytest.raises(llm.LLMError) as e:
        llm.complete('x')
    assert e.value.kind == 'config'


def test_no_backend_module_imports_anthropic():
    backend = Path(__file__).parents[1]
    offenders = [p.name for p in backend.glob('*.py')
                 if 'import anthropic' in p.read_text(encoding='utf-8', errors='ignore')]
    assert offenders == []
    assert 'anthropic' not in (backend / 'requirements.txt').read_text(encoding='utf-8').lower()
