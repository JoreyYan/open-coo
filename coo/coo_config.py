# -*- coding: utf-8 -*-
"""助手(coo + dsh)的本公司配置:默认收件人、内部邮箱域名、主群、ERP 地址、飞书表格编号……

和后端的 backend/site_config.py 同一个做法,只是单独一份(两个服务分开部署,名字也故意不同,
免得测试里两边都在 sys.path 上时导错模块):
    值放在 coo/site_config.json(私有,不随开源导出;公开版带 site_config.example.json)。
    这份文件在 coo/ 下、被 git 跟踪,dsh/package_release.py 打的发布包里有它,线上行为不变。

两种取法,对应原来的两种写法,语义完全一样:
    get(名字)       == os.getenv(名字, 私有默认值)        环境变量在(哪怕是空串)就用环境变量
    default(名字)   == 私有默认值,给 `os.getenv(名字) or default(名字)` 这种"空串也算没配"的写法用
"""
from __future__ import annotations

import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_PATH = Path(os.getenv('COO_SITE_CONFIG_PATH') or (_HERE / 'site_config.json'))
_values: dict[str, str] | None = None


def _load() -> dict[str, str]:
    global _values
    if _values is None:
        try:
            raw = json.loads(_PATH.read_text(encoding='utf-8'))
        except FileNotFoundError:
            raw = {}
        _values = {k: v for k, v in raw.items() if not k.startswith('_') and isinstance(v, str)}
    return _values


def default(name: str) -> str:
    """私有配置里的值(不看环境变量);没有就是空字符串。"""
    return _load().get(name, '')


def get(name: str) -> str:
    """语义同 os.getenv(name, <私有默认值>)。"""
    if name in os.environ:
        return os.environ[name]
    return default(name)


def names() -> list[str]:
    return sorted(_load())
