"""设计工具(/ai)用的设计引擎是可选的。

backend/core、backend/application 和几个端子接口不在开源范围。线上一定有;开源版里没有时,
相关接口不注册、优化任务报"未安装设计引擎"。

只放过"这几个模块本身不存在"(ModuleNotFoundError 且缺的就是它们);它们内部别的导入出错照常抛,
免得线上因为某个依赖坏了而悄悄关掉功能。
"""

DESIGN_ONLY = frozenset({'design_api', 'application', 'application.optimize_from_supabase_v2', 'terminal_config_api',
                         'terminal_templates_api', 'hg_calc_api', 'terminal_layout_v2'})


class Optional:
    """with optional: <导入设计引擎>;没装就记下 available=False,不抛。"""

    def __init__(self, names=DESIGN_ONLY):
        self.names = frozenset(names)
        self.available = True
        self.missing = []

    def __enter__(self):
        return self

    def __exit__(self, kind, err, tb):
        if kind is ModuleNotFoundError and err.name in self.names:
            self.available = False
            self.missing.append(err.name)
            return True
        return False


optional = Optional()
