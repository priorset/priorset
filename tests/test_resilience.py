"""When the database goes away, agents and the browser hear so quickly and clearly; when it's back, so is Priorset."""

import asyncio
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

from priorset import auth, db

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", db.DEFAULT_URL)
TEST_DB = "ps_test_resilience"
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def recreate() -> str:
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    url = make_conninfo(ADMIN_URL, dbname=TEST_DB)
    db.migrate(url)
    return url


@pytest.fixture
def server(tmp_path):
    url = recreate()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    output = tmp_path / "output.log"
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
    yield url, base
    process.terminate()
    process.wait(timeout=10)
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")


async def token_for(url: str) -> str:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True, row_factory=dict_row) as conn:
        return await auth.create_token(conn, "alex", "codex")


async def test_a_lost_database_is_reported_fast_and_recovered_from(server):
    url, base = server
    token = await token_for(url)
    auth_header = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(base_url=base, timeout=30) as http:
        assert (await http.post("/mcp", json=LIST_TOOLS, headers=auth_header)).status_code == 200
        assert (await http.get("/api/home")).status_code == 200

        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE {TEST_DB} WITH (FORCE)")

        started = time.monotonic()
        response = await http.post("/mcp", json=LIST_TOOLS, headers=auth_header)
        assert response.status_code == 503
        assert "can't reach its database" in response.json()["error"]
        assert time.monotonic() - started < 8  # the pool gives up after 5 s, not 30

        response = await http.get("/api/home")
        assert response.status_code == 503 and "can't reach its database" in response.json()["error"]
        assert (await http.get("/health")).status_code == 200  # the process itself is fine
        assert (await http.get("/")).status_code == 200  # the page loads and can show the message

        recreate()  # the database is back (empty: the old token no longer exists)
        for _ in range(40):  # up to 20 s for the pool to reconnect
            if (status := (await http.get("/api/status")).status_code) == 200:
                break
            await asyncio.sleep(0.5)
        assert status == 200
        assert (await http.post("/mcp", json=LIST_TOOLS, headers=auth_header)).status_code == 401
        fresh = await token_for(url)
        assert (await http.post("/mcp", json=LIST_TOOLS, headers={**MCP_HEADERS, "Authorization": f"Bearer {fresh}"})).status_code == 200
