"""China business-day filters shared by production lists and summaries."""
from datetime import datetime, time, timezone, timedelta
import re

CHINA = timezone(timedelta(hours=8))


def timestamp(value, end=False):
    """Expand a YYYY-MM-DD business date; timestamp inputs require a timezone."""
    if value is None or value == '':
        return None
    if not isinstance(value, str):
        raise ValueError('日期必须为字符串。')
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        return datetime.combine(datetime.fromisoformat(value).date(), time.max if end else time.min,
                                CHINA).isoformat()
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('时间必须包含时区。')
    return parsed.isoformat()


def window(start, end):
    """Return validated inclusive timestamps without inventing an omitted bound."""
    start, end = timestamp(start), timestamp(end, end=True)
    if start and end and datetime.fromisoformat(end) < datetime.fromisoformat(start):
        raise ValueError('截止时间不能早于开始时间。')
    return start, end


def page_context(value):
    """Validate browser-supplied query filters without accepting tool or actor fields."""
    if value is None:
        return None
    if not isinstance(value,dict) or value.get('kind')!='production' or set(value)!={'kind','filters'}:
        raise ValueError('看板上下文无效。')
    fields=value['filters']
    allowed={'company','line','station','product_code','since','until'}
    if not isinstance(fields,dict) or set(fields)-allowed or any(
            not isinstance(v,str) or len(v)>200 for v in fields.values()):
        raise ValueError('看板筛选条件无效。')
    result={k:v for k,v in fields.items() if v}
    start,end=window(result.get('since'),result.get('until'))
    if start:result['since']=start
    if end:result['until']=end
    return {'kind':'production','filters':result,'timezone':'Asia/Shanghai'}
