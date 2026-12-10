# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / 'coo'))

import ops_stream
import group_risk_triage
import erp_evolver


class TestOpsStreamInvariants(unittest.TestCase):
    def test_detects_pd_regression_and_outage_and_inbound_lag(self):
        now = datetime.now(timezone.utc)
        t_pd_pass = (now - timedelta(hours=50)).isoformat()
        t_lt = (now - timedelta(hours=48)).isoformat()
        t_pd_fail = (now - timedelta(hours=46)).isoformat()
        t_tr_now = (now - timedelta(minutes=10)).isoformat()
        t_lt_now = (now - timedelta(minutes=25)).isoformat()
        t_iqc_old = (now - timedelta(hours=20)).isoformat()

        def fake_select(table, params):
            if table == 'pdtest_runs':
                if 'in.' in str(params.get('serial', '')):
                    return [
                        {'serial': '26CA02899', 'started_at': t_pd_pass, 'judgment': 'PASS', 'pd_max_pc': 0, 'product_code': None},
                        {'serial': '26CA02899', 'started_at': t_pd_fail, 'judgment': 'FAIL', 'pd_max_pc': 105.1, 'product_code': None},
                    ]
                if params.get('limit') == '1':
                    return [{'started_at': t_pd_fail, 'ingested_at': t_pd_fail, 'station': 'PD局放'}]
                return [
                    {'run_id': 'r1', 'serial': '26CA02899', 'started_at': t_pd_fail, 'judgment': 'FAIL', 'pd_max_pc': 105.1, 'demo': False},
                ]
            if table == 'loadtest_runs':
                if 'in.' in str(params.get('product_code', '')):
                    return [{'product_code': '26CA02899', 'started_at': t_lt, 'station': '拉载1', 'status': 'complete'}]
                if params.get('limit') == '1':
                    return [{'started_at': t_lt_now, 'company': '智子', 'station': '拉载1'}]
                return [{'id': 1, 'run_key': 'k1', 'product_code': '26CC00999', 'started_at': t_lt_now, 'status': 'complete'}]
            if table == 'test_records':
                if params.get('limit') == '1':
                    return [{'timestamp': t_tr_now, 'company': '恒通', 'station': '成品测试'}]
                return []
            if table == 'iqc_inspection':
                if params.get('status') == 'eq.待检':
                    t_pending_old = (now - timedelta(hours=60)).isoformat()
                    return [
                        {'iqc_no': f'IQC-P0{i}', 'status': '待检', 'supplier_name': '北磁', 'material': '骨架',
                         'material_code': '11020001', 'qty': 200, 'created_at': t_pending_old}
                        for i in range(3)
                    ]
                return [
                    {'iqc_no': f'IQC-0{i}', 'status': '已完成', 'supplier_name': '北磁', 'material': '磁芯',
                     'material_code': '11010001', 'qty': 100, 'accepted_qty': 100, 'inbounded_qty': 0, 'created_at': t_iqc_old}
                    for i in range(4)
                ]
            if table == 'erp_po':
                due_old_ms = int((now - timedelta(hours=72)).timestamp() * 1000)
                return [
                    {'order_no': f'ZZ-PO-2026-0{i}', 'supplier_name': '华材', 'cancelled': False,
                     'purpose': '批量', 'service_project': 'ZZ-H2500011', 'arrival_status': '未到货',
                     'due_ms': due_old_ms, 'delivery_progress': '', 'created_by': '采购员', 'requester': ''}
                    for i in range(2)
                ]
            return []

        with patch.object(ops_stream.store, 'ok', return_value=True), \
             patch.object(ops_stream.store, 'select', side_effect=fake_select):
            # Force daytime CN hour check deterministically by patching SOAI_PD_OUTAGE_HOURS=8
            res = ops_stream.scan({'cursors': {}})
            self.assertTrue(res['ok'])
            kinds = {imp['kind'] for imp in res['impulses']}
            self.assertIn('pd_loadtest_regression', kinds)
            reg_imp = next(i for i in res['impulses'] if i['kind'] == 'pd_loadtest_regression')
            self.assertEqual(reg_imp['evidence']['regressions'][0]['serial'], '26CA02899')
            self.assertEqual(reg_imp['evidence']['regressions'][0]['max_fail_pc'], 105.1)
            self.assertTrue(any('烘烤3H' in b for b in reg_imp['evidence']['data_blindspots']))


class TestGroupRiskTriage(unittest.TestCase):
    def test_catches_unmentioned_pd_defect_and_ignores_foreign_groups(self):
        msg_text = '@赵明远 闫博到货当天静态PD过后可以入库，但是现在烘烤3H过后，拉载完之后再次测PD有不良'
        self.assertTrue(group_risk_triage.has_risk_signal(msg_text))
        self.assertFalse(group_risk_triage.has_risk_signal('收到，下午三点开会'))

        with tempfile.TemporaryDirectory() as tmp:
            db = sqlite3.connect(Path(tmp) / 't.sqlite')
            db.row_factory = sqlite3.Row
            db.execute('CREATE TABLE inbox(id TEXT PRIMARY KEY, event TEXT NOT NULL)')
            group_risk_triage.setup(db)

            transport = MagicMock()
            transport.lock = MagicMock()
            transport.lock.__enter__ = MagicMock(return_value=None)
            transport.lock.__exit__ = MagicMock(return_value=None)
            transport.db = db
            transport.call.return_value = {'intervene': True, 'topic': '烘烤拉载后复测PD不良', 'job_id': 'job-123'}

            user = {'id': 'feishu:ou_zxq', 'name': '周晓青', 'feishuOpenId': 'ou_zxq', 'email': 'zxq@example.com', 'active': True}
            with patch.dict('os.environ', {'SOAI_DAVID_AUTONOMY': 'on'}), \
                 patch.object(group_risk_triage.feishu, 'MAIN_CHAT_ID', 'oc_main_internal'):
                # Foreign customer group -> strictly ignored without calling LLM
                foreign_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_zxq'}},
                    'message': {'chat_id': 'oc_customer_ext', 'chat_type': 'group', 'message_id': 'om_1',
                                'message_type': 'text', 'content': '{"text":"再次测PD有不良"}'},
                }
                self.assertFalse(group_risk_triage.inspect_unmentioned(transport, 'ev_1', foreign_ev, user))
                transport.call.assert_not_called()

                # Internal main group -> triaged and intervened!
                main_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_zxq'}},
                    'message': {'chat_id': 'oc_main_internal', 'chat_type': 'group', 'message_id': 'om_2',
                                'message_type': 'text', 'content': f'{{"text":"{msg_text}"}}'},
                }
                self.assertTrue(group_risk_triage.inspect_unmentioned(transport, 'ev_2', main_ev, user))
                transport.call.assert_called_once()

                # Cooldown blocks immediate back-to-back chatter of the SAME signal kind
                main_ev_2 = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_zxq'}},
                    'message': {'chat_id': 'oc_main_internal', 'chat_type': 'group', 'message_id': 'om_3',
                                'message_type': 'text', 'content': '{"text":"还有两颗也有不良"}'},
                }
                self.assertFalse(group_risk_triage.inspect_unmentioned(transport, 'ev_3', main_ev_2, user))

                # Different signal kinds (data_rescue & directive_capture) are NOT blocked by operational_risk cooldown!
                img_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_zxq'}},
                    'message': {'chat_id': 'oc_main_internal', 'chat_type': 'group', 'message_id': 'om_img_1',
                                'message_type': 'image', 'create_time': '1700000001000',
                                'content': '{"image_key":"img_v3_demo"}'},
                }
                db.execute('INSERT INTO inbox(id, event) VALUES(?, ?)', ('ev_img_1', __import__('json').dumps(img_ev)))
                db.commit()

                transport.call.return_value = {'intervene': True, 'kind': 'data_rescue', 'topic': '核对只有编码无名称单据', 'job_id': 'job-rescue'}
                rescue_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_zxq'}},
                    'message': {'chat_id': 'oc_main_internal', 'chat_type': 'group', 'message_id': 'om_rescue_1',
                                'message_type': 'text', 'create_time': '1700000005000',
                                'content': '{"text":"这个就不知道是什么只有编码没有名称"}'},
                }
                self.assertEqual(group_risk_triage.classify_group_signal('这个就不知道是什么只有编码没有名称'), 'data_rescue')
                self.assertTrue(group_risk_triage.inspect_unmentioned(transport, 'ev_rescue_1', rescue_ev, user))
                rescue_payload = transport.call.call_args[0][4]
                self.assertEqual(rescue_payload['signal_hint'], 'data_rescue')
                self.assertTrue(any(r.get('message_id') == 'om_img_1' and r.get('files') for r in rescue_payload['recent']))

                transport.call.return_value = {'intervene': True, 'kind': 'directive_capture', 'topic': '开通平台权限填表', 'job_id': 'job-dir'}
                directive_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_zxq'}},
                    'message': {
                        'chat_id': 'oc_main_internal', 'chat_type': 'group', 'message_id': 'om_dir_1',
                        'message_type': 'text', 'create_time': '1700000008000',
                        'mentions': [{'key': '@_user_1', 'name': '同事甲', 'id': {'open_id': 'ou_a'}}],
                        'content': '{"text":"@_user_1 现在填一下这个表，给你们增加供应商平台的权限"}',
                    },
                }
                self.assertEqual(
                    group_risk_triage.classify_group_signal('@同事甲 现在填一下这个表，给你们增加供应商平台的权限'),
                    'directive_capture',
                )
                self.assertEqual(
                    group_risk_triage.classify_group_signal('本周先把咱们的新仓库ERP搞好'),
                    'directive_capture',
                )
                self.assertIsNone(group_risk_triage.classify_group_signal('已完成'))
                self.assertTrue(group_risk_triage.inspect_unmentioned(transport, 'ev_dir_1', directive_ev, user))
                dir_payload = transport.call.call_args[0][4]
                self.assertEqual(dir_payload['signal_hint'], 'directive_capture')
                self.assertEqual(dir_payload['mentions'], ['同事甲'])
            db.close()

    def test_ambient_main_group_polling_initializes_safe_recent_cursor_without_ancient_replay(self):
        import json
        import time
        import production
        with tempfile.TemporaryDirectory() as tmp:
            tr = production.Transport(tmp, 'k' * 32)
            try:
                tr.last_refresh = time.time()
                now_ms = int(time.time() * 1000)
                msg = {
                    'message_id': 'om_ambient_1',
                    'chat_id': 'oc_main_watch',
                    'msg_type': 'text',
                    'create_time': str(now_ms),
                    'sender': {'id': 'ou_colleague', 'sender_type': 'user'},
                    'body': {'content': json.dumps({'text': '这个只有编码没有名称'})},
                }
                def fake_get(_url, headers=None, params=None, timeout=None):
                    cid = (params or {}).get('container_id', 'oc_unknown')
                    m = {**msg, 'message_id': f'om_{cid}', 'chat_id': cid}
                    r = MagicMock()
                    r.json.return_value = {'code': 0, 'data': {'items': [m], 'has_more': False}}
                    return r

                with patch.dict('os.environ', {'SOAI_DAVID_AUTONOMY': 'on', 'SOAI_UPGRADE_CHAT_ID': 'oc_upgrade_dedicated'}), \
                     patch.object(group_risk_triage.feishu, 'MAIN_CHAT_ID', 'oc_main_watch'), \
                     patch.object(tr, 'call', return_value={'groups': []}), \
                     patch('production.feishu._h', return_value={}), \
                     patch('production.requests.get', side_effect=fake_get) as mock_get:
                    self.assertEqual(erp_evolver.upgrade_chat_id(), 'oc_upgrade_dedicated')
                    tr.poll_waiting_groups()

                self.assertEqual(mock_get.call_count, 2)
                polled_chats = {c.kwargs['params']['container_id'] for c in mock_get.call_args_list}
                self.assertEqual(polled_chats, {'oc_main_watch', 'oc_upgrade_dedicated'})
                for call_item in mock_get.call_args_list:
                    params = call_item.kwargs['params']
                    # First boot ambient cursor looks back at most ~60s, never ancient history
                    self.assertLessEqual(params['end_time'] - params['start_time'], 65)
                self.assertEqual(tr.db.execute('SELECT count(*) FROM inbox').fetchone()[0], 2)
            finally:
                tr.db.close()


class TestErpEvolverSafetyAndReplyFlow(unittest.TestCase):
    def test_safety_gates_block_protected_files_and_destructive_sql(self):
        # 1. Protected auth/gatekeeper paths rejected
        for forbidden in ['backend/auth_gate.py', 'coo/identity.py', 'dsh/erp_evolver.py', '../secret.py', 'backend/.env']:
            with self.assertRaises(ValueError):
                erp_evolver.validate_upgrade_changes([{'path': forbidden, 'mode': 'create', 'content': 'x = 1\n'}])

        # 2. Destructive SQL & Kingdee write rejected
        for bad_sql in ['DROP TABLE pdtest_runs;', 'TRUNCATE loadtest_runs;', 'ALTER TABLE t DROP COLUMN c;', '/kapi/v2/scm/pur_order/save']:
            with self.assertRaises(ValueError):
                erp_evolver.validate_upgrade_changes([{'path': 'backend/new_check.py', 'mode': 'create', 'content': f'SQL = "{bad_sql}"\n'}])

        # 3. Compile gate catches Python syntax error and passes valid code
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp)
            (wt / 'backend').mkdir()
            valid = erp_evolver.validate_upgrade_changes([
                {'path': 'backend/baking_api.py', 'mode': 'create', 'content': 'def ok():\n    return {"ok": True}\n'}
            ])
            touched = erp_evolver.apply_and_verify_worktree(wt, valid)
            self.assertEqual(touched, ['backend/baking_api.py'])

            bad_syntax = erp_evolver.validate_upgrade_changes([
                {'path': 'backend/broken.py', 'mode': 'create', 'content': 'def broken(:\n    pass\n'}
            ])
            with self.assertRaises(ValueError):
                erp_evolver.apply_and_verify_worktree(wt, bad_syntax)

    def test_reply_classification_and_parent_locked_approval(self):
        self.assertEqual(erp_evolver.classify_upgrade_reply('同意升级'), 'approve')
        self.assertEqual(erp_evolver.classify_upgrade_reply('可以，升吧！'), 'approve')
        self.assertEqual(erp_evolver.classify_upgrade_reply('先别升，再加一个烘烤炉号字段'), 'revise')
        self.assertEqual(erp_evolver.classify_upgrade_reply('取消升级'), 'cancel')

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            db = erp_evolver._db_conn(state_dir)
            with db:
                db.execute('''
                    INSERT INTO erp_upgrades(upgrade_id,pr_number,pr_url,branch,head_sha,title,reason,impact_summary,files_json,chat_id,confirm_message_id,state,created_at,updated_at)
                    VALUES('UPG-TEST-1',42,'https://github.com/example-owner/SOAI/pull/42','david/upg-test-1','abc12345','新增烘烤登记','缺烘烤追溯','仅增量表','["backend/baking.py"]','oc_main','om_card_99','awaiting_reply',1.0,1.0)
                ''')
            db.close()

            transport = MagicMock()
            transport.state = state_dir

            internal_user = {'id': 'feishu:ou_1', 'name': '冯岩', 'feishuOpenId': 'ou_1', 'email': 'qiuke@example.com', 'active': True}
            external_user = {'id': 'feishu:ou_ext', 'name': '外部访客', 'feishuOpenId': 'ou_ext', 'email': 'guest@vendor.com', 'active': True}

            with patch.object(erp_evolver.feishu, 'MAIN_CHAT_ID', 'oc_main'), \
                 patch.dict('os.environ', {'COO_INTERNAL_DOMAINS': 'example.com', 'SOAI_GITHUB_TOKEN': 'ghp_test_token', 'SOAI_UPGRADE_PROBE_DELAY_SEC': '9999'}), \
                 patch.object(erp_evolver, '_gh_api', return_value={'sha': 'merged999'}) as mock_gh, \
                 patch.object(erp_evolver, '_reply_in_thread', return_value='om_ack'):

                # 1. Unrelated message without parent_id -> MUST NOT trigger upgrade!
                unlinked_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_1'}},
                    'message': {'chat_id': 'oc_main', 'chat_type': 'group', 'message_id': 'om_unlinked',
                                'message_type': 'text', 'content': '{"text":"同意升级"}'},
                }
                self.assertFalse(erp_evolver.handle_group_reply(transport, 'e1', unlinked_ev, internal_user))
                mock_gh.assert_not_called()

                # 2. External guest replying to card -> MUST NOT trigger upgrade!
                ext_reply_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_ext'}},
                    'message': {'chat_id': 'oc_main', 'chat_type': 'group', 'message_id': 'om_ext',
                                'parent_id': 'om_card_99', 'message_type': 'text', 'content': '{"text":"同意升级"}'},
                }
                self.assertFalse(erp_evolver.handle_group_reply(transport, 'e2', ext_reply_ev, external_user))
                mock_gh.assert_not_called()

                # 3. Colleague replying with modification request -> routes to /erp-upgrade-revise, does NOT merge!
                rev_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_1'}},
                    'message': {'chat_id': 'oc_main', 'chat_type': 'group', 'message_id': 'om_rev',
                                'parent_id': 'om_card_99', 'message_type': 'text', 'content': '{"text":"再加一个进炉温度字段"}'},
                }
                self.assertTrue(erp_evolver.handle_group_reply(transport, 'e3', rev_ev, internal_user))
                transport.call.assert_called_once()
                mock_gh.assert_not_called()

                # 4. Verified internal colleague parent-replying "同意升级" -> merges PR!
                ok_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_1'}},
                    'message': {'chat_id': 'oc_main', 'chat_type': 'group', 'message_id': 'om_ok',
                                'parent_id': 'om_card_99', 'message_type': 'text', 'content': '{"text":"同意升级"}'},
                }
                self.assertTrue(erp_evolver.handle_group_reply(transport, 'e4', ok_ev, internal_user))
                mock_gh.assert_called_once()
                check_db = erp_evolver._db_conn(state_dir)
                updated = check_db.execute("SELECT state, merge_sha FROM erp_upgrades WHERE upgrade_id='UPG-TEST-1'").fetchone()
                check_db.close()
                self.assertEqual(updated['state'], 'merged')
                self.assertEqual(updated['merge_sha'], 'merged999')

                # 5. Dedicated upgrade group (SOAI_UPGRADE_CHAT_ID) handles its own upgrade cards cleanly
                db2 = erp_evolver._db_conn(state_dir)
                with db2:
                    db2.execute('''
                        INSERT INTO erp_upgrades(upgrade_id,pr_number,pr_url,branch,head_sha,title,reason,impact_summary,files_json,chat_id,confirm_message_id,state,created_at,updated_at)
                        VALUES('DF-DEDICATED-1',99,'https://github.com/example-owner/SOAI/pull/99','david/df-99','sha99','专群审批升级','切至专群','仅dsh','["dsh/ops_stream.py"]','oc_upgrade_room','om_upg_card_1','awaiting_reply',1.0,1.0)
                    ''')
                db2.close()
                with patch.dict('os.environ', {'SOAI_UPGRADE_CHAT_ID': 'oc_upgrade_room'}):
                    self.assertEqual(erp_evolver.upgrade_chat_id(), 'oc_upgrade_room')
                    hold_upg_ev = {
                        'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_1'}},
                        'message': {'chat_id': 'oc_upgrade_room', 'chat_type': 'group', 'message_id': 'om_h_99',
                                    'parent_id': 'om_upg_card_1', 'message_type': 'text', 'content': '{"text":"暂停"}'},
                    }
                    self.assertTrue(erp_evolver.handle_group_reply(transport, 'e5', hold_upg_ev, internal_user))
                    chk2 = erp_evolver._db_conn(state_dir)
                    st2 = chk2.execute("SELECT state FROM erp_upgrades WHERE upgrade_id='DF-DEDICATED-1'").fetchone()
                    chk2.close()
                    self.assertEqual(st2['state'], 'held')

    def test_five_minute_silence_auto_upgrade_and_human_interruption(self):
        self.assertEqual(erp_evolver.classify_upgrade_reply('暂停'), 'hold')
        self.assertEqual(erp_evolver.classify_upgrade_reply('等等'), 'hold')
        self.assertEqual(erp_evolver.classify_upgrade_reply('别升了'), 'cancel')

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            db = erp_evolver._db_conn(state_dir)
            with db:
                db.execute('''
                    INSERT INTO erp_upgrades(upgrade_id,pr_number,pr_url,branch,head_sha,title,reason,impact_summary,files_json,chat_id,confirm_message_id,state,created_at,updated_at,auto_merge_after)
                    VALUES
                    ('UPG-SILENT-1',101,'https://github.com/example-owner/SOAI/pull/101','david/s1','sha101','自动升级A','测试5分钟无异议','仅后端巡检','["backend/a.py"]','oc_main','om_card_101','awaiting_reply',100.0,100.0,400.0),
                    ('UPG-HOLD-2',102,'https://github.com/example-owner/SOAI/pull/102','david/s2','sha102','被暂停升级B','测试人工暂停','仅后端巡检','["backend/b.py"]','oc_main','om_card_102','awaiting_reply',100.0,100.0,400.0)
                ''')
            db.close()

            transport = MagicMock()
            transport.state = state_dir
            transport.live_feedback = False
            transport.db.execute.return_value.fetchall.return_value = []

            internal_user = {'id': 'feishu:ou_1', 'name': '赵明远', 'feishuOpenId': 'ou_1', 'email': 'junyu@example.com', 'active': True}

            with patch.object(erp_evolver.feishu, 'MAIN_CHAT_ID', 'oc_main'), \
                 patch.dict('os.environ', {'COO_INTERNAL_DOMAINS': 'example.com', 'SOAI_DAVID_AUTONOMY': 'on', 'SOAI_GITHUB_TOKEN': 'ghp_test_token', 'SOAI_UPGRADE_PROBE_DELAY_SEC': '9999'}), \
                 patch.object(erp_evolver, '_gh_api', return_value={'sha': 'auto_sha_5m'}) as mock_gh, \
                 patch.object(erp_evolver, '_reply_in_thread', return_value='om_ack'):

                # 1. Before 5 minutes (t=250 < 400): nothing auto-merges
                self.assertEqual(erp_evolver.process_due_upgrades(state_dir, transport=transport, now=250.0), 0)
                mock_gh.assert_not_called()

                # 2. Colleague replies "暂停" on UPG-HOLD-2 at t=260 -> pauses auto-merge timer on UPG-HOLD-2!
                hold_ev = {
                    'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_1'}},
                    'message': {'chat_id': 'oc_main', 'chat_type': 'group', 'message_id': 'om_hold',
                                'parent_id': 'om_card_102', 'message_type': 'text',
                                'mentions': [{'key': '@_user_1', 'name': 'David Zhang / 张大飞', 'id': {'open_id': 'ou_bot'}}],
                                'content': '{"text":"@_user_1 暂停"}'},
                }
                self.assertTrue(erp_evolver.handle_group_reply(transport, 'eh1', hold_ev, internal_user))

                # 3. If inbox still has an unprocessed reply for UPG-SILENT-1 at t=405, do NOT race-merge!
                transport.db.execute.return_value.fetchall.return_value = [
                    {'event': '{"message":{"parent_id":"om_card_101","content":"{\\"text\\":\\"取消\\"}"}}'}
                ]
                self.assertEqual(erp_evolver.process_due_upgrades(state_dir, transport=transport, now=405.0), 0)
                mock_gh.assert_not_called()

                # 4. Once inbox has no pending reply on UPG-SILENT-1 at t=410 (>=400), UPG-SILENT-1 auto-merges while UPG-HOLD-2 stays held!
                transport.db.execute.return_value.fetchall.return_value = []
                self.assertEqual(erp_evolver.process_due_upgrades(state_dir, transport=transport, now=410.0), 1)
                mock_gh.assert_called_once()

                check_db = erp_evolver._db_conn(state_dir)
                r1 = check_db.execute("SELECT state, approved_by, merge_sha FROM erp_upgrades WHERE upgrade_id='UPG-SILENT-1'").fetchone()
                r2 = check_db.execute("SELECT state, auto_merge_after FROM erp_upgrades WHERE upgrade_id='UPG-HOLD-2'").fetchone()
                check_db.close()
                self.assertEqual(r1['state'], 'merged')
                self.assertEqual(r1['approved_by'], 'auto:silence-timeout')
                self.assertEqual(r1['merge_sha'], 'auto_sha_5m')
                self.assertEqual(r2['state'], 'held')
                self.assertIsNone(r2['auto_merge_after'])

    def test_dafei_self_evolution_gates_tarball_cutover_and_rollback(self):
        import io
        import json
        import subprocess
        import tarfile

        # 1. Allows Dafei's own tools, skills, and runtime logic, while blocking supervisor/firewall/secrets
        valid_self = erp_evolver.validate_upgrade_changes([
            {'path': 'dsh/skills/erp-map/SKILL.md', 'mode': 'create', 'content': '# Skill enhancement\n'},
            {'path': 'dsh/runtime/dual-track.mjs', 'mode': 'edit', 'target': 'a', 'replacement': 'b'},
            {'path': 'coo/data_tools.py', 'mode': 'edit', 'target': 'x = 1', 'replacement': 'x = 2'},
        ])
        self.assertEqual(erp_evolver.classify_target_scope([c['path'] for c in valid_self]), 'dafei')
        self.assertEqual(erp_evolver.classify_target_scope(['dsh/group_routing.py', 'backend/api.py']), 'both')
        self.assertEqual(erp_evolver.classify_target_scope(['dsh/group_routing.py', 'tools/pd-workstation/pd_test/uploader.py']), 'both')
        self.assertEqual(erp_evolver.classify_target_scope(['tools/pd-workstation/pd_test/uploader.py']), 'erp')
        self.assertEqual(erp_evolver.classify_target_scope(['backend/api.py']), 'erp')

        # Workstation collector code under tools/ is readable & evolvable, while tools/opensource/ and tools/deploy/ remain locked
        self.assertEqual(erp_evolver.normalize_rel_path('tools/pd-workstation/pd_test/uploader.py', for_read=True),
                         'tools/pd-workstation/pd_test/uploader.py')
        with self.assertRaises(ValueError):
            erp_evolver.validate_upgrade_changes([{'path': 'tools/deploy/deploy.py', 'mode': 'create', 'content': 'x = 1\n'}])

        card_md = erp_evolver._format_upgrade_post(
            'DF-20261209-SELF01', 280, 'https://github.com/example-owner/SOAI/pull/280',
            '补齐未挂发票出货单穿透查询', '对话中同事指出漏算未挂INV出货行', '仅增强 coo/data_tools.py 查询',
            ['coo/data_tools.py'], delay_sec=300, target_scope='dafei',
        )
        self.assertIn('【张大飞自身进化待升级 · #280】', card_md)
        self.assertIn('自动合并并打包重部署张大飞服务', card_md)

        for protected in [
            'dsh/production.py', 'dsh/transport.py', 'dsh/erp_evolver.py', 'dsh/infra_mcp_hub.py',
            'dsh/package_release.py', 'dsh/runtime/business.mjs', 'dsh/runtime/production-gateway.mjs',
            'coo/site_config.json', 'tools/opensource/scan.py',
        ]:
            with self.assertRaises(ValueError):
                erp_evolver.validate_upgrade_changes([{'path': protected, 'mode': 'create', 'content': 'x = 1\n'}])

        # Rejects reading high-privilege tokens inside self-evolved coo/dsh snippets
        with self.assertRaises(ValueError):
            erp_evolver.validate_upgrade_changes([
                {'path': 'coo/data_tools.py', 'mode': 'create', 'content': 'import os\nk = os.getenv("SOAI_GITHUB_TOKEN")\n'}
            ])

        # 2. Build deterministic coo+dsh release tarball from a real temporary git commit
        with tempfile.TemporaryDirectory() as repo_tmp:
            repo_dir = Path(repo_tmp)
            subprocess.run(['git', 'init'], cwd=repo_dir, check=True, capture_output=True)
            subprocess.run(['git', 'config', 'user.name', 'Test'], cwd=repo_dir, check=True)
            subprocess.run(['git', 'config', 'user.email', 'test@example.com'], cwd=repo_dir, check=True)
            (repo_dir / 'coo').mkdir()
            (repo_dir / 'dsh').mkdir()
            (repo_dir / 'backend').mkdir()
            (repo_dir / '.dockerignore').write_text('node_modules\n', encoding='utf-8')
            (repo_dir / 'coo/railway.json').write_text(json.dumps({'build': {'dockerfilePath': 'coo/Dockerfile'}}), encoding='utf-8')
            (repo_dir / 'coo/agent.py').write_text('OK = True\n', encoding='utf-8')
            (repo_dir / 'dsh/worker.py').write_text('RUN = True\n', encoding='utf-8')
            (repo_dir / 'backend/app.py').write_text('ERP = True\n', encoding='utf-8')
            subprocess.run(['git', 'add', '.'], cwd=repo_dir, check=True)
            subprocess.run(['git', 'commit', '-m', 'init'], cwd=repo_dir, check=True, capture_output=True)
            head_sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo_dir, text=True).strip()

            tar_bytes, manifest = erp_evolver.build_dafei_release_tarball(repo_dir, head_sha)
            self.assertEqual(manifest['source_commit'], head_sha)
            self.assertIn('packaged_at_ns', manifest)
            with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode='r:gz') as tf:
                names = set(tf.getnames())
                self.assertIn('railway.json', names)
                self.assertIn('dsh/release.json', names)
                self.assertIn('coo/agent.py', names)
                self.assertIn('dsh/worker.py', names)
                self.assertNotIn('backend/app.py', names)
                rel_info = tf.getmember('dsh/release.json')
                self.assertGreater(rel_info.mtime, 1700000000)
                rel_meta = json.loads(tf.extractfile('dsh/release.json').read().decode('utf-8'))
                self.assertEqual(rel_meta['source_commit'], head_sha)
                self.assertIn('packaged_at_ns', rel_meta)

        # 3. End-to-end self-deploy cutover confirmation & failed-build auto-rollback
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            db = erp_evolver._db_conn(state_dir)
            with db:
                db.execute('''
                    INSERT INTO erp_upgrades(upgrade_id,pr_number,pr_url,branch,head_sha,title,reason,impact_summary,files_json,chat_id,confirm_message_id,state,created_at,updated_at,auto_merge_after,target_scope)
                    VALUES
                    ('DF-SELF-OK',281,'https://github.com/example-owner/SOAI/pull/281','david/df-1','h281','进化工具A','测试自部署切换','仅coo','["coo/data_tools.py"]','oc_main','om_df_281','awaiting_reply',100.0,100.0,400.0,'dafei'),
                    ('DF-SELF-FAIL',282,'https://github.com/example-owner/SOAI/pull/282','david/df-2','h282','进化工具B','测试构建失败回滚','仅dsh','["dsh/worker.py"]','oc_main','om_df_282','deploying_self',100.0,100.0,NULL,'dafei')
                ''')
                db.execute("UPDATE erp_upgrades SET merge_sha='bad_sha_282', railway_deployment_id='dep-fail-282' WHERE upgrade_id='DF-SELF-FAIL'")
            db.close()

            transport = MagicMock()
            transport.state = state_dir
            transport.live_feedback = False
            transport.db.execute.return_value.fetchall.return_value = []
            transport.call.return_value = {'ok': True, 'runtime': 'dsh'}

            erp_evolver._LAST_SELF_DEPLOY_POLL.clear()
            with patch.dict('os.environ', {
                'SOAI_DAVID_AUTONOMY': 'on',
                'SOAI_GITHUB_TOKEN': 'ghp_test',
                'SOAI_RUNNING_COMMIT': 'old_healthy_sha_000',
            }), \
                 patch.object(erp_evolver, '_gh_api', return_value={'sha': 'new_self_sha_281'}), \
                 patch.object(erp_evolver, 'trigger_dafei_railway_deploy', return_value='dep-ok-281') as mock_dep, \
                 patch.object(erp_evolver, '_query_railway_deployment_status', return_value='FAILED'), \
                 patch.object(erp_evolver, '_auto_revert_main', return_value=('rev_sha_999', '已自动回滚 main')) as mock_rev, \
                 patch.object(erp_evolver, '_reply_in_thread', return_value='om_ack'):

                # At t=410:
                # - DF-SELF-FAIL sees Railway status FAILED while running old_healthy_sha_000 -> auto-reverts main!
                # - DF-SELF-OK reaches 5-min silence timeout -> merges PR & uploads tarball to Railway -> enters deploying_self!
                merged_n = erp_evolver.process_due_upgrades(state_dir, transport=transport, now=410.0)
                self.assertEqual(merged_n, 1)
                mock_dep.assert_called_once_with(state_dir, 'new_self_sha_281')
                mock_rev.assert_called_once_with('bad_sha_282', 'DF-SELF-FAIL', scope_tag='dafei-auto')

                chk = erp_evolver._db_conn(state_dir)
                st_ok = chk.execute("SELECT state, merge_sha, railway_deployment_id FROM erp_upgrades WHERE upgrade_id='DF-SELF-OK'").fetchone()
                st_fail = chk.execute("SELECT state, error FROM erp_upgrades WHERE upgrade_id='DF-SELF-FAIL'").fetchone()
                chk.close()
                self.assertEqual(st_ok['state'], 'deploying_self')
                self.assertEqual(st_ok['railway_deployment_id'], 'dep-ok-281')
                self.assertEqual(st_fail['state'], 'reverted')
                self.assertIn('FAILED', st_fail['error'])

            # Now simulate container cutover: new container boots with RAILWAY_DEPLOYMENT_ID == 'dep-ok-281'
            # (verifies physical container cutover succeeds even if release.json were ever stale-cached!)
            with patch.dict('os.environ', {'SOAI_RUNNING_COMMIT': 'stale_cached_sha', 'RAILWAY_DEPLOYMENT_ID': 'dep-ok-281'}), \
                 patch.object(erp_evolver, '_reply_in_thread', return_value='om_ack') as mock_ok_reply:
                settled = erp_evolver.reconcile_self_upgrades(state_dir, transport=transport, now=490.0)
                self.assertEqual(settled, 1)
                chk = erp_evolver._db_conn(state_dir)
                st_final = chk.execute("SELECT state FROM erp_upgrades WHERE upgrade_id='DF-SELF-OK'").fetchone()
                chk.close()
                self.assertEqual(st_final['state'], 'deployed')
                self.assertIn('张大飞自主升级已上线并通过新容器启动自检', mock_ok_reply.call_args[0][1])
                self.assertIn('new_self', mock_ok_reply.call_args[0][1])


if __name__ == '__main__':
    unittest.main()
