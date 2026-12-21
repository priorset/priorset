"""Core operations against a real Postgres (the one from docker compose).

Each test runs in a transaction that is rolled back, so nothing is left behind.
"""

import uuid

import pytest

from priorset import auth, store


async def new_caller(conn, label: str = "test") -> auth.Caller:
    token = await auth.create_token(conn, f"test-{uuid.uuid4().hex[:8]}", label)
    return await auth.caller_for_token(conn, token)


REDIS_NOTE = dict(
    title="Redis timeouts caused by connection-pool exhaustion",
    content="Under concurrent ingestion the pool of 10 connections ran out. Raising max_connections to 50 fixed it.",
    tags=["Redis", "#timeouts", "redis"],
    repo="payments-api",
)


async def test_publish_then_get(conn):
    me = await new_caller(conn, label="claude-code")
    saved = await store.publish(conn, me, **REDIS_NOTE)

    document = await store.get(conn, me, saved["cite_as"])

    assert document["title"] == REDIS_NOTE["title"]
    assert document["content"] == REDIS_NOTE["content"]
    assert document["tags"] == ["redis", "timeouts"]
    assert document["source"] == {"client": "claude-code", "repo": "payments-api"}
    assert document["cite_as"] == f"ps:{saved['id']}"
    assert "evidence" in document["notice"]


async def test_search_matches_any_word_and_ranks(conn):
    me = await new_caller(conn)
    redis = await store.publish(conn, me, **REDIS_NOTE)
    await store.publish(conn, me, title="Deploy checklist", content="Run migrations before switching traffic.")

    # A long, error-like query with words the note doesn't contain still finds it.
    results = await store.search(conn, me, "TimeoutError: redis connection pool exhausted after 30s")

    assert results[0]["id"] == redis["id"]
    assert "**" in results[0]["excerpt"]


async def test_search_finds_hyphenated_error_codes(conn):
    me = await new_caller(conn)
    note = await store.publish(
        conn, me, title="LEDGER-E1042 one-cent invoice mismatches", content="Seen as `InvoiceTotalMismatch: LEDGER-E1042`."
    )

    for query in ["LEDGER-E1042", "ledger-e1042", "InvoiceTotalMismatch: LEDGER-E1042 invoice INV-2041"]:
        results = await store.search(conn, me, query)
        assert results and results[0]["id"] == note["id"], query


async def test_search_with_only_stopwords_finds_nothing(conn):
    me = await new_caller(conn)
    await store.publish(conn, me, **REDIS_NOTE)
    assert await store.search(conn, me, "the and of") == []


async def test_recent_is_newest_first(conn):
    me = await new_caller(conn)
    first = await store.publish(conn, me, title="First", content="one")
    second = await store.publish(conn, me, title="Second", content="two")

    ids = [card["id"] for card in await store.recent(conn, me)]

    assert ids.index(second["id"]) < ids.index(first["id"])


async def test_bad_or_unknown_ids_are_not_found(conn):
    me = await new_caller(conn)
    assert await store.get(conn, me, "not-an-id") is None
    assert await store.get(conn, me, f"ps:{uuid.uuid4()}") is None


async def test_other_users_see_nothing(conn):
    """One user today, but the access rule must already keep users apart."""
    me = await new_caller(conn)
    someone_else = await new_caller(conn)
    saved = await store.publish(conn, me, **REDIS_NOTE)

    assert await store.get(conn, someone_else, saved["id"]) is None
    assert await store.search(conn, someone_else, "redis pool") == []
    assert saved["id"] not in [card["id"] for card in await store.recent(conn, someone_else)]


async def test_tokens_are_stored_hashed_and_can_be_revoked(conn):
    token = await auth.create_token(conn, f"test-{uuid.uuid4().hex[:8]}", "test")
    cur = await conn.execute("SELECT count(*) AS n FROM api_tokens WHERE token_hash = %s", (token,))
    assert (await cur.fetchone())["n"] == 0  # the plain token is never stored

    await conn.execute("UPDATE api_tokens SET revoked_at = now() WHERE token_hash = %s", (auth.hash_token(token),))
    assert await auth.caller_for_token(conn, token) is None


@pytest.mark.parametrize(
    "headers, expected",
    [
        ({"authorization": "Bearer ps_abc"}, "ps_abc"),
        ({"Authorization": "bearer  ps_abc "}, "ps_abc"),
        ({"authorization": "Basic abc"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_bearer_token_parsing(headers, expected):
    assert auth.bearer_token(headers) == expected


# --- Corrections and delete -------------------------------------------------------------------


async def test_correction_replaces_the_old_version_in_search_and_lists(conn):
    me = await new_caller(conn)
    old = await store.publish(conn, me, **REDIS_NOTE)

    fixed = await store.publish(
        conn, me, title="Redis timeouts: pool exhaustion", content="The pool of 10 ran out; 50 connections fixed it.", replaces=old["cite_as"]
    )

    assert fixed["replaces"] == old["cite_as"]
    found = [card["id"] for card in await store.search(conn, me, "redis pool")]
    assert found == [fixed["id"]]
    listed = [card["id"] for card in await store.recent(conn, me)]
    assert fixed["id"] in listed and old["id"] not in listed


async def test_old_version_can_still_be_opened_and_points_to_the_correction(conn):
    me = await new_caller(conn)
    old = await store.publish(conn, me, **REDIS_NOTE)
    fixed = await store.publish(conn, me, title="Corrected", content="Corrected text.", replaces=old["id"])

    outdated = await store.get(conn, me, old["id"])
    current = await store.get(conn, me, fixed["id"])

    assert outdated["replaced_by"] == fixed["cite_as"]
    assert outdated["notice"].startswith(f"Outdated: {fixed['cite_as']}")
    assert current["replaces"] == old["cite_as"]
    assert "replaced_by" not in current
    assert not current["notice"].startswith("Outdated")


async def test_only_the_newest_version_can_be_replaced(conn):
    me = await new_caller(conn)
    first = await store.publish(conn, me, title="v1", content="one")
    second = await store.publish(conn, me, title="v2", content="two", replaces=first["id"])

    with pytest.raises(ValueError, match="already replaced by"):
        await store.publish(conn, me, title="v2 again", content="fork", replaces=first["id"])
    third = await store.publish(conn, me, title="v3", content="three", replaces=second["id"])
    assert third["replaces"] == second["cite_as"]


async def test_cannot_replace_someone_elses_note_or_an_unknown_id(conn):
    me, other = await new_caller(conn), await new_caller(conn)
    theirs = await store.publish(conn, other, **REDIS_NOTE)

    for target in [theirs["id"], str(uuid.uuid4()), "not-an-id"]:
        with pytest.raises(ValueError, match="no note of yours"):
            await store.publish(conn, me, title="Hijack", content="mine now", replaces=target)
    assert (await store.get(conn, other, theirs["id"]))["title"] == REDIS_NOTE["title"]


async def test_delete_removes_every_version(conn):
    me = await new_caller(conn)
    first = await store.publish(conn, me, title="v1", content="one")
    second = await store.publish(conn, me, title="v2", content="two", replaces=first["id"])
    third = await store.publish(conn, me, title="v3", content="three", replaces=second["id"])
    keep = await store.publish(conn, me, title="Unrelated", content="stays")

    deleted = await store.delete(conn, me, second["cite_as"])  # any version deletes the whole note

    assert [note["id"] for note in deleted] == [third["id"], second["id"], first["id"]]
    for note in (first, second, third):
        assert await store.get(conn, me, note["id"]) is None
    assert await store.get(conn, me, keep["id"]) is not None


async def test_people_can_only_delete_their_own_notes(conn):
    me, other = await new_caller(conn), await new_caller(conn)
    theirs = await store.publish(conn, other, **REDIS_NOTE)

    assert await store.delete(conn, me, theirs["id"]) == []
    assert await store.delete(conn, me, "not-an-id") == []
    assert await store.get(conn, other, theirs["id"]) is not None


async def test_the_operator_can_delete_any_note(conn):
    someone = await new_caller(conn)
    note = await store.publish(conn, someone, **REDIS_NOTE)

    deleted = await store.delete(conn, None, note["id"])

    assert [item["id"] for item in deleted] == [note["id"]]
    assert await store.get(conn, someone, note["id"]) is None
