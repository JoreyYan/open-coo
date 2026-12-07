"""Exercise the real model with isolated ERP, identities, DB, and message delivery."""
from pathlib import Path
import json
import os
import subprocess
import sys
import time
import requests


def main():
    root = Path(__file__).resolve().parent
    if not os.getenv('SOAI_LIVE_MODEL_KEY'):
        raise RuntimeError('SOAI_LIVE_MODEL_KEY is required')
    state_dir = Path(os.getenv('SOAI_LIVE_STATE', str(root / '.sandbox-live')))
    if (state_dir / 'state' / 'soai.sqlite').exists():
        raise RuntimeError('Use a fresh SOAI_LIVE_STATE directory for a new acceptance run')
    log = (state_dir.parent / 'live-runtime.stderr.log').open('w', encoding='utf-8')
    process = subprocess.Popen(
        ['node', 'runtime/sandbox.mjs', '--live-model', '--state', str(state_dir), '--port', '0'],
        cwd=root, stdout=subprocess.PIPE, stderr=log, text=True, encoding='utf-8',
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    headers = {'X-SOAI-Entrance': 'browser', 'Authorization': 'Bearer sandbox-browser-boss-token'}
    def ready():
        for line in process.stdout:
            try:
                value = json.loads(line)
                if value.get('event') == 'soai-ready':
                    return value['url']
            except ValueError:
                continue
        raise RuntimeError('Runtime exited before readiness')
    def get(url):
        response = requests.get(url + '/api/state', headers=headers, timeout=10)
        response.raise_for_status()
        return response.json()
    def wait(url, condition, label, seconds=240):
        start = time.monotonic()
        while time.monotonic() - start < seconds:
            value = get(url)
            if condition(value):
                print(label, flush=True)
                return value
            failed = [j for j in value['jobs'] if j['state'] == 'failed']
            if failed:
                raise RuntimeError(str([(j['event_id'], j['error']) for j in failed]))
            time.sleep(1)
        raise RuntimeError('Timed out: ' + label)
    try:
        url = ready()
        print('Real model + isolated business sandbox started', flush=True)
        prompt = ('读取会议纪要 https://sandbox.feishu.cn/docx/MeetingAcceptance ，'
                  '核查品质议题和责任人，再读取现行规范 '
                  'https://sandbox.feishu.cn/docx/StandardAcceptance 。'
                  '提出有原文和依据的规范修改建议；登记任务给品质同事，'
                  '建立长期事项并持续跟进。以后只在核实 ERP 的完成状态和验证资料后闭环。')
        response = requests.post(url + '/api/messages', headers=headers,
                                 json={'event_id': 'live-meeting', 'text': prompt}, timeout=10)
        response.raise_for_status()
        job_id = response.json()['id']
        first = wait(url, lambda s: any(j['id'] == job_id and j['state'] == 'done' for j in s['jobs']),
                     'Initial real-model work completed')
        (state_dir / 'live-initial.json').write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding='utf-8')
        assert first['items'], 'Real model did not create a long-lived item'
        assert first['drafts'], 'Real model did not save a standard proposal'
        assert any(e['type'] == 'tool/call' and e['data']['name'] == 'add_task' for e in first['events'])
        assert first['drafts'][0]['status'] == 'proposed'
        item_id, session_id = first['items'][0]['id'], first['session']['id']
        requests.post(url + '/api/sandbox/verify', headers=headers, json={}, timeout=10).raise_for_status()
        requests.post(url + '/api/sandbox/restart', headers=headers, json={}, timeout=10).raise_for_status()
        url = ready()
        print('Runtime restarted; no new user prompt submitted', flush=True)
        final = wait(url, lambda s: any(i['id'] == item_id and i['state'] == 'closed' for i in s['items'])
                     and any(j['item_id'] == item_id and j['state'] == 'done' for j in s['jobs']),
                     'Real model resumed and verified closure after restart')
        assert final['session']['id'] == session_id
        assert len(final['items']) == len(first['items'])
        artifact = state_dir / 'live-acceptance.json'
        artifact.write_text(json.dumps({'model': os.getenv('SOAI_LIVE_MODEL', 'deepseek-v4-flash'),
                                       'first': first, 'final': final}, ensure_ascii=False, indent=2), encoding='utf-8')
        print('Evidence: ' + str(artifact), flush=True)
    finally:
        if process.poll() is None:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                process.terminate()
            process.wait(timeout=15)
        log.close()


if __name__ == '__main__':
    main()
