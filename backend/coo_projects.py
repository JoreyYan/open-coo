"""Product-number grouping of existing work without changing task identity or completion."""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re

PRODUCT_HEADER = '归属产品料号：'
NEW_PRODUCT_HEADER = '归属新品项目：'
SYSTEM_HEADER = '事项归属：系统'
CUSTOMER_MARKER = '｜客户料号：'


def products():
    """Read the ERP product register merged with active R&D projects (product_project)."""
    from api import get_tenant_token
    from feishu_record_reader import list_records
    rows = list_records(site_config.get('ERP_APP_TOKEN'),
                        site_config.get('PRODUCT_TABLE_ID'), get_tenant_token())
    projects = []
    try:
        from harness_api import _sb
        projects = _sb().table('product_project').select(
            'part_no,product_name,customer_part_no,stage').execute().data or []
    except Exception:
        projects = []
    return catalog_from_records(rows, projects)


def _split_codes(raw):
    return [tok.strip() for tok in re.split(r'[,，/、;；]+', str(raw or '')) if tok and tok.strip()]


def catalog_from_records(rows, projects=()):
    """One product number remains one project even when historical rows or R&D stages use different names."""
    from ai_access_api import _txt
    names_by_code, cust_by_code, alias_by_code, stage_by_code = {}, {}, {}, {}
    for row in rows:
        fields = row.get('fields') or {}
        code = (_txt(fields.get('产品料号')) or _txt(fields.get('手动料号'))).strip().upper()
        name = (_txt(fields.get('产品名称')) or _txt(fields.get('说明'))).strip()
        if code and name:
            names_by_code.setdefault(code, set()).add(name)
            auto_code = _txt(fields.get('自动料号')).strip().upper()
            if auto_code and auto_code != code:
                alias_by_code.setdefault(code, set()).add(auto_code)
            for c in _split_codes(_txt(fields.get('客户料号'))):
                cust_by_code.setdefault(code, set()).add(c)
    for proj in projects or ():
        if not isinstance(proj, dict) or proj.get('stage') == '停产':
            continue
        code = str(proj.get('part_no') or '').strip().upper()
        name = str(proj.get('product_name') or '').strip()
        if code and name:
            names_by_code.setdefault(code, set()).add(name)
            if proj.get('stage'):
                stage_by_code[code] = str(proj['stage']).strip()
            for c in _split_codes(proj.get('customer_part_no')):
                cust_by_code.setdefault(code, set()).add(c)
    if not names_by_code:
        raise ValueError('未取得产品料号目录')
    out = []
    for code in sorted(names_by_code):
        item = {'code': code, 'name': ' / '.join(sorted(names_by_code[code])), 'names': sorted(names_by_code[code])}
        if cust_by_code.get(code):
            item['customer_codes'] = sorted(cust_by_code[code])
        if alias_by_code.get(code):
            item['alias_codes'] = sorted(alias_by_code[code])
        if stage_by_code.get(code):
            item['stage'] = stage_by_code[code]
        out.append(item)
    return out


def parse_scope_header(first_line):
    """Parse explicit first-line scope metadata (system, single/multi product + customer_code, or new_product)."""
    first = str(first_line or '').strip()
    if first == SYSTEM_HEADER:
        return {'scope_kind': 'system', 'codes': [], 'customer_code': '', 'new_label': ''}
    if first.startswith(PRODUCT_HEADER):
        rest = first[len(PRODUCT_HEADER):]
        codes_part, _, cust_part = rest.partition(CUSTOMER_MARKER)
        codes = [c.strip().upper() for c in re.split(r'[,，/、;；\s]+', codes_part) if c.strip()]
        return {'scope_kind': 'product', 'codes': codes, 'customer_code': cust_part.strip(), 'new_label': ''}
    if first.startswith(NEW_PRODUCT_HEADER):
        label = first[len(NEW_PRODUCT_HEADER):].strip()
        return {'scope_kind': 'new_product', 'codes': [], 'customer_code': label, 'new_label': label}
    return None


def _resolve_catalog_token(token, catalog):
    upper = token.strip().upper()
    known = {p['code'] for p in catalog}
    if upper in known:
        return upper
    alias_hits = [p['code'] for p in catalog if upper in {a.upper() for a in p.get('alias_codes', ())}]
    if len(alias_hits) == 1:
        return alias_hits[0]
    cust_hits = [p['code'] for p in catalog if upper in {c.upper() for c in p.get('customer_codes', ())}]
    if len(cust_hits) == 1:
        return cust_hits[0]
    return None


def registration(body, catalog):
    """Persist an explicit scope (product(s), new_product Scheme A, or system) in the task's detail header."""
    scope = body.get('scope_kind')
    code_raw = body.get('product_code', '')
    cust_raw = body.get('customer_code', '')
    if scope not in ('product', 'new_product', 'system') or not isinstance(code_raw, str) or not isinstance(cust_raw, str):
        raise ValueError('请选择产品料号、待建料号新品或系统事项')
    cust = cust_raw.strip()
    if any(ch in cust for ch in '\r\n\x00') or CUSTOMER_MARKER in cust or len(cust) > 100:
        raise ValueError('客户料号格式不正确')
    if scope == 'system':
        if code_raw.strip() or cust:
            raise ValueError('系统事项不能同时指定产品料号或客户料号')
        header = SYSTEM_HEADER
    elif scope == 'new_product':
        label = (cust or code_raw).strip()
        if len(label) < 2 or len(label) > 100 or any(ch in label for ch in '\r\n\x00'):
            raise ValueError('请填写明确的新品项目或客户型号（2-100字）')
        resolved = _resolve_catalog_token(label, catalog) if catalog else None
        if resolved:
            header = PRODUCT_HEADER + resolved + (CUSTOMER_MARKER + label if label.upper() != resolved else '')
        else:
            header = NEW_PRODUCT_HEADER + label
    else:
        tokens = _split_codes(code_raw)
        if not tokens:
            raise ValueError('请选择 ERP 产品档案中的有效料号')
        resolved_codes = []
        inferred_cust = cust
        for tok in tokens:
            matched = _resolve_catalog_token(tok, catalog)
            if not matched:
                raise ValueError('请选择 ERP 产品档案中的有效料号')
            if tok.strip().upper() != matched and not inferred_cust:
                inferred_cust = tok.strip()
            if matched not in resolved_codes:
                resolved_codes.append(matched)
        header = PRODUCT_HEADER + ', '.join(sorted(resolved_codes))
        if inferred_cust:
            header += CUSTOMER_MARKER + inferred_cust
    detail = body.get('detail') or ''
    if not isinstance(detail, str):
        raise ValueError('任务说明格式不正确')
    detail = header + ('\n' + detail.strip() if detail.strip() else '')
    if len(detail) > 2000:
        raise ValueError('归属和说明合计不能超过 2000 字')
    return detail


def _item_evidence_text(item):
    """Gather explicit business text across registration, sourced progress, history, and inquiries."""
    parts = [str(item.get(key) or '') for key in ('title', 'detail', 'ref', 'related_ref', 'project', 'evidence', 'answer')]
    for entry in item.get('history') or ():
        if isinstance(entry, dict):
            parts.extend(str(entry.get(k) or '') for k in ('text', 'note', 'evidence'))
    for ev in item.get('progress_evidence') or ():
        if isinstance(ev, dict):
            parts.append(str(ev.get('text') or ''))
    for comm in item.get('communications') or ():
        if isinstance(comm, dict):
            parts.extend(str(comm.get(k) or '') for k in ('ref', 'related_ref', 'title', 'answer'))
    return ' '.join(p for p in parts if p)


def _subitem_products(subitems, database, catalog):
    """Map ZB subitem codes to authoritative parent product numbers through BOM bindings."""
    subitems = sorted({s for s in subitems if str(s or '').startswith('ZB-')})
    if not subitems:
        return {}
    parents = {}
    for start in range(0, len(subitems), 100):
        bindings = database.table('bom_position_subitem').select('position_id,subitem_code') \
            .in_('subitem_code', subitems[start:start + 100]).execute().data or []
        if len(bindings) >= 1000:
            raise ValueError('子件关联达到单页上限，不能确认项目归属完整性')
        ids = sorted({b['position_id'] for b in bindings})
        positions = []
        for offset in range(0, len(ids), 100):
            positions.extend(database.table('bom_position').select('id,product_name')
                             .in_('id', ids[offset:offset + 100]).execute().data or [])
        by_id = {position['id']: position['product_name'] for position in positions}
        for binding in bindings:
            name = by_id.get(binding['position_id'])
            matches = [p['code'] for p in catalog if name in p.get('names', [p['name']])]
            if len(matches) == 1:
                parents.setdefault(binding['subitem_code'], set()).add(matches[0])
    return {zb: sorted(codes) for zb, codes in parents.items()}


def issue_products(items, database, catalog=()):
    """Read only the quality issues referenced by current work, without model inference."""
    refs = sorted({number for item in items for number in re.findall(
        r'(?<![\w-])QI-\d{8}-\d+(?![\w-])', _item_evidence_text(item))})
    rows = []
    for start in range(0, len(refs), 100):
        rows.extend(database.table('quality_issue').select('issue_no,material_code,material')
                    .in_('issue_no', refs[start:start + 100]).execute().data or [])
    parents = _subitem_products({r.get('material_code') for r in rows}, database, catalog)
    for row in rows:
        if row.get('material_code') in parents:
            row['product_codes'] = parents[row['material_code']]
    return {row['issue_no']: row for row in rows}


def order_products(items, database, catalog=()):
    """Map referenced -PO/-RO orders and ZB subitem codes to authoritative parent products via BOM."""
    known = {p['code'] for p in catalog}
    order_nos = sorted({no.upper() for item in items for no in re.findall(
        r'(?<![\w-])\d{6,12}-(?:PO|RO)(?![\w-])', _item_evidence_text(item), re.I)})
    direct_zbs = {zb.upper() for item in items for zb in re.findall(
        r'(?<![\w-])ZB-[A-Z0-9-]+(?![\w-])', _item_evidence_text(item), re.I)}
    po_rows, line_rows = [], []
    for start in range(0, len(order_nos), 100):
        po_rows.extend(database.table('purchase_order').select('id,order_no')
                       .in_('order_no', order_nos[start:start + 100]).execute().data or [])
    po_by_id = {r['id']: str(r['order_no']).strip().upper() for r in po_rows if r.get('id') and r.get('order_no')}
    po_ids = sorted(po_by_id)
    for start in range(0, len(po_ids), 100):
        line_rows.extend(database.table('purchase_order_item').select('po_id,zb_code,item_name')
                         .in_('po_id', po_ids[start:start + 100]).execute().data or [])
    all_zbs = set(direct_zbs) | {str(r.get('zb_code') or '').strip().upper() for r in line_rows if r.get('zb_code')}
    parents = _subitem_products(all_zbs, database, catalog)
    orders = {}
    for line in line_rows:
        ono = po_by_id.get(line.get('po_id'))
        if not ono:
            continue
        zb = str(line.get('zb_code') or '').strip().upper()
        codes = set(parents.get(zb, ()))
        if zb in known:
            codes.add(zb)
        else:
            item_name = str(line.get('item_name') or '').strip()
            if item_name.upper() in known:
                codes.add(item_name.upper())
            else:
                matches = [p['code'] for p in catalog if item_name and item_name in p.get('names', [p['name']])]
                if len(matches) == 1:
                    codes.add(matches[0])
        if codes:
            orders.setdefault(ono, set()).update(codes)
    return {
        'orders': {k: sorted(v) for k, v in orders.items()},
        'subitems': {k: [c for c in v if c in known] for k, v in parents.items()},
    }


def classify(item, catalog, issues=None, orders=None):
    """Prefer explicit registration, then exact product numbers, customer codes, and authoritative issue/order material."""
    issues = issues or {}
    orders = orders or {}
    known = {p['code']: p['name'] for p in catalog}
    detail = item.get('detail') or ''
    first = detail.splitlines()[0] if detail else ''
    parsed = parse_scope_header(first)
    if parsed:
        if parsed['scope_kind'] == 'system':
            return dict(scope_kind='system', product_codes=[], customer_code='', scope_basis='登记为系统事项')
        if parsed['scope_kind'] == 'new_product':
            label = parsed['new_label']
            upgraded = _resolve_catalog_token(label, catalog) if catalog and label else None
            if upgraded:
                return dict(scope_kind='product', product_codes=[upgraded], customer_code=label, scope_basis='新品已匹配ERP料号')
            return dict(scope_kind='new_product', product_codes=['NEW:' + label] if label else [],
                        customer_code=label, scope_basis='待建料号的新品/样机项目')
        valid = sorted({resolved for tok in parsed['codes'] if (resolved := _resolve_catalog_token(tok, catalog))})
        if valid:
            return dict(scope_kind='product', product_codes=valid, customer_code=parsed['customer_code'],
                        scope_basis='已登记产品料号')
        return dict(scope_kind='unassigned', product_codes=[], customer_code=parsed['customer_code'],
                    scope_basis='登记的产品料号未在目录中确认')
    ref = str(item.get('ref') or '')
    if ref in ('iqc', 'ng', 'production', 'issues', 'iqc_inbound') or re.fullmatch(r'patrol:\d{4}-\d{2}-\d{2}', ref):
        return dict(scope_kind='system', product_codes=[], customer_code='', scope_basis='公司级巡航或汇总事项')
    text = _item_evidence_text(item)
    codes = {code for code in known if re.search(r'(?<![A-Za-z0-9-])' + re.escape(code) + r'(?![A-Za-z0-9-])', text, re.I)}
    matched_cust = []
    for p in catalog:
        for alias in p.get('alias_codes', ()):
            if len(alias) >= 5 and re.search(r'(?<![A-Za-z0-9-])' + re.escape(alias) + r'(?![A-Za-z0-9-])', text, re.I):
                codes.add(p['code'])
        for ccode in p.get('customer_codes', ()):
            if len(ccode) >= 5 and re.search(r'(?<![A-Za-z0-9-])' + re.escape(ccode) + r'(?![A-Za-z0-9-])', text, re.I):
                codes.add(p['code'])
                if ccode not in matched_cust:
                    matched_cust.append(ccode)
    refs = re.findall(r'(?<![\w-])QI-\d{8}-\d+(?![\w-])', text)
    for qref in refs:
        issue = issues.get(qref) or {}
        codes.update(code for code in issue.get('product_codes', []) if code in known)
        material_code = str(issue.get('material_code') or '').strip().upper()
        if material_code in known:
            codes.add(material_code)
        else:
            material = str(issue.get('material') or '').strip()
            if material.upper() in known:
                codes.add(material.upper())
                continue
            matches = [p['code'] for p in catalog if material and material in p.get('names', [p['name']])]
            if len(matches) == 1:
                codes.add(matches[0])
    order_map = orders.get('orders') or {}
    subitem_map = orders.get('subitems') or {}
    for ono in re.findall(r'(?<![\w-])\d{6,12}-(?:PO|RO)(?![\w-])', text, re.I):
        codes.update(code for code in order_map.get(ono.upper(), ()) if code in known)
    for zb in re.findall(r'(?<![\w-])ZB-[A-Z0-9-]+(?![\w-])', text, re.I):
        codes.update(code for code in subitem_map.get(zb.upper(), ()) if code in known)
    if codes:
        return dict(scope_kind='product', product_codes=sorted(codes),
                    customer_code=', '.join(matched_cust),
                    scope_basis='原文准确料号 / 客户料号 / 议题或采购BOM')
    if item.get('category') == 'operations' and not refs:
        return dict(scope_kind='system', product_codes=[], customer_code='', scope_basis='公司制度或 ERP 系统工作')
    return dict(scope_kind='unassigned', product_codes=[], customer_code='', scope_basis='尚无明确的产品料号或系统归属')


def decorate(board, catalog, issues=None, orders=None):
    """Attach grouping metadata; each matter still counts once even when several products are involved."""
    issues = issues or {}
    orders = orders or {}
    for item in board['items']:
        item.update(classify(item, catalog, issues, orders))
    matters = {}
    for item in board['items']:
        matters.setdefault(item['matter_key'], []).append(item)
    for rows in matters.values():
        assigned = [r for r in rows if r['scope_kind'] != 'unassigned']
        kinds = {r['scope_kind'] for r in assigned}
        codes = sorted({code for row in assigned for code in row['product_codes']})
        for row in rows:
            if len(kinds) > 1:
                row.update(scope_kind='unassigned', product_codes=[], scope_basis='同一事项的系统与产品归属冲突，待确认')
            elif kinds:
                if row['scope_kind'] == 'unassigned':
                    row['scope_basis'] = '同一事项其他责任记录的已确认归属'
                row.update(scope_kind=next(iter(kinds)), product_codes=codes)
    board.update(products=catalog, products_ok=True)
    return board
