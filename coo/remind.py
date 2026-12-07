# -*- coding: utf-8 -*-
"""每人一条私聊:你名下还没交付的事(**确定性层**,不调模型)。

为什么要有这个文件 —— 08:30 原来是 ERP 的 `derive()` 产出**部门级规则**、再广播一条到主群。
用户的原话是「派活你怎么只给采购和品质,你是不是没有阅读很多的东西,而且没有和每一个人说吗」。
查下来不是"没读够",是**规则层结构上产生不了"每人一条"**:PO 在途 / 返修 / ASN / IQC 待检
那批规则项里只有单号、**没有任何"人"的字段**,最后靠 `_OWNERS_DEFAULT` 把采购/品质两段
挂到采购、品质两个人头上。所以这里做的是**换投递**,不是换数据源。

真正带名字的事实只有四处,全在这里按人聚合:

  harness_task.owner(姓名)          → 通讯录 → 邮箱
  quality_issue.opened_by(邮箱)     → 你开的议题
  quality_issue.handler(姓名)       → 你是处理人的议题
  规则项                            → 挂不到人,回落到该部门负责人(**数据里就没写谁跟这张单**)

「提到谁发给谁」在这里的诚实边界:上面前三条能做到,规则项做不到 —— 给它编个"人"出来
才是编数据。要真正挂到人,得先让 ERP 在采购单/检验单上记"经办人"(另一件活)。

**收件人不是一张名单,是每天算出来的**:谁名下有内容谁就收到,没内容一条都不发。
收件范围硬限制在 `COO_INTERNAL_DOMAINS`(默认公司邮箱域名,见 coo/site_config.json)—— 客户/供应商的邮箱
一条都发不出去。

不碰 backend/ 一行:coo 不直连 ERP 业务表(见 erp.py 头注释),事实一律走 HTTP。
"""
import coo_config  # 本公司配置(值在 coo/site_config.json)
from contextlib import closing
from pathlib import Path
import sqlite3
import os
import re
import time
from datetime import datetime, timedelta, timezone

import erp
import feishu
import identity
import items
import store
import task_progress

_CN = timezone(timedelta(hours=8))

# 只发内部。外部邮箱(sinexcel / rohmsz / le-meilleure / 163 / qq / devaza 那些)一律不发 ——
# 私聊是"提醒同事",不是给客户/供应商发通知。
INTERNAL_DOMAINS = tuple(d.strip().lower() for d in
                         (os.getenv('COO_INTERNAL_DOMAINS') or coo_config.default('COO_INTERNAL_DOMAINS')).split(',') if d.strip())

_LIMIT = 8          # 每段最多几条(再多就没人看了)
_MAX_CHARS = 3000   # 单条私聊上限,超了砍尾

_MARK = {1: '🔴', 2: '🟡', 3: '·'}


def _alias_map():
    """一个人的第二个邮箱 / 一个不是真人的称呼 → 主邮箱。

    为什么需要:`quality_issue.opened_by` 在生产库里存过管理员的私人邮箱(本人确认
    这就是他,只是没走公司邮箱)。不做映射,这些条目会一直躺在 `unrouted` 里 ——
    预览上看着"有内容",实际一条都发不出去,而且原因写的是"不在内部域名里",
    看的人会以为是收件范围配错了,而不是"这个邮箱其实就是某人"。

    `管理员` 同理:它不是人,是 ERP 里处理人字段没填时留下的占位符。收件人认不出它,
    整条议题就静默消失。映射到实际负责这摊事的人,比让它烂在 unrouted 里强。

    默认值在私有配置 COO_EMAIL_ALIAS_DEFAULT,`COO_EMAIL_ALIAS` 可加可覆盖:`a@x.com=me@example.com,某人=me@example.com`
    """
    m = {}
    for pair in (coo_config.default('COO_EMAIL_ALIAS_DEFAULT') + ',' + (os.getenv('COO_EMAIL_ALIAS') or '')).split(','):
        k, _, v = pair.partition('=')
        k, v = k.strip().lower(), v.strip()
        if k and v:
            m[k] = v
    return m


_ALIAS = _alias_map()


def _alias(s):
    """别名映射。认不出返回 ''(和"映射到了空"区分开:前者要继续查通讯录)。"""
    return _ALIAS.get(str(s or '').strip().lower(), '')


def _short(s, n=44):
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    return s if len(s) <= n else s[:max(1, n - 1)] + '…'


def is_internal(email):
    """内部邮箱判定。域名白名单 —— 外部邮箱一条都别想收到。"""
    em = (email or '').strip().lower()
    if '@' not in em:
        return False
    dom = em.rsplit('@', 1)[1]
    return any(dom == d or dom.endswith('.' + d) for d in INTERNAL_DOMAINS)


def _email_of(who):
    """姓名或邮箱 → 邮箱。认不出返回 ''(调用方自己决定降级到哪)。

    **别名查在通讯录之前** —— 别名是一条断言(本人确认过"这两个都是我"),
    比通讯录里的模糊姓名匹配更硬,不该被它盖掉。
    """
    s = str(who or '').strip()
    if not s:
        return ''
    a = _alias(s)
    if a:
        return a.lower()
    if '@' in s:
        return s.lower()
    try:
        return (identity.email_of(s) or '').lower()
    except Exception as e:
        print(f'[remind] 通讯录查 {s} 失败: {e}', flush=True)
        return ''


def _name_of(email):
    """邮箱 → 姓名(通讯录里没有就退回 @ 前面那段)。认不出就返回 '',调用方自己兜。"""
    try:
        return (identity.name_of_email(email) or '').strip()
    except Exception as e:
        print(f'[remind] 通讯录查 {email} 的姓名失败: {e}', flush=True)
        return ''


def _clean_name(name):
    """候选人名。**带 @ 的一律当没填** —— `quality_issue.opened_by_name` 实际存的是邮箱
    (生产库 QI-20260918-001 / QI-20260920-001 就是),照抄上去抬头就成了自己的邮箱地址。"""
    s = str(name or '').strip()
    return '' if ('@' in s or not s) else s


def _unreachable(who):
    """这个人为啥收不到 —— 返回半句理由(调用方前面配角色),认得出人返回 ''。

    分两种:**通讯录里没这个人** / **是外部邮箱按规则不发**。不区分就麻烦了 ——
    把"客户邮箱按规则挡掉"说成"查不到",排查时会往通讯录那个方向白跑一趟。
    """
    s = str(who or '').strip()
    if not s:
        return ''
    em = _email_of(s)
    if not em:
        # 姓名认不出唯一的人。两句必须分开 —— 合成一句"查不到"会让人去通讯录里找一个
        # 明明就在里面的同事,白跑一趟。注意**能按姓名发的人压根走不到这里**
        # (slot 会给他们开格子),走到这里说明是"同名不止一个",不是"没有这个人"。
        if _name_known(s):
            return f"「{s}」在公司通讯录里同名不止一个,分不清是哪一个,不敢发"
        if s in _group_index():
            return f"「{s}」在群里找得到,但公司通讯录里没有这个姓名"
        return f"「{s}」在通讯录里认不出"
    if not is_internal(em):
        return f"{em} 不在内部域名里,按规则不发"
    return ''


_group_dir = {'at': 0.0, 'by_name': {}}


def _group_index():
    """**机器人所在的所有群**的成员 → 姓名 → open_id。缓存 1 小时。

    为什么要有这条:邮箱 → open_id 走的是 ERP 通讯录,而那个口依赖飞书的
    `contact:contact.base:readonly` 之类权限 —— **应用没开这个权限时它整张表
    `open_id` 全空**(实测 26 人一个都没有,`feishu_error` 里写着要开哪个 scope),
    于是所有人一条都发不出去,而日志上看着一切正常。群成员接口用的是另一套权限
    (`im:chat.members:read`,本来就开着,`ingest` 每 6 小时已经在用它换发言人了)。

    **是所有群,不是主群** —— 主群只有十几个人,而同事散在机器人在的十来个群里
    (项目群、客户群、代工厂群),只认主群会把一大半能发私聊的人漏成"发不出去"。

    只认**唯一命中**:同一个名字对上两个不同的 open_id 就整条丢掉 —— 宁可这个人
    收不到(预览里会标成发不出去),也不能把话发给同名的另一个人。同一个人在好几个
    群里出现是常态,所以按 **open_id 去重**之后再数,不能数"命中几次"。
    """
    if _group_dir['by_name'] and time.time() - _group_dir['at'] < 3600:
        return _group_dir['by_name']
    try:
        chats = feishu.chats()
    except Exception as e:
        print(f'[remind] 读群列表失败(退回到只读主群): {e}', flush=True)
        chats = []
    ids = [feishu.MAIN_CHAT_ID]                       # 主群排最前:真读不到群列表它至少还在
    ids += [c.get('chat_id') for c in chats if c.get('chat_id') and c['chat_id'] != feishu.MAIN_CHAT_ID]
    hits, failed = {}, 0
    for cid in ids:
        try:
            ms = feishu.members(cid)                  # 每个群自己带 1 小时缓存
        except Exception as e:
            failed += 1
            print(f'[remind] 读群 {cid} 成员失败(跳过这个群): {e}', flush=True)
            continue
        for m in ms:
            nm = (m.get('name') or '').strip()
            oid = m.get('open_id')
            if nm and oid:
                hits.setdefault(nm, set()).add(oid)
    by_name = {nm: next(iter(o)) for nm, o in hits.items() if len(o) == 1}
    # **一个群都没读到就别覆盖缓存** —— 否则一次网络抖动会把兜底表清成空,
    # 接下来一小时所有人都"发不出去"。
    if by_name or not failed:
        _group_dir.update({'at': time.time(), 'by_name': by_name})
    print(f'[remind] 群成员表:{len(ids) - failed}/{len(ids)} 个群、{len(by_name)} 个可用姓名'
          + (f"(重名丢掉 {len(hits) - len(by_name)} 个)" if len(hits) > len(by_name) else ''), flush=True)
    return _group_dir['by_name']


def _open_id_by_name(name):
    """在**群成员表**里按姓名取 open_id(唯一命中)。没有 / 重名都返回 ''。"""
    nm = _clean_name(name)
    if not nm:
        return ''
    return _group_index().get(nm, '')


def _name_known(name):
    """这个姓名在通讯录里**出现过**吗(不管同名几条)。只用于把两句提示分清楚。"""
    nm = _clean_name(name)
    if not nm:
        return False
    try:
        return bool(identity.name_known(nm))
    except Exception:
        return False


def _oid_of_name(name):
    """按姓名去**公司通讯录**取 open_id。取不到返回 ''。

    和上面那条不是一回事,别互相替代:这条走通讯录(本企业成员名册,是"内部"的
    定义),那条走群成员表(含客户群、代工厂群,只是没权限时的拐杖)。开格子必须
    用这条,否则客户也会被当成同事收到私聊。
    """
    nm = _clean_name(name)
    if not nm:
        return ''
    try:
        return (identity.open_id_of_name(nm) or '').strip()
    except Exception as e:
        print(f'[remind] 通讯录按姓名查 {nm} 失败: {e}', flush=True)
        return ''


def _age_days(ts, today):
    s = str(ts or '').strip()
    if not s:
        return 0
    try:
        d = datetime.fromisoformat(s.replace('Z', '+00:00'))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return max(0, (today - d.astimezone(_CN).date()).days)
    except Exception:
        return 0


# ---------------- 按人聚合 ----------------

def _task_item(t, kind, progress=None, today=None):
    """harness_task 一行 → 渲染好的条目。text 直接是给人看的那句。"""
    od = int(t.get('overdue_days') or 0)
    due = str(t.get('due_date') or '')
    pri = int(t.get('priority') or 2)
    waiting = bool(progress and progress.get('waiting_on'))
    reported_today = bool(progress and items._dt(progress.get('at'))
                          and items._dt(progress['at']).astimezone(_CN).date() == today)
    if (od > 0 and not waiting and not reported_today) or pri == 1:
        pri = 1
    elif pri not in (2, 3):
        pri = 2
    no = t.get('task_no') or ''
    if kind == 'proposed':
        why = _short(t.get('ai_note'), 26)
        text = f"{no} {_short(t.get('title'), 40)}" + (f"（{why}）" if why else '')
        pri = 2
    else:
        if od > 0:
            sfx = f"，原截止 {due}（已过 {od} 天）" if progress else f"，已逾期 {od} 天"
        elif t.get('due_today'):
            sfx = '，今天到期'
        elif due:
            sfx = f"，{due[5:]} 到期"
        else:
            sfx = ''
        rem = f"，已提醒 {t['remind_count']} 次" if int(t.get('remind_count') or 0) >= 2 else ''
        text = f"{no} {_short(t.get('title'), 44)}{sfx}{rem}"
        if progress:
            text += f"；最新进展（{store.fmt_cn(progress['at'])}）：{_short(progress['text'], 100)}"
            if waiting:
                text += f"；等待：{_short(progress['waiting_on'], 60)}"
    return {'kind': kind, 'no': no, 'pri': pri, 'overdue_days': od,
            'due_today': bool(t.get('due_today')), 'due_date': due, 'text': text,
            'waiting': waiting, 'reported_today': reported_today,
            # 同一件事只报一遍:`_store_suggestions` 曾经一天跑两趟,ERP 里真攒出过
            # 同一个人同一条标题的两条 proposed(T-…-003 / -005)。渲染层不替它擦屁股,
            # 但也没必要把一模一样的两行推到人脸上。
            'key': re.sub(r'\s+', '', str(t.get('title') or '')) or no}


def _dedup(items):
    """(kind, key) 去重,保留先出现的。只对同一种 kind 生效 —— 建议和正式任务是两回事。"""
    out, seen = [], set()
    for it in items:
        k = (it.get('kind'), it.get('key') or it.get('no') or it.get('text'))
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
    return out


def _sort(items):
    return sorted(items, key=lambda i: (i.get('pri') or 2, -(i.get('overdue_days') or 0)))


def waiting_checkpoints():
    """Next internal review times of waiting ERP tasks in the native COO worker."""
    root = os.getenv('SOAI_DSH_STATE')
    if not root:
        return {}
    uri = (Path(root).resolve() / 'soai.sqlite').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return {no: datetime.fromtimestamp(at / 1000, tz=_CN) for no, at in db.execute(
            "SELECT task_no,next_run FROM erp_task_work WHERE state='waiting' AND next_run IS NOT NULL")}


def reminder_due(item, row, checkpoint, now):
    """Keep routine DMs on the recorded cadence while retaining all ERP references for reconciliation."""
    if row and not items.is_open(row):
        return False
    if item.get('reported_today') or (checkpoint and checkpoint > now):
        return False
    if row:
        earliest = items.reminder_after(row)
        if earliest and earliest > now:
            return False
    # An external dependency without a dated milestone is reviewed against evidence in the ledger.
    if (item.get('waiting') or (row and row.get('state') == 'waiting')) and not (checkpoint or (row and row.get('due_at'))):
        return False
    due = item.get('due_date')
    return not (due and row and row.get('last_nudge_at') and not checkpoint
                and str(due) > now.astimezone(_CN).date().isoformat())


def build(facts=None, today=None):
    """今天的"每人一份"素材。返回 {date, people:{email:{…}}, unrouted:[…], errors:{}}。

    `facts` 可以传现成的 `erp.daily_facts()` 结果 —— 早上一趟已经把 ERP 数据拉回来了,
    这里再拉一遍纯属浪费(那个口要跑规划/检验/产线一整串)。
    """
    now = store.now()
    if today is not None:
        now = datetime.combine(today, now.timetz())
    today = now.date()
    f = facts if facts is not None else erp.daily_facts()
    if not f or not f.get('success'):
        raise RuntimeError(f"取 ERP 事实失败:{(f or {}).get('error')}")

    # 通讯录读不到 = 每个负责人的姓名都换不出邮箱、每个人的邮箱都换不出 open_id,
    # 结果是**静默地一条都不发**,而日志上看起来一切正常。宁可炸出来让 _mark 记一笔。
    d = identity._directory()
    if not (d.get('by_name') or d.get('by_email')):
        raise RuntimeError('通讯录是空的(ERP /api/erp/roles/directory 没返回人):收件人一个都认不出来,停发')

    people, unrouted = {}, []
    errors = dict(f.get('errors') or {})
    seen_unrouted = set()
    # 这次算出来的事实里**此刻在 ERP 里还开着的号**。事项台账靠它判闭环(见 items.reconcile)。
    # 在这里攒而不是让调用方再拉一遍:同一趟事实只拉一次,是两个口都省钱、也不会走岔的写法。
    # **认不出收件人的条目也要算进来** —— 它仍然开着,漏了它下一趟 reconcile 就会把它关掉。
    refs = set()
    # A failed progress read stops dispatch rather than reporting a false lack of response.
    progress_rows = task_progress.read()

    def note_ref(*vals):
        for v in vals:
            s = str(v or '').strip()
            if s:
                refs.add(s)

    def miss(what, why):
        k = (str(what), why)
        if k not in seen_unrouted:
            seen_unrouted.add(k)
            unrouted.append({'what': str(what or ''), 'why': why})

    def slot(who, name=''):
        """给一个人开格子。两条路:

          ① **有内部邮箱** → 按邮箱开(和以前完全一样);
          ② **没有邮箱,但姓名在公司通讯录里** → 按姓名开。

        第②条是 2026-10-15 开了通讯录可见范围才成立的:飞书那边有一批人**没有企业
        邮箱**(实测 18 条里 11 条为空)。
        以前 `is_internal('')` 为假就直接判掉 —— 可**送达要的只是 open_id,
        邮箱不过是格子上的键**;他们在群里、能被 @、私聊也收得到,只是没公司邮箱。

        判据用**公司通讯录**而不是群成员表:那张表覆盖客户群、代工厂群,拿它当判据
        就把客户也放进来了,破了"只发内部"这条硬边界。通讯录是本企业成员名册。
        **有邮箱但不是内部邮箱的照旧拒掉**(客户/供应商走这条),不走第②条 ——
        否则"邮箱写着 sinexcel 却在公司通讯录里同名"这种脏数据会被悄悄放行。
        """
        em = _email_of(who)
        if is_internal(em):
            p = people.get(em)
            if p is None:
                p = people[em] = {'email': em, 'name': '', 'items': [], 'inquiry': 0}
            if not p['name']:
                # 只有邮箱时(议题的 opened_by 就是邮箱)去通讯录换姓名 —— 抬头写
                # 「zhangsan@公司域名」等于没说,本人也得愣一下才知道是叫自己。
                p['name'] = (_clean_name(name)
                             or _clean_name(who)
                             or _name_of(em))
            return p
        if em:
            return None
        nm = _clean_name(name) or _clean_name(who)
        if nm and _oid_of_name(nm):
            p = people.get(nm)
            if p is None:
                p = people[nm] = {'email': '', 'name': nm, 'items': [], 'inquiry': 0}
            return p
        return None

    # 1) 登记的任务(open)—— 这是"你名下"最硬的一层
    for t in f.get('stored') or []:
        note_ref(t.get('task_no'))
        p = slot(t.get('owner'))
        if p is None:
            why = _unreachable(t.get('owner'))
            miss(t.get('task_no'), f"负责人{why}" if why else '任务没有负责人,谁都收不到')
            continue
        p['items'].append(_task_item(t, 'task', task_progress.for_task(progress_rows, t), today))

    # 2) AI 建议(proposed)—— 还没转正,但点到了谁就该让谁知道,否则主群一停它就永远沉底
    for t in f.get('proposed') or []:
        # 建议的号也是 T-…,而且**不在 `tasks` 那份里**(它还没转正)。
        # 不记进来的话,下一趟 reconcile 会把每一条建议都判成"ERP 里已关闭"误关掉。
        note_ref(t.get('task_no') or t.get('no'))
        p = slot(t.get('owner'))
        if p is not None:
            p['items'].append(_task_item(t, 'proposed'))

    # 3) 品质议题:你开的 / 你是处理人的。同一议题同一人只出一条。
    try:
        issues = erp.quality_issues()
    except Exception as e:
        issues = []
        errors['issues'] = str(e)
    for i in issues:
        no = i.get('issue_no') or ''
        note_ref(no)
        age = _age_days(i.get('created_at'), today)
        desc = _short(i.get('description'), 34)
        sev = i.get('severity') or ''
        targets = []
        ob = (i.get('opened_by') or '').strip()
        if ob:
            targets.append((ob, i.get('opened_by_name') or '', '你开的'))
        hd = (i.get('handler') or '').strip()
        if hd:
            targets.append((hd, '', '你是处理人'))
        for who, nm, role in targets:
            p = slot(who, nm)
            if p is None:
                # 认不出人或者不是内部邮箱 —— 这条议题谁都没收到。记一条,别让它静默消失。
                why = _unreachable(who)
                miss(no, f"{role}:{why}" if why else f"{role}没开出收件格子")
                continue
            if any(it.get('no') == no and it['kind'] == 'issue' for it in p['items']):
                continue
            p['items'].append({'kind': 'issue', 'no': no, 'key': no,
                               'pri': 2,
                               'overdue_days': 0, 'due_today': False,
                               'text': f"议题 {no}{('（' + sev + '）') if sev else ''} {role},已开 {age} 天 —— {desc}"})

    # 4) 规则项(只有采购/品质,且只有单号没有"人")→ 回落到该部门负责人。
    #    带 `no`(T-编号)的那些是"已登记任务"从另一条路径进 derive 的,跳过 —— 否则同一件事报两遍。
    owners_map = f.get('owners') or {}
    for dept in ('purchase', 'quality'):
        rules = [it for it in ((f.get('tasks') or {}).get(dept) or []) if not it.get('no')]
        if not rules:
            continue
        # **一个部门查一次负责人,不许写在循环里。** slot() 走 `_email_of` → 通讯录,
        # 而通讯录那条路在权限没开时每次都要重下一遍;采购 30 + 品质 8 条就是 38 次
        # 往返、每次都在查同一个名字(实测把一次 /remind 从 60 秒拖到 285 秒)。
        recipients = {}
        for it in rules:
            ng_override = os.getenv('QUALITY_NG_OWNER', '').strip()
            whom = (ng_override if dept == 'quality' and it.get('ref') in ('ng', 'returns') and ng_override
                    else owners_map.get(dept))
            if whom not in recipients:
                recipients[whom] = slot(whom)
            p = recipients[whom]
            if p is None:
                miss(dept, f"事项负责人「{whom or '未配'}」认不出邮箱，本项未投递")
                continue
            ref = it.get('ref') or ''
            note_ref(it.get('no'), ref)
            # 议题类的规则项(「跟进 QI-…」「新议题 QI-…」「配合品质议题 QI-…」)的 ref 就是议题号。
            # 这条议题已经作为"你开的/你是处理人"进过他名下了 —— 同一件事报两遍纯属噪音。
            if ref and any(x['kind'] == 'issue' and x.get('no') == ref for x in p['items']):
                continue
            p['items'].append({'kind': 'rule', 'no': ref, 'key': f"{dept}:{ref}",
                               'pri': int(it.get('pri') or 2),
                               'overdue_days': 1 if int(it.get('pri') or 2) == 1 else 0,
                               'due_today': False, 'text': it.get('text') or ''})

    by_key = {r['item_key']: r for r in progress_rows if r.get('item_key')}
    checkpoints = waiting_checkpoints()
    for em, p in people.items():
        p['items'] = _sort(_dedup([it for it in p['items'] if reminder_due(
            it, by_key.get(items.key_of(em, it)), checkpoints.get(it['no']), now)]))
    # refs 用排好序的 list 出去,不用 set:**这个 dict 会原样进 HTTP 响应**
    # (/remind?dry=1),而 set 不是 JSON 可序列化的 —— 一个内部字段把整个预览口打成 500,
    # 而预览是这套系统**唯一**的验证手段。
    return {'date': today.isoformat(), 'people': people, 'unrouted': unrouted,
            'errors': errors, 'refs': sorted(refs)}


# ---------------- 渲染 ----------------

def _section(lines, title, items):
    if not items:
        return
    lines.append('')
    lines.append(f'▎{title}({len(items)} 件)')
    for i, it in enumerate(items[:_LIMIT], 1):
        lines.append(f"  {i}. {_MARK.get(it.get('pri'), '·')} {it.get('text')}")
    if len(items) > _LIMIT:
        lines.append(f"  …另有 {len(items) - _LIMIT} 条")


def _md(date_s):
    return f'{date_s[5:7]}-{date_s[8:10]}'


def render_person(p, date_s):
    """一个人的私聊稿。**没有内容返回 None** —— 没内容的人一条都不发。"""
    mine = [i for i in p['items'] if i['kind'] in ('task', 'issue')]
    prop = [i for i in p['items'] if i['kind'] == 'proposed']
    rule = [i for i in p['items'] if i['kind'] == 'rule']
    if not (mine or prop or rule):
        return None
    who = p.get('name') or p.get('email') or ''
    lines = [f'【soai · {_md(date_s)} 你名下的事】' + (f' {who}' if who else '')]
    _section(lines, '登记在你名下的', mine)
    _section(lines, '等你一句话 · AI 建议', prop)
    _section(lines, '本部门今天要盯的', rule)
    if prop:
        lines.append('')
        lines.append('  「等你一句话」那些回复「采纳 T-编号」我写进 ERP,回复「作废 T-编号」丢掉。')
    actionable = [it for it in (mine or rule) if not it.get('waiting') and not it.get('reported_today')]
    if actionable:
        first = actionable[0]
        lines.append('')
        lines.append(f"待关注:{_short(first.get('text'), 80)}")
    text = '\n'.join(lines)
    return text[:_MAX_CHARS] + ('\n…(还有内容被截断,到 ERP 里看全)' if len(text) > _MAX_CHARS else '')


def render_evening(p, date_s):
    """17:30 的催办稿:**只提逾期/今天到期的**和待采纳的建议。没有就返回 None。"""
    hot = [i for i in p['items']
           if i['kind'] == 'proposed'
           or (i['kind'] == 'task' and not i.get('waiting') and not i.get('reported_today')
               and (i.get('overdue_days') or i.get('due_today')))]
    if not hot:
        return None
    lines = [f'【soai · {_md(date_s)} 收工前】以下事项请同步进展；未完成也可以汇报当前情况，无需修改日期。']
    for it in hot[:6]:
        lines.append(f"  {_MARK.get(it.get('pri'), '·')} {it.get('text')}")
    if len(hot) > 6:
        lines.append(f"  …另有 {len(hot) - 6} 条")
    return '\n'.join(lines)


# ---------------- 投递 ----------------

def _resolve(em, name=''):
    """邮箱 → open_id;取不到就按姓名去群成员表里找;再取不到才认输返回 ''。

    姓名优先用调用方给的(任务 owner / 议题打开人 —— 那是原文里的称呼,最准),
    没给就回通讯录反查邮箱对应的名字。**第三条不能省**:通讯录权限没开时
    `open_id_of_email` 对全公司都返回 '',这时"回查名字 → 群成员表"是唯一
    还通的路;少了它,首页那条问询私聊就会整片发不出去。
    """
    em = _alias(em) or em            # 库外调用方(问询/延时任务)传进来的是原始邮箱,这里也要过一遍别名
    try:
        oid = identity.open_id_of_email(em)
    except Exception as e:
        print(f'[remind] 通讯录查 {em} 失败: {e}', flush=True)
        oid = ''
    return (oid
            # 公司通讯录按姓名:没有企业邮箱的同事从这里认出来(见 _oid_of_name)。
            # **排在群成员表前面** —— 通讯录是权威源,群成员表只是没权限时的拐杖。
            or _oid_of_name(name)
            or _open_id_by_name(name)
            or _open_id_by_name(_name_of(em)))


def open_id_for(email, name=''):
    """邮箱 → 能发私聊的 open_id(给库外调用方用,比如问询私聊)。

    单独开这个口是因为 `job_inquiries()` 一直都在直接调 `identity.open_id_of_email`,
    通讯录权限没开时它**静默地一条都发不出去**,而日志上看起来一切正常。
    """
    return _resolve(email, name)


def _deliver(people, render, dry, date_s, kind='morning'):
    """逐人发私聊。**发出去的话在这里落台账**(coo_dm_log)—— 这是唯一的写入点。

    以前拿到 message_id 就扔了,于是"我到底跟他说了什么"在数据上无法回答。
    落台账的时序:**只在 send_dm 返回之后记**;dry 一个字都不记 ——
    先记会把一次发送失败记成"已发出",dry 会把预览记成真发过。

    同一趟还把**事项台账**推进一步(见 items.py):先把今天的事实 ensure 进去,
    发成功之后再记"这件事跟他提过一次"。两者都只在真发的分支里做,dry 一点不碰。
    """
    # dry 一个字节都不写:它是上线前唯一的验证手段,预览顺手改了库就成了另一种事故。
    book = {} if dry else items.sync(people, date_s)
    out = []
    for em, p in sorted(people.items(), key=lambda kv: (kv[1].get('name') or kv[0])):
        text = render(p, date_s)
        if not text:
            continue
        # `email` 可能是空的:没有企业邮箱的同事是按**姓名**开的格子(见 slot),
        # 那种人 `name` 一定有、`email` 一定是空 —— 别把姓名填进 email 字段冒充邮箱。
        rec = {'email': p.get('email') or '', 'name': p.get('name') or '',
               'n': len(p['items']), 'text': text,
               # 按 kind 分开数。回执要靠它把「登记在你名下的」和「本部门今天要盯的」分开 ——
               # 后者只有单号、没有经办人,是靠 _OWNERS_DEFAULT 挂到部门负责人头上的,
               # 合成一个数字会读成"他一个人有 32 件私事"。这里只是重读系统本来就算出来的东西。
               'kinds': {k: sum(1 for i in p['items'] if i.get('kind') == k)
                         for k in ('task', 'issue', 'proposed', 'rule')}}
        oid = _resolve(em, p.get('name'))
        if dry:
            # 预览顺手确认一次**发不发得出去**:dry 是上线前唯一的验证手段,
            # 而"看日志一切正常、实际一条都没送达"正是这套系统最该避免的失败。
            # 只留一个布尔,open_id 本身不出这个函数(它是私有字段)。
            rec['reachable'] = bool(oid)
            out.append(rec)
            continue
        if not oid:
            # 三种人:ERP 里登录过但飞书通讯录没有 / 有 open_id 但不在**应用可用范围**里 /
            # 通讯录权限没开(那时整张表都空)。不重试 —— 重试还是失败。列出来让人去后台加。
            rec.setdefault('error', '发不出去:通讯录和机器人在的群里都找不到他,或者他不在应用可用范围内')
            _log_dm(kind, rec, date_s, oid='')
            out.append(rec)
            continue
        try:
            rec['message_id'] = feishu.send_dm(oid, text)
        except Exception as e:
            rec['error'] = f'私聊失败:{str(e)[:160]}'
        _log_dm(kind, rec, date_s, oid=oid)
        if rec.get('message_id'):
            # **发成功了才算"提过一次"。** 发失败的那条他根本没看见,记成提过会让退避提前,
            # 下一次该催的时候反而不催了 —— 而且这种错在台账上完全看不出来。
            rec['nudged'] = items.mark_nudged(book, items.keys_seen(em, p, text))
        out.append(rec)
    return out


def _log_dm(kind, rec, date_s, oid=''):
    """把一条投递结果落进私聊台账。**发失败也要记**(error 非空),否则回执上它凭空消失。

    台账本身写不进去不影响投递 —— store.log_dm 自己吃掉异常,这里再兜一层,
    保证"记一笔"这件事在任何情况下都不会反过来打断发送流程。
    """
    try:
        store.log_dm(kind, rec.get('text') or '', to_open_id=oid, to_email=rec.get('email') or '',
                     to_name=rec.get('name') or '', message_id=rec.get('message_id'),
                     error=rec.get('error'), kinds=rec.get('kinds'), biz_date=date_s)
    except Exception as e:
        print(f'[remind] 私聊台账记录失败(消息已按上面的结果处理): {e}', flush=True)


def _result(date_s, rows, dry, extra=None):
    ok = [r for r in rows if r.get('message_id')]
    bad = [r for r in rows if r.get('error')]
    r = {'date': date_s, 'dry': bool(dry), 'people': rows, 'sent': len(ok), 'failed': bad}
    r.update(extra or {})
    return r


def _ledger_extra(data):
    """把这一趟算出来的事实交给事项台账要用到的东西一起带出去。

    `verified` 是**闭环判定的总闸**:ERP 的议题那条路没取到时,`refs` 里就少了所有议题号,
    照着它去关会把每一件品质议题都关掉。所以取数是否完整必须由这里说清楚,
    不能由 items.reconcile 去猜 —— 见 items.py 文件头第 3 条。
    """
    return {'eligible_keys': [items.key_of(em, it) for em, p in data['people'].items() for it in p['items']],
            'unrouted': data['unrouted'], 'errors': data['errors'], 'refs': data['refs'],
            'verified': not (data['errors'] or {}).get('issues')}


def nudge_missed(people_rows, date_s, eligible_keys, dry=False):
    """催那些**今天的稿子里没排上**的旧事项。默认不发(`COO_NUDGE=0`,见 app.job_nudge)。

    为什么只发"没排上的":今天的事项全部来自 ERP 事实,而 ERP 事实每天已经全量推给本人了
    —— 对今天刚发过的那条再催一遍是同件事发两遍,人只会觉得这机器人在刷屏。
    真正没有别的手段送达的,是**被长度上限挤掉的那些**(render_person 的 _LIMIT /
    _MAX_CHARS):事项台账知道它被提过几次,也知道今天他到底看没看见(items.seen_in)。

    `people_rows` 就是 remind_all() 返回的 people —— 每条带 email/name/text,
    `text` 是**真发出去的那段**(截断之后),所以"没排上"是拿它比出来的,不是拿意图比的。
    """
    book = {r.get('item_key'): r for r in items.all_items()}
    out = []
    for rec in people_rows or []:
        em = rec.get('email') or rec.get('name') or ''
        # 发都没发出去的人不在这里催:催了也送不到,只会把 failed 数刷上去。
        if not rec.get('message_id'):
            continue
        text = rec.get('text') or ''
        missed = [r for r in items.open_for(em, book.values())
                  if r['item_key'] in eligible_keys and not items.seen_in(text, {'no': r.get('ref'), 'text': r.get('title')})]
        if not missed:
            continue
        body = _render_nudge(rec.get('name') or em, missed, date_s)
        if not body:
            continue
        oid = _resolve(em, rec.get('name'))
        if not oid:
            continue
        visible = [r for r in missed if items.seen_in(body, {'no': r.get('ref'), 'text': r.get('title')})]
        row = dict(rec, message_id=None, text=body, n=len(visible), kinds={'task': len(visible)})
        if dry:
            out.append(row)
            continue
        try:
            row['message_id'] = feishu.send_dm(oid, body)
        except Exception as e:
            row['error'] = f'私聊失败:{str(e)[:160]}'
        _log_dm('nudge', row, date_s, oid=oid)
        if row.get('message_id'):
            # 补催也要记 —— 不记的话这几件明天会被原样再催一遍,天天如此。
            items.mark_nudged(book, [r.get('item_key') for r in visible])
        out.append(row)
    return out


def _render_nudge(name, rows, date_s):
    """催办稿。**刻意短** —— 它只回答"上次说的那几件还没下文",完整清单在早上那条里。

    排序按"提过几次"从多到少:催到第 3 次的那件,比昨天刚提的急。
    """
    if not rows:
        return None
    rows = sorted(rows, key=lambda r: -int(r.get('nudge_count') or 0))
    lines = [f'【soai · {_md(date_s)} 持续跟进的事项】' + (f' {name}' if name else '')]
    for r in rows[:6]:
        ref = str(r.get('ref') or '').strip()
        cnt = int(r.get('nudge_count') or 0)
        lines.append(f"  · {ref + ' ' if ref else ''}{_short(r.get('title'), 40)}"
                     f"(已提 {cnt} 次,登记 {_age_days(r.get('opened_at'), datetime.fromisoformat(date_s).date())} 天)")
    if len(rows) > 6:
        lines.append(f'  …另有 {len(rows) - 6} 件')
    lines.append('')
    lines.append('  可以直接汇报进展或等待对象，不必修改日期；完成或取消时再明确说明。')
    text = '\n'.join(lines)
    return text[:_MAX_CHARS]


def remind_all(facts=None, dry=False, today=None):
    """早上一人一条。返回里 `people` 就是**预览全文**,dry 时一个字都不发。"""
    data = build(facts=facts, today=today)
    rows = _deliver(data['people'], render_person, dry, data['date'], kind='morning')
    return _result(data['date'], rows, dry, _ledger_extra(data))


def evening_all(facts=None, dry=False, today=None):
    """17:30 逐人催办(替换掉原来那条主群广播)。没逾期/没到期的日子,谁都收不到。"""
    data = build(facts=facts, today=today)
    rows = _deliver(data['people'], render_evening, dry, data['date'], kind='evening')
    return _result(data['date'], rows, dry, _ledger_extra(data))
