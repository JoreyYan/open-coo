"""任务结束或换负责人时收回它名下未答的问询;别的未结束任务还挂着的问询不动;出错不影响任务本身。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import inquiry_followups as followups


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.values = db, table, [], None

    def select(self, *_):
        return self

    def update(self, values):
        self.values = values
        return self

    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def like(self, key, pattern):
        needle = pattern.strip('%')
        self.filters.append(lambda row: needle in (row.get(key) or ''))
        return self

    def in_(self, key, values):
        self.filters.append(lambda row: row.get(key) in values)
        return self

    def execute(self):
        rows = [row for row in self.db.rows[self.table] if all(check(row) for check in self.filters)]
        if self.values is not None:
            for row in rows:
                row.update(self.values)
        return type('Result', (), {'data': [dict(row) for row in rows]})()


class Database:
    def __init__(self, inquiries, tasks=()):
        self.rows = {'ai_inquiry': [dict(row) for row in inquiries], 'harness_task': [dict(row) for row in tasks]}

    def table(self, name):
        return Query(self, name)


def inquiry(no, ref, to='冯岩', status='open'):
    return {'id': no, 'thread_no': no, 'context_ref': ref, 'to_name': to, 'status': status}


def test_ending_a_task_closes_only_the_open_inquiries_that_hang_on_it():
    db = Database([inquiry('Q-1', 'T-20261015-009'), inquiry('Q-2', 'T-20261015-009 / 品质任务负责人字段', to='周海宁'),
                   inquiry('Q-3', 'T-20261015-0091'), inquiry('Q-4', 'T-20261015-009', status='answered'),
                   inquiry('Q-5', 'T-20261020-004')])
    closed = followups.on_task_ended(db, {'task_no': 'T-20261015-009', 'status': 'done'})
    assert closed == ['Q-1', 'Q-2']
    state = {row['thread_no']: row['status'] for row in db.rows['ai_inquiry']}
    assert state == {'Q-1': 'closed', 'Q-2': 'closed', 'Q-3': 'open', 'Q-4': 'answered', 'Q-5': 'open'}
    assert '已完成' in db.rows['ai_inquiry'][0]['answer'] and db.rows['ai_inquiry'][0]['answered_at']


def test_an_inquiry_that_also_waits_on_an_unfinished_task_stays_open():
    db = Database([inquiry('Q-1', 'T-20261026-012 T-20261026-011'), inquiry('Q-2', 'T-20261026-012 T-20261015-005')],
                  [{'task_no': 'T-20261026-011', 'status': 'open'}, {'task_no': 'T-20261015-005', 'status': 'done'}])
    assert followups.on_task_ended(db, {'task_no': 'T-20261026-012', 'status': 'dropped'}) == ['Q-2']
    assert '已作废' in db.rows['ai_inquiry'][1]['answer']


def test_changing_the_owner_takes_back_only_the_previous_owners_inquiries():
    db = Database([inquiry('Q-1', 'T-20261015-009', to='冯岩'), inquiry('Q-2', 'T-20261015-009', to='周海宁'),
                   inquiry('Q-3', 'T-20261020-004', to='冯岩')])
    assert followups.on_owner_changed(db, 'T-20261015-009', '冯岩', '周海宁') == ['Q-1']
    assert '负责人已由冯岩改为周海宁' in db.rows['ai_inquiry'][0]['answer']
    assert followups.on_owner_changed(db, 'T-20261015-009', '周海宁', '周海宁') == []
    assert followups.on_owner_changed(db, 'T-20261015-009', None, '周海宁') == []


def test_a_storage_error_is_logged_and_does_not_break_the_task_change(capsys):
    class Broken:
        def table(self, name):
            raise RuntimeError('ai_inquiry unavailable')
    assert followups.on_task_ended(Broken(), {'task_no': 'T-20261015-009', 'status': 'done'}) == []
    assert '没有收完' in capsys.readouterr().out
