"""Two reproducible end-to-end scenarios. Never open the user's library."""

import argparse
import asyncio
import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

QUERY = "谁掌握顾客入口和品牌关系？"
FIXTURE = [
    (
        "代办时代的航旅",
        "个人助理会替乘客比较航班并完成订票。",
        "那以后还有谁会主动打开航空公司的 App？",
        [
            "订票可能完全由代理执行。乘客未必知道服务商是谁。",
            "如果乘客连名字都没看到，下次为什么还会指定同一家？",
            "也许靠里程积分。",
            "先别假定他们记得积分。航班取消时，最后找谁改签？",
        ],
        "订票可能交给代理。",
    ),
    (
        "复购率的另一种解释",
        "自动续订能显著提高次月留存。",
        "如果只是没有取消，怎么能算他愿意回来？",
        ["可以把主动续订和自动续订分开。", "我想看他有别的选择时还会不会选我们。"],
        None,
    ),
    ("搜索广告竞价", "商家可以通过出价购买更多展示机会。", "", [], None),
    (
        "本地维修市场",
        "顾客通常通过平台预约，但会保留师傅的电话。",
        "出了问题以后，顾客直接找师傅，这次信任算谁的？",
        [
            "看下一次预约绕不绕过平台。",
            "也可能他信任师傅，却仍然为了保修走平台。不能只看下单渠道。",
        ],
        None,
    ),
    (
        "企业采购的例外",
        "采购人、付款人与实际使用者可能不同。",
        "如果合同是总部统一签的，员工根本没得选，我之前那个判断还成立吗？",
        [],
        None,
    ),
]


def seed(root):
    with closing(sqlite3.connect(root / "comments.db")) as db:
        db.executescript("""
        create table comments(id integer primary key,page_url text,page_title text,selected_text text,surrounding_text text,comment text,created_at text,status text);
        create table replies(id integer primary key,comment_id integer,author text,content text,created_at text);
        create table page_cache(id integer primary key,page_url text,page_title text,full_text text,summary text,created_at text);
        create table thinking_summaries(id integer primary key,title text,synthesis_md text,evidence_comment_ids text,created_at text,status text);
        """)
        for n, (title, quote, question, turns, summary) in enumerate(FIXTURE, 1):
            url = f"https://example.org/reading/{n}"
            when = f"2026-11-{n + 10:02}T10:00:00+09:00"
            db.execute(
                "insert into page_cache values(?,?,?,?,?,?)",
                (n, url, title, title + "\n" + quote, summary, when),
            )
            db.execute(
                "insert into comments values(?,?,?,?,?,?,?,?)",
                (n, url, title, quote, "", question, when, "open"),
            )
            for j, text in enumerate(turns, 1):
                db.execute(
                    "insert into replies values(?,?,?,?,?)",
                    (
                        10 * n + j,
                        n,
                        "agent" if j % 2 else "user",
                        text,
                        when.replace("10:00", f"10:0{j}"),
                    ),
                )
        db.execute(
            "insert into thinking_summaries values(1,?,?,?,?,?)",
            ("阶段回顾", "关注代理订票与用户留存。", "[1,2]", when, "active"),
        )
        db.commit()


async def run(root, model, report):
    args = [
        "-m",
        "margin_mcp",
        "--data-dir",
        str(root),
        "--cache-dir",
        str(root / "cache"),
    ]
    args += ["--model", model or ""]
    async with (
        stdio_client(
            StdioServerParameters(command=sys.executable, args=args)
        ) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        tools = [t.name for t in (await session.list_tools()).tools]
        assert set(tools) == {"browse", "read", "recall", "search", "fetch"}

        async def call(name, **kw):
            result = await session.call_tool(name, kw)
            if result.isError:
                raise RuntimeError(result.content[0].text)
            data = json.loads(result.content[0].text)
            report.append({"tool": name, "arguments": kw, "result": data})
            return data

        ambiguous = await call(
            "recall", intent="locate", hint="discussion", query=QUERY, limit=3
        )
        print("broad clue", [(h["title"], h["hit"]) for h in ambiguous["items"]])
        found = await call(
            "recall",
            intent="locate",
            hint="discussion",
            query="机器替人买机票后，旅客还能记住品牌吗？",
            limit=3,
        )
        print(
            found["retrieval"],
            [(h["title"], h["hit"], h["matched_by"]) for h in found["items"]],
        )
        if model:
            assert found["retrieval"] == "hybrid"
            assert (
                found["items"][0]["id"] == "t1"
                and "semantic" in found["items"][0]["matched_by"]
            )
        target = found["items"][0]["id"] if found["items"] else None
        if target:
            discussion = await call("read", refs=[target], view="thread")
            assert [
                r["text"] for r in discussion["items"] if r.get("role") == "assistant"
            ] == FIXTURE[0][3][::2]
            print(
                "discussion",
                [(r["id"], r["text"]) for r in discussion["items"] if r.get("text")],
            )
        window = {
            "since": "2026-11-01T00:00:00+09:00",
            "until": "2026-12-01T00:00:00+09:00",
            "limit": 2,
        }
        page = await call("browse", **window)
        ref = page["set_id"]
        print("scope", page["counts"])
        pages = list(page["items"])
        while page["next"]:
            page = await call("browse", **window, cursor=page["next"])
            assert page["set_id"] == ref
            pages.extend(page["items"])
        assert len({p["id"] for p in pages}) == 5
        for material in ("raw", "summary"):
            rows = []
            cursor = None
            count = 0
            while True:
                part = await call(
                    "read",
                    refs=[ref],
                    view="bundle",
                    material=material,
                    budget=650,
                    **({"cursor": cursor} if cursor else {}),
                )
                rows.extend(part["items"])
                count += 1
                cursor = part["next"]
                if not cursor:
                    break
            print(
                material,
                count,
                "calls",
                [(r["id"], r.get("text")) for r in rows if r.get("text")],
            )
            if material == "raw":
                assert sum(r.get("role") == "user" for r in rows) == 8
                assert sum(r.get("role") == "assistant" for r in rows) == 4
                assert sum(r.get("kind") == "page" for r in rows) == 5
                assert not any(r.get("role") == "derived" for r in rows)
            else:
                assert any("t5" in r.get("missing", []) for r in rows)
                assert any(r.get("id") == "thinking_summaries-1" for r in rows)
        item = (await call("search", query="维修市场"))["results"][0]
        assert (await call("fetch", id=item["id"]))["text"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = []
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        seed(root)
        asyncio.run(run(root, None, report))
        if args.model:
            asyncio.run(run(root, str(Path(args.model).resolve()), report))
    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
