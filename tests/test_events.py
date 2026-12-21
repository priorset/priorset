"""The usage log's parts: what is kept from a request, what the core reports, and how events are stored.

Database tests run in a transaction that is rolled back, like test_store.py.
"""

import hashlib
import json
import logging
import uuid
from contextlib import asynccontextmanager

import psycopg
import pytest

from priorset import auth, events, store
from priorset.events import Event, Outcome, Role


async def new_caller(conn, label: str = "test") -> auth.Caller:
    token = await auth.create_token(conn, f"test-{uuid.uuid4().hex[:8]}", label)
    return await auth.caller_for_token(conn, token)


def test_content_is_reduced_to_length_and_hash():
    body = "Raising max_connections to 50 fixed it."
    kept, clipped = events.sanitize_input({"title": "Redis timeouts", "content": body, "tags": ["redis"]})

    assert kept == {
        "title": "Redis timeouts",
        "content": {"chars": len(body), "sha256": hashlib.sha256(body.encode()).hexdigest()},
        "tags": ["redis"],
    }
    assert body not in json.dumps(kept)
    assert clipped == []


def test_long_strings_are_clipped_and_listed():
    long = "x" * (events.MAX_TEXT + 5)
    kept, clipped = events.sanitize_input({"query": long, "filters": {"text": long}, "_meta": {"a": 1}})

    assert len(kept["query"]) == events.MAX_TEXT
    assert len(kept["filters"]["text"]) == events.MAX_TEXT
    assert clipped == ["query", "filters.text"]
    assert "_meta" not in kept


def test_input_that_isnt_a_mapping_is_logged_as_empty():
    assert events.sanitize_input(None) == ({}, [])
    assert events.sanitize_input(["not", "a", "mapping"]) == ({}, [])


def test_client_meta_keeps_only_the_clients_own_scalars():
    meta = {
        "io.modelcontextprotocol/clientInfo": {"name": "codex"},
        "progressToken": 7,
        "claudecode/toolUseId": "toolu_01",
        "nested": {"a": 1},
        "retry": True,
    }
    assert events.client_meta(meta) == {"claudecode/toolUseId": "toolu_01", "retry": True}
    assert events.client_meta(None) == {}


def test_ip_parsing():
    assert events.parse_ip("127.0.0.1") == "127.0.0.1"
    assert events.parse_ip("::1") == "::1"
    assert events.parse_ip("testclient") is None
    assert events.parse_ip(None) is None


def test_surface_hash_changes_with_the_instructions():
    tools = [{"name": "ps_search", "description": "Search saved notes."}]
    assert events.surface_hash("Search first.", tools) == events.surface_hash("Search first.", tools)
    assert events.surface_hash("Search first.", tools) != events.surface_hash("Search later.", tools)


def test_failures_are_recorded_on_the_active_event_only():
    events.fail(Outcome.NOT_FOUND, "no active event: nothing happens")

    with events.activate(Event(interface="test", operation="op", action="get")) as event:
        events.fail(Outcome.NOT_FOUND, "x" * 5_000)

    assert event.outcome is Outcome.NOT_FOUND
    assert len(event.detail["error"]) == events.MAX_ERROR
    assert events.current() is None


async def test_store_reports_what_it_touched(conn):
    me = await new_caller(conn)
    with events.activate(Event(interface="test", operation="op", action="mixed")) as event:
        saved = await store.publish(conn, me, title="Redis pool exhaustion", content="The pool of 10 ran out.")
        other = await store.publish(conn, me, title="Deploy checklist", content="Run migrations first.")
        await store.search(conn, me, "redis pool")
        await store.get(conn, me, saved["id"])
        await store.recent(conn, me, limit=2)

    refs = [(str(ref.document_id), ref.role, ref.rank) for ref in event.documents]
    assert refs == [
        (saved["id"], Role.CREATED, None),
        (other["id"], Role.CREATED, None),
        (saved["id"], Role.SHOWN, 1),  # search: only the Redis note matches
        (saved["id"], Role.OPENED, None),
        (other["id"], Role.SHOWN, 1),  # recent: newest first
        (saved["id"], Role.SHOWN, 2),
    ]
    assert event.documents[2].score > 0
    assert event.documents[4].score is None  # recency has no score
    assert event.detail["ranker"] == store.RANKER


async def test_store_works_with_no_active_event(conn):
    me = await new_caller(conn)
    saved = await store.publish(conn, me, title="Untracked", content="Saved from a script.")
    assert (await store.get(conn, me, saved["id"]))["title"] == "Untracked"


async def test_write_stores_the_event_and_its_edges(conn):
    me = await new_caller(conn, label="codex")
    document_id = uuid.uuid4()
    event = Event(interface="mcp", operation="ps_search", action="search", duration_ms=3.5, ip="127.0.0.1")
    event.identify(me)
    event.input = {"query": "redis"}
    event.documents.append(events.DocumentRef(document_id, Role.SHOWN, rank=1, score=0.25))

    event_id = await events.write(conn, event)

    cur = await conn.execute("SELECT * FROM events WHERE id = %s", (event_id,))
    row = await cur.fetchone()
    assert (row["user_id"], row["token_id"], row["client"]) == (me.user_id, me.token_id, "codex")
    assert (row["operation"], row["action"], row["outcome"]) == ("ps_search", "search", "ok")
    assert row["input"] == {"query": "redis"}
    assert str(row["ip"]) == "127.0.0.1"
    assert row["server_version"]

    cur = await conn.execute("SELECT * FROM event_documents WHERE event_id = %s", (event_id,))
    edge = await cur.fetchone()
    assert (edge["document_id"], edge["role"], edge["rank"]) == (document_id, "shown", 1)
    assert edge["score"] == pytest.approx(0.25)


async def test_record_never_raises(monkeypatch, caplog):
    @asynccontextmanager
    async def unavailable():
        raise psycopg.OperationalError("database is down")
        yield  # pragma: no cover

    monkeypatch.setattr(events.db, "connection", unavailable)
    event = Event(interface="mcp", operation="ps_search", action="search", input={"query": "redis"})

    with caplog.at_level(logging.ERROR, logger="priorset.events"):
        await events.record(event)

    assert "Usage event not saved" in caplog.text
    assert '"query": "redis"' in caplog.text  # the event itself is kept in the process log
