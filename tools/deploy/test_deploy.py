"""一键部署脚本的测试:命令行、数据库、飞书都用假的,看流程、幂等和"密钥不落地"。"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import deploy  # noqa: E402

SECRET_VALUES = {
    'SUPABASE_DB_URL': 'db-url-SECRET',          # connect 是假的,不解析它
    'SUPABASE_ANON_KEY': 'anon-SECRET',
    'SUPABASE_SERVICE_ROLE_KEY': 'service-SECRET',
    'FEISHU_APP_ID': 'cli_appid',
    'FEISHU_APP_SECRET': 'feishu-SECRET',
    'FEISHU_VERIFICATION_TOKEN': 'verify-SECRET',
    'DEEPSEEK_API_KEY': 'deepseek-SECRET',
}


class FakeCli:
    def __init__(self):
        self.calls = []

    def which(self, name):
        return name

    def run(self, args, input=None, cwd=None, check=True):
        self.calls.append((list(args), input, str(cwd) if cwd else None))
        if args[:2] == ['railway', 'init']:
            return 'Created project\n{"id": "proj-123", "name": "x"}'
        if args[:2] == ['railway', 'domain']:
            svc = args[args.index('--service') + 1]
            return json.dumps({'domain': f'https://{svc}-prod.up.railway.app'})
        if args[:2] == ['vercel', 'deploy']:
            return 'https://my-co-abc123.vercel.app\nAliased: https://my-co.vercel.app [1s]'
        return ''


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self._rows = []

    def execute(self, sql, params=None):
        self.db.executed.append((sql, params))
        if self.db.fail_on and self.db.fail_on in sql:
            raise RuntimeError('relation "nope" does not exist')
        if sql.startswith('select name, sha256'):
            self._rows = list(self.db.recorded.items())
        if sql.startswith('insert into public._deploy_sql'):
            self.db.recorded[params[0]] = params[1]

    def fetchall(self):
        return self._rows


class FakeDb:
    def __init__(self, recorded=None, fail_on=None):
        self.recorded = dict(recorded or {})
        self.executed = []
        self.fail_on = fail_on

    def cursor(self):
        return FakeCursor(self)


class FakeFeishu:
    def __init__(self):
        self.calls = []

    def call(self, method, path, body=None, params=None):
        self.calls.append((method, path, body, params))
        if path == '/bitable/v1/apps':
            return {'app': {'app_token': f'bascn{len(self.calls)}'}}
        if path.endswith('/tables') and method == 'POST':
            return {'table_id': f'tbl{len(self.calls)}'}
        return {}

    def tables(self, app):
        return {}

    def fields(self, app, table):
        return set()


class Sandbox(unittest.TestCase):
    """把脚本的仓库根目录换到临时目录,里面放最小的配置样例和 sql。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'backend' / 'sql').mkdir(parents=True)
        (root / 'frontend' / 'soai-frontend').mkdir(parents=True)
        (root / 'coo').mkdir()
        (root / 'backend' / 'site_config.example.json').write_text(
            json.dumps({'ADMIN_USERS': '', 'ALLOWED_ORIGINS': '', 'API_BASE_URL': '', 'COMPANY_SHORT': ''}), encoding='utf-8')
        (root / 'frontend' / 'soai-frontend' / 'site_config.example.json').write_text(
            json.dumps({'API_BASE_URL': '', 'SITE_TITLE': ''}), encoding='utf-8')
        (root / 'coo' / 'site_config.example.json').write_text(json.dumps({'ERP_BASE': ''}), encoding='utf-8')
        for name, body in (('000_baseline.sql', 'create table a(x int);'), ('b.sql', 'create table b(x int);'),
                           ('zz_baseline_views.sql', 'create view v as select 1;')):
            (root / 'backend' / 'sql' / name).write_text(body, encoding='utf-8')
        (root / 'backend' / 'sql' / 'ORDER.txt').write_text(
            '# 顺序\n000_baseline.sql\nb.sql\nzz_baseline_views.sql\n', encoding='utf-8')
        (root / 'deploy.json').write_text(json.dumps({
            'project_name': 'my-co', 'supabase_url': 'https://ref.supabase.co/', 'admin_emails': ['boss@example.com'],
            'company': {'COMPANY_SHORT': '示例', 'SITE_TITLE': '示例 ERP'},
            'feishu': {'ERP_APP_TOKEN': 'bascnERP', 'TEST_BASE_TOKEN': 'bascnTEST'}}), encoding='utf-8')
        self.root = root
        self.patches = [mock.patch.multiple(deploy, ROOT=root, STATE_DIR=root / '.deploy', STATE=root / '.deploy' / 'state.json',
                                            CONFIG=root / 'deploy.json', SQL_DIR=root / 'backend' / 'sql',
                                            FRONTEND=root / 'frontend' / 'soai-frontend')]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def all_written_text(self):
        return '\n'.join(p.read_text(encoding='utf-8') for p in self.root.rglob('*') if p.is_file())


class SqlTests(Sandbox):
    def test_runs_in_order_and_records(self):
        db = FakeDb()
        ran, skipped = deploy.apply_sql(db, deploy.sql_files(), log=lambda m: None)
        self.assertEqual((ran, skipped), (3, 0))
        bodies = [s for s, _ in db.executed if s.startswith('create table a') or s.startswith('create table b') or s.startswith('create view')]
        self.assertEqual(bodies, ['create table a(x int);', 'create table b(x int);', 'create view v as select 1;'])
        self.assertEqual(set(db.recorded), {'000_baseline.sql', 'b.sql', 'zz_baseline_views.sql'})
        self.assertIn('enable row level security', db.executed[0][0])     # 记录表本身也不让 anon 读

    def test_rerun_skips_and_warns_on_changed_file(self):
        db = FakeDb()
        deploy.apply_sql(db, deploy.sql_files(), log=lambda m: None)
        (self.root / 'backend' / 'sql' / 'b.sql').write_text('create table b(y int);', encoding='utf-8')
        logs = []
        ran, skipped = deploy.apply_sql(db, deploy.sql_files(), log=logs.append)
        self.assertEqual((ran, skipped), (0, 3))
        self.assertTrue(any('b.sql' in m and '改过' in m for m in logs))

    def test_failure_stops_and_keeps_earlier_records(self):
        db = FakeDb(fail_on='create table b')
        with self.assertRaises(deploy.Fail) as e:
            deploy.apply_sql(db, deploy.sql_files(), log=lambda m: None)
        self.assertIn('b.sql', str(e.exception))
        self.assertEqual(set(db.recorded), {'000_baseline.sql'})


class FlowTests(Sandbox):
    def run_main(self, cli, db, feishu=None, argv=()):
        out = io.StringIO()
        with mock.patch.object(deploy, 'connect', return_value=mock.MagicMock(cursor=db.cursor)), \
             mock.patch.object(deploy, 'feishu_tables', side_effect=lambda cfg, sec, state: {'ERP_APP_TOKEN': 'bascnERP', 'ORDER_TABLE_ID': 'tblOrder'}), \
             mock.patch.dict('os.environ', SECRET_VALUES), redirect_stdout(out):
            code = deploy.main(list(argv), cli=cli)
        return code, out.getvalue()

    def test_full_flow(self):
        cli, db = FakeCli(), FakeDb()
        code, out = self.run_main(cli, db)
        self.assertEqual(code, 0)
        cmds = [' '.join(c[0][:3]) for c in cli.calls]
        # 后端网址先定下来 → 前端带着它构建 → 再把前端网址设给后端 → 最后发后端和助手
        self.assertLess(cmds.index('railway domain --service'), cmds.index('vercel deploy --prod'))
        self.assertLess(cmds.index('vercel deploy --prod'), cmds.index('railway variable set'))
        self.assertEqual([c[0][3] for c in cli.calls if c[0][:2] == ['railway', 'up']], ['backend', 'coo'])
        self.assertIn('/feishu/event', out)

        be = json.loads((self.root / 'backend' / 'site_config.json').read_text(encoding='utf-8'))
        self.assertEqual(be['ADMIN_USERS'], 'boss@example.com')
        self.assertEqual(be['ALLOWED_ORIGINS'], 'https://my-co.vercel.app')
        self.assertEqual(be['ORDER_TABLE_ID'], 'tblOrder')
        self.assertEqual(be['COMPANY_SHORT'], '示例')
        fe = json.loads((self.root / 'frontend' / 'soai-frontend' / 'site_config.json').read_text(encoding='utf-8'))
        self.assertEqual(fe['API_BASE_URL'], 'https://backend-prod.up.railway.app')
        co = json.loads((self.root / 'coo' / 'site_config.json').read_text(encoding='utf-8'))
        self.assertEqual(co['ERP_BASE'], 'https://backend-prod.up.railway.app')

        sets = {(c[0][3], c[0][c[0].index('--service') + 1]): c[1] for c in cli.calls if c[0][:3] == ['railway', 'variable', 'set']}
        self.assertEqual(sets[('ERP_BASE', 'coo')], 'https://backend-prod.up.railway.app')
        self.assertEqual(sets[('COO_BASE', 'backend')], 'https://coo-prod.up.railway.app')
        self.assertEqual(sets[('COO_KEY', 'backend')], sets[('COO_KEY', 'coo')])     # 两边同一把
        self.assertEqual(sets[('RAILWAY_DOCKERFILE_PATH', 'coo')], 'coo/Dockerfile')
        self.assertEqual(sets[('PO_TARGET', 'backend')], 'supabase')

    def test_secrets_never_in_args_or_files(self):
        cli, db = FakeCli(), FakeDb()
        self.run_main(cli, db)
        args_text = '\n'.join(' '.join(c[0]) for c in cli.calls)
        files_text = self.all_written_text()
        coo_key = next(c[1] for c in cli.calls if c[0][:4] == ['railway', 'variable', 'set', 'COO_KEY'])
        for v in [*SECRET_VALUES.values(), coo_key]:
            if v == SECRET_VALUES['FEISHU_APP_ID']:
                continue
            self.assertNotIn(v, args_text)
            self.assertNotIn(v, files_text)
        # 密钥只经 stdin 传
        stdin_values = {c[1] for c in cli.calls if c[1]}
        self.assertIn('service-SECRET', stdin_values)
        self.assertIn('anon-SECRET', stdin_values)

    def test_rerun_reuses_project_services_and_urls(self):
        cli, db = FakeCli(), FakeDb()
        self.run_main(cli, db)
        cli2 = FakeCli()
        self.run_main(cli2, db)
        cmds = [' '.join(c[0][:2]) for c in cli2.calls]
        self.assertNotIn('railway init', cmds)
        self.assertNotIn('railway add', cmds)
        self.assertNotIn('railway domain', cmds)
        self.assertNotIn('railway volume', cmds)
        self.assertIn('railway link', cmds)
        self.assertNotIn('vercel link', cmds)

    def test_plan_changes_nothing(self):
        cli = FakeCli()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(deploy.main(['--plan'], cli=cli), 0)
        self.assertEqual(cli.calls, [])
        self.assertFalse((self.root / '.deploy').exists())
        self.assertIn('3 个文件', out.getvalue())

    def test_refuses_to_run_in_the_private_production_repo(self):
        (self.root / 'tools' / 'opensource').mkdir(parents=True)
        (self.root / 'tools' / 'opensource' / 'private_terms.json').write_text('{}', encoding='utf-8')
        cli = FakeCli()
        with self.assertRaises(deploy.Fail):
            deploy.main([], cli=cli)
        self.assertEqual(cli.calls, [])

    def test_bad_project_name_rejected(self):
        (self.root / 'deploy.json').write_text(json.dumps({'project_name': 'My Co', 'supabase_url': 'x', 'admin_emails': ['a@b']}),
                                               encoding='utf-8')
        with self.assertRaises(deploy.Fail):
            deploy.read_config()


class FeishuTests(unittest.TestCase):
    def test_creates_bases_when_tokens_missing_and_shares_them(self):
        cfg = {'project_name': 'my-co', 'admin_emails': ['boss@example.com'], 'feishu': {}}
        fs = FakeFeishu()
        state = {}
        with mock.patch.object(deploy, 'save_state'):
            out = deploy.feishu_tables(cfg, SECRET_VALUES, state, log=lambda m: None, client=fs)
        created = [c for c in fs.calls if c[1] == '/bitable/v1/apps']
        self.assertEqual(len(created), 2)
        shares = [c for c in fs.calls if '/permissions/' in c[1]]
        self.assertEqual([c[2]['member_id'] for c in shares], ['boss@example.com'] * 2)
        self.assertEqual(shares[0][3]['type'], 'bitable')
        self.assertTrue(out['ERP_APP_TOKEN'].startswith('bascn'))
        self.assertEqual(state['feishu']['ERP_APP_TOKEN'], out['ERP_APP_TOKEN'])
        self.assertIn('ORDER_TABLE_ID', out)        # 模板里的表都建了

    def test_given_tokens_are_used_as_is(self):
        cfg = {'project_name': 'my-co', 'admin_emails': ['boss@example.com'],
               'feishu': {'ERP_APP_TOKEN': 'bascnA', 'TEST_BASE_TOKEN': 'bascnB'}}
        fs = FakeFeishu()
        out = deploy.feishu_tables(cfg, SECRET_VALUES, {}, log=lambda m: None, client=fs)
        self.assertFalse([c for c in fs.calls if c[1] == '/bitable/v1/apps'])
        self.assertEqual((out['ERP_APP_TOKEN'], out['TEST_BASE_TOKEN']), ('bascnA', 'bascnB'))


class RealRepoTests(unittest.TestCase):
    def test_order_file_of_this_repo_resolves(self):
        files = deploy.sql_files()
        self.assertTrue(all(f.exists() for f in files))
        self.assertEqual(files[0].name, '000_baseline.sql')
        self.assertIn('storage_buckets.sql', [f.name for f in files])


if __name__ == '__main__':
    unittest.main()
