"""后端总闸:默认要身份,公开的写在名单里,自带凭据的要真的在校验。"""
import ast
import contextlib
import io
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

from flask import Flask, g

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
import auth_gate  # noqa: E402


def _jwt(exp):
    import base64
    import json
    seg = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip('=')
    return f"{seg({'alg': 'HS256'})}.{seg({'exp': exp, 'sub': 'u1'})}.sig"


GOOD = _jwt(time.time() + 3600)
EXPIRED = _jwt(time.time() - 60)
USER = {'id': 'u1', 'email': 'operator@example.invalid'}


def _app():
    app = Flask(__name__)
    auth_gate.install(app)

    @app.route('/api/erp/orders/list', methods=['GET', 'POST'])
    def orders():
        return {'ok': True, 'who': getattr(g, 'auth_gate', None)}

    @app.route('/api/health')
    def health():
        return {'ok': True}

    @app.route('/api/supplier/orders')
    def supplier_orders():
        return {'ok': True}

    @app.route('/api/supplier/login', methods=['POST'])
    def supplier_login():
        return {'ok': True}

    return app


class GateBehaviour(unittest.TestCase):
    def setUp(self):
        auth_gate._cache.clear()
        auth_gate._stats.clear()
        self.out = io.StringIO()
        self.env = patch.dict(os.environ, {'AUTH_GATE': 'enforce', 'COO_KEY': 'coo-secret',
                                           'AI_ACCESS_TOKEN': 'agent-secret', 'ADMIN_KEY': ''})
        self.env.start()
        self.fetch = patch.object(auth_gate, '_fetch_user', side_effect=lambda t: USER if t == GOOD else None)
        self.fetch_mock = self.fetch.start()
        self.member = patch.object(auth_gate, '_fetch_member',
                                   side_effect=lambda t: {'id': 'm1', 'email': 'rd@example.invalid'} if t == 'member-token' else None)
        self.member_mock = self.member.start()
        self.redirect = contextlib.redirect_stdout(self.out)
        self.redirect.__enter__()
        self.client = _app().test_client()

    def tearDown(self):
        self.redirect.__exit__(None, None, None)
        self.member.stop()
        self.fetch.stop()
        self.env.stop()

    def test_anonymous_request_is_rejected_with_marker_header(self):
        r = self.client.get('/api/erp/orders/list')
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.headers[auth_gate.HEADER], 'login')
        self.assertTrue(r.json['login_required'])
        self.assertEqual(r.headers['Cache-Control'], 'no-store')

    def test_public_and_self_guarded_paths_are_not_touched(self):
        self.assertEqual(self.client.get('/api/health').status_code, 200)
        self.assertEqual(self.client.post('/api/supplier/login').status_code, 200)
        self.assertEqual(self.client.get('/api/supplier/orders').status_code, 200)
        self.fetch_mock.assert_not_called()

    def test_preflight_passes(self):
        self.assertNotEqual(self.client.options('/api/erp/orders/list').status_code, 401)

    def test_unknown_path_stays_404(self):
        self.assertEqual(self.client.get('/api/erp/no-such-thing').status_code, 404)

    def test_logged_in_user_passes_and_is_verified_once(self):
        h = {'Authorization': 'Bearer ' + GOOD}
        for _ in range(3):
            r = self.client.get('/api/erp/orders/list', headers=h)
            self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json['who'], {'kind': 'user', 'who': USER['email']})
        self.assertEqual(self.fetch_mock.call_count, 1)

    def test_expired_token_is_rejected_without_asking_upstream(self):
        r = self.client.get('/api/erp/orders/list', headers={'Authorization': 'Bearer ' + EXPIRED})
        self.assertEqual(r.status_code, 401)
        self.fetch_mock.assert_not_called()

    def test_invalid_token_is_rejected_and_remembered(self):
        forged = _jwt(time.time() + 3600) + 'x'                       # 形状是登录令牌,上游不认
        h = {'Authorization': 'Bearer ' + forged}
        self.assertEqual(self.client.get('/api/erp/orders/list', headers=h).status_code, 401)
        self.assertEqual(self.client.get('/api/erp/orders/list', headers=h).status_code, 401)
        self.assertEqual(self.fetch_mock.call_count, 1)
        self.member_mock.assert_not_called()

    def test_member_personal_token_in_either_header(self):
        ok = lambda h: self.client.get('/api/erp/orders/list', headers=h)
        r = ok({'Authorization': 'Bearer member-token'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json['who'], {'kind': 'member', 'who': 'rd@example.invalid'})
        # 代理工具两个头都带同一枚:X-SOAI-Token 对不上共享令牌,不能因此就拒
        self.assertEqual(ok({'Authorization': 'Bearer member-token', 'X-SOAI-Token': 'member-token'}).status_code, 200)
        self.assertEqual(ok({'X-SOAI-Token': 'member-token'}).status_code, 200)
        self.assertEqual(ok({'Authorization': 'Bearer revoked-token'}).status_code, 401)
        self.assertEqual(ok({'Authorization': 'Bearer agent-secret'}).json['who'], {'kind': 'service', 'who': 'agent'})
        self.fetch_mock.assert_not_called()                           # 不是登录令牌,不去问登录服务

    def test_service_keys(self):
        ok = lambda h: self.client.get('/api/erp/orders/list', headers=h).status_code
        self.assertEqual(ok({'X-COO-Key': 'coo-secret'}), 200)
        self.assertEqual(ok({'X-SOAI-Token': 'agent-secret'}), 200)
        self.assertEqual(ok({'X-COO-Key': 'forged'}), 401)
        self.assertEqual(ok({'X-Admin-Key': 'anything'}), 401)      # ADMIN_KEY 没配:任何值都不认
        self.assertEqual(ok({'X-Admin-Key': ''}), 401)

    def test_cookie_and_query_token_only_for_safe_methods(self):
        self.client.set_cookie(auth_gate.COOKIE, GOOD)
        self.assertEqual(self.client.get('/api/erp/orders/list').status_code, 200)
        self.assertEqual(self.client.post('/api/erp/orders/list').status_code, 401)
        fresh = _app().test_client()
        self.assertEqual(fresh.get('/api/erp/orders/list?access_token=' + GOOD).status_code, 200)
        self.assertEqual(fresh.post('/api/erp/orders/list?access_token=' + GOOD).status_code, 401)

    def test_upstream_outage_is_503_not_logout(self):
        self.fetch_mock.side_effect = auth_gate.Upstream('timeout')
        r = self.client.get('/api/erp/orders/list', headers={'Authorization': 'Bearer ' + GOOD})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.headers[auth_gate.HEADER], 'unavailable')
        self.assertTrue(r.json['retryable'])

    def test_recently_verified_user_survives_upstream_outage(self):
        h = {'Authorization': 'Bearer ' + GOOD}
        self.assertEqual(self.client.get('/api/erp/orders/list', headers=h).status_code, 200)
        for key, (who, _fresh, exp) in list(auth_gate._cache.items()):
            auth_gate._cache[key] = (who, 0, exp)                    # 缓存到点,该重新问上游了
        self.fetch_mock.side_effect = auth_gate.Upstream('timeout')
        self.assertEqual(self.client.get('/api/erp/orders/list', headers=h).status_code, 200)

    def test_log_mode_never_blocks_but_records(self):
        with patch.dict(os.environ, {'AUTH_GATE': 'log'}):
            self.assertEqual(self.client.get('/api/erp/orders/list').status_code, 200)
            self.fetch_mock.side_effect = auth_gate.Upstream('timeout')
            self.assertEqual(self.client.get('/api/erp/orders/list',
                                             headers={'Authorization': 'Bearer ' + GOOD}).status_code, 200)
        log = self.out.getvalue()
        self.assertIn('would-block method=GET rule=/api/erp/orders/list reason=no-credential', log)
        self.assertIn('reason=upstream', log)

    def test_log_mode_survives_a_broken_gate(self):
        with patch.dict(os.environ, {'AUTH_GATE': 'log'}), patch.object(auth_gate, 'classify', side_effect=RuntimeError):
            self.assertEqual(self.client.get('/api/erp/orders/list').status_code, 200)
        with patch.object(auth_gate, 'classify', side_effect=RuntimeError):
            self.assertEqual(self.client.get('/api/erp/orders/list').status_code, 503)

    def test_off_and_typo_modes(self):
        with patch.dict(os.environ, {'AUTH_GATE': 'off'}):
            self.assertEqual(self.client.get('/api/erp/orders/list').status_code, 200)
        with patch.dict(os.environ, {'AUTH_GATE': 'enforced'}):       # 打错字不能变成不设防
            self.assertEqual(self.client.get('/api/erp/orders/list').status_code, 401)
        with patch.dict(os.environ, {'AUTH_GATE': ''}):
            # 环境变量为空 → 看私有配置(线上写的是 log);配置里也没有 → 默认拦截(开源版就是这样)
            with patch('site_config.file_value', return_value='log'):
                self.assertEqual(auth_gate.mode(), 'log')
            with patch('site_config.file_value', return_value=''):
                self.assertEqual(auth_gate.mode(), 'enforce')

    def test_repeated_events_are_logged_once_and_counted(self):
        for _ in range(5):
            self.client.get('/api/erp/orders/list')
        self.assertEqual(self.out.getvalue().count('[auth-gate] blocked'), 1)
        row = [r for r in auth_gate.stats()['rows'] if r['rule'] == '/api/erp/orders/list'][0]
        self.assertEqual(row['count'], 5)

    def test_credentials_never_reach_the_log(self):
        secret = 'private-credential-must-never-be-logged'
        self.client.get('/api/erp/orders/list?access_token=' + secret,
                        headers={'Authorization': 'Bearer ' + secret, 'X-COO-Key': secret,
                                 'Referer': 'https://example.invalid/erp/orders?token=' + secret})
        self.assertNotIn(secret[:10], self.out.getvalue())
        self.assertIn('from=/erp/orders', self.out.getvalue())

    def test_stats_endpoint_needs_identity_even_in_log_mode(self):
        with patch.dict(os.environ, {'AUTH_GATE': 'log'}):
            self.assertEqual(self.client.get('/api/erp/admin/auth-gate').status_code, 401)
            r = self.client.get('/api/erp/admin/auth-gate', headers={'X-COO-Key': 'coo-secret'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json['mode'], 'log')


class Classification(unittest.TestCase):
    def test_path_segments_not_string_prefixes(self):
        c = auth_gate.classify
        self.assertEqual(c('/api/auth/signin'), 'public')
        self.assertEqual(c('/api/authx'), 'protected')
        self.assertEqual(c('/api/supplier/login'), 'public')
        self.assertEqual(c('/api/supplier/orders'), 'self')
        self.assertEqual(c('/api/erp/production/ingest/ping'), 'public')
        self.assertEqual(c('/api/erp/production/ingest'), 'self')
        self.assertEqual(c('/api/erp/production/records'), 'protected')
        self.assertEqual(c('/api/erp/feishu/event'), 'public')
        self.assertEqual(c('/api/erp/feishu/doc-write'), 'protected')
        self.assertEqual(c('/api/ai-prompts/refresh'), 'protected')
        self.assertEqual(c('/api/debug/group-orders-data'), 'protected')
        self.assertEqual(c('/brand-new-route'), 'protected')


# ── 对着真代码核对 ──────────────────────────────────────────────────────
def _routes():
    """后端顶层每个路由 → (文件, 函数名, 路径, 函数里出现过的名字)。只读源码,不 import 业务模块。"""
    out = []
    for path in sorted(BACKEND.glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8', errors='ignore'))
        consts, prefix = {}, ''
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    consts[node.targets[0].id] = node.value.value
                if isinstance(node.value, ast.Call) and getattr(node.value.func, 'id', '') == 'Blueprint':
                    for kw in node.value.keywords:
                        if kw.arg == 'url_prefix' and isinstance(kw.value, ast.Constant):
                            prefix = kw.value.value

        def text(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name):
                return consts.get(node.id)
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left, right = text(node.left), text(node.right)
                return None if left is None or right is None else left + right
            return None

        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | \
                    {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and getattr(dec.func, 'attr', '') == 'route' and dec.args:
                    rule = text(dec.args[0])
                    is_app = getattr(dec.func.value, 'id', '') == 'app'
                    out.append((path.name, node.name, None if rule is None else ('' if is_app else prefix) + rule, names))
    return out


class AgainstRealCode(unittest.TestCase):
    def test_every_route_path_is_readable(self):
        """路径读不出来的路由没法归类 —— 那等于绕过了下面所有核对。"""
        unreadable = [f'{f}:{fn}' for f, fn, rule, _ in _routes() if rule is None]
        self.assertEqual(unreadable, [])

    def test_self_guarded_routes_really_guard(self):
        """"自带凭据"是一句承诺:区域里每个接口都得真的调了自己的校验。

        没调的只能出现在 KNOWN_UNGUARDED(欠账清单)里;清单里已经补上或已经删掉的,也要报出来。
        """
        open_now = set()
        for f, fn, rule, names in _routes():
            if rule is None or auth_gate.classify(rule) != 'self':
                continue
            guards = next(gs for base, _who, gs in auth_gate.SELF_GUARDED if auth_gate._under(rule, base))
            if not names & set(guards):
                open_now.add(f'{f}:{fn}')
        known = set(auth_gate.KNOWN_UNGUARDED)
        self.assertEqual(sorted(open_now - known), [], '这些接口在"自带凭据"区域里,却没有调任何校验')
        self.assertEqual(sorted(known - open_now), [], '这些已经不欠了,请从 KNOWN_UNGUARDED 删掉')

    def test_erp_business_routes_are_protected_by_default(self):
        kinds = {}
        for _f, _fn, rule, _ in _routes():
            if rule and rule.startswith('/api/erp/'):
                kinds.setdefault(auth_gate.classify(rule), []).append(rule)
        self.assertGreater(len(kinds['protected']), 300)
        self.assertEqual(sorted(set(kinds.get('public', []))),
                         ['/api/erp/feishu/event', '/api/erp/production/ingest/ping'])

    def test_gate_is_installed_on_the_real_app(self):
        src = (BACKEND / 'api.py').read_text(encoding='utf-8')
        self.assertTrue('auth_gate.install(app)' in src, 'api.py 里没有挂总闸')
        self.assertLess(src.index('auth_gate.install(app)'), src.index('app.register_blueprint('))


if __name__ == '__main__':
    unittest.main()
