"""Migrations: `db.migrate` applies schema.sql on every start, so it must be safe to run again and again.

Covers a fresh database, re-runs that change nothing, several processes starting at once, data
that survives a re-run, an install upgraded from the first schema, and drift between an upgraded
dev database and a fresh one. Each test makes its own throwaway databases (named ps_test_migrations*)
and drops them; the shared database is only ever read, through a read-only connection.
"""

import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from priorset import auth, db, events, store
from priorset.events import DocumentRef, Event, Role

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", db.DEFAULT_URL)
PREFIX = "ps_test_migrations"
READ_ONLY = "-c default_transaction_read_only=on"

TABLES = {"users", "api_tokens", "documents", "events", "event_documents", "agent_surfaces"}
INDEXES = {
    "agent_surfaces_pkey", "api_tokens_pkey", "api_tokens_token_hash_key", "documents_pkey", "documents_owner_created_idx",
    "documents_replaces_idx", "documents_search_idx", "event_documents_pkey", "event_documents_document_idx", "events_pkey",
    "events_occurred_at_idx", "events_user_idx", "users_handle_key", "users_pkey",
}

# Everything migrate can create or change, one line per object, in a stable order: columns (with their
# position, type, default, nullability and generation), indexes (and whether they are valid),
# constraints, relations, functions (by a hash of their definition), triggers, extensions and schemas.
CATALOG = """
SELECT 'column ' || c.relname || '.' || a.attname || ' #' || a.attnum || ' ' || format_type(a.atttypid, a.atttypmod)
       || ' not_null=' || a.attnotnull || ' dropped=' || a.attisdropped || ' generated=' || a.attgenerated::text
       || ' default=' || coalesce(pg_get_expr(d.adbin, d.adrelid), '')
FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p') AND a.attnum > 0
UNION ALL
SELECT 'index ' || i.indexrelid::regclass::text || ' valid=' || i.indisvalid || ' ' || pg_get_indexdef(i.indexrelid)
FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid WHERE c.relnamespace = 'public'::regnamespace
UNION ALL
SELECT 'constraint ' || conrelid::regclass::text || '.' || conname || ' ' || pg_get_constraintdef(oid) || ' validated=' || convalidated
FROM pg_constraint WHERE connamespace = 'public'::regnamespace
UNION ALL
SELECT 'relation ' || relname || ' kind=' || relkind::text || ' options=' || coalesce(array_to_string(reloptions, ','), '')
FROM pg_class WHERE relnamespace = 'public'::regnamespace
UNION ALL
SELECT 'function ' || oid::regprocedure::text || ' ' || md5(pg_get_functiondef(oid)) FROM pg_proc WHERE pronamespace = 'public'::regnamespace
UNION ALL
SELECT 'trigger ' || tgrelid::regclass::text || '.' || tgname FROM pg_trigger WHERE NOT tgisinternal
UNION ALL
SELECT 'extension ' || extname || ' ' || extversion FROM pg_extension
UNION ALL
SELECT 'schema ' || nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'
ORDER BY 1
"""

# The schema as first released to testers: notes and tokens, before corrections and the usage log.
FIRST_SCHEMA = """
CREATE TABLE users (
    id         uuid PRIMARY KEY DEFAULT uuidv7(),
    handle     text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE api_tokens (
    id           uuid PRIMARY KEY DEFAULT uuidv7(),
    user_id      uuid NOT NULL REFERENCES users (id),
    label        text NOT NULL,
    token_hash   text NOT NULL UNIQUE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at   timestamptz
);
CREATE FUNCTION ps_tags_text(tags text[]) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $$ SELECT array_to_string(tags, ' ') $$;
CREATE TABLE documents (
    id         uuid PRIMARY KEY DEFAULT uuidv7(),
    owner_id   uuid NOT NULL REFERENCES users (id),
    title      text NOT NULL,
    content    text NOT NULL,
    tags       text[] NOT NULL DEFAULT '{}',
    source     jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    search     tsvector GENERATED ALWAYS AS (
                   setweight(to_tsvector('english', title), 'A') ||
                   setweight(to_tsvector('english', ps_tags_text(tags)), 'B') ||
                   setweight(to_tsvector('english', content), 'C')
               ) STORED
);
CREATE INDEX documents_search_idx ON documents USING gin (search);
CREATE INDEX documents_owner_created_idx ON documents (owner_id, created_at DESC);
"""


# These tests make their own databases. Overriding conftest's session fixture keeps them from
# migrating the shared database (by default the developer's own `ps`).
@pytest.fixture(scope="session", autouse=True)
def schema():
    yield


@pytest.fixture(scope="module", autouse=True)
def drop_leftovers():
    yield
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        names = admin.execute("SELECT datname FROM pg_database WHERE datname LIKE %s", (PREFIX.replace("_", r"\_") + "%",)).fetchall()
        for (name,) in names:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@contextmanager
def fresh_database(suffix: str) -> Iterator[str]:
    """An empty database named ps_test_migrations_<suffix>, dropped afterwards."""
    name = f"{PREFIX}_{suffix}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {name}")
    try:
        yield make_conninfo(ADMIN_URL, dbname=name)
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def catalog(url: str) -> list[str]:
    with psycopg.connect(url, options=READ_ONLY) as conn:
        return [row[0] for row in conn.execute(CATALOG).fetchall()]


def table_contents(url: str) -> dict[str, tuple[int, str]]:
    """Each table's row count and a hash of every row, to show data is untouched."""
    with psycopg.connect(url, options=READ_ONLY) as conn:
        return {
            table: conn.execute(f"SELECT count(*), md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) FROM {table} t").fetchone()
            for table in sorted(TABLES)
        }


@pytest.fixture(scope="module")
def reference() -> list[str]:
    """The catalog of a freshly migrated database: what every install must end up with."""
    with fresh_database("reference") as url:
        db.migrate(url)
        return catalog(url)


# --- Tests ---------------------------------------------------------------------------------------


def test_a_fresh_database_gets_every_table_and_index(reference):
    tables = {line.split()[1] for line in reference if line.startswith("relation ") and "kind=r" in line}
    indexes = {line.split()[1] for line in reference if line.startswith("index ")}
    assert tables == TABLES
    assert indexes >= INDEXES
    assert all("valid=true" in line for line in reference if line.startswith("index "))
    assert any(line.startswith("function ps_tags_text(text[])") for line in reference)


def test_migrating_again_changes_nothing(reference):
    with fresh_database("rerun") as url:
        db.migrate(url)
        first = catalog(url)
        db.migrate(url)
        db.migrate(url)
        assert catalog(url) == first == reference


def test_no_index_is_created_twice(reference):
    # "index <name> valid=true CREATE INDEX <name> ON public.t USING btree (a)", without the names
    definitions = [re.sub(r" INDEX \S+ ON ", " INDEX ON ", line.split(" ", 3)[3]) for line in reference if line.startswith("index ")]
    assert len(definitions) == len(set(definitions)), "two indexes with the same definition"


def test_five_processes_migrating_at_once_all_succeed(reference):
    script = "import sys; from priorset import db; db.migrate(sys.argv[1])"
    with fresh_database("concurrent") as url:
        # Hold the migration lock until all five are queued behind it, so they really start together.
        with psycopg.connect(url, autocommit=True) as holder:
            holder.execute("SELECT pg_advisory_lock(%s)", (db._MIGRATION_LOCK,))
            processes = [
                subprocess.Popen([sys.executable, "-c", script, url], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                for _ in range(5)
            ]
            deadline = time.monotonic() + 30
            waiting = 0
            while waiting < 5 and time.monotonic() < deadline:
                time.sleep(0.05)
                waiting = holder.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = %s AND NOT granted",
                    (db._MIGRATION_LOCK,),
                ).fetchone()[0]
            holder.execute("SELECT pg_advisory_unlock(%s)", (db._MIGRATION_LOCK,))
        results = [(process.wait(timeout=60), process.stdout.read()) for process in processes]
        assert waiting == 5, "the five processes never queued together"
        assert [code for code, _ in results] == [0] * 5, "\n".join(output for _, output in results)
        assert catalog(url) == reference


async def _fill(url: str) -> dict[str, str]:
    """A user with two tokens, a note and its correction, and usage events, written by the real code."""
    async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
        token = await auth.create_token(conn, "alex", "codex")
        await auth.create_token(conn, "alex", "cursor")
        caller = await auth.caller_for_token(conn, token)
        first = await store.publish(conn, caller, title="Pool exhausted under load", content="Release before awaiting.", tags=["postgres"])
        second = await store.publish(conn, caller, title="Pool exhausted under load", content="Release the connection first.",
                                     tags=["postgres", "pooling"], replaces=first["id"])
        search = Event(interface="mcp", operation="ps_search", action="search", input={"query": "pool"}, detail={"ranker": store.RANKER},
                       documents=[DocumentRef(store.parse_id(second["id"]), Role.SHOWN, 1, 0.5)])
        search.identify(caller)
        await events.write(conn, search)
        await events.register_surface(conn, "abc123", "instructions", [{"name": "ps_search"}])
        await conn.commit()
    return {"token": token, "first": first["id"], "second": second["id"]}


async def test_data_survives_migrating_again(reference):
    with fresh_database("data") as url:
        db.migrate(url)
        saved = await _fill(url)
        before = table_contents(url)
        db.migrate(url)
        db.migrate(url)
        assert table_contents(url) == before
        assert all(count > 0 for count, _ in before.values())
        assert catalog(url) == reference

        async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
            caller = await auth.caller_for_token(conn, saved["token"])
            assert caller is not None and caller.client == "codex"
            found = await store.search(conn, caller, "pool connection")
            assert [card["id"] for card in found] == [saved["second"]]  # the correction, not the old version
            assert (await store.get(conn, caller, saved["first"]))["replaced_by"] == store.cite_as(saved["second"])


async def test_an_install_on_the_first_schema_upgrades_to_match_a_fresh_one(reference):
    with fresh_database("upgrade") as url:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(FIRST_SCHEMA)
            user = conn.execute("INSERT INTO users (handle) VALUES ('alex') RETURNING id").fetchone()[0]
            conn.execute("INSERT INTO documents (owner_id, title, content, tags) VALUES (%s, 'Old note', 'Saved before corrections.', '{ci}')", (user,))
        db.migrate(url)
        assert catalog(url) == reference
        db.migrate(url)
        assert catalog(url) == reference

        async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
            token = await auth.create_token(conn, "alex", "codex")
            caller = await auth.caller_for_token(conn, token)
            [old] = await store.search(conn, caller, "corrections")
            corrected = await store.publish(conn, caller, title="Old note", content="Corrected.", replaces=old["id"])
            assert corrected["replaces"] == store.cite_as(old["id"])


def test_the_dev_database_matches_a_fresh_one(reference):
    """An install created by an earlier schema and migrated forward must look exactly like a fresh one.

    Reads DRIFT_DATABASE_URL (default: the shared test database) through a read-only connection.
    """
    url = os.environ.get("DRIFT_DATABASE_URL", ADMIN_URL)
    try:
        with psycopg.connect(url, options=READ_ONLY, connect_timeout=3) as conn:
            migrated = conn.execute("SELECT to_regclass('public.documents') IS NOT NULL").fetchone()[0]
    except psycopg.OperationalError as error:
        pytest.skip(f"no database to compare: {error}")
    if not migrated:
        pytest.skip("the database hasn't been migrated yet")
    upgraded = catalog(url)
    missing = sorted(set(reference) - set(upgraded))
    extra = sorted(set(upgraded) - set(reference))
    assert (missing, extra) == ([], []), f"missing from the upgraded install: {missing}\nonly in the upgraded install: {extra}"
