"""这里的测试统一读假配置 coo/site_config.test.json,不读本公司的私有配置(开源版拿到也能跑)。"""
import os
from pathlib import Path

os.environ.setdefault('COO_SITE_CONFIG_PATH', str(Path(__file__).resolve().parents[1] / 'coo' / 'site_config.test.json'))
