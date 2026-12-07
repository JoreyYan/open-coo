"""backend/tests 下的测试统一读假配置(site_config.test.json),不读本公司的私有配置。

这样测试断言里写的都是假值,开源版拿到也能跑;本仓库的真实配置换了,测试也不受影响。
要在测试里用真实配置,自己设 SITE_CONFIG_PATH 再导入。
"""
import os
from pathlib import Path

os.environ.setdefault('SITE_CONFIG_PATH', str(Path(__file__).with_name('site_config.test.json')))
