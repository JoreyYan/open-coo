"""dsh 这边取本公司配置的入口:就是 coo/coo_config.py(值在 coo/site_config.json)。

dsh 的模块有的直接跑、有的被别的进程导入,不一定事先把 coo/ 放进了 sys.path,所以这里补上(放在最后,不抢别的模块)。
"""
import sys
from pathlib import Path

_COO = str(Path(__file__).resolve().parents[1] / 'coo')
if _COO not in sys.path:
    sys.path.append(_COO)

from coo_config import default, get  # noqa: E402,F401
