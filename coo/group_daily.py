"""Build and publish source-linked operating reports using David's existing Feishu and ERP access."""

import argparse
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import sys
import uuid
from urllib.parse import unquote

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coo"))
import doc_tools
import erp
import feishu
import ingest
import meeting_progress
import store
import task_progress

CN = timezone(timedelta(hours=8))
FIRST = date(2026, 11, 23)
CATEGORIES = ("研发", "采购", "品质", "生产", "仓储", "交付", "客户与经营")
MEMORY = "群务日报"
NS = uuid.UUID("936004dd-37ab-4a46-afdf-78bbe2c479e0")


def page(service, params, field):
    seen = set()
    while True:
        data = doc_tools._call("GET", service, params=params)
        yield from data.get(field, [])
        if not data.get("has_more"):
            return
        token = data.get("page_token")
        if not token or token in seen:
            raise RuntimeError("飞书分页未能继续")
        seen.add(token)
        params = {**params, "page_token": token}


def collect_group(group, start, end):
    cid = group["chat_id"]
    result = {"id": cid, "name": group["name"], "messages": [], "error": None}
    try:
        params = {
            "container_id_type": "chat",
            "container_id": cid,
            "page_size": 50,
            "start_time": int(start.timestamp()) - 1,
            "end_time": int(end.timestamp()) + 1,
        }
        messages = {
            m["message_id"]: m for m in page("/im/v1/messages", params, "items")
        }
        for thread in sorted(
            {m["thread_id"] for m in messages.values() if m.get("thread_id")}
        ):
            for m in page(
                "/im/v1/messages",
                {**params, "container_id_type": "thread", "container_id": thread},
                "items",
            ):
                messages[m["message_id"]] = m
        names = (
            {p["open_id"]: p["name"] for p in feishu.members(cid)} if messages else {}
        )
        for m in sorted(
            messages.values(), key=lambda x: (int(x["create_time"]), x["message_id"])
        ):
            if (
                not start.timestamp() * 1000
                < int(m["create_time"])
                <= end.timestamp() * 1000
            ):
                continue
            row = ingest.normalize(m, cid, group["name"], names)
            result["messages"].append(
                {
                    "id": row["message_id"],
                    "at": row["msg_time"],
                    "by": row["sender_name"],
                    "type": row["msg_type"],
                    "app": row["sender_type"] == "app",
                    "recalled": bool(m.get("deleted")),
                    "parent": m.get("parent_id"),
                    "text": "" if m.get("deleted") else row["text"],
                    "files": []
                    if m.get("deleted")
                    else [v["file_name"] for v in row["files"] if v["kind"] == "file"],
                }
            )
    except (ValueError, RuntimeError, requests.RequestException, KeyError) as exc:
        result["error"] = str(exc)[:200]
    result["fingerprint"] = hashlib.sha256(
        json.dumps(result["messages"], sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return result


def read_all(table, params):
    result = []
    while True:
        rows = store.select(
            table, {**params, "limit": "400", "offset": str(len(result))}
        )
        result.extend(rows)
        if len(rows) < 400:
            return result


def key(name):
    return str(uuid.uuid5(NS, name))


def memory(name):
    rows = store.select("coo_memory", {"id": "eq." + key(name), "select": "meta"})
    return rows[0]["meta"] if rows else {}


def save(name, text, meta, create_only=False):
    mode = "ignore-duplicates" if create_only else "merge-duplicates"
    r = requests.post(
        store.URL + "/rest/v1/coo_memory",
        params={"on_conflict": "id"},
        headers=store._h({"Prefer": "resolution=" + mode + ",return=representation"}),
        json={"id": key(name), "kind": MEMORY, "text": text, "meta": meta},
        timeout=30,
    )
    r.raise_for_status()
    return bool(r.json())


def save_topics(entries):
    for offset in range(0, len(entries), 30):
        batch = entries[offset : offset + 30]
        records = [
            {"id": key(name), "kind": MEMORY, "text": summary, "meta": meta}
            for name, summary, meta in batch
        ]
        previous = {
            r["id"]: r["meta"]
            for r in store.select(
                "coo_memory",
                {
                    "id": "in.(" + ",".join(r["id"] for r in records) + ")",
                    "select": "id,meta",
                },
            )
        }
        changed = [
            r
            for r in records
            if previous.get(r["id"]) != r["meta"]
            and previous.get(r["id"], {}).get("day", "") <= r["meta"]["day"]
        ]
        if not changed:
            continue
        response = requests.post(
            store.URL + "/rest/v1/coo_memory",
            params={"on_conflict": "id", "select": "id"},
            headers=store._h(
                {"Prefer": "resolution=merge-duplicates,return=representation"}
            ),
            json=changed,
            timeout=40,
        )
        response.raise_for_status()
        if {r["id"] for r in changed} != {r["id"] for r in response.json()}:
            raise ValueError("台账回执未覆盖本批全部事项")


def latest_day():
    now = datetime.now(CN)
    return now.date() if now.time() >= time(21, 30) else now.date() - timedelta(days=1)


def collect(day, *, include_context=True):
    end = datetime.combine(day, time(21, 30), CN)
    if day > latest_day():
        raise ValueError("日报时段尚未结束")
    gs = feishu.chats()
    if not gs:
        raise ValueError("飞书未返回大飞可读的群")
    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = list(
            pool.map(lambda g: collect_group(g, end - timedelta(days=1), end), gs)
        )
    snapshot = {"day": str(day), "cutoff": end.isoformat(), "groups": groups}
    if not include_context:
        return snapshot
    base = {"kind": "eq." + MEMORY, "order": "id.asc"}
    reports = read_all(
        "coo_memory", {**base, "meta->>published": "eq.true", "select": "meta"}
    )
    days = {v["meta"]["day"] for v in reports if not v["meta"].get("gaps")}
    outstanding = read_all(
        "coo_memory",
        {
            **base,
            "meta->>topic": "not.is.null",
            "meta->>state": "neq.已完成",
            "select": "meta",
        },
    )
    projects = read_all(
        "product_project", {"select": "id,product_name,part_no,stage", "order": "id"}
    )
    tasks = read_all(
        "harness_task",
        {
            "status": "eq.open",
            "select": "task_no,title,owner,due_date",
            "order": "task_no",
        },
    )
    ledger = task_progress.read()
    for task in tasks:
        latest = task_progress.for_task(ledger, task)
        if latest:
            task["latest_progress"] = {
                k: latest.get(k) for k in ("at", "text", "waiting_on", "source")
            }
    return {
        **snapshot,
        "intraday": [
            r["meta"]
            for r in read_all(
                "coo_memory",
                {**base, "meta->>sync_day": "eq." + str(day), "select": "meta"},
            )
        ],
        "outstanding": [v["meta"] for v in outstanding],
        "open_tasks": tasks,
        "projects": [p for p in projects if p["stage"] != "停产"],
        "missing_days": [
            str(FIRST + timedelta(days=x))
            for x in range((latest_day() - FIRST).days + 1)
            if str(FIRST + timedelta(days=x)) not in days
        ],
    }


def source_rows(ids):
    result = {}
    for i in range(0, len(ids), 35):
        batch = ids[i : i + 35]
        if any(
            not isinstance(x, str) or not x.startswith("om_") or not x[3:].isalnum()
            for x in batch
        ):
            raise ValueError("无效群消息号")
        for row in store.select(
            "feishu_msg",
            {
                "message_id": "in.(" + ",".join(batch) + ")",
                "select": "message_id,chat_id,chat_name,msg_time,sender_id,sender_name",
            },
        ):
            message_id = row["message_id"]
            live = doc_tools._call("GET", "/im/v1/messages/" + message_id).get(
                "items", []
            )
            if (
                len(live) != 1
                or live[0].get("deleted")
                or live[0].get("message_id") != message_id
            ):
                raise ValueError("历史消息已撤回或无法核实：" + message_id)
            if live[0].get("chat_id") != row["chat_id"]:
                raise ValueError("历史消息所在群不一致")
            result[message_id] = ingest.normalize(
                live[0],
                row["chat_id"],
                row["chat_name"],
                {row["sender_id"]: row["sender_name"]},
            )
    return result


def event_id(item):
    suffix = ":" + item["document"]["quote"] if item.get("document") else ""
    return "group-" + key(
        "rd:"
        + (item.get("project_id") or item["topic"])
        + ":"
        + item["primary"]
        + suffix
    )


def write_rd(item, sources):
    origin = sources[item["primary"]]
    cid = event_id(item)
    body = {
        "client_event_id": cid,
        "project_id": item.get("project_id"),
        "project": item.get("intake_project", ""),
        "reporter": "David 张大飞（群消息整理）",
        "source": "feishu-group",
        "category": item["category"],
        "summary": item["summary"],
        "detail": item["detail"]
        + "\n群消息："
        + origin["chat_name"]
        + "，"
        + (origin["sender_name"] or "飞书")
        + " https://applink.feishu.cn/client/chat/open?openChatId="
        + origin["chat_id"]
        + "&messageId="
        + item["primary"]
        + "\n来源："
        + "、".join(item["refs"]),
        "occurred_at": origin["msg_time"],
        "next_step": item["next"],
        "kind": item.get("rd_kind", "progress"),
        "status": item.get("rd_status", "进行中"),
    }

    def read():
        rows = store.select(
            "rd_progress",
            {
                "client_event_id": "eq." + cid,
                "select": "id,project_id,source,detail,occurred_at",
            },
        )
        if not rows:
            return None
        (row,) = rows
        if (
            row["project_id"] != body["project_id"]
            or row["source"] != "feishu-group"
            or item["primary"] not in (row["detail"] or "")
        ):
            raise ValueError("同一来源已有不同研发登记，请复核原记录")
        return row["id"]

    record = read()
    if not record:
        res = requests.post(
            erp.BASE + "/api/erp/ai/progress",
            json=body,
            headers={"Authorization": "Bearer " + os.environ["AI_ACCESS_TOKEN"]},
            timeout=45,
        )
        res.raise_for_status()
        if not res.json().get("success"):
            raise ValueError("研发进展接口未确认")
        record = read()
    if not record:
        raise ValueError("研发进展未能读回")
    return record


def report_document(name, title):
    state = memory(name)
    if state.get("token"):
        return state
    owner = save(name, title, {"creating": True}, create_only=True)
    matches = [
        f
        for f in page("/drive/v1/files", {"page_size": 200}, "files")
        if f["type"] == "docx" and f["name"] == title
    ]
    if len(matches) > 1:
        raise ValueError("同名日报多于一篇，请核对文档归属")
    if matches:
        token = matches[0]["token"]
    elif owner:
        token = doc_tools._call("POST", "/docx/v1/documents", json={"title": title})[
            "document"
        ]["document_id"]
    else:
        raise ValueError("日报创建回执待核对，暂不重复创建")
    url = doc_tools._call(
        "POST",
        "/drive/v1/metas/batch_query",
        json={
            "request_docs": [{"doc_token": token, "doc_type": "docx"}],
            "with_url": True,
        },
    )["metas"][0]["url"]
    doc_tools._call(
        "PATCH",
        f"/drive/v1/permissions/{token}/public?type=docx",
        json={"link_share_entity": "tenant_readable"},
    )
    state = {"token": token, "url": url}
    save(name, title, state)
    return state


def monthly_doc(month):
    return report_document("month:" + month, "大飞经营日报｜" + month)


def index_month(month, doc):
    index = report_document("index:series", "大飞经营日报｜总目录")

    def has_link():
        blocks = doc_tools._children(index["token"])
        section = doc_tools.section_range(blocks, month)
        if not section:
            return False
        start, end, _ = section
        return any(
            unquote(
                run.get("text_run", {})
                .get("text_element_style", {})
                .get("link", {})
                .get("url", "")
            )
            == doc["url"]
            for block in blocks[start:end]
            for payload in block.values()
            if isinstance(payload, dict)
            for run in payload.get("elements", [])
        )

    if not has_link():
        doc_tools.edit(
            {
                "url": index["url"],
                "mode": "section",
                "section": month,
                "markdown": "## " + month + "\n\n[打开本月日报](" + doc["url"] + ")",
                "summary": "登记月度日报入口",
            }
        )
        if not has_link():
            raise ValueError("日报目录链接读回失败")
    return index["url"]


def publish(bundle):
    day = date.fromisoformat(bundle["day"])
    snap = collect(day, include_context=False)
    if bundle.get("reviewed") != {
        g["id"]: g["fingerprint"] for g in snap["groups"] if not g["error"]
    }:
        raise ValueError("可读群或消息自审阅后发生变化，请重新核对")
    heads = {g["id"]: g["name"] for g in snap["groups"]}
    rows = {
        m["id"]: {
            "message_id": m["id"],
            "chat_id": g["id"],
            "chat_name": g["name"],
            "msg_time": m["at"],
            "sender_name": m["by"],
            "text": m["text"],
            "recalled": m["recalled"],
        }
        for g in snap["groups"]
        for m in g["messages"]
    }
    items = bundle["items"]
    ids = list(dict.fromkeys(i for x in items for i in x["refs"] if i not in rows))
    rows.update(source_rows(ids))
    if len({x["topic"] for x in items}) != len(items):
        raise ValueError("同一件事请归并")
    documents = {}
    ledger = task_progress.read() if any(x.get("task_quotes") for x in items) else []
    for x in items:
        if (
            x["category"] not in CATEGORIES
            or not x["refs"]
            or x["primary"] not in x["refs"]
        ):
            raise ValueError("事项缺分类或来源")
        for ref in x["refs"]:
            r = rows.get(ref)
            if not r or r["chat_id"] not in heads or r.get("recalled"):
                raise ValueError("来源不可用或已撤回：" + ref)
        if x.get("project_id") and x.get("intake_project"):
            raise ValueError("项目与待归属需求不能同时指定")
        source_doc = x.get("document")
        if source_doc:
            url = source_doc["url"]
            token = doc_tools._document(url)
            uri = meeting_progress.document_uri(url)
            if not any(
                uri in meeting_progress.shared_documents(rows[ref]["text"])
                for ref in x["refs"]
            ):
                raise ValueError("文档链接未在消息来源中出现")
            if token not in documents:
                documents[token] = doc_tools._call(
                    "GET", f"/docx/v1/documents/{token}/raw_content"
                )["content"]
            if (
                not source_doc["quote"].strip()
                or source_doc["quote"] not in documents[token]
            ):
                raise ValueError("未能在链接的文档中验证原话")
        for update in x.get("task_progress", []):
            if (
                update["ref"] not in x["refs"]
                or update["task_no"] not in x.get("task_refs", [])
                or not update["quote"].strip()
                or (
                    not update.get("subject")
                    and update["quote"] not in rows[update["ref"]]["text"]
                )
                or (update.get("subject") and not source_doc)
            ):
                raise ValueError("任务进展需要已核对的原单及逐字来源")
    gaps = [g["name"] for g in snap["groups"] if g["error"]]
    if gaps and memory("day:" + str(day)).get("published"):
        raise ValueError(
            "此日已有日报，本轮仍有读群缺口，请补齐后再更新：" + "、".join(gaps)
        )
    count = sum(len(g["messages"]) for g in snap["groups"])
    doc = monthly_doc(str(day)[:7])
    lines = [
        "## " + str(day),
        "统计时段为北京时间前一日 21:30 至当日 21:30。已读取 %s/%s 个可见群，%s 条群消息。"
        % (len(heads) - len(gaps), len(heads), count),
    ]
    if gaps:
        lines.append("未读完整：" + "、".join(gaps))
    silent = [g["name"] for g in snap["groups"] if not g["messages"] and not g["error"]]
    if silent:
        lines.append("本期无消息的群：" + "、".join(silent) + "。")
    by_topic = {x["topic"]: x for x in items}
    if bundle.get("highlights"):
        lines.append("### 今日重点")
        for topic in bundle["highlights"]:
            lines.append(
                "• " + by_topic[topic]["summary"] + "。" + by_topic[topic]["next"]
            )
    receipts = {}
    entries = []
    for cat in CATEGORIES:
        subset = [x for x in items if x["category"] == cat]
        if not subset:
            continue
        lines.append("### " + cat)
        for x in subset:
            if x.get("project_id") or x.get("intake_project"):
                receipts[x["topic"]] = write_rd(x, rows)
            refs = [
                {
                    "group": heads[rows[i]["chat_id"]],
                    "time": rows[i]["msg_time"],
                    "actor": rows[i]["sender_name"],
                    "chat_id": rows[i]["chat_id"],
                    "message_id": i,
                }
                for i in x["refs"]
            ]
            origin = rows[x["primary"]]
            url = (
                "https://applink.feishu.cn/client/chat/open?openChatId="
                + origin["chat_id"]
                + "&messageId="
                + x["primary"]
            )
            tags = x.get("task_refs", [])
            task_receipts = []
            if tags:
                matches = store.select(
                    "harness_task",
                    {
                        "task_no": "in.(" + ",".join(tags) + ")",
                        "select": "task_no,title,detail,ref,owner,status,due_date",
                    },
                )
                tasks = {v["task_no"]: v for v in matches}
                if set(tasks) != set(tags):
                    raise ValueError("关联原单未核实")
                for evidence in x.get("task_quotes", []):
                    task = tasks[evidence["task_no"]]
                    matching = [
                        ev
                        for row in ledger
                        if row.get("ref") == task["task_no"]
                        and row.get("owner_name") == task["owner"]
                        for ev in row.get("history") or []
                        if ev.get("kind") in ("progress", "progress-evidence")
                        and ev.get("at")
                        and datetime.fromisoformat(ev["at"])
                        == datetime.fromisoformat(evidence["at"])
                        and evidence["quote"].strip()
                        and evidence["quote"] in ev.get("text", "")
                    ]
                    if not matching:
                        raise ValueError("找不到原任务内对应的进展原话")
                    if datetime.fromisoformat(evidence["at"]) > datetime.fromisoformat(
                        snap["cutoff"]
                    ):
                        raise ValueError("此项原单进展发生在日报截止后")
                for update in x.get("task_progress", []):
                    ref = update["ref"]
                    source = {
                        "channel": "feishu",
                        "source_id": ref,
                        "chat_id": rows[ref]["chat_id"],
                    }
                    passage = None
                    if update.get("subject"):
                        uri = meeting_progress.document_uri(x["document"]["url"])
                        document = {
                            "uri": uri,
                            "text": documents[doc_tools._document(uri)],
                        }
                        source, passage = meeting_progress.verified_passage(
                            tasks[update["task_no"]],
                            {"url": uri, "subject": update["subject"]},
                            update["quote"],
                            "",
                            rows[ref]["text"],
                            document,
                            ref,
                            rows[ref]["chat_id"],
                        )
                    result = task_progress.report(
                        tasks[update["task_no"]],
                        "David 张大飞",
                        update["quote"],
                        source=source,
                        passage=passage,
                        preserve_current=True,
                    )
                    task_receipts.append(
                        {"task_no": result["task_no"], "source": source["source_id"]}
                    )
            lines.extend(
                [
                    "#### " + x["summary"],
                    x["detail"],
                    "状态：" + x["state"] + "。" + x["next"],
                    "来源："
                    + "、".join(dict.fromkeys(v["group"] for v in refs))
                    + " · "
                    + store.fmt_cn(origin["msg_time"])
                    + " · "
                    + (origin["sender_name"] or "群消息")
                    + " [查看讨论]("
                    + url
                    + ")"
                    + (
                        " · [查看纪要原文](" + x["document"]["url"] + ")"
                        if x.get("document")
                        else ""
                    )
                    + (" · " + "、".join(tags) if tags else ""),
                ]
            )
            entry = {
                **x,
                "day": str(day),
                "sources": refs,
                "rd_id": receipts.get(x["topic"]),
                "task_receipts": task_receipts,
                "report": doc["url"],
            }
            entries.append(
                (
                    "history:" + str(day) + ":" + x["topic"],
                    x["summary"],
                    {**entry, "topic": None, "history_topic": x["topic"]},
                )
            )
            entries.append(("topic:" + x["topic"], x["summary"], entry))
    if not items:
        lines.append("本时段可读群消息未形成新的业务进展或待办。")
    md = "\n\n".join(lines)
    token = doc["token"]
    digest = hashlib.sha256(md.encode()).hexdigest()

    def verified():
        blocks = doc_tools._children(token)
        region = doc_tools.section_range(blocks, str(day))
        if not region:
            return False
        start, end, _ = region
        content = "".join(
            run.get("text_run", {}).get("content", "")
            for b in blocks[start:end]
            for payload in b.values()
            if isinstance(payload, dict)
            for run in payload.get("elements", [])
        )

        def plain(line):
            line = re.sub(r"^#{1,6} ", "", line)
            return doc_tools._norm(re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line))

        return all(plain(line) in doc_tools._norm(content) for line in lines)

    if not verified():
        doc_tools.edit(
            {
                "url": doc["url"],
                "mode": "section",
                "section": str(day),
                "markdown": md,
                "summary": "汇总已核对的群进展",
            }
        )
        if not verified():
            raise ValueError("日报章节正文读回不完整")
    save_topics(entries)
    result = {
        "published": True,
        "day": str(day),
        "url": doc["url"],
        "messages": count,
        "groups": len(heads),
        "gaps": gaps,
        "topics": len(items),
        "rd_receipts": receipts,
        "digest": digest,
    }
    result["index_url"] = index_month(str(day)[:7], doc)
    save("day:" + str(day), "大飞经营日报 " + str(day), result)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("Collect", "Publish"))
    ap.add_argument("--day", type=date.fromisoformat)
    ap.add_argument("--input")
    args = ap.parse_args()
    if not store.ok():
        raise SystemExit("未连接经营台账")
    if args.action == "Collect":
        value = collect(args.day or latest_day())
    else:
        value = publish(json.loads(Path(args.input).read_text(encoding="utf-8-sig")))
    print(json.dumps(value, ensure_ascii=False))
