"""设计引擎可选导入:只放过设计模块本身不存在,别的导入错误照常抛。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from design_optional import Optional  # noqa: E402


class OptionalImport(unittest.TestCase):
    def test_missing_design_module_is_tolerated(self):
        opt = Optional({'no_such_design_module_x'})
        with opt:
            import no_such_design_module_x  # noqa: F401
        self.assertFalse(opt.available)
        self.assertEqual(opt.missing, ['no_such_design_module_x'])

    def test_other_missing_modules_still_raise(self):
        opt = Optional({'no_such_design_module_x'})
        with self.assertRaises(ModuleNotFoundError):
            with opt:
                import no_such_other_module_y  # noqa: F401
        self.assertTrue(opt.available)

    def test_other_errors_still_raise(self):
        with self.assertRaises(ValueError):
            with Optional():
                raise ValueError('boom')

    def test_present_modules_keep_it_available(self):
        opt = Optional({'json'})
        with opt:
            import json  # noqa: F401
        self.assertTrue(opt.available)


if __name__ == '__main__':
    unittest.main()
