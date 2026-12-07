# -*- coding: utf-8 -*-
"""本公司的部署配置:飞书表 ID、默认负责人、线上地址……按名字取值。

为什么单独放一个地方
    这些值以前直接写在各个文件里,当 os.getenv('名字', '默认值') 的默认值。
    它们不是密钥,但属于"本公司的数据":开源版里不能带着,别人部署时也得换成自己的。
    现在默认值统一收进 site_config.json(私有,不随开源导出),代码里只留名字。

取值顺序(和原来的 os.getenv(名字, 默认值) 完全一样):
    1. 环境变量里有这个名字 → 用环境变量(哪怕是空字符串,也照用,和 os.getenv 一致)
    2. site_config.json 里有 → 用它
    3. 都没有 → 空字符串

部署
    生产仓库带着 site_config.json,线上行为不变。
    开源版只有 site_config.example.json(键齐全、值为空):复制成 site_config.json 填自己的值,
    或者全部用环境变量配置。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_PATH = Path(os.getenv('SITE_CONFIG_PATH') or (_HERE / 'site_config.json'))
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


def get(name: str) -> str:
    """按名字取一项配置。语义同 os.getenv(name, <私有默认值>)。"""
    if name in os.environ:
        return os.environ[name]
    return _load().get(name, '')


def file_value(name: str) -> str:
    """只看私有配置文件、不看环境变量的值(给"环境变量为空时回落到文件"的场合)。"""
    return _load().get(name, '')


def names() -> list[str]:
    """私有配置里有哪些键(给测试和示例文件生成用)。"""
    return sorted(_load())


def get_list(name: str) -> list[str]:
    """逗号分隔的一组值(如本公司的几个开票主体),去空白、去空项。"""
    return [x.strip() for x in get(name).split(',') if x.strip()]


def get_json(name: str, default=None):
    """值是一段 JSON(如报价联系人名单)。没配或写坏了返回 default,不让整个模块导入失败。"""
    raw = get(name).strip()
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


# 模板(采购单、报价单、出库单……)里要印的本公司信息。各模板的 jinja Environment 都把它放进 globals;
# 没放的(比如测试里自己建的 Environment)渲染成空字符串,不报错。
TEMPLATE_KEYS = ('COMPANY_SHORT', 'COMPANY_LEGAL_NAME', 'COMPANY_PO_ENTITY', 'COMPANY_OFFICE_EMAIL')


def template_globals() -> dict[str, str]:
    return {k.lower(): get(k) for k in TEMPLATE_KEYS}
