"""本公司部署配置:取值语义同 os.getenv(名字, 默认值);代码里不再写死本公司的值。"""
import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
import site_config  # noqa: E402


def _with_file(content):
    d = tempfile.mkdtemp()
    p = Path(d) / 'site_config.json'
    p.write_text(json.dumps(content, ensure_ascii=False), encoding='utf-8')
    return p


class Semantics(unittest.TestCase):
    def setUp(self):
        self._saved = (site_config._PATH, site_config._values)

    def tearDown(self):
        site_config._PATH, site_config._values = self._saved

    def use(self, content):
        site_config._PATH, site_config._values = _with_file(content), None

    def test_env_wins_even_when_empty_like_getenv(self):
        self.use({'X_TABLE': 'from-file'})
        with patch.dict(os.environ, {'X_TABLE': 'from-env'}):
            self.assertEqual(site_config.get('X_TABLE'), 'from-env')
        with patch.dict(os.environ, {'X_TABLE': ''}):
            self.assertEqual(site_config.get('X_TABLE'), '')
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('X_TABLE', None)
            self.assertEqual(site_config.get('X_TABLE'), 'from-file')

    def test_missing_key_and_missing_file_give_empty(self):
        self.use({'_说明': 'x', 'A': 'a', 'BAD': 3})
        os.environ.pop('NOPE', None)
        self.assertEqual(site_config.get('NOPE'), '')
        self.assertEqual(site_config.names(), ['A'])
        site_config._PATH, site_config._values = Path(tempfile.mkdtemp()) / 'absent.json', None
        self.assertEqual(site_config.get('A'), '')


class Helpers(unittest.TestCase):
    def setUp(self):
        self._saved = (site_config._PATH, site_config._values)
        site_config._PATH, site_config._values = _with_file({'L': ' a, b ,,c ', 'J': '[{"name": "x"}]', 'BAD': '{'}), None

    def tearDown(self):
        site_config._PATH, site_config._values = self._saved

    def test_list_json_and_template_globals(self):
        for k in ('L', 'J', 'BAD', 'NONE', *site_config.TEMPLATE_KEYS):
            os.environ.pop(k, None)
        self.assertEqual(site_config.get_list('L'), ['a', 'b', 'c'])
        self.assertEqual(site_config.get_list('NONE'), [])
        self.assertEqual(site_config.get_json('J'), [{'name': 'x'}])
        self.assertEqual(site_config.get_json('BAD', []), [])
        self.assertEqual(site_config.get_json('NONE', 'd'), 'd')
        self.assertEqual(set(site_config.template_globals()), {k.lower() for k in site_config.TEMPLATE_KEYS})


class Files(unittest.TestCase):
    def test_example_has_every_key_and_no_values(self):
        real = json.loads((BACKEND / 'site_config.json').read_text(encoding='utf-8'))
        example = json.loads((BACKEND / 'site_config.example.json').read_text(encoding='utf-8'))
        keys = lambda d: sorted(k for k in d if not k.startswith('_'))
        self.assertEqual(keys(real), keys(example))
        self.assertTrue(all(v == '' for k, v in example.items() if not k.startswith('_')))

    def test_fake_test_config_and_frontend_example_match(self):
        """测试用的假配置、前端的示例配置,键都要和各自的私有配置一致。"""
        keys = lambda p: sorted(k for k in json.loads(p.read_text(encoding='utf-8')) if not k.startswith('_'))
        self.assertEqual(keys(BACKEND / 'site_config.json'), keys(BACKEND / 'tests' / 'site_config.test.json'))
        fe = BACKEND.parent / 'frontend' / 'soai-frontend'
        self.assertEqual(keys(fe / 'site_config.json'), keys(fe / 'site_config.example.json'))
        self.assertTrue(all(v in ('', []) for k, v in json.loads((fe / 'site_config.example.json').read_text(encoding='utf-8')).items()
                            if not k.startswith('_')))

    def test_every_name_used_in_code_is_configured(self):
        """代码里 site_config.get('名字') 的名字都要在私有配置里,否则线上会拿到空值。"""
        configured = set(json.loads((BACKEND / 'site_config.json').read_text(encoding='utf-8')))
        used = set()
        for p in BACKEND.glob('*.py'):
            for node in ast.walk(ast.parse(p.read_text(encoding='utf-8'))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in ('get', 'get_list', 'get_json')
                        and getattr(node.func.value, 'id', '') == 'site_config'):
                    self.assertTrue(node.args and isinstance(node.args[0], ast.Constant), f'{p.name}:{node.lineno}')
                    used.add(node.args[0].value)
        used |= set(site_config.TEMPLATE_KEYS)
        self.assertTrue(used)
        self.assertEqual(sorted(used - configured), [])

    @unittest.skipUnless((BACKEND.parent / 'tools' / 'opensource' / 'export.py').exists(), '导出工具只在私有仓库里(公开版不带它)')
    def test_private_file_never_exported(self):
        sys.path.insert(0, str(BACKEND.parent / 'tools' / 'opensource'))
        import export
        self.assertTrue(export.never_export('backend/site_config.json'))
        self.assertFalse(export.never_export('backend/site_config.example.json'))


if __name__ == '__main__':
    unittest.main()
