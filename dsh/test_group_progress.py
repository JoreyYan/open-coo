"""Progress is attributed to business evidence and survives a partial ERP write."""

from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coo"))
import group_progress as gp


class GroupProgressTest(unittest.TestCase):
    def setUp(self):
        self.group = {"name": "研发讨论", "chat_id": "oc_group"}
        self.targets = {
            "ten": {
                "name": "10kV SST",
                "code": "ZL-T260042A",
                "aliases": ["为光-10kV-SST-结构"],
            },
            "other": {
                "name": "35kV SST",
                "code": "ZL-B",
                "aliases": ["为光-35kV-SST-需求"],
            },
        }
        self.msg = {
            "id": "om_a",
            "by": "李",
            "at": "2026-11-23T12:00:00+00:00",
            "type": "text",
            "files": [],
            "text": "为光10kV-SST结构调整，待评审",
            "app": False,
            "recalled": False,
        }
        self.choice = {
            "kind": "progress",
            "id": "om_a",
            "target": "ten",
            "quote": "结构调整",
            "anchors": ["为光", "10kV"],
            "support": [],
        }

    def plan(self, choice=None):
        complete = Mock(return_value=json.dumps({"rows": [choice or self.choice]}))
        return gp.plan(self.group, [self.msg], [], self.targets, complete)[0]

    def test_grounded_unique_target_preserves_qualification(self):
        item = self.plan()
        self.assertEqual(item["target"], "ten")
        self.assertEqual(item["quote"], self.msg["text"])
        for changed in [
            {"anchors": ["为光"]},
            {"target": "other"},
            {"quote": "已批准"},
            {"anchors": ["ZL-T260042A"]},
        ]:
            self.assertIsNone(self.plan({**self.choice, **changed})["target"])

    def test_existing_report_is_reused(self):
        noisy = {**self.choice, "anchors": ["为光", "10kV-SST", "结构已做了调整"]}
        self.assertEqual(self.plan(noisy)["target"], "ten")
        item = self.plan()
        with (
            patch.object(gp.daily, "memory", return_value={}),
            patch.object(gp.daily, "save") as saved,
            patch.object(gp.daily, "write_rd") as write,
        ):
            self.assertEqual(
                gp.apply(item, self.targets, {("ten", "om_a"): "existing"}),
                "已关联原记录",
            )
            self.assertEqual(saved.call_args.args[2]["receipt"], "existing")
            write.assert_not_called()

    def test_one_message_about_two_projects_keeps_each_quotation_with_its_project(self):
        self.msg["text"] = "为光10kV-SST结构调整，待评审；为光35kV-SST要求高度低于260mm"
        second = {
            **self.choice,
            "target": "other",
            "anchors": ["为光", "35kV"],
            "quote": "低于260mm",
        }
        complete = Mock(return_value=json.dumps({"rows": [self.choice, second]}))
        result = gp.plan(self.group, [self.msg], [], self.targets, complete)
        self.assertEqual(
            [(r["target"], r["quote"]) for r in result],
            [
                ("ten", "为光10kV-SST结构调整，待评审"),
                ("other", "为光35kV-SST要求高度低于260mm"),
            ],
        )

    def test_failed_write_keeps_cursor_and_identical_plan(self):
        with sqlite3.connect(":memory:") as db, ExitStack() as stack:
            db.executescript(
                "CREATE TABLE plans(chat,until,content,PRIMARY KEY(chat,until));CREATE TABLE cursors(chat PRIMARY KEY,at);INSERT INTO cursors VALUES('oc_group',10);"
            )
            batch = stack.enter_context(
                patch.object(gp, "plan", return_value=[self.plan()])
            )
            stack.enter_context(
                patch.object(
                    gp.daily,
                    "collect_group",
                    return_value={"error": None, "messages": []},
                )
            )
            write = stack.enter_context(
                patch.object(
                    gp, "apply", side_effect=[RuntimeError("lost receipt"), "已同步"]
                )
            )
            args = (
                db,
                self.group,
                10,
                1210,
                [self.msg],
                lambda: (self.targets, {}),
                Mock(),
            )
            with self.assertRaises(RuntimeError):
                gp.records(*args)
            self.assertEqual(db.execute("select at from cursors").fetchone()[0], 10)
            gp.records(*args)
            self.assertEqual(batch.call_count, 1)
            self.assertEqual(write.call_args_list[0], write.call_args_list[1])
            self.assertEqual(db.execute("select at from cursors").fetchone()[0], 1210)

    def test_wrong_supplier_is_not_linked_to_training(self):
        target = {
            "task": {"title": "铜螺母焊接培训", "detail": "恒通写入OI"},
            "name": "铜螺母焊接培训",
            "code": "T-1",
            "aliases": [],
        }
        with patch.object(
            gp, "suppliers", return_value={"恒通": {"han"}, "卓胜": {"wei"}}
        ):
            result = gp.resolve(
                {"anchors": ["铜螺母焊接"], "target": "T-1"},
                [{"text": "卓胜铜螺母焊接优化"}],
                {"T-1": target},
            )
            self.assertIsNone(result)

    def test_cadence_and_empty_windows_cost_no_model_calls(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            stack.enter_context(patch.dict(gp.os.environ, {"SOAI_DSH_STATE": temp}))
            stack.enter_context(
                patch.object(gp.daily.feishu, "chats", return_value=[self.group])
            )
            stack.enter_context(patch.object(gp.time, "time", return_value=2440))
            collect = stack.enter_context(
                patch.object(
                    gp.daily,
                    "collect_group",
                    return_value={"error": None, "messages": []},
                )
            )
            stack.enter_context(patch.object(gp.daily, "save"))
            complete = Mock()
            self.assertEqual(gp.run(complete)["checked"], 1)
            self.assertEqual(gp.run(complete)["checked"], 0)
            self.assertEqual(
                collect.call_args.args[1:],
                tuple(datetime.fromtimestamp(t, timezone.utc) for t in (1200, 2400)),
            )
            complete.assert_not_called()
