"""Read complete Bitable pages without treating provider errors as empty business data."""
import requests
from master_data import reads_table


@reads_table('table_id', app_param='app_token')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def list_records(app_token, table_id, token, page_size=500):
    """Return all pages, or fail when HTTP, provider validation or pagination is incomplete."""
    records, seen, page_token = [], set(), None
    while True:
        params = {'page_size': page_size}
        if page_token:
            params['page_token'] = page_token
        response = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records',
            headers={'Authorization': 'Bearer ' + token}, params=params, timeout=(10, 60))
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get('code') != 0:
            raise RuntimeError('飞书业务记录读取失败，不能作为空列表使用')
        data = payload.get('data')
        if not isinstance(data, dict) or not isinstance(data.get('items'), list) or type(data.get('has_more')) is not bool:
            raise RuntimeError('飞书业务记录分页格式异常，查询未完成')
        records.extend(data['items'])
        if not data['has_more']:
            return records
        page_token = data.get('page_token')
        if not isinstance(page_token, str) or not page_token or page_token in seen:
            raise RuntimeError('飞书业务记录分页未完成，不能声称已查全')
        seen.add(page_token)
