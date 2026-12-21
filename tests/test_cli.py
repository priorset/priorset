"""The command line, run as a person would run it, against a throwaway database."""

import json
import os
import re
import subprocess
import sys
import tomllib

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from priorset import auth, db, store

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", db.DEFAULT_URL)
TEST_DB = "ps_test_cli"


@pytest.fixture(scope="module")
def database_url():
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    url = make_conninfo(ADMIN_URL, dbname=TEST_DB)
    yield url
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")


def priorset(url: str, *args: str, answer: str | None = None, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "priorset.cli", *args],
        env={**os.environ, "DATABASE_URL": url, **env},
        input=answer,
        capture_output=True,
        text=True,
        timeout=60,
    )


async def save(url: str, token: str, title: str) -> dict:
    async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
        caller = await auth.caller_for_token(conn, token)
        saved = await store.publish(conn, caller, title=title, content=f"{title}: the cause and the fix.", tags=["cli"])
        await conn.commit()
        return saved


async def test_new_token_prints_working_setup_for_every_tool(database_url):
    result = priorset(database_url, "new-token", "Codex", PS_PUBLIC_URL="http://localhost:8099/mcp", PS_OWNER="alex")
    assert result.returncode == 0, result.stderr
    token = re.search(r"^    (ps_\S+)$", result.stdout, re.M).group(1)
    assert "Token for @alex (codex)" in result.stdout
    assert f'claude mcp add --transport http ps http://localhost:8099/mcp --header "Authorization: Bearer {token}"' in result.stdout
    assert 'url = "http://localhost:8099/mcp"' in result.stdout and f'http_headers = {{ Authorization = "Bearer {token}" }}' in result.stdout
    # Each config block parses as its file format and has the shape that tool's docs ask for.
    blocks = {m.group(1): "\n".join(line[4:] for line in m.group(2).splitlines())
              for m in re.finditer(r"(~/\S+)\n\n((?:    .*\n?)+)", result.stdout)}
    url, auth_header = "http://localhost:8099/mcp", {"Authorization": f"Bearer {token}"}
    assert tomllib.loads(blocks["~/.codex/config.toml"]) == {"mcp_servers": {"ps": {"url": url, "http_headers": auth_header}}}
    assert json.loads(blocks["~/.cursor/mcp.json"]) == {"mcpServers": {"ps": {"url": url, "headers": auth_header}}}
    assert json.loads(blocks["~/.copilot/mcp-config.json"]) == {
        "mcpServers": {"ps": {"type": "http", "url": url, "headers": auth_header, "tools": ["*"]}}}
    async with await psycopg.AsyncConnection.connect(database_url, row_factory=dict_row) as conn:
        caller = await auth.caller_for_token(conn, token)
        assert caller is not None and caller.handle == "alex" and caller.client == "codex"


async def test_every_tool_is_the_same_person_and_sees_the_same_notes(database_url):
    """The free edition has one owner. A token from the command line belongs to the same person as one from the
    browser (both use auth.owner_handle), so a note saved from one tool is found from every other."""
    tokens = [re.search(r"^    (ps_\S+)$", priorset(database_url, "new-token", tool, PS_OWNER="someone-else").stdout, re.M).group(1)
              for tool in ("claude-code", "codex")]
    saved = await save(database_url, tokens[0], "Ledger totals drift by a cent: round tax per line")
    async with await psycopg.AsyncConnection.connect(database_url, row_factory=dict_row) as conn:
        claude, codex = [await auth.caller_for_token(conn, token) for token in tokens]
        # PS_OWNER only names the owner before anyone has a token; once there is one, it is always them.
        assert claude.user_id == codex.user_id and claude.handle == codex.handle == await auth.owner_handle(conn) == "alex"
        assert [hit["id"] for hit in await store.search(conn, codex, "ledger cent rounding")] == [saved["id"]]
        await store.delete(conn, None, saved["id"])
        await conn.commit()
    assert priorset(database_url, "new-token", "  ").returncode != 0  # a token needs a tool name


async def test_notes_delete_and_log(database_url):
    assert priorset(database_url, "notes").stdout.strip() == "No notes yet."
    token = re.search(r"^    (ps_\S+)$", priorset(database_url, "new-token", "cursor").stdout, re.M).group(1)
    keep = await save(database_url, token, "Keep this note about pool timeouts")
    drop = await save(database_url, token, "Drop this note about flaky tests")

    listed = priorset(database_url, "notes").stdout
    assert keep["cite_as"] in listed and drop["cite_as"] in listed and "@alex" in listed
    assert listed.index(drop["cite_as"]) < listed.index(keep["cite_as"])  # newest first

    # Saying no, or nothing, deletes nothing.
    for answer in ("n\n", "\n"):
        result = priorset(database_url, "delete", drop["cite_as"], answer=answer)
        assert result.returncode == 0 and "Nothing deleted." in result.stdout
    assert drop["cite_as"] in priorset(database_url, "notes").stdout

    result = priorset(database_url, "delete", drop["cite_as"], answer="y\n")
    assert result.returncode == 0 and "Deleted." in result.stdout
    assert drop["cite_as"] not in priorset(database_url, "notes").stdout

    result = priorset(database_url, "delete", keep["cite_as"], "--yes")
    assert result.returncode == 0 and keep["cite_as"] in result.stdout
    missing = priorset(database_url, "delete", keep["cite_as"], "--yes")
    assert missing.returncode == 1 and "No note with id" in missing.stdout

    log = priorset(database_url, "log", "-n", "50").stdout
    assert "cancelled" in log and "1 deleted" in log and "not_found" in log
    lines = priorset(database_url, "log", "--json").stdout.strip().splitlines()
    rows = [json.loads(line) for line in lines]
    assert {row["interface"] for row in rows} == {"cli"}
    assert token not in log and all(token not in line for line in lines)


def test_a_database_that_cannot_be_reached_is_explained(database_url):
    result = priorset(make_conninfo(database_url, port="1", connect_timeout="2"), "notes")
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "database" in result.stderr.lower()
