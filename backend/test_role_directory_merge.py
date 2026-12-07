# -*- coding: utf-8 -*-
"""回归:`/api/erp/roles/directory` 把飞书行和 ERP 登录行按姓名合成一个人。

跑法(纯函数,不联网、不读库、不碰生产数据):
    cd backend && PYTHONIOENCODING=utf-8 python test_role_directory_merge.py

要钉住的是**每一处都对应一个真实会出事的写法**:
  1) 飞书行常常没有企业邮箱,ERP 登录行的 open_id 恒为空 —— 不合起来的话
     「邮箱 → open_id」两半各在一行上,coo 发私聊时谁也接不上(2026-10-15 实测:
     飞书 18 条全带 open_id,只有 7 条有邮箱);
  2) **同名不许瞎合** —— 合错了就是把 A 的话发给 B,比"这个人收不到"严重;
  3) 飞书行已经有邮箱的不动(那是这个人真有两个账号,不是数据被切成了两半);
  4) 不改调用方传进来的那份列表。
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from role_api import merge_directory   # noqa: E402

FAIL = []


def chk(name, cond, detail=''):
    print(f"  [{'OK' if cond else '!!'}]  {name}{'  ' + detail if detail else ''}")
    if not cond:
        FAIL.append(name)


def by_email(people):
    """照 coo/identity._directory() 的写法做一次「邮箱 → open_id」——
    这才是这条链路真正要的东西,前面几项都只是它的前提。"""
    d = {}
    for p in people:
        em = (p.get('email') or '').strip().lower()
        if em and p.get('open_id'):
            d[em] = p['open_id']
    return d


def test_merge_gap():
    print('\n=== 1) 补上飞书行缺的邮箱(这条链路的全部意义) ===')
    fs = [{'name': '冯岩', 'email': '', 'open_id': 'ou_qiu'},
          {'name': '钱立新', 'email': 'liuzijiang@example.com', 'open_id': 'ou_liu'}]
    sb = [('qiuke@example.com', '冯岩'),
          ('liuzijiang@example.com', '钱立新')]
    out = merge_directory(fs, sb)
    chk('同一个人不再出两行', len(out) == 2, f'实际 {len(out)} 行')
    qiu = next(p for p in out if p.get('name') == '冯岩')
    chk('冯岩这行同时有了邮箱和 open_id',
        qiu['email'] == 'qiuke@example.com' and qiu['open_id'] == 'ou_qiu', str(qiu))
    chk('邮箱 → open_id 真的接上了(改之前这里只有钱立新)',
        by_email(out) == {'liuzijiang@example.com': 'ou_liu',
                          'qiuke@example.com': 'ou_qiu'}, str(by_email(out)))
    chk('邮箱已经对得上的那条不会再合出第三行',
        sum(1 for p in out if p.get('name') == '钱立新') == 1)


def test_no_false_merge():
    print('\n=== 2) 同名歧义一律不合(宁可收不到,也不发给同名的另一个人) ===')
    # 飞书侧两条同名 —— 比如两个"张伟"
    fs = [{'name': '张伟', 'email': '', 'open_id': 'ou_a'},
          {'name': '张伟', 'email': '', 'open_id': 'ou_b'}]
    out = merge_directory(fs, [('zhangwei@example.com', '张伟')])
    chk('飞书侧同名 → 不合,邮箱那条单独留着',
        len(out) == 3 and sum(1 for p in out if p.get('email')) == 1, f'{len(out)} 行')
    chk('没有把邮箱塞给任何一个张伟',
        all(not p.get('email') for p in out if p.get('open_id')))

    # ERP 登录侧两条同名
    fs = [{'name': '张伟', 'email': '', 'open_id': 'ou_a'}]
    out = merge_directory(fs, [('zhangwei@example.com', '张伟'),
                               ('zhangwei2@example.com', '张伟')])
    chk('ERP 登录侧同名 → 也不合', len(out) == 3, f'{len(out)} 行')
    chk('两个 open_id 行都没被塞邮箱',
        all(not p.get('email') for p in out if p.get('open_id')))

    # 没有 display_name,姓名退回邮箱前缀 —— 绝不能和中文名撞上
    fs = [{'name': '何一川', 'email': '', 'open_id': 'ou_chen'}]
    out = merge_directory(fs, [('chenjiansheng@example.com', 'chenjiansheng')])
    chk('姓名是邮箱前缀时不会误合到同音的中文名',
        next(p for p in out if p.get('open_id'))['email'] == '')


def test_feishu_email_wins():
    print('\n=== 3) 飞书行已经有邮箱的不动(两个账号是真的两个账号) ===')
    fs = [{'name': '孙一鸣', 'email': 'sunyiming@example.com', 'open_id': 'ou_jin'}]
    out = merge_directory(fs, [('sun.yiming@other.example.com', '孙一鸣')])
    chk('飞书那行原样不动',
        next(p for p in out if p.get('open_id'))['email'] == 'sunyiming@example.com')
    chk('另一个账号照旧单独一行,没被抹掉',
        any(p.get('email') == 'sun.yiming@other.example.com' for p in out), f'{len(out)} 行')


def test_shape():
    print('\n=== 4) 形状与副作用 ===')
    fs = [{'name': '冯岩', 'email': '', 'open_id': 'ou_qiu'}]
    snapshot = [dict(p) for p in fs]
    sb = [('qiuke@example.com', '冯岩'), ('newbie@example.com', '新来的')]
    out = merge_directory(fs, sb)
    chk('不改调用方传进来的那份', fs == snapshot, str(fs))
    chk('同一个人只合一进飞书那行', len(out) == 2, f'{len(out)} 行')
    chk('合不了的那条照旧标 ERP登录 且 open_id 为空',
        next(p for p in out if p.get('name') == '新来的')
        == {'name': '新来的', 'email': 'newbie@example.com', 'open_id': '', 'source': 'ERP登录'})
    chk('合出来的行不带 source(它仍是飞书那条)',
        'source' not in next(p for p in out if p.get('name') == '冯岩'))
    chk('空 auth_rows 原样返回', merge_directory(fs, []) == fs)
    chk('两边都空不炸', merge_directory([], []) == [])
    chk('空邮箱不进来', merge_directory([], [('', '谁')]) == [])
    chk('姓名两边都空不会互合',
        len(merge_directory([{'name': '', 'email': '', 'open_id': 'ou_x'}],
                            [('a@example.com', '')])) == 2)


def main():
    test_merge_gap()
    test_no_false_merge()
    test_feishu_email_wins()
    test_shape()
    print()
    if FAIL:
        print(f'!! {len(FAIL)} 项没过:')
        for f in FAIL:
            print('   -', f)
        return 1
    print('全过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
