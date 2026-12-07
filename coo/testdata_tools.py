"""Bounded, read-only access to ERP test records and uploaded load-test samples."""
from datetime import datetime, time, timezone, timedelta
import re
from urllib.parse import quote

import erp

_PAGE = {'offset': {'type': 'integer', 'minimum': 0},
         'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}
_RUN = {'run_key': {'type': 'string', 'minLength': 1, 'maxLength': 200}}
TOOLS = [
    {'name': 'get_test_stations', 'description': '查询测试库实际公司、产线、工位名称及记录数。工位名称不确定时先自行查询，不要求用户猜名称。',
     'input_schema': {'type': 'object', 'properties': {}}},
    {'name':'get_test_summary',
     'description':('统计测试成功case、PASS数量、合格磁芯/产品数、良率和重测时优先使用本工具，直接调用产线看板同一批次统计接口。'
                    '同时返回PASS记录条数、去重后的当前合格数和待复测数，不要求用户先选择口径。'
                    '按准确公司/产线/工位/产品及北京时间整日筛选；未指定产品时分产品按看板识别号去重汇总。'
                    '沿用用户给定或当前看板的起止日期；不把结束日期丢掉。产品或工位名称不清楚先自行查询。'),
     'input_schema':{'type':'object','properties':{
         k:{'type':'string','minLength':1,'maxLength':200} for k in
         ('company','line','station','product_code','since','until')}}},
    {'name': 'get_test_records',
     'description': ('查询逐条原始工位测试记录，含识别号、时间、PASS/FAIL 和 items 中的感值、漏感、DCR、N 等真实测值。'
                     '不会只留最后 PASS。可查拉载前后 FQC 并按识别号与时间配对；不把同台多次测试算多台。'
                     '工具自动读取全部数据库分页，一次返回完整明细，不需要用户确认是否继续翻页。'
                     '仅统计数量或良率时使用get_test_summary；两站同号对比优先用compare_test_stations；大批量多表配对或统计汇总请用run_python脚本处理。'),
     'input_schema': {'type': 'object', 'properties': {
         **{k: {'type': 'string', 'minLength': 1, 'maxLength': 200} for k in
            ('company', 'line', 'station', 'product_code', 'number', 'since', 'until')}}, 'required': ['since']}},
    {'name': 'compare_test_stations',
     'description': ('两工位同一识别号跨站数值对比（复用 ERP /api/erp/core-trace/compare），直接返回两边都测过的共同识别号、各站最后一次测值及漂移%。'
                     '适合出厂端磁芯测试段↔代工厂磁芯检等同号跨站配对，不必手动翻页找交集。'),
     'input_schema': {'type': 'object', 'properties': {
         **{k: {'type': 'string', 'minLength': 1, 'maxLength': 200} for k in
            ('a_company', 'a_line', 'a_station', 'b_company', 'b_line', 'b_station', 'product_code', 'since', 'until')}},
         'required': ['a_company', 'b_company']}},
    {'name': 'get_test_journey',
     'description': ('按准确识别号读取各工位全部测试测值及时间。ERP delta_pct 是相对上一测点的变化，'
                     '不是自动配对的拉载前后 FQC；分析须先按工位和拉载时间选择正确前后记录。'),
     'input_schema': {'type': 'object', 'properties': {'number': {'type': 'string', 'minLength': 1, 'maxLength': 200}, **_PAGE}, 'required': ['number']}},
    {'name': 'get_loadtest_run', 'description': '按总览中的准确 run_key 查询单轮拉载结局、配置、阶段事件与 NTC 汇总。曲线详情须用 get_loadtest_samples 取上传采样点。',
     'input_schema': {'type': 'object', 'properties': _RUN, 'required': ['run_key']}},
    {'name': 'list_loadtest_runs', 'description': '按公司、工位、成品识别号 product 或磁芯号 core 查拉载轮次，同时返回成品码 product_code 与磁芯号 core_number（成品测试表本身无磁芯号，跨工序将磁芯测试与成品测试配对须通过拉载记录或 supabase_query 查 loadtest_runs 桥接）。product 是测试系统登记的识别号，不猜测它等于 ERP 物料型号。分页或可能截断时不能声称已取得全部轮次。',
     'input_schema': {'type': 'object', 'properties': {**{k: {'type': 'string', 'minLength': 1, 'maxLength': 200}
         for k in ('company', 'line', 'station', 'product', 'core')}, **_PAGE}}},
    {'name': 'get_loadtest_samples',
     'description': ('按准确 run_key 分页读取云端实际上传的逐点 NTC 温度、电阻、故障标志、时间及功率，不降采样。'
                     '必须继续读取 next_offset 直到结束；云端数据是产线校正后上传值，不等同于本地 CSV 的全量原始采样。'),
     'input_schema': {'type': 'object', 'properties': {**_RUN, **_PAGE}, 'required': ['run_key']}},
]
NAMES = {t['name'] for t in TOOLS}


def _identifier(value):
    """Accept identifier text without PostgREST filter operators or path traversal."""
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}', value) or '..' in value:
        raise ValueError('请使用查询返回的准确编号，不接受路径或查询表达式')
    return value


def _timestamp(value, end=False):
    """Interpret date-only filters as China business dates; require offsets on timestamps."""
    if len(value) == 10:
        parsed = datetime.combine(datetime.fromisoformat(value).date(), time.max if end else time.min,
                                  timezone(timedelta(hours=8)))
    else:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('时间须包含时区，或使用 YYYY-MM-DD 北京时间日期')
    return parsed.isoformat()


def _get(path, params=None):
    """Reject ERP failures instead of returning an empty successful measurement set."""
    data = erp.get(path, params, timeout=180)
    if not isinstance(data, (dict, list)) or (isinstance(data, dict) and
            (data.get('error') or data.get('success') is False or data.get('ok') is False)):
        raise RuntimeError('ERP 明细查询失败；不能把查询失败当作没有测试数据')
    return data


def _page(rows, args):
    """Page an explicitly bounded response with a continuation offset and total count."""
    offset, limit = args.get('offset', 0), args.get('limit', 50)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('分页要求 offset>=0，limit 为 1 到 100')
    return {'total': len(rows), 'offset': offset, 'items': rows[offset:offset + limit],
            'next_offset': offset + limit if offset + limit < len(rows) else None}


def _filters(args, snapshot=False):
    """Freeze the requested range once so every internal page uses identical bounds."""
    params = {k:args[k] for k in ('company','line','station','product_code') if args.get(k)}
    if args.get('since'):
        params['since'] = _timestamp(args['since'])
    params['until'] = _timestamp(args['until'],end=True) if args.get('until') else (
        datetime.now(timezone(timedelta(hours=8))).isoformat() if snapshot else
        _timestamp(datetime.now(timezone(timedelta(hours=8))).date().isoformat(),end=True))
    if params.get('since') and datetime.fromisoformat(params['until']) < datetime.fromisoformat(params['since']):
        raise ValueError('截止时间不能早于开始时间')
    return params


def _all_records(params):
    """Consume and validate actual ERP pagination; never return a partial success."""
    rows, seen, offset, total, pages = [],set(),0,None,0
    while True:
        data = _get('/api/erp/production/records',{**params,'mode':'raw','match':'exact','offset':offset,'limit':500})
        if (not isinstance(data,dict) or data.get('mode')!='raw' or not isinstance(data.get('items'),list)
                or type(data.get('total')) is not int or data.get('offset')!=offset):
            raise RuntimeError('ERP未返回完整测试分页，不能把部分明细当作全量')
        if total is None:
            total=data['total']
            if not 0<=total<=100000:raise RuntimeError('明细范围过大，请使用看板统计或按时间拆分查询')
        if data['total']!=total:raise RuntimeError('测试数据在翻页期间发生变化，请自动重新查询')
        page=data['items'];pages+=1
        for row in page:
            identifier=row.get('id') if isinstance(row,dict) else None
            if type(identifier) not in (str,int) or identifier in seen:
                raise RuntimeError('分页记录缺少唯一ID或发生重复，未返回部分结果')
            seen.add(identifier)
        rows.extend(page)
        if len(rows)>total:raise RuntimeError('测试分页数量不一致')
        if data.get('next_offset') is None:
            if len(rows)!=total:raise RuntimeError('测试分页未读取完整')
            return rows,pages
        if not page or data['next_offset']!=offset+len(page):raise RuntimeError('测试分页未前进')
        offset=data['next_offset']


def execute(name, args):
    """Dispatch only fixed ERP GET routes; model input cannot select an endpoint or identity."""
    if name in ('get_test_journey', 'get_loadtest_samples', 'list_loadtest_runs'):
        _page([], args)
    if name == 'get_test_stations':
        data = _get('/api/erp/production/stations')
        if not isinstance(data, list):
            raise RuntimeError('ERP 工位列表格式异常')
        return {'success': True, 'stations': data}
    if name == 'get_test_summary':
        params=_filters(args)
        query={k:params[k] for k in ('company','line','station') if params.get(k)}
        if params.get('product_code'):query['product']=params['product_code']
        if params.get('since'):query['from']=params['since']
        query['to']=params['until']
        data=_get('/api/erp/production/batch-summary',query)
        if not isinstance(data,dict) or data.get('complete') is not True or not all(
                isinstance(data.get(k),dict) for k in ('raw','units','filters')):
            raise RuntimeError('看板未返回完整统计结果，不能使用部分计数')
        return data
    if name == 'get_test_records':
        params = _filters(args,snapshot=True)
        if args.get('number'):
            params['q'] = _identifier(args['number'])
        rows,pages = _all_records(params)
        return {'success':True,'total':len(rows),'items':rows,'filters':params,'pages_read':pages,
                'complete':True,'next_offset':None,'possibly_truncated':False,
                'note':'全部数据库分页已自动读取；数量与去重结论请用get_test_summary复用看板统计。number是模糊检索，配对须核对完整编号。'}
    if name == 'compare_test_stations':
        query = {k: args[k] for k in ('a_company', 'a_line', 'a_station', 'b_company', 'b_line', 'b_station')
                 if args.get(k)}
        if args.get('product_code'):
            query['product'] = args['product_code']
        if args.get('since'):
            query['from'] = _timestamp(args['since'])
        if args.get('until'):
            query['to'] = _timestamp(args['until'], end=True)
        if query.get('from') and query.get('to') and datetime.fromisoformat(query['to']) < datetime.fromisoformat(query['from']):
            raise ValueError('截止时间不能早于开始时间')
        data = _get('/api/erp/core-trace/compare', query)
        if not isinstance(data, dict) or not isinstance(data.get('rows'), list):
            raise RuntimeError('ERP 未返回两站对比结果')
        return {'success': True, **data, 'possibly_truncated': (data.get('both') or 0) > len(data['rows']),
                'note': '仅按相同识别号配对（如出厂端磁芯测试段↔代工厂磁芯检）；若需连到成品测试，请结合 loadtest_runs 里的 core_number↔product_code 映射。'}
    if name == 'get_test_journey':
        data = _get('/api/erp/core-trace/journey', {'number': _identifier(args['number'])})
        if not isinstance(data, dict) or not isinstance(data.get('records'), list):
            raise RuntimeError('ERP 未返回单台测试档案')
        page = _page(data['records'], args)
        return {'success': True, 'number': data.get('number'), 'labels': data.get('labels'),
                **{k: v for k, v in page.items() if k != 'items'}, 'records': page['items'],
                'possibly_truncated': len(data['records']) >= 100000,
                'note': 'delta_pct 是相对前一测点；请自行按工位、时间选择拉载前后 FQC，不把跨工位变化误称 FQC 前后变化。'}
    if name == 'list_loadtest_runs':
        params = {k: args[k] for k in ('company', 'line', 'station', 'product', 'core') if args.get(k)}
        data = _get('/api/loadtest/runs', {**params, 'limit': 1000})
        if not isinstance(data, dict) or not isinstance(data.get('runs'), list):
            raise RuntimeError('ERP 未返回拉载轮次列表')
        columns = ('run_key', 'product_code', 'core_number', 'company', 'line', 'station',
                   'started_at', 'ended_at', 'status', 'sample_count')
        rows = [{k: r.get(k) for k in columns} for r in data['runs']]
        return {'success': True, **_page(rows, args), 'filters': params,
                'possibly_truncated': len(rows) >= 1000,
                'note': 'status 不是测试结局；结局以 get_loadtest_run 返回的阶段事件为准。'}
    if name in ('get_loadtest_run', 'get_loadtest_samples'):
        key = quote(_identifier(args['run_key']), safe='')
        if name == 'get_loadtest_run':
            data = _get('/api/erp/loadtest/run/' + key)
            if not isinstance(data, dict) or not isinstance(data.get('run'), dict):
                raise RuntimeError('ERP 未返回拉载轮次详情')
            return {k: data.get(k) for k in ('success', 'run', 'config', 'events', 'calibration_id', 'ntc2_profile_id')}
        data = _get('/api/loadtest/run/' + key + '/samples')
        if not isinstance(data, dict) or not isinstance(data.get('samples'), list):
            raise RuntimeError('ERP 未返回拉载上传采样点')
        columns = ('seq', 'ts', 'stage', 'input_w', 'output_w', 'efficiency',
                   'ntc2_r_kohm', 'ntc2_temp_c', 'ntc2_fault', 'ntc1_raw')
        rows = [{k: r.get(k) for k in columns} for r in data['samples']]
        return {'success': True, 'run_key': args['run_key'], **_page(rows, args),
                'possibly_truncated': len(rows) >= 200000,
                'sampling': '云端校正后上传采样点；本工具不降采样；不代表本地 CSV 全量原始值'}
    raise ValueError('未知测试数据工具')
