"""Hostile and odd input never crashes Priorset: every request gets a clear answer, and the server stays up.

One server, every odd input we know of, then three checks: no 5xx or internal error came back, the usage log
recorded no unhandled error, and the server printed no traceback.
"""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import httpx2
import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from priorset import auth, db, store
from priorset.server import SDK_CRASH

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", db.DEFAULT_URL)
TEST_DB = "ps_test_security"
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
UI = {"X-Priorset": "1"}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    url = make_conninfo(ADMIN_URL, dbname=TEST_DB)
    db.migrate(url)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    output = tmp_path_factory.mktemp("security") / "output.log"
    env = {**os.environ, "DATABASE_URL": url, "PS_HOST": "127.0.0.1", "PS_PORT": str(port)}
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
    yield url, base, output
    process.terminate()
    process.wait(timeout=10)
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")


async def tool(http, token: str, name: str, arguments: dict) -> dict:
    """Call a tool and return its result; fail on anything but a clean answer."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    response = await http.post("/mcp", content=body, headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"})
    assert response.status_code in (200, 400), (name, response.status_code, response.text[:300])
    reply = response.json()
    if "error" in reply:  # a protocol error is a clean answer too, if it's about the request
        assert reply["error"]["code"] in (-32700, -32602, -32600), reply
        return {"isError": True, "text": reply["error"]["message"]}
    result = reply["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    assert not SDK_CRASH.fullmatch(text) and "Traceback" not in text, text[:300]  # a crash says nothing more
    return {"isError": bool(result.get("isError")), "text": text}


async def test_odd_input_gets_clear_answers_and_never_crashes(server):
    url, base, output = server
    async with await psycopg.AsyncConnection.connect(url, autocommit=True, row_factory=dict_row) as conn:
        token = await auth.create_token(conn, "alex", "codex")
        caller = await auth.caller_for_token(conn, token)
        note = await store.publish(conn, caller, title="Pool exhausted", content="Jobs held connections.", tags=["postgres"])

    big = "x" * (store.MAX_CONTENT_CHARS + 1)
    async with httpx2.AsyncClient(base_url=base, timeout=60) as http:
        # Saving: NUL bytes (Postgres can't store them), broken Unicode, sizes past every limit.
        refused = [
            {"title": "a\x00b", "content": "c"},
            {"title": "t", "content": "a\x00b"},
            {"title": "t", "content": "c", "tags": ["a\x00b"]},
            {"title": "t", "content": "half a surrogate \ud800 here"},
            {"title": "x" * 100_000, "content": "c"},
            {"title": "t", "content": big},
            {"title": "t", "content": "c", "replaces": "not-an-id"},
            {"title": "t", "content": "c", "replaces": "ps:00000000-0000-0000-0000-000000000000"},
            {"title": " ", "content": "c"},
        ]
        for arguments in refused:
            result = await tool(http, token, "ps_publish", arguments)
            assert result["isError"], (arguments.keys(), result)
        assert (await tool(http, token, "ps_publish", {"title": "t", "content": "c", "tags": ["x" * 10_000]}))["isError"]
        assert (await tool(http, token, "ps_publish", {"title": "t", "content": "c", "repo": "r\x00"}))["isError"]
        saved = await tool(http, token, "ps_publish", {"title": "t", "content": "c", "tags": [f"t{i}" for i in range(1000)]})
        assert not saved["isError"]
        opened = await tool(http, token, "ps_get", {"id": json.loads(saved["text"])["cite_as"]})
        assert len(json.loads(opened["text"])["tags"]) == store.MAX_TAGS

        # Searching and opening.
        for query in ("a\x00b", "half \ud800", "x" * 1_000_000, "'; DROP TABLE documents; --", "%_\\", "   "):
            await tool(http, token, "ps_search", {"query": query})
        for note_id in ("garbage", "ps:\x00", "x" * 100_000, "' OR 1=1 --", note["cite_as"] + "\x00"):
            assert (await tool(http, token, "ps_get", {"id": note_id}))["isError"]
        assert not (await tool(http, token, "ps_get", {"id": note["cite_as"]}))["isError"]

        # The browser API.
        for path, params in [
            ("/api/notes", {"q": "a\x00b"}), ("/api/notes", {"tag": "a\x00b"}), ("/api/notes", {"q": "x" * 20_000}),
            ("/api/notes", {"q": "'; DROP TABLE documents; --"}), ("/api/home", {"tz": "a\x00b"}), ("/api/home", {"tz": "x" * 5000}),
            ("/api/analytics", {"days": "abc"}), ("/api/analytics", {"days": "-1"}), ("/api/analytics", {"days": "1e9"}),
            ("/api/notes/garbage", {}), ("/api/notes/%00", {}), (f"/api/notes/{note['id']}%00", {}),
        ]:
            response = await http.get(path, params=params)
            assert response.status_code < 500, (path, params, response.status_code, response.text[:300])
        for body in (b"x" * 10_000_000, b"[" * 100_000 + b"]" * 100_000, json.dumps({"label": "a\x00b"}).encode(), b"\xff\xfe"):
            response = await http.post("/api/tokens", content=body, headers={**UI, "Content-Type": "application/json"})
            assert response.status_code < 500, (body[:20], response.status_code, response.text[:300])
        assert (await http.post("/api/tokens/not-an-id/revoke", headers=UI)).status_code == 404

        # Files outside /static stay out of reach, however the path is spelled.
        for path in ("/static/../pyproject.toml", "/static/%2e%2e/%2e%2e/pyproject.toml", "/static/..%2f..%2fpyproject.toml",
                     "/static//etc/passwd", "/static/%2fetc%2fpasswd", "/static/fonts/../../web.py", "/static/"):
            response = await http.get(path)
            assert response.status_code in (400, 404) or "/static/app.js" in response.text, (path, response.status_code)
            assert "[project]" not in response.text and "root:" not in response.text and "def create_web_app" not in response.text

        # DNS rebinding: only this computer's own names are answered.
        port = base.rsplit(":", 1)[1]
        for host in (f"localhost:{port}", f"LOCALHOST:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"):
            assert (await http.get("/api/home", headers={"Host": host})).status_code == 200, host
        for host in ("localhost.attacker.com", "attacker.com", "localhost@attacker.com", "attacker.com#localhost", f"0.0.0.0:{port}", ""):
            assert (await http.get("/api/home", headers={"Host": host})).status_code == 403, host

        assert (await http.get("/health")).status_code == 200

    async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
        crashed = await (await conn.execute("SELECT operation, detail FROM events WHERE outcome = 'error'")).fetchall()
    assert crashed == [], crashed
    assert "Traceback" not in output.read_text(), output.read_text()[-3000:]
