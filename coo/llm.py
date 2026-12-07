# -*- coding: utf-8 -*-
"""DeepSeek(OpenAI 兼容)最小客户端 + 工具循环。只用 requests,不引新依赖。

为什么不用 anthropic SDK:模型换成 DeepSeek。工具定义在 agent.py 里保持
{name, description, input_schema} 原样(那是 JSON Schema,和厂商无关),
到这里才转成 OpenAI 的 {type:'function', function:{...}} —— 将来再换模型只改这个文件。

两个 2026 年的坑,这里都处理了:
1. 模型名不写死。实测 /v1/models 返回的是 deepseek-v4-pro 和 deepseek-flash;
   老名字 deepseek-chat 还能调通但已经不在列表里,随时可能没。用环境变量覆盖。
2. thinking 模式下多轮工具调用,上一轮 assistant 消息(含 reasoning_content)必须原样回传,
   否则报 "The reasoning_content in the thinking mode must be passed back to the API"。
   所以循环里是 messages.append(msg) 整个塞回去,不是自己拼 {'role':'assistant','content':…}。
3. thinking 会吃掉 max_tokens 预算。实测同一句话:
      max_tokens=100 → content 0 字, finish_reason=length(预算全花在推理上)
      max_tokens=500 → content 39 字, finish_reason=stop
   所以纯生成任务(派工稿/分类/摘要)一律 thinking=disabled —— 快、便宜、不会写空。
   开关是 {"thinking":{"type":"disabled"}};**{"enable_thinking":false} 被静默忽略**
   (接口不报错,reasoning 照跑),别用那个。工具对话保留 thinking。
"""
import os
import json
import time
import requests

BASE = (os.getenv('DEEPSEEK_BASE') or 'https://api.deepseek.com').rstrip('/')
if not BASE.endswith('/v1'):
    BASE += '/v1'
MODEL = os.getenv('COO_MODEL') or os.getenv('DEEPSEEK_MODEL') or 'deepseek-v4-pro'
FAST_MODEL = os.getenv('COO_FAST_MODEL') or os.getenv('DEEPSEEK_FAST_MODEL') or 'deepseek-flash'
TIMEOUT = int(os.getenv('COO_LLM_TIMEOUT', '180'))
_RETRIES = int(os.getenv('COO_LLM_RETRIES', '2'))


def api_key():
    k = os.getenv('DEEPSEEK_API_KEY') or os.getenv('DEEPSEEK_KEY') or ''
    if not k:
        raise RuntimeError('DEEPSEEK_API_KEY 未配置')
    return k


def ok():
    try:
        api_key()
        return True
    except Exception:
        return False


def _headers():
    return {'Authorization': 'Bearer ' + api_key(), 'Content-Type': 'application/json'}


def _post(path, body):
    """带重试的 POST。本机/容器偶发 SSL 断开,重试两次再抛。"""
    last = None
    for i in range(_RETRIES + 1):
        try:
            r = requests.post(BASE + path, headers=_headers(),
                              data=json.dumps(body, ensure_ascii=False).encode('utf-8'), timeout=TIMEOUT)
            if r.status_code >= 500 and i < _RETRIES:
                last = f'HTTP {r.status_code}'
                time.sleep(2 * (i + 1))
                continue
            if r.status_code != 200:
                raise RuntimeError(f'DeepSeek {r.status_code}: {r.text[:300]}')
            return r.json()
        except requests.RequestException as e:
            last = repr(e)
            if i < _RETRIES:
                time.sleep(2 * (i + 1))
                continue
            break
    raise RuntimeError(f'DeepSeek 请求失败: {last}')


def models():
    """当前账号真实可用的模型名。诊断用——别靠记忆猜模型名。"""
    r = requests.get(BASE + '/models', headers=_headers(), timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f'DeepSeek /models {r.status_code}: {r.text[:200]}')
    return [m.get('id') for m in (r.json().get('data') or [])]


# ---------- 纯文本进、纯文本出 ----------
# 派工稿、消息分类、摘要走这条:拿固定 JSON schema 约束它,比给它工具自由发挥稳。

def complete(messages, model=None, max_tokens=2000, json_mode=False, temperature=None, thinking=False):
    """thinking 默认关:这类活(派工稿、分类、摘要)要的是"照着事实写",不是"想很久"。
    实测依据见文件头第 3 条。"""
    body = {'model': model or MODEL, 'messages': messages, 'max_tokens': max_tokens}
    if json_mode:
        body['response_format'] = {'type': 'json_object'}
    if temperature is not None:
        body['temperature'] = temperature
    if thinking is not None:
        body['thinking'] = {'type': 'enabled' if thinking else 'disabled'}
    try:
        j = _post('/chat/completions', body)
    except RuntimeError as e:
        # 将来换模型可能不认 thinking 参数;认不出就退回去再来一次,别把功能打死
        if 'thinking' in body and ' 400' in str(e):
            body.pop('thinking', None)
            j = _post('/chat/completions', body)
        else:
            raise
    ch = (j.get('choices') or [{}])[0]
    txt = ((ch.get('message') or {}).get('content') or '').strip()
    if not txt and ch.get('finish_reason') == 'length':
        raise RuntimeError(f'模型没吐出正文:max_tokens={max_tokens} 被 thinking 吃光了。'
                           f'调大 max_tokens,或确认 thinking 已关')
    return txt


def complete_text(prompt, system=None, **kw):
    msgs = ([{'role': 'system', 'content': system}] if system else []) + [{'role': 'user', 'content': prompt}]
    return complete(msgs, **kw)


def _json_in(text):
    """从模型输出里抠出第一个 JSON 对象/数组。兼容 ```json 围栏和前后废话。"""
    if not text:
        return None
    s = text.strip()
    if s.startswith('```'):
        s = s.split('```')[1] if len(s.split('```')) > 1 else s
        if s.lstrip().lower().startswith('json'):
            s = s.lstrip()[4:]
    try:
        return json.loads(s)
    except Exception:
        pass
    for opener, closer in (('{', '}'), ('[', ']')):
        i, j = s.find(opener), s.rfind(closer)
        if i >= 0 and j > i:
            try:
                return json.loads(s[i:j + 1])
            except Exception:
                continue
    return None


def complete_json(prompt, system=None, model=None, max_tokens=2000):
    """要 JSON。DeepSeek 的 json_object 模式要求提示里出现 "json" 字样,这里补上。
    解析失败返回 None,由调用方决定怎么办——不在这里抛,免得整条流程挂掉。"""
    sys_p = (system or '') + '\n只输出一个 json 对象,不要解释、不要 markdown 代码块。'
    try:
        txt = complete_text(prompt, system=sys_p, model=model, max_tokens=max_tokens, json_mode=True)
    except Exception:
        txt = complete_text(prompt, system=sys_p, model=model, max_tokens=max_tokens)
    return _json_in(txt)


# ---------- 带工具 ----------

def _openai_tools(tools):
    """agent.py 里的 {name,description,input_schema} → OpenAI 的 function 定义。"""
    out = []
    for t in tools or []:
        out.append({'type': 'function', 'function': {
            'name': t['name'],
            'description': t.get('description') or '',
            'parameters': t.get('input_schema') or {'type': 'object', 'properties': {}}}})
    return out


def _stream_once(body, on_event):
    """流式跑一轮,把 delta 还原成**和 _post 非流式一模一样的 message 结构**。

    三个 2026 年实测的坑,全在这一段里:
    1. tool_calls 是**分片 delta**:delta.tool_calls[i].function.arguments 是字符串片段,
       要按 index 累积拼完才能 json.loads。看见一片就当完整 JSON 解析 → 必然炸。
    2. thinking 模式下 reasoning_content 也是分片,而且**下一轮必须原样回传**,
       少一个字就报 "reasoning_content in the thinking mode must be passed back"。
       所以它跟着 index 一起拼,最后整条塞回 conv。
    3. index 有时缺省(finish 那一帧),按 id 兜底归并,别新建数组元素。
    """
    body = dict(body)
    body['stream'] = True
    # role 必须在这里补上:非流式拿的是 choices[0].message(自带 role='assistant'),
    # 而这里是从 delta 一片片拼出来的,delta 里**没有 role**。chat_with_tools 会把
    # 这个 dict 整个 append 回 conv,缺 role 下一轮就是 422 missing field `role`。
    # 2026-10 实测过一次,只在流式分支复现,非流式永远看不到。
    out = {'role': 'assistant', 'content': '', 'reasoning_content': '', 'tool_calls': []}
    by_idx = {}
    resp = requests.post(BASE + '/chat/completions', headers=_headers(),
                         data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                         timeout=TIMEOUT, stream=True)
    if resp.status_code != 200:
        raise RuntimeError(f'DeepSeek {resp.status_code}: {resp.text[:300]}')
    finish = None
    for raw in resp.iter_lines(decode_unicode=True):
        if not raw:
            continue
        if raw.startswith('data:'):
            raw = raw[5:].strip()
        if raw == '[DONE]':
            break
        try:
            j = json.loads(raw)
        except Exception:
            continue
        ch = (j.get('choices') or [{}])[0]
        if ch.get('finish_reason'):
            finish = ch['finish_reason']
        d = ch.get('delta') or {}
        if d.get('reasoning_content'):
            out['reasoning_content'] += d['reasoning_content']
        if d.get('content'):
            out['content'] += d['content']
            if on_event:
                on_event('delta', {'text': d['content']})
        for tc in d.get('tool_calls') or []:
            i = tc.get('index')
            if i is None:
                i = next((k for k, v in by_idx.items() if v.get('id') and v['id'] == tc.get('id')), len(by_idx))
            cur = by_idx.setdefault(i, {'id': '', 'type': 'function',
                                        'function': {'name': '', 'arguments': ''}})
            if tc.get('id'):
                cur['id'] = tc['id']
            fn = tc.get('function') or {}
            if fn.get('name'):
                cur['function']['name'] = cur['function']['name'] or fn['name']   # 名字只发一次,别叠
            if fn.get('arguments'):
                cur['function']['arguments'] += fn['arguments']
    out['tool_calls'] = [by_idx[k] for k in sorted(by_idx)]
    for c in out['tool_calls']:
        if not c['id']:
            # 分片里偶尔没有 id,补一个稳定的假 id —— tools 结果要靠它对上号
            c['id'] = 'call_' + str(abs(hash(c['function']['name'])))[:12]
    if not out['tool_calls']:
        # 纯文本轮:别留一个空的 tool_calls,有些网关会因此要求配对的 tool 响应
        out.pop('tool_calls')
    if not out['reasoning_content']:
        out.pop('reasoning_content')
    return out, finish


# 步数用尽时的那一轮收口提示。要点是**明确禁掉工具**,否则模型会再要一次调用。
_WRAP_UP = ('这一轮的工具调用次数已经用完。不要再请求调用任何工具,'
            '直接根据你上面已经查到的结果回答:①查到了什么(照抄工具返回的单号/数量/结论)'
            '②还差什么没查到 ③下一步建议谁去做什么。'
            '**凡是上面工具已经返回过的内容,一个字都不许说成"没查到/没有/不存在/列表为空"** ——'
            '那只是你还没定下来用哪一条,不是系统里没有;拿不定主意就把几条原文照抄出来让人挑。'
            '只有这一轮真的一个字都没查到,才可以说没查到,并且要写明查的是什么。'
            '不要道歉,不要提"步骤/次数/工具/限制"这些词,就当这是你原本要给的回答。')


def chat_with_tools(system, messages, tools, run_tool, max_steps=8, model=None, max_tokens=2000,
                    turn_budget=None, on_event=None):
    """工具循环。run_tool(name, args) -> 可 JSON 化的结果。返回 (最终文本, 用过的工具名列表)。

    关键:assistant 消息原样回传(见文件头第 2 条)。

    on_event(kind, data):有它就走流式,每段正文发 ('delta', {'text': …}),
    每个工具调用前后发 ('tool', …) / ('tool_done', …)。ERP 那边转成 SSE 推给侧边栏。
    turn_budget 是**墙钟预算**(秒):超过就不再开新的一步(见 agent.TURN_BUDGET 的说明)。
    """
    conv = [{'role': 'system', 'content': system}] + list(messages or [])
    used, text = [], ''
    seen = {}                      # (工具名, 参数) → 上一次的返回,用来发现"在原地打转"
    t0 = time.time()
    for step in range(max(1, max_steps)):
        if step and turn_budget and (time.time() - t0) > turn_budget:
            text += ('' if not text else '\n') + f'（这一轮查得有点久,先说到这。还差的部分你再说一句我接着查）'
            break
        body = {'model': model or MODEL, 'messages': conv,
                'tools': _openai_tools(tools), 'max_tokens': max_tokens}
        if on_event:
            msg, finish = _stream_once(body, on_event)
        else:
            j = _post('/chat/completions', body)
            ch = (j.get('choices') or [{}])[0]
            msg, finish = (ch.get('message') or {}), ch.get('finish_reason')
        conv.append(msg)                              # ← 整个塞回去,保住 reasoning_content
        text = (msg.get('content') or '').strip() or text
        calls = msg.get('tool_calls') or []
        if not calls:
            # 这里返回空串的话,上层会当成"没话说"直接不发回复 —— 静默失败。
            # 实测 thinking 吃光 max_tokens 就会这样,所以显式报出来。
            if not text and finish == 'length':
                raise RuntimeError(f'工具对话返回空:max_tokens={max_tokens} 被 thinking 吃光,调大它')
            return text, used
        for c in calls:
            fn = c.get('function') or {}
            name = fn.get('name') or ''
            args = _json_in(fn.get('arguments') or '') or {}
            if not isinstance(args, dict):
                args = {}
            used.append(name)
            if on_event:
                on_event('tool', {'name': name, 'args': args})
            try:
                out = run_tool(name, args)
            except Exception as e:
                out = {'error': str(e)}
                # **必须留痕。** 以前这里悄无声息,于是"每一次 ERP 取数都在发包前抛
                # UnicodeEncodeError"这件事在界面上只表现为模型说一句"查询工具报错了",
                # 而日志里一个字都没有 —— 排查时完全不知道是哪一层挂了(2026-10-15)。
                print(f'[coo] 工具 {name} 抛异常: {type(e).__name__}: {e}', flush=True)
            if isinstance(out, dict) and out.get('error'):
                print(f'[coo] 工具 {name} 返回错误: {str(out.get("error"))[:200]}', flush=True)
            if on_event:
                on_event('tool_done', {'name': name, 'error': (out or {}).get('error') if isinstance(out, dict) else None})
            payload = json.dumps(out, ensure_ascii=False, default=str)
            # 同一轮里"同一个工具、同样参数、一模一样的返回"就是在原地打转。
            # 实测:一句品质议题,模型把**没有参数**的 get_quality_issues 连调 3 遍,每遍都是
            # 同一张 30 条的列表,把步数烧光,收口那一轮反而说"没查到品质议题列表"。
            # **不拦它调用**(拦了会挡掉真需要重查的场景),只在结果后面点破一句。
            sig = (name, json.dumps(args, sort_keys=True, ensure_ascii=False, default=str))
            note = ''
            if seen.get(sig) == payload:
                note = ('\n\n(提示:你上面已经用**同样的参数**调过这个工具了,这次的返回和那次'
                        '一模一样,没有新信息,再调也不会有。别再调它了 —— 拿已经在手上的事实'
                        '用中文回答;真的还缺别的,就换个关键词或者换一个工具。)')
            else:
                seen[sig] = payload
            conv.append({'role': 'tool', 'tool_call_id': c.get('id') or '',
                         'content': payload[:20000] + note})

    # 步数用尽。**再开一轮、不给工具**,让模型把已经查到的事实收口说清楚。
    # 原来这里直接拼一句「（步骤太多,先到这里）」返回 —— 实测那一轮模型的 content 本来就是空的,
    # 于是用户收到的是一条毫无信息的回复:不知道查到了什么,也不知道为什么停下,只能再问一遍。
    try:
        conv.append({'role': 'user', 'content': _WRAP_UP})
        body = {'model': model or MODEL, 'messages': conv, 'max_tokens': max_tokens}
        if on_event:
            m2, _f = _stream_once(body, on_event)
        else:
            j = _post('/chat/completions', body)
            m2 = ((j.get('choices') or [{}])[0].get('message') or {})
        tail = (m2.get('content') or '').strip()
        if tail:
            return ((text + '\n' + tail).strip() if text else tail), used
    except Exception as e:
        print(f'[coo] 收口那一轮失败,退回已有内容: {e}', flush=True)
    return (text or '') + '\n（这次查得有点多,先把上面这些给你。还差的部分你再说一句我接着查）', used
