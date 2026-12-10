import asyncio
import json
import socket
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .__main__ import http_app, server
from .demo import seed
from .service import Service


class LibraryTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        seed(self.root)
        self.db = self.root / "comments.db"
        self.call = Service(self.root).call

    def change(self, sql, args=()):
        with closing(sqlite3.connect(self.db)) as c:
            c.execute(sql, args)
            c.commit()

    def test_readonly(self):
        original = self.db.read_bytes()
        for name, args in [
            ("browse", {}),
            ("recall", {"query": "改签"}),
            ("read", {"refs": ["t1"]}),
        ]:
            self.call(name, args)
        self.assertEqual(original, self.db.read_bytes())
        with self.assertRaises(sqlite3.OperationalError):
            Service(self.root / "nothing").call("browse", {})
        self.assertFalse((self.root / "nothing").exists())

    def test_lossless_and_stale(self):
        body = ("一行\n\n  代码\t😀" * 400) + "尾"
        self.change("update page_cache set full_text=? where id=1", (body,))
        opts = {
            "refs": ["https://example.org/reading/1"],
            "view": "text",
            "budget": 256,
        }
        first = self.call("read", opts)
        self.assertTrue(first["next"])
        part = first
        rows = []
        while True:
            rows.extend(part["items"])
            if not part["next"]:
                break
            part = self.call("read", dict(opts, cursor=part["next"]))
        self.assertEqual("".join(r.get("text", "") for r in rows), body)
        with self.assertRaisesRegex(ValueError, "stale_cursor"):
            self.call("read", dict(opts, view="annotations", cursor=first["next"]))
        old = self.call("browse", {})["set_id"]
        self.change("delete from replies where id=14")
        with self.assertRaisesRegex(ValueError, "stale_cursor"):
            self.call("read", dict(opts, cursor=first["next"]))
        self.assertEqual(
            self.call("read", {"refs": [old]})["items"][0]["error"], "stale_set"
        )
        self.assertFalse(self.call("recall", {"query": "改签"})["items"])

    def test_range(self):
        result = self.call(
            "browse",
            {
                "activity": "after_ai",
                "since": "2026-11-11T10:02:00+09:00",
                "until": "2026-11-11T10:04:00+09:00",
            },
        )
        self.assertEqual(result["counts"]["user_turns"], 1)
        rows = self.call("read", {"refs": [result["set_id"]]})["items"]
        self.assertEqual(
            [r["id"] for r in rows if r.get("context_only") == False], ["r12"]
        )
        self.assertTrue(any(r.get("id") == "r14" and r["context_only"] for r in rows))

    def test_summary_is_separate(self):
        part = self.call("read", {"refs": ["t1"], "material": "summary"})
        self.assertTrue(any(r.get("outside_scope") == ["t2"] for r in part["items"]))
        self.assertFalse(any(r.get("role") == "user" for r in part["items"]))
        missing = self.call("read", {"refs": ["t5"], "material": "summary"})
        self.assertEqual(missing["items"][-1]["status"], "summary_missing")

    def test_recall_stays_within_browse_selection(self):
        window = self.call(
            "browse",
            {
                "activity": "after_ai",
                "since": "2026-11-11T10:02:00+09:00",
                "until": "2026-11-11T10:03:00+09:00",
            },
        )
        scope = {"within": window["set_id"], "speaker": "user"}
        inside = self.call("recall", dict(scope, query="指定同一家"))["items"]
        self.assertEqual([item["hit"] for item in inside], ["r12"])
        outside = self.call("recall", dict(scope, query="改签"))["items"]
        self.assertEqual(outside, [])

    def test_wechat(self):
        url = "https://mp.weixin.qq.com/s?__biz=b&mid=2&idx=1"
        self.change("update comments set page_url=? where id=1", (url,))
        other = url.replace("mid=2", "mid=3")
        self.change("update comments set page_url=? where id=2", (other,))
        rows = self.call("read", {"refs": [url + "&from=x", url + "&idx=2"]})["items"]
        self.assertTrue(any(r.get("id") == "t1" for r in rows))
        self.assertFalse(any(r.get("id") == "t2" for r in rows))
        self.assertIn("error", rows[-1])

    def test_ai_only_and_highlight(self):
        self.change("update replies set content='灰犀牛' where id=11")
        hit = self.call("recall", {"query": "灰犀牛", "speaker": "assistant"})["items"][
            0
        ]
        self.assertEqual(hit["id"], "t1")
        self.assertFalse(
            self.call("recall", {"query": "灰犀牛", "speaker": "user"})["items"]
        )
        rows = self.call("read", {"refs": ["t3"]})["items"]
        self.assertFalse(any(r.get("role") == "user" for r in rows))

    def test_passage_ambiguity(self):
        self.change("update page_cache set full_text='重复重复' where id=1")
        rows = self.call("read", {"refs": ["t1"], "view": "passage", "focus": "重复"})[
            "items"
        ]
        self.assertEqual(rows[-1]["error"], "passage_missing_or_ambiguous")

    def test_notebook(self):
        self.change(
            "create table working_skills(id integer,name text,description text,status text)"
        )
        self.change("insert into working_skills values(1,'例子','先给反例','active')")
        (self.root / "project_context.md").write_text("合成的项目说明")
        self.assertEqual(
            self.call("recall", {"query": "反例", "kinds": ["skill"]})["items"][0][
                "id"
            ],
            "working_skills-1",
        )
        self.assertEqual(
            self.call("read", {"refs": ["project_context.md"]})["items"][0]["role"],
            "unknown",
        )

    def test_local_reference_and_fallback(self):
        result = Service(self.root, model=self.root / "absent").call(
            "recall", {"query": "改签"}
        )
        self.assertEqual(result["retrieval"], "lexical_only")
        self.assertEqual(result["warning"], "embedding_model_unavailable")
        rows = self.call("read", {"refs": [result["items"][0]["ref"]]})["items"]
        self.assertTrue(any(r.get("id") == "r14" for r in rows))

    def test_compatibility(self):
        result = self.call("search", {"query": "改签"})["results"][0]
        data = self.call("fetch", {"id": result["id"]})
        self.assertEqual(result, {k: data[k] for k in result})
        self.assertEqual(data["metadata"]["role"], "user")
        self.assertIn("改签", data["text"])


async def check_http():
    with tempfile.TemporaryDirectory() as d, closing(socket.socket()) as sock:
        seed(Path(d))
        sock.bind(("127.0.0.1", 0))
        token = "synthetic-only-secret-for-tests"
        app = http_app(server(Service(d)), token)
        instance = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        task = asyncio.create_task(instance.serve(sockets=[sock]))
        try:
            while not instance.started:
                if task.done():
                    await task
                await asyncio.sleep(0.01)
            url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (await client.post(url)).status_code == 401
                client.headers["Authorization"] = "Bearer " + token
                assert (
                    await client.post(url, headers={"origin": "https://example.org"})
                ).status_code == 403
                async with (
                    streamable_http_client(url, http_client=client) as (r, w, _),
                    ClientSession(r, w) as session,
                ):
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    assert len(tools) == 5 and all(
                        t.annotations.readOnlyHint for t in tools
                    )
                    result = await session.call_tool("browse", {})
                    assert json.loads(result.content[0].text)["counts"]["pages"] == 5
                    assert (await session.call_tool("read", {"refs": []})).isError
        finally:
            instance.should_exit = True
            await task
    print("HTTP auth, initialization, discovery, browse and invalid input passed")


if __name__ == "__main__":
    asyncio.run(check_http())
