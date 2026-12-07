# -*- coding: utf-8 -*-
"""采购表字段清洗管线(草稿写入/审批落表共用)
飞书采购表字段类型五花八门,写错形态就报各种 ConvFail / Permission denied:
  1. 供应商(link) 文本 → 按供应商表名称解析成 record_id
  2. 公式/引用/系统字段 → 丢弃(不可写)
  3. Number 字段 → 字符串转数值,¥/逗号清洗,% 按百分比换算
  4. Link 字段 → 文本按被链接表主字段匹配 record_id
  5. 单选/多选 → 值匹配已有选项(精确→模糊),多选包成数组
任何一项解析不动 → 挪进备注标注,绝不让整单失败。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import requests

_APP = site_config.get('ERP_APP_TOKEN')
_PO_TABLE = site_config.get('PURCHASE_TABLE_ID')
_SUPPLIER_TABLE = site_config.get('SUPPLIER_TABLE_ID')


def _txt(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return ''.join((x.get('text') or x.get('name') or '') if isinstance(x, dict) else str(x) for x in v)
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    return str(v)


def clean_po_fields(fields, token):
    """就地清洗 fields 使其可安全写入采购表。返回 (fields, clean_error|None)"""
    clean_err = None
    # 1. 供应商 link 解析
    sup_v = fields.get('供应商')
    if isinstance(sup_v, str) and sup_v.strip():
        rid = None
        try:
            r = requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_SUPPLIER_TABLE}/records',
                headers={'Authorization': f'Bearer {token}'}, params={'page_size': 500}, timeout=30).json()
            needle = re.sub(r'\s+', '', sup_v).lower()
            for rec in (r.get('data') or {}).get('items') or []:
                nm = (_txt(rec['fields'].get('供应商厂家', '')) or
                      _txt(rec['fields'].get('供应商厂家名称', '')))
                nn = re.sub(r'\s+', '', nm).lower()
                if nn and (needle in nn or nn in needle):
                    rid = rec['record_id']
                    break
        except Exception:
            pass
        if rid:
            fields['供应商'] = [rid]
        else:
            fields.pop('供应商', None)
            fields['备注'] = (f'供应商(待关联): {sup_v} ' + str(fields.get('备注') or '')).strip()

    try:
        fmeta = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_PO_TABLE}/fields',
            headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
        fdefs = {f.get('field_name'): f for f in (fmeta.get('data') or {}).get('items') or []}
        # 2. 不可写字段丢弃
        for k in list(fields.keys()):
            if (fdefs.get(k) or {}).get('type') in (19, 20, 1001, 1002, 1003, 1004, 1005):
                fields.pop(k, None)
        # 3. 数字字段转数值
        for k, v in list(fields.items()):
            if (fdefs.get(k) or {}).get('type') == 2 and isinstance(v, str):
                s = v.replace('¥', '').replace(',', '').replace('，', '').strip()
                pct = s.endswith('%')
                if pct:
                    s = s[:-1].strip()
                try:
                    num = float(s)
                    fields[k] = num / 100 if pct else num
                except ValueError:
                    fields.pop(k, None)
        # 4. link 字段文本解析
        for k, v in list(fields.items()):
            fdef = fdefs.get(k) or {}
            if fdef.get('type') != 18 or not isinstance(v, str) or not v.strip():
                continue
            lt = (fdef.get('property') or {}).get('table_id')
            if not lt:
                continue
            rid = None
            try:
                lf = requests.get(
                    f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{lt}/fields',
                    headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
                prim = next((x.get('field_name') for x in (lf.get('data') or {}).get('items') or []
                             if x.get('is_primary')), None)
                recs = requests.get(
                    f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{lt}/records',
                    headers={'Authorization': f'Bearer {token}'}, params={'page_size': 500}, timeout=60).json()
                needle = re.sub(r'\s+', '', v).lower()
                best = None
                for rec in (recs.get('data') or {}).get('items') or []:
                    nm = _txt(rec['fields'].get(prim, '')) if prim else ''
                    nn = re.sub(r'\s+', '', nm).lower()
                    if not nn:
                        continue
                    if nn == needle:
                        best = rec['record_id']
                        break
                    if best is None and (needle in nn or nn in needle):
                        best = rec['record_id']
                rid = best
            except Exception:
                pass
            if rid:
                fields[k] = [rid]
            else:
                fields.pop(k, None)
                fields['备注'] = (f'{k}(待关联): {v} ' + str(fields.get('备注') or '')).strip()
        # 5. 单选/多选匹配
        for k, v in list(fields.items()):
            fdef = fdefs.get(k) or {}
            if fdef.get('type') not in (3, 4) or not isinstance(v, str) or not v.strip():
                continue
            opts = [o.get('name') for o in (fdef.get('property') or {}).get('options') or [] if o.get('name')]
            is_multi = fdef.get('type') == 4
            if v in opts:
                if is_multi:
                    fields[k] = [v]
                continue
            nv = re.sub(r'\s+', '', v).lower()
            hit = next((o for o in opts if re.sub(r'\s+', '', o).lower() == nv), None) or \
                next((o for o in opts if nv in re.sub(r'\s+', '', o).lower()
                      or re.sub(r'\s+', '', o).lower() in nv), None)
            if hit:
                fields[k] = [hit] if is_multi else hit
            else:
                fields.pop(k, None)
                fields['备注'] = (f'{k}(非选项): {v} ' + str(fields.get('备注') or '')).strip()
    except Exception:
        import traceback
        clean_err = traceback.format_exc()
        traceback.print_exc()
    return fields, clean_err
