"""The notes browser: its API against a real server process, and the helpers behind its charts."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import asynccontextmanager
from datetime import date

import httpx2
import psycopg
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from priorset import db, web

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", db.DEFAULT_URL)
TEST_DB = "ps_test_web"
UI = {"X-Priorset": "1"}


# --- Helpers -----------------------------------------------------------------------------------


def test_streaks_count_back_from_today_or_yesterday():
    days = {date(2026, 12, d) for d in (1, 2, 3, 10, 11, 12, 13)}
    assert web.streaks(days, date(2026, 12, 13)) == (4, 4)
    assert web.streaks(days, date(2026, 12, 14)) == (4, 4)  # nothing yet today: the run isn't broken
    assert web.streaks(days, date(2026, 12, 15)) == (0, 4)
    assert web.streaks(set(), date(2026, 12, 15)) == (0, 0)


def test_summary_is_plain_text_from_the_first_paragraph():
    assert web.summary("## Cause\n\nThe **pool** ran out; see [the doc](https://x.dev) and `pool.py`.\n\nMore.") == (
        "The pool ran out; see the doc and pool.py."
    )
    assert len(web.summary("word " * 100)) <= 180


def test_search_words_skip_filler_and_count_each_search_once():
    words = web.search_words([("timeout timeout in the pool", True), ("Timeout after deploy", False), ("why does it fail", False)])
    assert words[0] == {"word": "timeout", "key": "timeout", "searches": 2, "found": 1}
    assert {w["key"] for w in words} == {"timeout", "pool", "deploy", "fail"}
    assert web.search_words([("LEDGER-E1042 mismatch", True)])[0]["word"] == "LEDGER-E1042"


def test_tags_that_share_notes_are_grouped():
    notes = [["postgres", "pooling"], ["postgres", "migrations"], ["postgres"], ["stripe", "webhooks"], ["stripe"], ["react"]]
    topics = [{"tag": t, "found": f, "notes": 1} for t, f in
              [("postgres", 9), ("stripe", 7), ("pooling", 5), ("migrations", 4), ("webhooks", 3), ("react", 1)]]
    groups = web.group_topics(notes, topics, groups=2)
    assert groups["postgres"] == groups["pooling"] == groups["migrations"]
    assert groups["stripe"] == groups["webhooks"] != groups["postgres"]
    assert groups["react"] == 2  # shares no note with either group: Other


# --- The API, end to end -----------------------------------------------------------------------


@pytest.fixture(scope="module")
def base_url(tmp_path_factory):
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    url = make_conninfo(ADMIN_URL, dbname=TEST_DB)
    db.migrate(url)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    output = tmp_path_factory.mktemp("web") / "output.log"
    env = {**os.environ, "DATABASE_URL": url, "PS_HOST": "127.0.0.1", "PS_PORT": str(port)}
    env.pop("PS_PUBLIC_URL", None)
    with output.open("w") as sink:
        process = subprocess.Popen([sys.executable, "-m", "priorset.cli", "serve"], env=env, stdout=sink, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30
    while True:
        try:
            urllib.request.urlopen(f"{base}/health", timeout=1)
            break
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"server didn't start:\n{output.read_text()}")
            time.sleep(0.1)
    yield base
    process.terminate()
    process.wait(timeout=10)
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")


@asynccontextmanager
async def agent(base: str, token: str):
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
            yield client


def payload(result) -> dict:
    return result.structured_content or json.loads(result.content[0].text)


async def test_pages_are_served_with_a_strict_policy(base_url):
    async with httpx2.AsyncClient(base_url=base_url) as http:
        for path in ("/", "/notes", "/notes/abc", "/analytics", "/connect"):
            response = await http.get(path)
            assert response.status_code == 200, path
            assert "/static/app.js" in response.text
        assert "script-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-frame-options"] == "DENY"
        assert (await http.get("/static/app.js")).status_code == 200
        assert (await http.get("/static/fonts/newsreader.woff2")).status_code == 200
        assert (await http.get("/api/nope")).status_code == 404


async def test_only_this_computer_can_use_it(base_url):
    async with httpx2.AsyncClient(base_url=base_url) as http:
        # Another website reaching the server through DNS rebinding names its own host.
        assert (await http.get("/api/home", headers={"Host": "attacker.example"})).status_code == 403
        assert (await http.get("/", headers={"Host": "attacker.example:8080"})).status_code == 403
        # Changes need the page's own header, and never come from another site.
        assert (await http.post("/api/tokens", json={"label": "cursor"})).status_code == 403
        cross = {**UI, "Origin": "https://attacker.example"}
        assert (await http.post("/api/tokens", json={"label": "cursor"}, headers=cross)).status_code == 403
        assert (await http.post("/api/tokens", json={"label": "cursor"}, headers={**UI, "Sec-Fetch-Site": "cross-site"})).status_code == 403
        # MCP still needs a token.
        assert (await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})).status_code == 401


async def test_the_browser_shows_what_agents_did(base_url):
    async with httpx2.AsyncClient(base_url=base_url, headers=UI) as http:
        made = {}
        for label in ("claude-code", "codex"):
            response = await http.post("/api/tokens", json={"label": label})
            assert response.status_code == 200, response.text
            made[label] = response.json()
        assert made["codex"]["url"] == f"{base_url}/mcp"
        assert (await http.post("/api/tokens", json={"label": "  "})).status_code == 400

        # Claude Code saves a finding; Codex finds it and opens it.
        async with agent(base_url, made["claude-code"]["token"]) as claude:
            saved = payload(await claude.call_tool("ps_publish", {
                "title": "Pool exhausted under load", "content": "## Cause\n\nJobs held connections across awaits.",
                "tags": ["postgres", "pooling"],
            }))
        async with agent(base_url, made["codex"]["token"]) as codex:
            await codex.call_tool("ps_search", {"query": "pool exhausted"})
            await codex.call_tool("ps_search", {"query": "kafka lag"})
            await codex.call_tool("ps_get", {"id": saved["cite_as"]})
            listed = payload(await codex.call_tool("ps_list", {"limit": 5}))
            assert [n["id"] for n in listed["notes"]] == [saved["id"]]

        home = (await http.get("/api/home", params={"tz": "America/Chicago"})).json()
        assert home["notes"] == 1 and home["saved_week"] == 1
        assert home["found_week"] == 1 and home["searches_90"] == 2 and home["found_90"] == 1
        assert home["streak"] == 1
        assert home["recent"][0]["title"] == "Pool exhausted under load"
        assert home["recent"][0]["found"] == 1 and home["recent"][0]["tool"] == "Claude Code"
        assert home["recent"][0]["summary"] == "Jobs held connections across awaits."
        assert [item["action"] for item in home["feed"]] == ["get", "search", "search", "publish"]
        assert home["tag_groups"]["postgres"] == home["tag_groups"]["pooling"]

        note = (await http.get(f"/api/notes/{saved['id']}")).json()
        assert note["found"] == 1 and note["opened"] == 1
        assert {(use["tool"], use["action"]) for use in note["usage"]} == {("Codex", "search"), ("Codex", "get")}

        stats = (await http.get("/api/analytics", params={"days": 30, "tz": "Europe/Berlin"})).json()
        assert stats["totals"] == {"searches": 2, "found": 1, "opened": 1, "saved": 1, "corrected": 0, "cross_tool_opens": 1}
        assert stats["flows"] == [{"from": "Claude Code", "to": "Codex", "opens": 1}]
        assert sum(stats["hours"]) == 2
        assert {w["key"] for w in stats["words"]} >= {"pool", "exhausted", "kafka", "lag"}
        assert {t["tag"]: t["found"] for t in stats["topics"]} == {"postgres": 1, "pooling": 1}
        assert stats["calendar"]["days"][-1] == 1

        search = (await http.get("/api/notes", params={"q": "pool"})).json()
        assert [n["id"] for n in search["notes"]] == [saved["id"]]
        assert (await http.get("/api/notes", params={"tag": "react"})).json()["notes"] == []
        assert len((await http.get("/api/notes")).json()["notes"]) == 1

        # The browser's own requests are logged, but never counted as agent activity.
        again = (await http.get("/api/analytics", params={"days": 30})).json()
        assert again["totals"]["searches"] == 2

        # Revoking a token cuts that tool off.
        tools = (await http.get("/api/tools")).json()
        assert {t["label"] for t in tools["tokens"]} == {"claude-code", "codex"}
        assert (await http.post(f"/api/tokens/{made['codex']['id']}/revoke")).status_code == 200
        assert (await http.post(f"/api/tokens/{made['codex']['id']}/revoke")).status_code == 404
        response = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                   headers={"Authorization": f"Bearer {made['codex']['token']}"})
        assert response.status_code == 401

        # Deleting from the browser removes the note for good.
        assert (await http.delete(f"/api/notes/{saved['id']}")).json()["deleted"][0]["id"] == saved["id"]
        assert (await http.get(f"/api/notes/{saved['id']}")).status_code == 404
        assert (await http.delete(f"/api/notes/{saved['id']}")).status_code == 404

    async with await psycopg.AsyncConnection.connect(make_conninfo(ADMIN_URL, dbname=TEST_DB), row_factory=dict_row) as conn:
        rows = await (await conn.execute("SELECT action, outcome FROM events WHERE interface = 'web' ORDER BY id")).fetchall()
        everything = await (await conn.execute("SELECT string_agg(to_jsonb(e)::text, ' ') AS log FROM events e")).fetchone()
        listed = await (await conn.execute("SELECT detail FROM events WHERE interface = 'web' AND action = 'list'")).fetchall()
    assert [row["detail"] for row in listed] == [{"listed": 0}, {"listed": 1}]  # browsing shows a count, not "found" notes
    logged = [(row["action"], row["outcome"]) for row in rows]
    assert ("create_token", "ok") in logged and ("create_token", "invalid") in logged
    assert ("revoke_token", "ok") in logged and ("revoke_token", "not_found") in logged
    assert ("delete", "ok") in logged and ("get", "not_found") in logged
    for created in made.values():  # a new token is shown once, in the browser, and never logged
        assert created["token"] not in everything["log"]
