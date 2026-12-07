"""Pass only validated current-view filters to COO and preserve the displayed user text."""
import sys
from pathlib import Path
from unittest.mock import Mock, patch
from flask import Flask
sys.path.insert(0,str(Path(__file__).parents[1]))
import assistant_api as api


def test_current_view_filters_are_logged_and_forwarded_without_actor_override():
    app=Flask(__name__)
    context={'kind':'production','filters':{'company':'北磁','since':'2026-10-08','until':'2026-10-16'}}
    svc=Mock();svc.get_owned_session.return_value={'success':True}
    upstream=Mock(status_code=200)
    upstream.iter_lines.return_value=['event: done','data: {"reply":"统计完成"}','']
    with app.test_request_context('/api/erp/assistant/chat/stream',method='POST',json={
        'text':'成功几个','chat_session_id':'1b4e28ba-2fa1-11d2-883f-0016d3cca427','page_context':context}), \
         patch.object(api,'_coo_missing',return_value=None), \
         patch.object(api,'_me',return_value={'id':'viewer','email':'viewer@example.invalid','name':'同事','roles':[]}), \
         patch.object(api,'SessionService',return_value=svc),patch.object(api,'_history',return_value=[]), \
         patch.object(api._rq,'post',return_value=upstream) as post:
        response=api.assistant_chat_stream.__wrapped__()
        assert '统计完成' in response.get_data(as_text=True)
    payload=post.call_args.kwargs['json']
    assert '2026-10-16T23:59:59.999999+08:00' in payload['text']
    assert payload['text'].endswith('成功几个')
    saved=svc.add_message.call_args_list[0]
    assert saved.args[2]=='成功几个'
    assert saved.kwargs['card_data']['page_context']['filters']['company']=='北磁'
    assert post.call_args.kwargs['headers']['X-Actor-Email']=='viewer@example.invalid'


def test_forged_page_actor_is_rejected_before_session_write():
    app=Flask(__name__)
    with app.test_request_context('/api/erp/assistant/chat/stream',method='POST',json={
        'text':'统计','chat_session_id':'1b4e28ba-2fa1-11d2-883f-0016d3cca427',
        'page_context':{'kind':'production','filters':{'roles':'admin'}}}), \
         patch.object(api,'_coo_missing',return_value=None),patch.object(api,'_me',return_value={}), \
         patch.object(api,'SessionService') as service:
        _,code=api.assistant_chat_stream.__wrapped__()
    assert code==400
    service.assert_not_called()
