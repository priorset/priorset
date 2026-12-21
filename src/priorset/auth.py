"""Tokens. Every request carries one, and each token belongs to exactly one user."""

import hashlib
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

import psycopg

TOKEN_PREFIX = "ps_"


@dataclass(frozen=True)
class Caller:
    """Who is making a request. Every core operation takes one."""

    user_id: UUID
    handle: str
    client: str  # the token's label, e.g. "claude-code"; saved as provenance
    token_id: UUID


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def bearer_token(headers: Mapping[str, str] | None) -> str | None:
    """The token from an `Authorization: Bearer ...` header, if there is one."""
    if not headers:
        return None
    value = headers.get("authorization") or headers.get("Authorization") or ""
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


async def caller_for_token(conn: psycopg.AsyncConnection, token: str, *, touch: bool = True) -> Caller | None:
    """The user a token belongs to, or None if it is unknown or revoked."""
    if touch:
        query = """
            UPDATE api_tokens t SET last_used_at = now()
            FROM users u
            WHERE t.token_hash = %s AND t.revoked_at IS NULL AND u.id = t.user_id
            RETURNING u.id AS user_id, u.handle, t.label, t.id AS token_id
        """
    else:
        query = """
            SELECT u.id AS user_id, u.handle, t.label, t.id AS token_id
            FROM api_tokens t JOIN users u ON u.id = t.user_id
            WHERE t.token_hash = %s AND t.revoked_at IS NULL
        """
    cur = await conn.execute(query, (hash_token(token),))
    row = await cur.fetchone()
    if row is None:
        return None
    return Caller(user_id=row["user_id"], handle=row["handle"], client=row["label"], token_id=row["token_id"])


async def owner_handle(conn: psycopg.AsyncConnection) -> str:
    """The person this Priorset belongs to. The free edition has one person, and every tool's token is theirs,
    so every tool sees the same notes. It is the first user, or PS_OWNER (default "me") before anyone has a token.
    The browser and the command line both make tokens for this person."""
    cur = await conn.execute("SELECT handle FROM users ORDER BY created_at, id LIMIT 1")
    row = await cur.fetchone()
    if row:
        return row["handle"] if isinstance(row, dict) else row[0]
    return os.environ.get("PS_OWNER") or "me"


async def create_token(conn: psycopg.AsyncConnection, handle: str, label: str) -> str:
    """Create a token for `handle`, creating the user if needed. Returns the token; only its hash is stored."""
    handle = handle.strip().lstrip("@").lower()
    if not handle:
        raise ValueError("handle is required")
    cur = await conn.execute(
        """
        INSERT INTO users (handle) VALUES (%s)
        ON CONFLICT (handle) DO UPDATE SET handle = EXCLUDED.handle
        RETURNING id
        """,
        (handle,),
    )
    user_id = (await cur.fetchone())["id"]
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    await conn.execute(
        "INSERT INTO api_tokens (user_id, label, token_hash) VALUES (%s, %s, %s)",
        (user_id, label, hash_token(token)),
    )
    return token
