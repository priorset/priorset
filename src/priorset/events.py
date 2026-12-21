"""The usage log: one row in `events` for every request, whatever its outcome.

Each request gets an Event. The interface adapter (server.py, for MCP) records who asked,
from which client, how long it took and how it ended. The core (store.py) records what it
touched: the documents it showed, opened or created, with rank and score. It does that
through the module-level `touch` and `note`, which act on the request's active event and do
nothing when there isn't one, so the core needs no logging plumbing.

The log records facts, not conclusions. Metrics, the usage graph and retrieval evaluation
are queries over it. Anything that can be recomputed later, such as a query's stemmed terms,
is left out; anything that can't, such as the rank and score a document got, is kept.

Two guarantees:
- Logging never changes a request's result. A write that fails goes to the process log as JSON.
- Tokens and document content are never logged. Content is reduced to its length and hash.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from priorset import __version__, db
from priorset.auth import Caller

logger = logging.getLogger("priorset.events")

MAX_TEXT = 10_000  # longest string kept from a request's input; longer ones are clipped and listed in detail.clipped
MAX_ERROR = 1_000
CONTENT_FIELDS = frozenset({"content"})  # input fields reduced to their length and hash
RESERVED_META_PREFIX = "io.modelcontextprotocol/"  # protocol keys; client info is kept in its own columns


class Outcome(StrEnum):
    OK = "ok"
    NOT_FOUND = "not_found"
    INVALID = "invalid"  # the request was malformed or broke a rule
    DENIED = "denied"  # no valid token
    CANCELLED = "cancelled"  # the client gave up or the user interrupted
    ERROR = "error"  # the server failed


class Role(StrEnum):
    """How a request touched a document: the edge types of the usage graph."""

    SHOWN = "shown"  # appeared in a result list, at a rank
    OPENED = "opened"  # read in full
    CREATED = "created"
    REPLACED = "replaced"  # a correction replaced it
    DELETED = "deleted"


@dataclass
class DocumentRef:
    document_id: UUID
    role: Role
    rank: int | None = None
    score: float | None = None


@dataclass
class Event:
    interface: str
    operation: str
    action: str
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    outcome: Outcome = Outcome.OK
    duration_ms: float | None = None
    user_id: UUID | None = None
    token_id: UUID | None = None
    client: str | None = None
    client_name: str | None = None
    client_version: str | None = None
    user_agent: str | None = None
    ip: str | None = None
    protocol_version: str | None = None
    request_id: str | None = None
    surface_hash: str | None = None
    response_chars: int | None = None
    input: dict[str, Any] = field(default_factory=dict)
    detail: dict[str, Any] = field(default_factory=dict)
    client_meta: dict[str, Any] = field(default_factory=dict)
    documents: list[DocumentRef] = field(default_factory=list)

    def identify(self, caller: Caller) -> None:
        self.user_id, self.token_id, self.client = caller.user_id, caller.token_id, caller.client

    def fail(self, outcome: Outcome, message: str) -> None:
        self.outcome = outcome
        self.detail["error"] = message[:MAX_ERROR]

    def to_json(self) -> str:
        return json.dumps(asdict(self), default=str)


# --- The active event: set by the interface adapter for the length of one request -----------

_active: ContextVar[Event | None] = ContextVar("priorset_event", default=None)


@contextmanager
def activate(event: Event) -> Iterator[Event]:
    token = _active.set(event)
    try:
        yield event
    finally:
        _active.reset(token)


def current() -> Event | None:
    return _active.get()


def touch(document_id: UUID, role: Role, *, rank: int | None = None, score: float | None = None) -> None:
    """Record that the active request touched a document."""
    if (event := _active.get()) is not None:
        event.documents.append(DocumentRef(document_id, role, rank, score))


def note(**detail: Any) -> None:
    """Add facts about what the server decided, such as which ranker it used."""
    if (event := _active.get()) is not None:
        event.detail.update(detail)


def fail(outcome: Outcome, message: str) -> None:
    """Record how the active request failed, before the adapter turns the failure into an error reply."""
    if (event := _active.get()) is not None:
        event.fail(outcome, message)


# --- What gets kept from a request -----------------------------------------------------------


def sanitize_input(params: Mapping[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """A request's arguments as they will be logged, and the paths of any strings that were clipped.

    Document content becomes {"chars", "sha256"}: the text is already in `documents` when the
    save succeeds, and stays out of the log when it doesn't. Protocol `_meta` is dropped here
    and kept, filtered, in client_meta.
    """
    clipped: list[str] = []

    def walk(value: Any, path: str) -> Any:
        if isinstance(value, Mapping):
            return {
                str(key): _summarize(item) if key in CONTENT_FIELDS and isinstance(item, str) else walk(item, _join(path, key))
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [walk(item, f"{path}[{index}]") for index, item in enumerate(value)]
        if isinstance(value, str) and len(value) > MAX_TEXT:
            clipped.append(path)
            return value[:MAX_TEXT]
        return value

    if not isinstance(params, Mapping):
        return {}, clipped
    return walk({key: value for key, value in params.items() if key != "_meta"}, ""), clipped


def client_meta(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """The client's own `_meta` keys, such as a tool-use id that ties a call to its conversation turn.

    Keeps up to 20 scalar values; protocol keys are left out.
    """
    kept: dict[str, Any] = {}
    for key, value in (meta or {}).items():
        if len(kept) == 20:
            break
        if not isinstance(key, str) or key.startswith(RESERVED_META_PREFIX) or key == "progressToken":
            continue
        if isinstance(value, str):
            kept[key[:100]] = value[:500]
        elif isinstance(value, (bool, int, float)):
            kept[key[:100]] = value
    return kept


def parse_ip(host: Any) -> str | None:
    try:
        return str(ipaddress.ip_address(host))
    except (TypeError, ValueError):
        return None


def surface_hash(instructions: str, tools: list[dict[str, Any]]) -> str:
    body = json.dumps({"instructions": instructions, "tools": tools}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def _summarize(text: str) -> dict[str, Any]:
    return {"chars": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}


def _join(path: str, key: Any) -> str:
    return f"{path}.{key}" if path else str(key)


# --- Storage ---------------------------------------------------------------------------------

_INSERT_EVENT = """
INSERT INTO events (
    occurred_at, duration_ms, interface, operation, action, outcome,
    user_id, token_id, client, client_name, client_version, user_agent, ip,
    protocol_version, request_id, server_version, surface_hash, response_chars,
    input, detail, client_meta
) VALUES (
    %(occurred_at)s, %(duration_ms)s, %(interface)s, %(operation)s, %(action)s, %(outcome)s,
    %(user_id)s, %(token_id)s, %(client)s, %(client_name)s, %(client_version)s, %(user_agent)s, %(ip)s,
    %(protocol_version)s, %(request_id)s, %(server_version)s, %(surface_hash)s, %(response_chars)s,
    %(input)s, %(detail)s, %(client_meta)s
)
RETURNING id
"""


async def write(conn: psycopg.AsyncConnection, event: Event) -> UUID:
    """Insert an event and its document edges on the given connection."""
    cur = await conn.execute(
        _INSERT_EVENT,
        {
            "occurred_at": event.occurred_at,
            "duration_ms": event.duration_ms,
            "interface": event.interface,
            "operation": event.operation,
            "action": event.action,
            "outcome": str(event.outcome),
            "user_id": event.user_id,
            "token_id": event.token_id,
            "client": event.client,
            "client_name": event.client_name,
            "client_version": event.client_version,
            "user_agent": event.user_agent,
            "ip": event.ip,
            "protocol_version": event.protocol_version,
            "request_id": event.request_id,
            "server_version": __version__,
            "surface_hash": event.surface_hash,
            "response_chars": event.response_chars,
            "input": Jsonb(event.input),
            "detail": Jsonb(event.detail),
            "client_meta": Jsonb(event.client_meta),
        },
    )
    event_id = (await cur.fetchone())["id"]
    if event.documents:
        async with conn.cursor() as edges:
            await edges.executemany(
                """
                INSERT INTO event_documents (event_id, document_id, role, rank, score)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                [(event_id, ref.document_id, str(ref.role), ref.rank, ref.score) for ref in event.documents],
            )
    return event_id


async def record(event: Event) -> None:
    """Save an event in its own transaction, so it's kept even when the request failed. Never raises."""
    try:
        async with db.connection() as conn:
            await write(conn, event)
    except Exception as error:
        logger.error("Usage event not saved (%s: %s). The event: %s", type(error).__name__, error, event.to_json())


async def register_surface(conn: psycopg.AsyncConnection, digest: str, instructions: str, tools: list[dict[str, Any]]) -> None:
    await conn.execute(
        "INSERT INTO agent_surfaces (hash, instructions, tools) VALUES (%s, %s, %s) ON CONFLICT (hash) DO NOTHING",
        (digest, instructions, Jsonb(tools)),
    )


async def recent(conn: psycopg.AsyncConnection, limit: int = 30) -> list[dict[str, Any]]:
    """The latest events, oldest first, each with the documents it touched."""
    cur = await conn.execute(
        """
        SELECT e.*, coalesce((
            SELECT json_agg(json_build_object(
                       'id', ed.document_id, 'role', ed.role, 'rank', ed.rank, 'score', ed.score, 'title', d.title
                   ) ORDER BY ed.role, ed.rank)
            FROM event_documents ed LEFT JOIN documents d ON d.id = ed.document_id
            WHERE ed.event_id = e.id
        ), '[]') AS documents
        FROM events e
        ORDER BY e.id DESC
        LIMIT %(limit)s
        """,
        {"limit": max(1, limit)},
    )
    rows = await cur.fetchall()
    rows.reverse()
    return rows
