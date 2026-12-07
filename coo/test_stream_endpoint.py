# -*- coding: utf-8 -*-
"""验 coo 的 /chat/stream 帧格式(侧边栏唯一入口)。

跑法:
    cd coo && COO_ALLOW_NO_KEY=1 PYTHONIOENCODING=utf-8 python test_stream_endpoint.py

验的是**分帧**而不是内容:
  * 必须是 `event:` / `data:` / 空行 的标准 SSE,前端吃的是这个格式;
  * 帧必须**逐条**到达(不是最后一次性一坨)—— 这条靠 Flask test_client 看不出,
    所以这里直接读响应体的块边界来判;
  * done 帧必须带 used(工具轨迹要落进 card_data)。

会真调一次 DeepSeek(一次短问答,量很小)。
"""
import json
import os
import pathlib
import sys

# 本地调试:和 selftest.py 一样,允许从仓库根目录的 .env 取(线上是进程环境)
_ROOT = pathlib.Path(__file__).resolve().parent.parent
_ENV = _ROOT / '.env'
if _ENV.exists():
    for _l in _ENV.read_text(encoding='utf-8', errors='ignore').splitlines():
        _l = _l.strip()
        if _l and not _l.startswith('#') and '=' in _l:
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('COO_ALLOW_NO_KEY', '1')

FAIL = []


def chk(name, cond, detail=''):
    print(f"  [{'OK' if cond else '!!'}]  {name}{'  ' + detail if detail else ''}")
    if not cond:
        FAIL.append(name)


def main():
    print('=== /chat/stream 帧自检 ===')
    import app as coo_app
    import identity

    c = coo_app.app.test_client()
    # 刻意要一段长回复:两个字的问题模型可能一个分片就吐完,
    # 那样分片数=1 判不出"到底是流式还是一坨",测不出真问题。
    r = c.post('/chat/stream', json={'text': '用大约 80 个字说明磁性元件是什么'},
               headers={'X-Actor-Surface': 'erp', 'X-Actor-Email': 'selftest@local',
                        'X-Actor-Name': '自检', 'X-Actor-Roles': '',
                        'X-COO-Key': identity.SERVICE_KEY or 'dev'})
    chk('HTTP 200', r.status_code == 200, f'实际 {r.status_code} {r.data[:200]}')
    chk('Content-Type 是 event-stream', 'text/event-stream' in (r.headers.get('Content-Type') or ''),
        str(r.headers.get('Content-Type')))
    chk('关掉了反代缓冲', (r.headers.get('X-Accel-Buffering') or '').lower() == 'no',
        str(r.headers.get('X-Accel-Buffering')))

    body = r.data.decode('utf-8', 'replace')
    frames, ev, data = [], '', ''
    for line in body.split('\n'):
        line = line.rstrip('\r')
        if line == '':
            if data:
                frames.append((ev, data))
            ev, data = '', ''
        elif line.startswith('event:'):
            ev = line[6:].strip()
        elif line.startswith('data:'):
            data += line[5:].strip()

    kinds = [e for e, _ in frames]
    chk('有帧', len(frames) >= 2, f'{len(frames)} 帧: {kinds}')
    chk('首帧是 start', kinds[:1] == ['start'], str(kinds[:3]))
    chk('末帧是 done', kinds[-1:] == ['done'], str(kinds[-3:]))
    chk('正文按 delta 分片', kinds.count('delta') >= 2, f'delta×{kinds.count("delta")}')
    chk('没有 error 帧', 'error' not in kinds,
        str([json.loads(d) for e, d in frames if e == 'error'][:1]))

    done = next((json.loads(d) for e, d in frames if e == 'done'), {})
    chk('done 带 used', 'used' in done, json.dumps(done, ensure_ascii=False)[:120])
    text = ''.join(json.loads(d).get('text', '') for e, d in frames if e == 'delta')
    chk('拼回来的正文非空', bool(text.strip()), repr(text[:60]))

    print()
    if FAIL:
        print(f'有 {len(FAIL)} 项没过: ' + ', '.join(FAIL))
        return 1
    print('全过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
