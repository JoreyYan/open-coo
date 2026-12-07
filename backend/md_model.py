# -*- coding: utf-8 -*-
"""主数据的字段规则:飞书镜像 ⇄ md_* 正式表(停用飞书多维表 · W1)

一份规则,三处用:
  - scripts/import_md_from_mirror.py  首次导入
  - md_sync.py                         飞书仍为准期间,每轮镜像同步后把变化刷进 md_*
  - master_data.py                     MASTER_SOURCE=md 时从 md_* 读,还原成飞书接口的样子给现有读取代码

还原(to_feishu)的原则:某个字段在 md_* 里的值和镜像原值"意思一样"就直接用镜像原值
(连空串和首尾空格都原样保留),只有真的不一样(以后 ERP 先写 md_* 了)才按飞书的格式重新生成。
所以飞书仍为准的过渡期里,从 md_* 读出来的结果和镜像逐字节一致。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

_CN = timezone(timedelta(hours=8))

ORDER = ['客户列表', '客户收货地址', '出货主体', '供应商建档', '产品型号', '子件建档']
TARGET = {'客户列表': 'md_customer', '客户收货地址': 'md_customer_address', '出货主体': 'md_seller',
          '供应商建档': 'md_supplier', '产品型号': 'md_product', '子件建档': 'md_subitem'}
TABLE_ID = {'客户列表': site_config.get('CUSTOMER_TABLE_ID'), '客户收货地址': site_config.get('ADDRESS_TABLE_ID'), '出货主体': site_config.get('SELLER_TABLE_ID'),
            '供应商建档': site_config.get('SUPPLIER_TABLE_ID'), '产品型号': site_config.get('PRODUCT_TABLE_ID'), '子件建档': site_config.get('SUBITEM_TABLE_ID')}
BY_TABLE_ID = {v: k for k, v in TABLE_ID.items()}
# 关联字段的显示文字 = 被关联记录的主字段
DISPLAY = {'客户列表': 'short_name', '产品型号': 'name', '供应商建档': 'name', '子件建档': 'name'}
META_COLS = ('feishu_record_id', 'source', 'created_at', 'created_by', 'updated_at', 'updated_by')


# ---------------- 取值小工具 ----------------

def _s(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _num(v):
    try:
        return None if v in (None, '') else float(str(v).replace(',', ''))
    except ValueError:
        return None


def _int(v):
    n = _num(v)
    return int(n) if n is not None else None


def _tags(raw):
    """多选:飞书原样是字符串数组"""
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if isinstance(x, str) and str(x).strip()]
    return []


def _date(v):
    s = _s(v)
    return s[:10] if s and re.match(r'\d{4}-\d{2}-\d{2}', s) else None


PAYMENT_METHODS = ('款到发货', '货到付款', '预付款', '月结')


def _payment(v):
    """'款到发货' / '货到付款' / '预付款' / '月结60天' → (方式, 天数)"""
    s = _s(v)
    if not s:
        return None, None
    m = re.fullmatch(r'月结\s*(\d+)\s*天', s)
    if m:
        return '月结', int(m.group(1))
    return (s, None) if s in PAYMENT_METHODS and s != '月结' else (None, None)


def _meta(row):
    return {'feishu_record_id': row['record_id'], 'source': 'feishu-import',
            'created_at': row.get('created_time') or datetime.now(timezone.utc).isoformat(),
            'created_by': row.get('created_by'),
            'updated_at': row.get('last_modified_time') or row.get('created_time') or datetime.now(timezone.utc).isoformat(),
            'updated_by': row.get('last_modified_by')}


# ---------------- 镜像 → 正式表 ----------------
# (飞书字段名 → 正式表列) 之外的飞书字段不迁,照样留在镜像里存档。

def map_customer(r, t, raw, links):
    return {'id': r['record_id'], 'code': _s(t.get('客户代码')), 'short_name': _s(t.get('简称')),
            'full_name': _s(t.get('全称')), 'name_en': _s(t.get('客户_英文名')), **_meta(r)}


def map_address(r, t, raw, links):
    c = links.get('客户') or []
    return {'id': r['record_id'], 'customer_id': c[0] if c else None, 'alias': _s(t.get('地址别名')),
            'consignee': _s(t.get('收货人')), 'phone': _s(t.get('收货电话')),
            'address_en': _s(t.get('收货地址_英文')), 'address_cn': _s(t.get('收货地址_中文')),
            'is_default': raw.get('是否默认') is True, 'remark': _s(t.get('备注')), **_meta(r)}


def map_seller(r, t, raw, links):
    return {'id': r['record_id'], 'short_name': _s(t.get('主体简称')), 'name_cn': _s(t.get('公司名_中文')),
            'name_en': _s(t.get('公司名_英文')), 'address_cn': _s(t.get('地址_中文')),
            'address_en': _s(t.get('地址_英文')), 'phone': _s(t.get('电话')), 'email': _s(t.get('邮箱')),
            'tax_no': _s(t.get('税号')), 'contact': _s(t.get('联系人')), 'remark': _s(t.get('备注')), **_meta(r)}


def map_supplier(r, t, raw, links):
    method, days = _payment(t.get('付款方式'))
    return {'id': r['record_id'], 'code': _s(t.get('供应商代码')), 'name': _s(t.get('供应商厂家')),
            'full_name': _s(t.get('供应商厂家名称')), 'category': _s(t.get('供应商类别')),
            'category_code': _s(t.get('类别代码')), 'business_scope': _s(t.get('主营业务范围')),
            'payment_method': method, 'monthly_days': days, 'contact': _s(t.get('联系人')),
            'phone': _s(t.get('电话')), 'email': _s(t.get('邮箱')), 'supply_tags': _tags(raw.get('关联')), **_meta(r)}


def map_product(r, t, raw, links):
    return {'id': r['record_id'], 'part_no': _s(t.get('产品料号')), 'auto_part_no': _s(t.get('自动料号')),
            'manual_part_no': _s(t.get('手动料号')), 'serial_no': _int(t.get('流水号')),
            'major_version': _s(t.get('重大版本号')), 'parasitic_part_no': _s(t.get('寄生料号')),
            'parasitic_use_count': _num(t.get('寄生料号使用次数')),
            'exclude_parasitic_serial': _num(t.get('排除寄生流水号')),
            'name': _s(t.get('产品名称')), 'form': _s(t.get('产品形态')), 'winding': _s(t.get('绕线方式')),
            'status': _s(t.get('状态')), 'remark': _s(t.get('说明')), 'customer_ids': links.get('客户') or [],
            'customer_part_no': _s(t.get('客户料号')), 'customs_name': _s(t.get('报关品名')),
            'name_en': _s(t.get('商品名称_英文')), 'hs_code': _s(t.get('HS编码')), 'material': _s(t.get('材质')),
            'net_kg': _num(t.get('单件净重_KG')), 'gross_kg': _num(t.get('单件毛重_KG')),
            'approval_doc': _s(t.get('承认书')), 'usage': _s(t.get('用途')),
            'component_tags': _tags(raw.get('关联 1')), 'register_date': _date(t.get('创建时间')), **_meta(r)}


def map_subitem(r, t, raw, links):
    parent = links.get('父记录 2') or []
    return {'id': r['record_id'], 'zb_code': _s(t.get('物料编号')), 'name': _s(t.get('产品名称')),
            'category': _s(t.get('类型')), 'product_supplier': _s(t.get('产品供应商')),
            'self_procured': _s(t.get('是否自采')), 'maker_part_no': _s(t.get('生产厂家料号')),
            'maker_ids': links.get('生产厂商list') or [], 'product_ids': links.get('关联产品') or [],
            'product_tags': _tags(raw.get('从属产品  67kw')), 'parent_id': parent[0] if parent else None,
            'process_note': _s(t.get('工艺说明')), 'lead_weeks': _num(t.get('备料周期（周）')),
            'foundry_part_no': _s(t.get('代工厂流转料号')), 'temp_flame_grade': _s(t.get('温度|阻燃等级')),
            'ul_file_no': _s(t.get('UL FILE NO')), 'approval_doc': _s(t.get('承认书')),
            'legacy_stock_qty': _num(t.get('在库数量')), **_meta(r)}


MAPPERS = {'客户列表': map_customer, '客户收货地址': map_address, '出货主体': map_seller,
           '供应商建档': map_supplier, '产品型号': map_product, '子件建档': map_subitem}
MAPPED_FIELDS = {
    '客户列表': {'客户代码', '简称', '全称', '客户_英文名'},
    '客户收货地址': {'客户', '地址别名', '收货人', '收货电话', '收货地址_英文', '收货地址_中文', '是否默认', '备注'},
    '出货主体': {'主体简称', '公司名_中文', '公司名_英文', '地址_中文', '地址_英文', '电话', '邮箱', '税号', '联系人', '备注'},
    '供应商建档': {'供应商代码', '供应商厂家', '供应商厂家名称', '供应商类别', '类别代码', '主营业务范围', '付款方式',
               '联系人', '电话', '邮箱', '关联'},
    '产品型号': {'产品料号', '自动料号', '手动料号', '流水号', '重大版本号', '寄生料号', '寄生料号使用次数', '排除寄生流水号',
             '产品名称', '产品形态', '绕线方式', '状态', '说明', '客户', '客户料号', '报关品名', '商品名称_英文',
             'HS编码', '材质', '单件净重_KG', '单件毛重_KG', '承认书', '用途', '关联 1', '创建时间'},
    '子件建档': {'物料编号', '产品名称', '类型', '产品供应商', '是否自采', '生产厂家料号', '生产厂商list', '关联产品',
             '从属产品  67kw', '父记录 2', '工艺说明', '备料周期（周）', '代工厂流转料号', '温度|阻燃等级',
             'UL FILE NO', '承认书', '在库数量'},
}
WHY_DROPPED = {
    ('客户列表', '关联'): '订单表反向带过来的日期串,订单切过来后按订单表反查',
    ('产品型号', '创建时间-提取年度'): '公式,由「创建时间」算出',
    ('产品型号', '关联 3'): '拼接出来的备注片段(如",,11-6发50颗"),像是从别的表带过来的',
    ('产品型号', '关联 4'): '同上',
    ('供应商建档', '子件建档'): '反向关联,由子件的「生产厂商list」反查',
    ('供应商建档', '子件列表'): '反向关联,指向已停用的旧 BOM 表',
}


def to_md(name, mirror_row):
    """一条镜像行(含 fields / fields_text / links / 元数据)→ 正式表的一行"""
    return MAPPERS[name](mirror_row, mirror_row.get('fields_text') or {}, mirror_row.get('fields') or {},
                         mirror_row.get('links') or {})


# ---------------- 正式表 → 飞书接口的样子 ----------------
# (飞书字段, 格式, 正式表列[, 关联目标表])。格式按实测的飞书原始数据:
#   text/single/auto 字符串;number 字符串("2.58");multi 字符串数组;check True;formula [{text,type}];
#   date 毫秒;link [{text,type,table_id,text_arr,record_ids}] —— 所有关联在同一个对象里,没关联时 record_ids=None。
#   没有值一律 None(飞书原始数据里字段总是在,空就是 null)。
RECON = {
    '客户列表': [('客户代码', 'auto', 'code'), ('简称', 'text', 'short_name'), ('全称', 'text', 'full_name'),
             ('客户_英文名', 'text', 'name_en')],
    '客户收货地址': [('客户', 'link1', 'customer_id', '客户列表'), ('地址别名', 'text', 'alias'), ('收货人', 'text', 'consignee'),
               ('收货电话', 'text', 'phone'), ('收货地址_英文', 'text', 'address_en'), ('收货地址_中文', 'text', 'address_cn'),
               ('是否默认', 'check', 'is_default'), ('备注', 'text', 'remark')],
    '出货主体': [('主体简称', 'text', 'short_name'), ('公司名_中文', 'text', 'name_cn'), ('公司名_英文', 'text', 'name_en'),
             ('地址_中文', 'text', 'address_cn'), ('地址_英文', 'text', 'address_en'), ('电话', 'text', 'phone'),
             ('邮箱', 'text', 'email'), ('税号', 'text', 'tax_no'), ('联系人', 'text', 'contact'), ('备注', 'text', 'remark')],
    '供应商建档': [('供应商代码', 'text', 'code'), ('供应商厂家', 'text', 'name'), ('供应商厂家名称', 'text', 'full_name'),
              ('供应商类别', 'single', 'category'), ('类别代码', 'formula', 'category_code'),
              ('主营业务范围', 'single', 'business_scope'), ('付款方式', 'payment', ('payment_method', 'monthly_days')),
              ('联系人', 'text', 'contact'), ('电话', 'text', 'phone'), ('邮箱', 'text', 'email'), ('关联', 'multi', 'supply_tags')],
    '产品型号': [('产品料号', 'formula', 'part_no'), ('自动料号', 'formula', 'auto_part_no'), ('手动料号', 'text', 'manual_part_no'),
             ('流水号', 'serial4', 'serial_no'), ('重大版本号', 'formula', 'major_version'),
             ('寄生料号', 'text', 'parasitic_part_no'), ('寄生料号使用次数', 'number', 'parasitic_use_count'),
             ('排除寄生流水号', 'number', 'exclude_parasitic_serial'), ('产品名称', 'text', 'name'),
             ('产品形态', 'single', 'form'), ('绕线方式', 'single', 'winding'), ('状态', 'single', 'status'),
             ('说明', 'text', 'remark'), ('客户', 'link', 'customer_ids', '客户列表'), ('客户料号', 'text', 'customer_part_no'),
             ('报关品名', 'text', 'customs_name'), ('商品名称_英文', 'text', 'name_en'), ('HS编码', 'text', 'hs_code'),
             ('材质', 'text', 'material'), ('单件净重_KG', 'number', 'net_kg'), ('单件毛重_KG', 'number', 'gross_kg'),
             ('承认书', 'text', 'approval_doc'), ('用途', 'text', 'usage'), ('关联 1', 'multi', 'component_tags'),
             ('创建时间', 'date', 'register_date')],
    '子件建档': [('物料编号', 'auto', 'zb_code'), ('产品名称', 'text', 'name'), ('类型', 'single', 'category'),
             ('产品供应商', 'text', 'product_supplier'), ('是否自采', 'single', 'self_procured'),
             ('生产厂家料号', 'text', 'maker_part_no'), ('生产厂商list', 'link', 'maker_ids', '供应商建档'),
             ('关联产品', 'link', 'product_ids', '产品型号'), ('从属产品  67kw', 'multi', 'product_tags'),
             ('父记录 2', 'link1', 'parent_id', '子件建档'), ('工艺说明', 'text', 'process_note'),
             ('备料周期（周）', 'number', 'lead_weeks'), ('代工厂流转料号', 'text', 'foundry_part_no'),
             ('温度|阻燃等级', 'single', 'temp_flame_grade'), ('UL FILE NO', 'text', 'ul_file_no'),
             ('承认书', 'text', 'approval_doc'), ('在库数量', 'number', 'legacy_stock_qty')],
}


def _cols(entry):
    c = entry[2]
    return c if isinstance(c, tuple) else (c,)


def data_cols(name):
    """正式表里由飞书字段决定的列(不含 id 和元数据列)"""
    return [c for e in RECON[name] for c in _cols(e)]


def _norm(v):
    if v in ('', [], None) or v is False:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        return v.strip() or None
    return v


def same_value(a, b):
    return _norm(a) == _norm(b)


def _num_str(v):
    if v is None:
        return None
    f = float(v)
    return str(int(f)) if f.is_integer() else ('%.10f' % f).rstrip('0').rstrip('.')


def _ids(md_row, entry):
    v = md_row.get(entry[2])
    if entry[1] == 'link1':
        return [v] if v else []
    return [x for x in (v or []) if x]


def _names(target, ids, ctx):
    """被关联记录的显示名。被关联记录主字段为空时飞书给的是空串(text_arr=[''],text=''),这里照样给空串。"""
    names = (ctx or {}).get(target) or {}
    return [names.get(i) or '' for i in ids]


def build(entry, md_row, ctx):
    """按飞书原始格式生成一个字段的值"""
    kind = entry[1]
    v = md_row.get(entry[2]) if not isinstance(entry[2], tuple) else None
    if kind in ('text', 'single', 'auto'):
        return v if v not in ('', None) else None
    if kind == 'number':
        return _num_str(v)
    if kind == 'multi':
        return list(v) if v else None
    if kind == 'check':
        return True if v else None
    if kind == 'formula':
        return [{'text': v, 'type': 'text'}] if v not in ('', None) else None
    if kind == 'serial4':
        return f'{int(v):04d}' if v is not None else None
    if kind == 'date':
        if not v:
            return None
        y, m, d = (int(x) for x in str(v)[:10].split('-'))
        return int(datetime(y, m, d, tzinfo=_CN).timestamp() * 1000)
    if kind == 'payment':
        method, days = md_row.get('payment_method'), md_row.get('monthly_days')
        if method == '月结' and days:
            return f'月结{int(days)}天'
        return method or None
    if kind in ('link', 'link1'):
        ids = _ids(md_row, entry)
        texts = _names(entry[3], ids, ctx)
        return [{'text': ','.join(texts) if ids else None, 'type': 'text', 'table_id': TABLE_ID[entry[3]],
                 'text_arr': texts, 'record_ids': ids or None}]
    raise ValueError(f'unknown kind {kind}')


def _link_texts_current(raw, entry, md_row, ctx):
    """镜像里关联字段的显示文字是不是还和被关联记录的现名一致(改了名就得重新生成)"""
    if not isinstance(raw, list) or not raw or not isinstance(raw[0], dict):
        return False
    have = [str(t).strip() for t in (raw[0].get('text_arr') or [])]
    want = [str(t).strip() for t in _names(entry[3], _ids(md_row, entry), ctx)]
    return have == want


def to_feishu(name, md_row, base_row, ctx, force=False):
    """正式表一行 → 飞书接口返回的 fields。base_row:同 id 的镜像行(没有就 None)。
    返回 (fields, 重新生成了的字段名列表)。force=True 时全部重新生成(用来验证还原规则)。"""
    base = dict((base_row or {}).get('fields') or {})
    expected = to_md(name, base_row) if base_row and not force else None
    fields, rebuilt = dict(base), []
    for entry in RECON[name]:
        f = entry[0]
        keep = expected is not None and all(same_value(md_row.get(c), expected.get(c)) for c in _cols(entry))
        if keep and entry[1] in ('link', 'link1') and f in base:
            keep = _link_texts_current(base.get(f), entry, md_row, ctx)
        if keep:
            continue          # 意思没变:原值照旧(原值里没有这个字段就继续没有)
        fields[f] = build(entry, md_row, ctx)
        rebuilt.append(f)
    return fields, rebuilt


# ---------------- 飞书公式,在正式表这边照样算(正式表为准以后用;规则逐字照搬飞书公式) ----------------
# 产品料号 = IF(ISBLANK(手动料号), 自动料号, 手动料号)
# 自动料号 = 有寄生料号 → LEFT(寄生料号, 10) & 重大版本号
#           否则       → 绕线方式码 & "-" & 产品形态码 & TEXT(创建时间, "yy") & 流水号 & 重大版本号
# 重大版本号 = 有寄生料号 → CHAR(64 + 寄生料号使用次数 + 2),否则 "A"
# 供应商类别代码 = 按类别查 md_supplier_category(飞书公式里的 SWITCH 对照表原样搬进了这张表)
WINDING_CODE = {'PCB磁件': 'ZZ', '利兹线磁件': 'ZL', '扁铜线磁件': 'ZF', '圆铜线磁件': 'ZY'}
FORM_CODE = {'电源半成品': 'H', '电感': 'L', '变压器': 'T', '磁芯': 'ZC'}
PRODUCT_STATUS = ('小批量', '结束', '量产')
SELF_PROCURED = ('全自采', '部分自采', '代工厂代采')


def product_part_numbers(row):
    """→ {'major_version', 'auto_part_no', 'part_no'}"""
    parasitic = _s(row.get('parasitic_part_no'))
    if parasitic:
        major = chr(64 + int(_num(row.get('parasitic_use_count')) or 0) + 2)
        auto = parasitic[:10] + major
    else:
        major = 'A'
        d = _date(row.get('register_date'))
        serial = row.get('serial_no')
        auto = (WINDING_CODE.get(_s(row.get('winding')) or '', '') + '-' + FORM_CODE.get(_s(row.get('form')) or '', '')
                + (d[2:4] if d else '') + (f'{int(serial):04d}' if serial is not None else '') + major)
    return {'major_version': major, 'auto_part_no': auto, 'part_no': _s(row.get('manual_part_no')) or auto}


def supplier_category_code(category, categories):
    """categories:{类别名: 代码}(md_supplier_category)"""
    c = _s(category)
    return (categories or {}).get(c) if c else None


# ---------------- 写飞书时的值格式(和读出来的格式不一样) ----------------
# 自动编号、公式由飞书自己算,不写。清空一个字段:传 None。
WRITABLE_KINDS = ('text', 'single', 'number', 'multi', 'check', 'date', 'payment', 'link', 'link1')


def fs_value(entry, md_row):
    """正式表一行里某个字段 → 飞书写入接口要的值"""
    kind = entry[1]
    if kind not in WRITABLE_KINDS:
        raise ValueError(f'{entry[0]} 由飞书计算,不能写')
    if kind in ('text', 'single'):
        v = _s(md_row.get(entry[2]))
        return v
    if kind == 'number':
        n = _num(md_row.get(entry[2]))
        return None if n is None else (int(n) if float(n).is_integer() else n)
    if kind == 'multi':
        v = [x for x in (md_row.get(entry[2]) or []) if _s(x)]
        return v or None
    if kind == 'check':
        return bool(md_row.get(entry[2]))
    if kind in ('date', 'payment'):
        return build(entry, md_row, None)
    ids = _ids(md_row, entry)
    return ids or None


def entries_for(name, cols):
    """哪些飞书字段由这些正式表列决定(只要可写的)"""
    cols = set(cols)
    return [e for e in RECON[name] if e[1] in WRITABLE_KINDS and cols & set(_cols(e))]


def select_rows(query):
    """Execute a master-data SELECT, retrying a dropped remote protocol at most three times.

    Callers supply SELECT builders only. Retries cover the individual read page,
    never writes, a complete business operation, or SQL/permission failures.
    Exhaustion propagates the error instead of replacing unavailable data with an
    empty result. Other transport failures retain their SDK retry policy.
    """
    for attempt in range(3):
        try:
            return query.execute().data or []
        except httpx.RemoteProtocolError:
            if attempt == 2:
                raise
            time.sleep(0.2 * (2 ** attempt))


def load_context(sb):
    """关联字段显示文字要用的名字表:{飞书表名: {id: 主字段}}"""
    ctx = {}
    for name, col in DISPLAY.items():
        rows, off = [], 0
        while True:
            page = select_rows(sb.table(TARGET[name]).select(f'id,{col}').order('id').range(off, off + 999))
            rows += page
            if len(page) < 1000:
                break
            off += 1000
        ctx[name] = {r['id']: r.get(col) or '' for r in rows}
    return ctx
