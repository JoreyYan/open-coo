"""助手的本公司配置:语义同 os.getenv;键与假配置、示例一致;私有文件不导出。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

COO = Path(__file__).resolve().parent
sys.path.insert(0, str(COO))
import coo_config  # noqa: E402


class Semantics(unittest.TestCase):
    def setUp(self):
        self._saved = (coo_config._PATH, coo_config._values)
        p = Path(tempfile.mkdtemp()) / 'site_config.json'
        p.write_text(json.dumps({'_x': 'y', 'A': 'from-file', 'N': 3}), encoding='utf-8')
        coo_config._PATH, coo_config._values = p, None

    def tearDown(self):
        coo_config._PATH, coo_config._values = self._saved

    def test_get_is_getenv_and_default_ignores_env(self):
        with patch.dict(os.environ, {'A': ''}):
            self.assertEqual(coo_config.get('A'), '')          # 环境变量在,哪怕是空串
            self.assertEqual(coo_config.default('A'), 'from-file')
        os.environ.pop('A', None)
        self.assertEqual(coo_config.get('A'), 'from-file')
        self.assertEqual(coo_config.get('MISSING'), '')
        self.assertEqual(coo_config.names(), ['A'])


class Files(unittest.TestCase):
    def test_test_and_example_configs_have_the_same_keys(self):
        keys = lambda n: sorted(k for k in json.loads((COO / n).read_text(encoding='utf-8')) if not k.startswith('_'))
        self.assertEqual(keys('site_config.json'), keys('site_config.test.json'))
        self.assertEqual(keys('site_config.json'), keys('site_config.example.json'))
        ex = json.loads((COO / 'site_config.example.json').read_text(encoding='utf-8'))
        self.assertTrue(all(v == '' for k, v in ex.items() if not k.startswith('_')))

    @unittest.skipUnless((COO.parent / 'tools' / 'opensource' / 'export.py').exists(),
                         '导出工具只在私有仓库里(公开版不带它)')
    def test_private_file_is_never_exported(self):
        sys.path.insert(0, str(COO.parent / 'tools' / 'opensource'))
        import export
        self.assertTrue(export.never_export('coo/site_config.json'))
        chosen = set(export.select_files(export.repo_root()))
        self.assertNotIn('coo/site_config.json', chosen)


if __name__ == '__main__':
    unittest.main()
