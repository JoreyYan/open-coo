"""W2-2:出货链 8 张表在 Supabase 里"照飞书原样"存时,原来由飞书替我们做的事。纯函数,不碰网络和数据库。

- write_value():接口写进来的值(飞书写入格式) → 存储格式
- from_feishu():飞书读出来的记录 → 存储格式(种子、对账用)
- assemble():存储 → 飞书读出来的样子,含关联显示文字、公式、查找引用、附件地址
- autonumber():自动编号

格式按 2026-10 对这个飞书库的实测:文本是字符串;数字也是字符串("100"、"0.065");日期是毫秒整数;
每个字段都返回,空的是 null;关联是 [{record_ids, table_id, text, text_arr, type}],空关联 record_ids 是 null;
公式结果是数字;查找引用按目标列类型返回(文本是片段+逗号片段,公式是一个逗号拼好的片段,自动编号是 {number, sequence})。
存储格式:写得进的字段照读出格式存;关联只存 record_id 数组;附件只存 file_token/name/size/type;
自动编号存值;公式和查找引用不存,读的时候现算(查找引用要读采购表等,现算才不会过时)。
"""
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import quote

CN = timezone(timedelta(hours=8))

LOCAL_NAMES = ('订单', '交付计划批次', 'INV出货单主表', 'INV出货明细', '出库单头表', '出库记录', '仓库', '报价记录表',
               '采购执行', '产品成本')

T_TEXT, T_NUMBER, T_SELECT, T_MULTI, T_DATE, T_CHECKBOX = 1, 2, 3, 4, 5, 7
T_USER, T_PHONE, T_URL, T_ATTACH, T_LINK, T_LOOKUP, T_FORMULA, T_DUPLEX = 11, 13, 15, 17, 18, 19, 20, 21
T_AUTO = 1005
SYSTEM_TYPES = (1001, 1002, 1003, 1004)
LINK_TYPES = (T_LINK, T_DUPLEX)
COMPUTED_TYPES = (T_LOOKUP, T_FORMULA, T_AUTO) + SYSTEM_TYPES
WRITABLE_TYPES = (T_TEXT, T_NUMBER, T_SELECT, T_MULTI, T_DATE, T_CHECKBOX, T_USER, T_PHONE, T_URL, T_ATTACH,
                  T_LINK, T_DUPLEX)

# 飞书的错误码(多维表格):接口原来就按 code != 0 处理,这里用同一套
E_RECORD_NOT_FOUND = 1254043
E_FIELD_NOT_FOUND = 1254045
E_TEXT = 1254060
E_NUMBER = 1254061
E_SELECT = 1254062
E_DATE = 1254064
E_CHECKBOX = 1254065
E_LINK = 1254067
E_ATTACH = 1254069
E_COMPUTED = 1254070          # 写公式/查找引用/自动编号
E_UNSUPPORTED = 1254099       # 这层没实现的写法(带筛选条件的查询等):明确报错,不悄悄给错数据


class FieldError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


# ---------------- 表结构 ----------------

class Table:
    """一张表的字段定义(飞书 fields 接口原样:field_id/field_name/type/property/is_primary)"""

    def __init__(self, table_id, name, fields):
        self.id, self.name, self.fields = table_id, name, list(fields)
        self.by_name = {f['field_name']: f for f in self.fields}
        self.by_id = {f['field_id']: f for f in self.fields}
        prim = [f for f in self.fields if f.get('is_primary')]
        self.primary = prim[0]['field_name'] if prim else (self.fields[0]['field_name'] if self.fields else None)

    def field(self, name):
        f = self.by_name.get(name)
        if not f:
            raise FieldError(E_FIELD_NOT_FOUND, f'FieldNameNotFound: {name}')
        return f

    def auto_fields(self):
        return [f for f in self.fields if f['type'] == T_AUTO]

    def select_options(self, name):
        return [o.get('name') for o in ((self.by_name.get(name) or {}).get('property') or {}).get('options') or []]


# ---------------- 值的格式 ----------------

def fmt_number(v):
    """数字 → 飞书读出来的字符串:整数不带小数点,小数去掉末尾 0(2.50 → "2.5")"""
    if isinstance(v, bool):
        raise ValueError('bool')
    if isinstance(v, float):
        d = Decimal(repr(v))
    elif isinstance(v, int):
        d = Decimal(v)
    else:
        s = str(v).strip().replace(',', '')
        if not s:
            raise ValueError('empty')
        d = Decimal(s)
    if not d.is_finite():
        raise ValueError('not finite')
    if d == d.to_integral_value():
        return str(int(d))
    return format(d.normalize(), 'f')


def _num(v):
    """读出格式的值 → 数字(公式用);空或不是数字 → None"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return Decimal(repr(v)) if isinstance(v, float) else Decimal(v)
    t = display_text(v).strip().replace(',', '')
    if not t:
        return None
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def _json_num(d):
    if d is None:
        return None
    if d == d.to_integral_value():
        return int(d)
    return float(d)


def display_text(v):
    """任意读出格式的值 → 显示文字(关联、查找引用比较,链接显示用)"""
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return fmt_number(v)
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        if 'text_arr' in v or 'record_ids' in v:
            return ','.join(str(t) for t in (v.get('text_arr') or []) if t is not None)
        if 'number' in v:
            return str(v.get('number') or '')
        if 'file_token' in v:
            return str(v.get('name') or '')
        for k in ('text', 'name', 'link'):
            if v.get(k) not in (None, ''):
                return str(v[k])
        return ''
    if isinstance(v, list):
        if not v:
            return ''
        if all(isinstance(x, dict) and 'text' in x and not ({'text_arr', 'record_ids', 'file_token'} & set(x))
               for x in v):
            return ''.join(str(x.get('text') or '') for x in v)      # 富文本片段 / 查找引用的文本片段
        if all(isinstance(x, str) for x in v):
            return ','.join(v)                                         # 多选
        return ','.join(t for t in (display_text(x) for x in v) if t)
    return str(v)


def link_ids(v):
    """关联字段的值(写入格式的 id 数组,或读出格式)→ record_id 数组。
    飞书分得清"从没填过"(读出 record_ids 是 null)和"填过又清空"(record_ids 是 []),这里也分:
    读出格式里 record_ids 是 null → 返回 None。"""
    if v is None:
        return []
    if isinstance(v, list) and len(v) == 1 and isinstance(v[0], dict) and 'record_ids' in v[0] \
            and v[0].get('record_ids') is None and not v[0].get('link_record_ids'):
        return None
    items = v if isinstance(v, list) else [v]
    out = []
    for x in items:
        if isinstance(x, str):
            if x:
                out.append(x)
        elif isinstance(x, dict):
            out += [r for r in (x.get('record_ids') or x.get('link_record_ids') or []) if isinstance(r, str) and r]
        else:
            raise FieldError(E_LINK, f'LinkFieldConvFail: {x!r}')
    seen, uniq = set(), []
    for r in out:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq


def write_value(table, name, value, file_meta=None, current=None):
    """接口写入的一个字段值 → 存储格式。file_meta(token) → {name,size,type} 或 None;current:原存储值"""
    f = table.field(name)
    t = f['type']
    if t in COMPUTED_TYPES:
        raise FieldError(E_COMPUTED, f'{name} 是公式/查找引用/自动编号,不能写')
    if t not in WRITABLE_TYPES:
        raise FieldError(E_UNSUPPORTED, f'{name}:字段类型 {t} 还不支持写')
    if t in LINK_TYPES:
        return link_ids(value) or []          # 写入时清空 = [](飞书读出 record_ids: [])
    if value is None:
        return None
    if t == T_TEXT:
        if isinstance(value, bool):
            raise FieldError(E_TEXT, f'TextFieldConvFail: {name}')
        if isinstance(value, (int, float)):
            return fmt_number(value)
        if isinstance(value, list):
            value = display_text(value)
        if not isinstance(value, str):
            raise FieldError(E_TEXT, f'TextFieldConvFail: {name}')
        return value                          # 空字符串飞书也照存 ""(订单「单价」有 4 条)
    if t == T_NUMBER:
        if isinstance(value, str) and not value.strip():
            return None
        try:
            return fmt_number(value)
        except (ValueError, InvalidOperation):
            raise FieldError(E_NUMBER, f'NumberFieldConvFail: {name}={value!r}')
    if t == T_SELECT:
        if not isinstance(value, str):
            raise FieldError(E_SELECT, f'SingleSelectFieldConvFail: {name}')
        return value if value != '' else None
    if t == T_MULTI:
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise FieldError(E_SELECT, f'MultiSelectFieldConvFail: {name}')
        return value or None
    if t == T_DATE:
        if isinstance(value, bool):
            raise FieldError(E_DATE, f'DatetimeFieldConvFail: {name}')
        try:
            return int(value)
        except (TypeError, ValueError):
            raise FieldError(E_DATE, f'DatetimeFieldConvFail: {name}={value!r}')
    if t == T_CHECKBOX:
        if not isinstance(value, bool):
            raise FieldError(E_CHECKBOX, f'CheckboxFieldConvFail: {name}')
        return value
    if t == T_ATTACH:
        if not isinstance(value, list):
            raise FieldError(E_ATTACH, f'AttachFieldConvFail: {name}')
        known = {x.get('file_token'): x for x in (current or []) if isinstance(x, dict)}
        out = []
        for x in value:
            tok = x.get('file_token') if isinstance(x, dict) else None
            if not tok:
                raise FieldError(E_ATTACH, f'AttachFieldConvFail: {name}')
            meta = known.get(tok) or (file_meta(tok) if file_meta else None) or \
                (x if isinstance(x, dict) and x.get('name') else None) or {}
            out.append({'file_token': tok, 'name': meta.get('name') or '', 'size': meta.get('size') or 0,
                        'type': meta.get('type') or meta.get('mime') or ''})
        return out or None
    # 人员、电话、超链接:原样存
    return value


def from_feishu(table, fields):
    """飞书读出来的 fields → 存储格式(去掉公式/查找引用,关联只留 id,附件去掉临时地址)"""
    out = {}
    for name, v in (fields or {}).items():
        f = table.by_name.get(name)
        if not f or f['type'] in (T_LOOKUP, T_FORMULA) or f['type'] in SYSTEM_TYPES:
            continue
        if f['type'] in LINK_TYPES:
            out[name] = link_ids(v)
        elif f['type'] == T_ATTACH and isinstance(v, list):
            out[name] = [{k: x.get(k) for k in ('file_token', 'name', 'size', 'type')} for x in v
                         if isinstance(x, dict)] or None
        else:
            out[name] = v
    return out


def to_write_payload(table, stored):
    """存储格式 → 业务代码会发给飞书的写入格式(回放测试用):数字发数字,关联发 id 数组,附件发 file_token"""
    out = {}
    for name, v in stored.items():
        f = table.by_name.get(name)
        if not f or f['type'] in COMPUTED_TYPES or v is None:
            continue
        if f['type'] == T_NUMBER:
            d = Decimal(v)
            out[name] = int(d) if d == d.to_integral_value() else float(d)
        elif f['type'] == T_ATTACH and v:
            out[name] = [{'file_token': x['file_token']} for x in v]
        else:
            out[name] = v
    return out


# ---------------- 自动编号 ----------------

def autonumber(field, seq, created_ms):
    """自动编号字段的值。auto_increment_number → "12";custom → 按 options 拼(created_time 用北京时间)"""
    auto = (field.get('property') or {}).get('auto_serial') or {}
    if auto.get('type') != 'custom':
        return str(seq)
    parts = []
    for o in auto.get('options') or []:
        if o.get('type') == 'created_time':
            fmt = (o.get('value') or 'yyyyMMdd').replace('yyyy', '%Y').replace('MM', '%m').replace('dd', '%d')
            parts.append(datetime.fromtimestamp(created_ms / 1000, CN).strftime(fmt))
        elif o.get('type') == 'fixed_text':
            parts.append(o.get('value') or '')
        elif o.get('type') == 'system_number':
            parts.append(str(seq).zfill(int(o.get('value') or 1)))
        else:
            raise FieldError(E_UNSUPPORTED, f'自动编号规则 {o.get("type")} 不支持')
    return ''.join(parts)


def autonumber_seq(value):
    """自动编号的值 → 序号(取最后一段数字)"""
    m = re.search(r'(\d+)\D*$', str(value or ''))
    return int(m.group(1)) if m else 0


# ---------------- 公式 ----------------

_TOKEN = re.compile(r'\s*(?:(bitable::\$table\[\w+\]\.\$field\[(\w+)\])|(\d+(?:\.\d+)?)|([A-Z]+)\(|([-+*/(),]))')


class _Formula:
    """够用的小解析器:字段引用、数字、+ - * /、括号、ROUND(x, n)、VALUE(x)。认不出的公式在建表结构时就报错。"""

    def __init__(self, expr):
        self.toks, pos = [], 0
        expr = expr.strip()
        while pos < len(expr):
            m = _TOKEN.match(expr, pos)
            if not m or m.end() == pos:
                raise FieldError(E_UNSUPPORTED, f'公式不支持:{expr}')
            if m.group(2):
                self.toks.append(('field', m.group(2)))
            elif m.group(3):
                self.toks.append(('num', Decimal(m.group(3))))
            elif m.group(4):
                if m.group(4) not in ('ROUND', 'VALUE'):
                    raise FieldError(E_UNSUPPORTED, f'公式函数 {m.group(4)} 不支持:{expr}')
                self.toks.append(('fn', m.group(4)))
            else:
                self.toks.append(('op', m.group(5)))
            pos = m.end()
        self.fields = [v for k, v in self.toks if k == 'field']

    def eval(self, get):
        """get(field_id) → 读出格式的值。空当 0(飞书算术里空就是 0)"""
        self.i = 0
        v = self._expr(get)
        if self.i != len(self.toks):
            raise FieldError(E_UNSUPPORTED, '公式多余内容')
        return v

    def _peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def _take(self, op=None):
        t = self._peek()
        if op is not None and t != ('op', op):
            raise FieldError(E_UNSUPPORTED, f'公式缺 {op}')
        self.i += 1
        return t

    def _expr(self, get):
        v = self._term(get)
        while self._peek() in (('op', '+'), ('op', '-')):
            op = self._take()[1]
            r = self._term(get)
            v = v + r if op == '+' else v - r
        return v

    def _term(self, get):
        v = self._atom(get)
        while self._peek() in (('op', '*'), ('op', '/')):
            op = self._take()[1]
            r = self._atom(get)
            v = v * r if op == '*' else (v / r if r else Decimal(0))
        return v

    def _atom(self, get):
        k, val = self._take()
        if k == 'num':
            return val
        if k == 'field':
            return _num(get(val)) or Decimal(0)
        if k == 'op' and val == '-':
            return -self._atom(get)
        if k == 'op' and val == '(':
            v = self._expr(get)
            self._take(')')
            return v
        if k == 'fn' and val == 'VALUE':
            v = self._expr(get)
            self._take(')')
            return v
        if k == 'fn' and val == 'ROUND':
            v = self._expr(get)
            self._take(',')
            n = int(self._expr(get))
            self._take(')')
            return v.quantize(Decimal(1).scaleb(-n), rounding=ROUND_HALF_UP)
        raise FieldError(E_UNSUPPORTED, f'公式写法不支持:{val}')


# ---------------- 查找引用 ----------------

_LOOKUP_EQ = re.compile(r'^bitable::\$table\[(\w+)\]\.FILTER\(CurrentValue\.\$column\[(\w+)\]=bitable::\$table\[\w+\]'
                        r'\.\$field\[(\w+)\]\)\.\$column\[(\w+)\]\.LISTCOMBINE\(\)$')
_LOOKUP_CONTAIN = re.compile(r'^bitable::\$table\[(\w+)\]\.FILTER\(CurrentValue\.\$column\[(\w+)\]\.CONTAIN\('
                             r'bitable::\$table\[\w+\]\.\$field\[(\w+)\]\)\)\.\$column\[(\w+)\]\.LISTCOMBINE\(\)$')


class _Lookup:
    """目标表.FILTER(目标列 = 本表字段 / 目标列.CONTAIN(本表字段)).结果列.LISTCOMBINE()"""

    def __init__(self, formula):
        m, op = _LOOKUP_EQ.match(formula or ''), 'eq'
        if not m:
            m, op = _LOOKUP_CONTAIN.match(formula or ''), 'contain'
        if not m:
            raise FieldError(E_UNSUPPORTED, f'查找引用不支持:{formula}')
        self.target, self.column, self.current, self.result = m.groups()
        self.op = op


def _combine(result_field, values):
    """查找引用匹配到的各行结果列的值 → 飞书读出格式"""
    t = result_field['type']
    vals = [v for v in values if v not in (None, '', [])]
    if not vals:
        return None
    if t == T_AUTO:
        return [{'number': str(v), 'sequence': str(autonumber_seq(v))} for v in vals]
    if t == T_SELECT:
        options = (result_field.get('property') or {}).get('options') or []
        by_name = {o.get('name'): o.get('id') for o in options if o.get('id')}
        ids = {o.get('id') for o in options if o.get('id')}
        out = []
        for value in vals:
            text = display_text(value)
            option_id = text if text in ids else by_name.get(text)
            if not option_id:
                raise FieldError(E_SELECT, f'{result_field["field_name"]}:查找引用值尚未登记为选项')
            out.append(option_id)
        return out
    if t in (T_DATE, 1001, 1002):
        out = []
        for value in vals:
            number = _num(value)
            if number is None:
                raise FieldError(E_DATE, f'{result_field["field_name"]}:查找引用日期无效')
            out.append(int(number))
        return out
    if t != T_TEXT:
        # 公式、关联等:一个片段,逗号拼好(仓库「关联产品」「供应商」、订单「智子料号」实测如此)。
        # 结果列是公式时飞书按文字排序(订单「智子料号」16 条实测),其余按目标 record_id 顺序。
        texts = [s for s in (display_text(v) for v in vals) if s]
        if t == T_FORMULA:
            texts.sort()
        return [{'text': ','.join(texts), 'type': 'text'}] if texts else None
    out = []
    for v in vals:                            # 文本列:每个值一个片段,中间夹逗号片段(仓库「采购订单」)
        if out:
            out.append({'text': ',', 'type': 'text'})
        out.append({'text': display_text(v), 'type': 'text'})
    return out


# ---------------- 组装读出格式 ----------------

def attachment_urls(table_id, token, rev=0):
    extra = quote(json.dumps({'bitablePerm': {'tableId': table_id, 'rev': rev}}, separators=(',', ':')))
    base = 'https://open.feishu.cn/open-apis/drive/v1/medias'
    return (f'{base}/{token}/download?extra={extra}',
            f'{base}/batch_get_tmp_download_url?file_tokens={token}&extra={extra}')


def check_supported(table):
    """建表结构时检查:公式、查找引用都认得出来"""
    for f in table.fields:
        if f['type'] == T_FORMULA:
            _Formula((f.get('property') or {}).get('formula_expression') or '')
        elif f['type'] == T_LOOKUP:
            _Lookup((f.get('property') or {}).get('formula'))


class Context:
    """组装时要用到的外部数据。tables:{table_id: Table};
    link_text(table_id, record_id) → 显示文字,记录不存在返回 None;
    rows(table_id) → 那张表全部记录 [{record_id, fields(读出格式)}](查找引用用)"""

    def __init__(self, tables, link_text, rows):
        self.tables, self.link_text, self.rows = tables, link_text, rows
        self._formula, self._lookup = {}, {}

    def formula(self, f):
        k = f['field_id']
        if k not in self._formula:
            self._formula[k] = _Formula((f.get('property') or {}).get('formula_expression') or '')
        return self._formula[k]

    def lookup(self, f):
        k = f['field_id']
        if k not in self._lookup:
            self._lookup[k] = _Lookup((f.get('property') or {}).get('formula'))
        return self._lookup[k]


def link_value(target_table_id, ids, ctx):
    """存的 id 数组 → 飞书读出格式。ids 是 None = 从没填过(record_ids: null);[] = 清空过。
    目标记录找不到时飞书照样留着 id,只是没有显示文字(仓库有 4 条关联到已删的采购单/子件)。"""
    texts = []
    for rid in ids or []:
        t = ctx.link_text(target_table_id, rid)
        if t is not None:
            texts.append(t)
    return [{'record_ids': None if ids is None else list(ids), 'table_id': target_table_id,
             'text': ','.join(texts) if texts else None, 'text_arr': texts, 'type': 'text'}]


def assemble(table, stored, ctx, rev=0):
    """存储格式 → 飞书读出格式(全部字段都有,空的是 null)"""
    stored = stored or {}
    out, busy = {}, set()

    def get(name):
        if name in out:
            return out[name]
        f = table.by_name[name]
        t = f['type']
        if name in busy:
            raise FieldError(E_UNSUPPORTED, f'{table.name}.{name} 循环引用')
        busy.add(name)
        if t in LINK_TYPES:
            v = link_value((f.get('property') or {}).get('table_id'), stored.get(name), ctx)
        elif t == T_FORMULA:
            v = _json_num(ctx.formula(f).eval(lambda fid: get(table.by_id[fid]['field_name'])))
        elif t == T_LOOKUP:
            lk = ctx.lookup(f)
            target = ctx.tables[lk.target]
            col, res = target.by_id[lk.column]['field_name'], target.by_id[lk.result]
            cur = display_text(get(table.by_id[lk.current]['field_name']))
            hits = []
            # 飞书按目标记录的 record_id(字节序)排列结果(仓库「采购订单」194 条实测)
            for rec in sorted(ctx.rows(lk.target), key=lambda r: r['record_id']):
                row = rec.get('fields') or {}
                tv = row.get(col)
                if lk.op == 'eq':
                    ok = display_text(tv) == cur
                else:
                    ok = bool(cur) and cur in (display_text(tv).split(',') if tv is not None else [])
                if ok:
                    hits.append(row.get(res['field_name']))
            v = _combine(res, hits)
        elif t == T_ATTACH:
            v = None
            if stored.get(name):
                v = []
                for x in stored[name]:
                    url, tmp = attachment_urls(table.id, x['file_token'], rev)
                    v.append({**x, 'url': url, 'tmp_url': tmp})
        else:
            v = stored.get(name)
        busy.discard(name)
        out[name] = v
        return v

    for f in table.fields:
        get(f['field_name'])
    return out


def primary_text(table, stored):
    """一条记录被别的表关联时显示的文字(主字段)"""
    v = (stored or {}).get(table.primary)
    return display_text(v)


def same_fields(a, b):
    """两份读出格式是否一样(附件的临时地址不算)"""
    def norm(v):
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items() if not (k in ('url', 'tmp_url') and 'file_token' in v)}
        if isinstance(v, list):
            return [norm(x) for x in v]
        return v
    return json.dumps(norm(a), sort_keys=True, ensure_ascii=False) == json.dumps(norm(b), sort_keys=True,
                                                                                 ensure_ascii=False)
