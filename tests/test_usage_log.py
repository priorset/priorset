"""End to end: a real MCP client calls a real server process, and every request lands in the usage log.

The server runs as `priorset serve`, as in the container, against a throwaway database created
for this module, so the test never touches real data.
"""

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from contextlib import asynccontextmanager

import httpx2
import psycopg
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp_types import CallToolResult, TextContent
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from priorset import __version__, auth, db, events, server, store
from priorset.server import INSTRUCTIONS

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", db.DEFAULT_URL)
TEST_DB = "ps_test_usage_log"
SECRET = "the-note-body-must-never-reach-the-log"


@pytest.fixture(scope="module")
def database_url():
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    url = make_conninfo(ADMIN_URL, dbname=TEST_DB)
    db.migrate(url)
    yield url
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")


@pytest.fixture(scope="module")
def server_url(database_url, tmp_path_factory):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    output = tmp_path_factory.mktemp("server") / "output.log"
    env = {**os.environ, "DATABASE_URL": database_url, "PS_HOST": "127.0.0.1", "PS_PORT": str(port)}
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
    yield f"{base}/mcp"
    process.terminate()
    process.wait(timeout=10)


@asynccontextmanager
async def connect(url: str, token: str):
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield client


def payload(result) -> dict:
    return result.structured_content or json.loads(result.content[0].text)


async def test_every_request_lands_in_the_usage_log(database_url, server_url):
    async with await psycopg.AsyncConnection.connect(database_url, row_factory=dict_row, autocommit=True) as conn:
        claude_token = await auth.create_token(conn, "alex", "claude-code")
        codex_token = await auth.create_token(conn, "alex", "codex")

    # Monday, in Claude Code: save a finding, then a few calls that fail in different ways.
    async with connect(server_url, claude_token) as client:
        saved = payload(
            await client.call_tool(
                "ps_publish",
                {"title": "LEDGER-E1042 one-cent invoice mismatches", "content": f"Round tax per line. {SECRET}", "tags": ["ledger"]},
            )
        )
        await client.call_tool("ps_search", {"query": "LEDGER-E1042 invoice"})
        await client.call_tool("ps_get", {"id": f"ps:{uuid.uuid4()}"})  # doesn't exist
        await client.call_tool("ps_publish", {"title": " ", "content": "x"})  # breaks a rule: no title
        with contextlib.suppress(Exception):
            await client.call_tool("ps_search", {"query": "x", "limit": "many"})  # fails the input schema
        with contextlib.suppress(Exception):
            await client.call_tool("ps_nope", {})  # no such tool

    # Thursday, in Codex: find the finding and open it.
    async with connect(server_url, codex_token) as client:
        await client.call_tool("ps_search", {"query": "one-cent invoice mismatch"})
        await client.call_tool("ps_get", {"id": saved["cite_as"]})

    # Someone with a wrong token.
    async with httpx2.AsyncClient() as http:
        response = await http.post(server_url, headers={"Authorization": "Bearer ps_wrong"}, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response.status_code == 401

    async with await psycopg.AsyncConnection.connect(database_url, row_factory=dict_row) as conn:
        rows = await (await conn.execute("SELECT * FROM events ORDER BY id")).fetchall()
        edges = await (await conn.execute("SELECT * FROM event_documents")).fetchall()
        surfaces = await (await conn.execute("SELECT * FROM agent_surfaces")).fetchall()
        # The plan's first product metric, straight from the log: a note saved in one tool and read in another.
        reuse = await (
            await conn.execute(
                """
                SELECT author.client AS saved_in, reader.client AS read_in, opened.document_id
                FROM event_documents opened
                JOIN events reader ON reader.id = opened.event_id
                JOIN event_documents created ON created.document_id = opened.document_id AND created.role = 'created'
                JOIN events author ON author.id = created.event_id
                WHERE opened.role = 'opened' AND reader.client <> author.client
                """
            )
        ).fetchall()

    tool_calls = [row for row in rows if row["operation"].startswith("ps_")]

    def only(operation: str, client: str, outcome: str) -> dict:
        matches = [row for row in tool_calls if (row["operation"], row["client"], row["outcome"]) == (operation, client, outcome)]
        assert len(matches) == 1, (operation, client, outcome, [(r["operation"], r["client"], r["outcome"]) for r in tool_calls])
        return matches[0]

    def edges_of(event: dict) -> list[tuple[str, str, int | None]]:
        return sorted((str(e["document_id"]), e["role"], e["rank"]) for e in edges if e["event_id"] == event["id"])

    # Who asked: every tool call is tied to the user, the token and the client, whatever its outcome.
    assert len(tool_calls) == 8
    assert {row["user_id"] for row in tool_calls} == {tool_calls[0]["user_id"]} != {None}
    assert len({(row["client"], row["token_id"]) for row in tool_calls}) == 2
    for row in tool_calls:
        assert row["interface"] == "mcp"
        assert row["server_version"] == __version__
        assert row["surface_hash"] == surfaces[0]["hash"]
        assert row["duration_ms"] is not None and row["duration_ms"] >= 0
        assert row["response_chars"] > 0
        assert row["user_agent"]
        assert str(row["ip"]) == "127.0.0.1"
        assert row["protocol_version"]
        assert row["client_name"]  # 2026-07-28 clients send their name with every request

    # What happened.
    publish = only("ps_publish", "claude-code", "ok")
    assert publish["action"] == "publish"
    assert edges_of(publish) == [(saved["id"], "created", None)]
    assert publish["input"]["content"]["chars"] == len(f"Round tax per line. {SECRET}")
    assert publish["input"]["tags"] == ["ledger"]

    search = only("ps_search", "claude-code", "ok")
    assert search["input"] == {"query": "LEDGER-E1042 invoice"}
    assert search["detail"]["ranker"] == store.RANKER
    assert edges_of(search) == [(saved["id"], "shown", 1)]
    assert next(e for e in edges if e["event_id"] == search["id"])["score"] > 0

    assert only("ps_get", "claude-code", "not_found")["detail"]["error"].startswith("Not found")
    assert only("ps_publish", "claude-code", "invalid")["detail"]["error"] == "title is required"
    assert only("ps_search", "claude-code", "invalid")["input"] == {"query": "x", "limit": "many"}
    assert only("ps_nope", "claude-code", "invalid")["action"] == "ps_nope"

    assert edges_of(only("ps_search", "codex", "ok")) == [(saved["id"], "shown", 1)]
    assert edges_of(only("ps_get", "codex", "ok")) == [(saved["id"], "opened", None)]
    assert [(row["saved_in"], row["read_in"], str(row["document_id"])) for row in reuse] == [("claude-code", "codex", saved["id"])]

    # The wrong token is logged, without the token.
    denied = [row for row in rows if row["action"] == "authenticate"]
    assert len(denied) == 1
    assert (denied[0]["outcome"], denied[0]["user_id"], denied[0]["operation"]) == ("denied", None, "POST /mcp")
    assert denied[0]["detail"]["error"] == "invalid token"

    # Session starts are logged too, with what the client says it is: the denominator for
    # "how often does an agent search unprompted".
    connects = [row for row in rows if row["action"] == "connect"]
    assert len(connects) == 2
    assert all(row["client_name"] and row["outcome"] == "ok" for row in connects)
    assert all(row["server_version"] == __version__ for row in rows)

    # What agents were told is kept, once per version.
    assert len(surfaces) == 1
    assert surfaces[0]["instructions"] == INSTRUCTIONS
    assert {tool["name"] for tool in surfaces[0]["tools"]} == {"ps_search", "ps_get", "ps_list", "ps_publish"}

    # Never logged: tokens and note content.
    everything = json.dumps(rows, default=str)
    for secret in (SECRET, claude_token, codex_token, "ps_wrong"):
        assert secret not in everything


@pytest.mark.parametrize(
    "message, outcome",
    [
        ("Error executing tool ps_search", "error"),  # a crash: the SDK hides the details
        ("Error executing tool ps_search: Error executing tool inner", "error"),  # a nested crash
        ("Error executing tool ps_search: 1 validation error for ps_searchArguments", "invalid"),
        ("Unknown tool: ps_nope", "invalid"),
    ],
)
def test_crashes_and_rejections_are_told_apart(message, outcome):
    event = events.Event(interface="mcp", operation="ps_search", action="search")
    server._describe_result(event, CallToolResult(content=[TextContent(type="text", text=message)], is_error=True))
    assert (event.outcome, event.detail["error"]) == (outcome, message)
    assert event.response_chars > 0


def test_an_outcome_the_tool_recorded_is_kept():
    event = events.Event(interface="mcp", operation="ps_get", action="get")
    event.fail(events.Outcome.NOT_FOUND, "Not found: ps:1")
    server._describe_result(event, CallToolResult(content=[TextContent(type="text", text="Error executing tool ps_get: Not found: ps:1")], is_error=True))
    assert (event.outcome, event.detail["error"]) == ("not_found", "Not found: ps:1")


async def test_corrections_through_mcp_are_logged_and_agents_cannot_delete(database_url, server_url):
    async with await psycopg.AsyncConnection.connect(database_url, row_factory=dict_row, autocommit=True) as conn:
        token = await auth.create_token(conn, f"fixer-{uuid.uuid4().hex[:6]}", "cursor")

    async with connect(server_url, token) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        old = payload(await client.call_tool("ps_publish", {"title": "Flaky test: wrong cause", "content": "Blamed the network."}))
        fixed = payload(
            await client.call_tool(
                "ps_publish", {"title": "Flaky test: clock skew", "content": "Caused by clock skew.", "replaces": old["cite_as"]}
            )
        )
        outdated = payload(await client.call_tool("ps_get", {"id": old["cite_as"]}))

    assert tools == {"ps_search", "ps_get", "ps_list", "ps_publish"}  # no delete tool: only people delete
    assert fixed["replaces"] == old["cite_as"]
    assert outdated["replaced_by"] == fixed["cite_as"]

    async with await psycopg.AsyncConnection.connect(database_url, row_factory=dict_row) as conn:
        cur = await conn.execute(
            """
            SELECT ed.role, ed.document_id::text AS id FROM events e JOIN event_documents ed ON ed.event_id = e.id
            WHERE e.action = 'publish' AND e.input->>'replaces' = %s
            """,
            (old["cite_as"],),
        )
        edges = {(row["role"], row["id"]) for row in await cur.fetchall()}
    assert edges == {("created", fixed["id"]), ("replaced", old["id"])}
