"""PD recipe value validation; same manual limits as PDTest v0.4.0."""
import hashlib
import json
import math
STAGES = {1:2,2:2,3:1,4:3,5:3}

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def numeric(value, low, high, step, label):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{label} 必须在 {low:g}～{high:g} 范围内。')
    if not math.isclose(value / step, round(value / step), abs_tol=1e-5, rel_tol=0):
        raise ValueError(f'{label} 的步进必须为 {step:g}。')
    return round(value / step) * step


def validate_recipe(value):
    if not isinstance(value, dict):
        raise ValueError('配方必须为对象。')
    method = value.get('method')
    if type(method) is not int or method not in STAGES:
        raise ValueError('请选择 Method 1～5。')
    model = value.get('module_model')
    if model not in ('A195004', 'A195005'):
        raise ValueError('请先读取已识别高压模块的仪器配方。')
    stages = value.get('stages')
    if not isinstance(stages, list) or len(stages) != STAGES[method]:
        raise ValueError('Stage 数量与 Method 不匹配。')
    if type(value.get('open_correction_enabled')) is not bool:
        raise ValueError('缺少开路电流归零开关。')
    result = {'method': method, 'module_model': model,
              'open_correction_enabled': value['open_correction_enabled'], 'stages': []}
    for index, row in enumerate(stages, 1):
        if not isinstance(row, dict) or type(row.get('stage')) is not int or row['stage'] != index:
            raise ValueError('Stage 编号必须按顺序排列。')
        out = {'stage': index}
        bounds = {
            'voltage_v': (100, 10000 if model == 'A195004' else 5000, 100),
            'pd_range': (1, 2 if model == 'A195004' else 4, 1),
            'pd_count': (1, 10, 1),
            'pd_max_pc': (0, 999999999, 1),
            'pd_average_pc': (0, 99999, 1),
            'current_high_a': (1e-7, .01 if model == 'A195004' else .003, 1e-7),
            'current_low_a': (0, .01 if model == 'A195004' else .003, 1e-7),
        }
        for key, (low, high, step) in bounds.items():
            out[key] = numeric(row.get(key), low, high, step, f'Stage {index} {key}')
        frequencies = (50, 60, 100, 200, 300, 400, 500, 600) if model == 'A195004' else (50, 60)
        if type(row.get('frequency_hz')) not in (int, float) or row['frequency_hz'] not in frequencies:
            raise ValueError(f'Stage {index} 频率不受 {model} 支持。')
        out['frequency_hz'] = int(row['frequency_hz'])
        if out['current_low_a'] > out['current_high_a']:
            raise ValueError(f'Stage {index} 电流下限不能大于上限。')
        if model == 'A195004':
            v = row.get('flashover_a')
            out['flashover_a'] = 0.0 if v == 0 and type(v) in (int, float) else numeric(v, .0001, .02, .0001, 'Flashover A')
        for timing in ('rise', 'test', 'fall', 'delay', 'pause'):
            key = timing + '_s'; v = row.get(key)
            if timing == 'pause' and (method not in (2, 5) or index == STAGES[method]):
                if v is not None:
                    raise ValueError(f'Stage {index} 没有暂停时间字段。')
                out[key] = None
            else:
                out[key] = None if v is None else numeric(v, 0 if timing == 'delay' else .3 if timing == 'test' else .1,
                                                         99.9, .1, f'Stage {index} {key}')
        result['stages'].append(out)
    return result


