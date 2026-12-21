"""The notes browser: a web app for the person who runs this installation, on the same port as MCP.

The pages are one static app (web/index.html, app.js, app.css) over a small JSON API under /api.
It is for this computer only. A request must name localhost (or PS_PUBLIC_URL's host) as its
Host, which stops other websites reaching it through DNS rebinding. A request that changes
anything must also carry an X-Priorset header, which a page on another origin can't send
without a CORS preflight that this app never answers.

Agent activity comes from the usage log, and analytics count MCP requests only. The browser's
own requests are logged too, with interface "web", and are never counted as agent activity.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import psycopg
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from priorset import __version__, auth, db, events, store
from priorset.events import Outcome, Role

logger = logging.getLogger("priorset.web")

STATIC_DIR = Path(__file__).parent / "web"

# A note counts as found by a search when it is in the top three results.
FOUND_RANK = 3
TOOL_NAMES = {"claude-code": "Claude Code", "codex": "Codex", "cursor": "Cursor", "vscode": "VS Code"}
AGENT = "e.interface = 'mcp' AND e.outcome = 'ok'"
CURRENT = "NOT EXISTS (SELECT 1 FROM documents newer WHERE newer.replaces = d.id)"
RANGES = (7, 30, 90, 365)

# Every version of every note, with the newest version of its line (its head).
# Usage of an older version counts toward the note as it is now.
HEADS = """
heads AS (
    SELECT d.id AS doc, d.id AS head FROM documents d WHERE NOT EXISTS (SELECT 1 FROM documents n WHERE n.replaces = d.id)
    UNION ALL
    SELECT d.replaces, h.head FROM heads h JOIN documents d ON d.id = h.doc WHERE d.replaces IS NOT NULL
)"""

SECURITY_HEADERS = [
    (b"content-security-policy", b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
     b"img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
]


# --- Local only ------------------------------------------------------------------------------


def allowed_hosts() -> set[str]:
    hosts = {"localhost", "127.0.0.1", "::1"}
    public = urlsplit(os.environ.get("PS_PUBLIC_URL", "")).hostname
    if public:
        hosts.add(public)
    hosts |= {host.strip().lower() for host in os.environ.get("PS_ALLOWED_HOSTS", "").split(",") if host.strip()}
    return hosts


def _hostname(netloc: str) -> str | None:
    try:
        return urlsplit("//" + netloc).hostname
    except ValueError:
        return None


class LocalOnly:
    """Refuses requests that don't come from this computer's browser, and adds security headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {key.decode().lower(): value.decode() for key, value in scope["headers"]}
        allowed = allowed_hosts()
        if _hostname(headers.get("host", "")) not in allowed:
            response = JSON({"error": "Priorset only opens on the computer it runs on, at http://localhost."}, status_code=403)
            await response(scope, receive, send)
            return
        if scope["method"] not in ("GET", "HEAD"):
            origin = headers.get("origin")
            cross_site = headers.get("sec-fetch-site") not in (None, "same-origin", "none")
            if headers.get("x-priorset") != "1" or cross_site or (origin and _hostname(urlsplit(origin).netloc) not in allowed):
                response = JSON({"error": "Changes can only be made from the Priorset page itself."}, status_code=403)
                await response(scope, receive, send)
                return

        async def send_secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + SECURITY_HEADERS
            await send(message)

        await self.app(scope, receive, send_secured)


# --- Responses and the usage log -------------------------------------------------------------


def _default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


class JSON(JSONResponse):
    def render(self, content: Any) -> bytes:
        return json.dumps(content, default=_default, ensure_ascii=False, separators=(",", ":")).encode()


class Problem(Exception):
    def __init__(self, status: int, message: str, outcome: Outcome) -> None:
        super().__init__(message)
        self.status, self.message, self.outcome = status, message, outcome


Handler = Callable[[Request, psycopg.AsyncConnection], Awaitable[Any]]


def endpoint(operation: str, action: str, *, logged: bool = True) -> Callable[[Handler], Callable[[Request], Awaitable[Response]]]:
    """An API endpoint: a database connection, a JSON reply, and one usage event per request."""

    def wrap(handler: Handler) -> Callable[[Request], Awaitable[Response]]:
        async def run(request: Request) -> Response:
            event = events.Event(
                interface="web",
                operation=operation,
                action=action,
                user_agent=request.headers.get("user-agent"),
                ip=events.parse_ip(request.client.host if request.client else None),
                input={**request.query_params, **request.path_params},
            )
            started = time.perf_counter()
            status, body = 200, None
            with events.activate(event):
                try:
                    async with db.connection() as conn:
                        body = await handler(request, conn)
                except Problem as problem:
                    event.fail(problem.outcome, problem.message)
                    status, body = problem.status, {"error": problem.message}
                except (psycopg.DataError, UnicodeEncodeError) as error:
                    event.fail(Outcome.INVALID, f"{type(error).__name__}: {error}")
                    status, body = 400, {"error": "Priorset can't use that input: it has characters the database can't store."}
                except psycopg.OperationalError as error:
                    logger.exception("%s couldn't reach the database", operation)
                    event.fail(Outcome.ERROR, f"{type(error).__name__}: {error}")
                    status, body = 503, {"error": db.UNAVAILABLE}
                except Exception as error:
                    logger.exception("%s failed", operation)
                    event.fail(Outcome.ERROR, f"{type(error).__name__}: {error}")
                    status, body = 500, {"error": "Something went wrong on the server. Details are in its log."}
            if logged:
                event.duration_ms = round((time.perf_counter() - started) * 1000, 2)
                await events.record(event)
            return JSON(body, status_code=status, headers={"cache-control": "no-store"})

        return run

    return wrap


# --- Shared pieces ---------------------------------------------------------------------------


async def _timezone(conn: psycopg.AsyncConnection, request: Request) -> str:
    """The browser's time zone, if Postgres knows it; else UTC."""
    name = request.query_params.get("tz", "")
    if name and len(name) < 64:
        cur = await conn.execute("SELECT 1 FROM pg_timezone_names WHERE name = %s", (name,))
        if await cur.fetchone():
            return name
    return "UTC"


async def _today(conn: psycopg.AsyncConnection, tz: str) -> date:
    cur = await conn.execute("SELECT (now() AT TIME ZONE %s)::date AS today", (tz,))
    return (await cur.fetchone())["today"]


async def _search_days(conn: psycopg.AsyncConnection, tz: str, since: date) -> dict[date, dict[str, int]]:
    """Agent searches per local day since `since`, and how many found at least one note."""
    cur = await conn.execute(
        f"""
        SELECT (e.occurred_at AT TIME ZONE %(tz)s)::date AS day, count(*) AS searches,
               count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM event_documents ed WHERE ed.event_id = e.id AND ed.role = 'shown'
               )) AS found
        FROM events e
        WHERE {AGENT} AND e.action = 'search' AND (e.occurred_at AT TIME ZONE %(tz)s)::date >= %(since)s
        GROUP BY 1
        """,
        {"tz": tz, "since": since},
    )
    return {row["day"]: {"searches": row["searches"], "found": row["found"]} for row in await cur.fetchall()}


def streaks(days: set[date], today: date) -> tuple[int, int]:
    """The current run of days in `days` (ending today, or yesterday if today has none yet) and the longest run."""
    current, day = 0, today if today in days else today - timedelta(days=1)
    while day in days:
        current, day = current + 1, day - timedelta(days=1)
    longest = run = 0
    previous: date | None = None
    for day in sorted(days):
        run = run + 1 if previous is not None and day - previous == timedelta(days=1) else 1
        longest, previous = max(longest, run), day
    return current, longest


def tool_name(label: str | None) -> str:
    if not label:
        return "Unknown tool"
    return TOOL_NAMES.get(label, label)


_MARKDOWN = re.compile(r"`{1,3}|\*\*|__|^#+\s*|^\s*[-*+]\s+|^\s*\d+\.\s+|\[([^\]]*)\]\([^)]*\)", re.MULTILINE)


def summary(content: str, limit: int = 180) -> str:
    """The first sentence or so of a note, as plain text."""
    for block in re.split(r"\n\s*\n", content):
        if block.strip().startswith("#") and "\n" not in block.strip():
            continue  # a heading on its own
        text = " ".join(_MARKDOWN.sub(lambda m: m.group(1) or "", block).split())
        if text:
            return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
    return ""


async def _notes(conn: psycopg.AsyncConnection, *, where: str = "", params: dict[str, Any] | None = None,
                 order: str = "d.created_at DESC, d.id DESC", limit: int = 200, query: str | None = None) -> list[dict[str, Any]]:
    """Current notes as list items, with how often agents found each (all versions counted)."""
    params = dict(params or {}, limit=limit, found_rank=FOUND_RANK)
    search_cte, search_join = "", ""
    if query:
        params["query"] = query
        search_cte = f", q AS (SELECT {store._ANY_WORD_QUERY} AS tsq)"
        search_join = ", q"
        where += " AND d.search @@ q.tsq"
        order = "ts_rank(d.search, q.tsq) DESC, d.created_at DESC"
    cur = await conn.execute(
        f"""
        WITH RECURSIVE {HEADS},
        found AS (
            SELECT h.head, count(DISTINCT ed.event_id) AS found, max(e.occurred_at) AS last_found
            FROM event_documents ed JOIN events e ON e.id = ed.event_id JOIN heads h ON h.doc = ed.document_id
            WHERE {AGENT} AND e.action = 'search' AND ed.role = 'shown' AND ed.rank <= %(found_rank)s
            GROUP BY h.head
        ),
        versions AS (SELECT head, count(*) AS versions FROM heads GROUP BY head){search_cte}
        SELECT d.id, d.title, d.tags, d.source, d.created_at, d.replaces, u.handle AS owner,
               left(d.content, 2000) AS opening, coalesce(f.found, 0) AS found, f.last_found,
               coalesce(v.versions, 1) AS versions
        FROM documents d JOIN users u ON u.id = d.owner_id
        LEFT JOIN found f ON f.head = d.id LEFT JOIN versions v ON v.head = d.id{search_join}
        WHERE {CURRENT} {where}
        ORDER BY {order}
        LIMIT %(limit)s
        """,
        params,
    )
    return [
        {
            "id": str(row["id"]),
            "cite_as": store.cite_as(row["id"]),
            "title": row["title"],
            "summary": summary(row["opening"]),
            "tags": row["tags"],
            "tool": tool_name(row["source"].get("client")),
            "created_at": row["created_at"],
            "found": row["found"],
            "last_found": row["last_found"],
            "versions": row["versions"],
            "owner": row["owner"],
        }
        for row in await cur.fetchall()
    ]


# --- Home ------------------------------------------------------------------------------------


@endpoint("GET /api/status", "status", logged=False)
async def status(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    cur = await conn.execute(f"SELECT count(*) AS notes FROM documents d WHERE {CURRENT}")
    notes = (await cur.fetchone())["notes"]
    return {"version": __version__, "notes": notes}


@endpoint("GET /api/home", "view")
async def home(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    tz = await _timezone(conn, request)
    today = await _today(conn, tz)
    days = await _search_days(conn, tz, today - timedelta(days=400))
    found_on = {day for day, counts in days.items() if counts["found"]}
    current_streak, longest_streak = streaks(found_on, today)

    def found_between(first: int, last: int) -> int:
        return sum(days.get(today - timedelta(days=back), {}).get("found", 0) for back in range(first, last + 1))

    week = [
        {"date": today - timedelta(days=back), "found": days.get(today - timedelta(days=back), {}).get("found", 0)}
        for back in range(6, -1, -1)
    ]
    last_90 = [counts for day, counts in days.items() if day > today - timedelta(days=90)]

    topics = await _topics(conn, since=None)
    groups = await _grouping(conn, topics)
    for topic in topics:
        topic["group"] = groups.get(topic["tag"], 3)

    cur = await conn.execute(
        f"""
        SELECT count(*) FILTER (WHERE {CURRENT}) AS notes,
               count(*) FILTER (WHERE d.created_at >= now() - interval '7 days') AS saved_week,
               count(*) FILTER (WHERE {CURRENT} AND d.replaces IS NOT NULL) AS corrected
        FROM documents d
        """
    )
    totals = await cur.fetchone()

    return {
        "today": today,
        "found_week": found_between(0, 6),
        "found_last_week": found_between(7, 13),
        "week": week,
        "notes": totals["notes"],
        "saved_week": totals["saved_week"],
        "corrected": totals["corrected"],
        "searches_90": sum(counts["searches"] for counts in last_90),
        "found_90": sum(counts["found"] for counts in last_90),
        "streak": current_streak,
        "longest_streak": longest_streak,
        "streak_week": [
            {"date": today - timedelta(days=back), "on": (today - timedelta(days=back)) in found_on} for back in range(6, -1, -1)
        ],
        "recent": await _notes(conn, limit=5),
        "topics": topics[:12],
        "tag_groups": groups,
        "feed": await _feed(conn, limit=6),
    }


async def _feed(conn: psycopg.AsyncConnection, limit: int) -> list[dict[str, Any]]:
    """The latest things agents did: searches, opened notes and saves."""
    cur = await conn.execute(
        f"""
        SELECT e.occurred_at, e.client, e.action, e.input->>'query' AS query, e.input->>'replaces' AS replaces,
               (SELECT count(*) FROM event_documents ed WHERE ed.event_id = e.id AND ed.role = 'shown') AS shown,
               (SELECT json_build_object('id', d.id, 'title', d.title)
                FROM event_documents ed JOIN documents d ON d.id = ed.document_id
                WHERE ed.event_id = e.id AND ed.role IN ('opened', 'created') LIMIT 1) AS note
        FROM events e
        WHERE {AGENT} AND e.action IN ('search', 'get', 'publish')
        ORDER BY e.id DESC
        LIMIT %(limit)s
        """,
        {"limit": limit},
    )
    feed = []
    for row in await cur.fetchall():
        item = {"when": row["occurred_at"], "tool": tool_name(row["client"]), "action": row["action"]}
        if row["action"] == "search":
            item.update(query=row["query"] or "", found=row["shown"])
        elif row["note"]:
            item.update(note=row["note"], corrected=bool(row["replaces"]))
        else:
            item.update(note={"id": None, "title": "a note that has since been deleted"})
        feed.append(item)
    return feed


# --- Notes -----------------------------------------------------------------------------------


@endpoint("GET /api/notes", "list")
async def notes(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    query = store.searchable(request.query_params.get("q", "")).strip()[:500]
    tag = store.searchable(request.query_params.get("tag", "")).strip().lstrip("#").lower()[:100]
    where, params = "", {}
    if tag:
        where, params = " AND %(tag)s = ANY(d.tags)", {"tag": tag}
    items = await _notes(conn, where=where, params=params, query=query or None, limit=500)
    if query:  # a search from the browser: log what it showed, as for an agent's search
        events.current().action = "search"
        for rank, item in enumerate(items[:20], start=1):
            events.touch(UUID(item["id"]), Role.SHOWN, rank=rank)
    else:  # browsing the list: log how many it showed, without counting each note as found
        events.current().detail["listed"] = len(items)
    return {"notes": items, "tag_groups": await _grouping(conn, await _topics(conn, since=None))}


@endpoint("GET /api/notes/{id}", "get")
async def note(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    doc_id = store.parse_id(request.path_params["id"])
    row = None
    if doc_id is not None:
        cur = await conn.execute(
            """
            SELECT d.id, d.title, d.content, d.tags, d.source, d.created_at, d.replaces, u.handle AS owner,
                   (SELECT n.id FROM documents n WHERE n.replaces = d.id) AS replaced_by
            FROM documents d JOIN users u ON u.id = d.owner_id
            WHERE d.id = %s
            """,
            (doc_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise Problem(404, "This note doesn't exist. It may have been deleted.", Outcome.NOT_FOUND)
    events.touch(row["id"], Role.OPENED)

    cur = await conn.execute(
        """
        WITH RECURSIVE chain AS (
            SELECT d.id, d.replaces FROM documents d WHERE d.id = %(id)s
            UNION
            SELECT d.id, d.replaces FROM documents d JOIN chain c ON d.replaces = c.id OR d.id = c.replaces
        )
        SELECT d.id, d.title, d.created_at, d.source FROM documents d WHERE d.id IN (SELECT id FROM chain)
        ORDER BY d.created_at, d.id
        """,
        {"id": row["id"]},
    )
    chain = await cur.fetchall()
    ids = [version["id"] for version in chain]

    cur = await conn.execute(
        f"""
        SELECT e.occurred_at, e.client, e.action, ed.role, ed.rank, e.input->>'query' AS query, ed.document_id
        FROM event_documents ed JOIN events e ON e.id = ed.event_id
        WHERE ed.document_id = ANY(%(ids)s) AND {AGENT}
          AND ((e.action = 'search' AND ed.role = 'shown' AND ed.rank <= %(found_rank)s) OR (e.action = 'get' AND ed.role = 'opened'))
        ORDER BY e.id DESC
        """,
        {"ids": ids, "found_rank": FOUND_RANK},
    )
    usage = await cur.fetchall()
    return {
        "id": str(row["id"]),
        "cite_as": store.cite_as(row["id"]),
        "title": row["title"],
        "content": row["content"],
        "tags": row["tags"],
        "owner": row["owner"],
        "tool": tool_name(row["source"].get("client")),
        "repo": row["source"].get("repo"),
        "path": row["source"].get("path"),
        "url": row["source"].get("url"),
        "created_at": row["created_at"],
        "replaced_by": store.cite_as(row["replaced_by"]) if row["replaced_by"] else None,
        "versions": [
            {"id": str(version["id"]), "title": version["title"], "created_at": version["created_at"],
             "tool": tool_name(version["source"].get("client")), "current": version["id"] == row["id"]}
            for version in chain
        ],
        "found": sum(1 for use in usage if use["action"] == "search"),
        "opened": sum(1 for use in usage if use["action"] == "get"),
        "usage": [
            {"when": use["occurred_at"], "tool": tool_name(use["client"]), "action": use["action"], "rank": use["rank"],
             "query": use["query"], "older_version": use["document_id"] != row["id"]}
            for use in usage[:40]
        ],
    }


@endpoint("DELETE /api/notes/{id}", "delete")
async def delete_note(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    deleted = await store.delete(conn, None, request.path_params["id"])
    if not deleted:
        raise Problem(404, "This note doesn't exist. It may have been deleted already.", Outcome.NOT_FOUND)
    return {"deleted": deleted}


# --- Analytics -------------------------------------------------------------------------------


async def _topics(conn: psycopg.AsyncConnection, since: date | None, tz: str = "UTC") -> list[dict[str, Any]]:
    """Each tag on current notes: how many notes have it, and how often agents found them."""
    cur = await conn.execute(
        f"""
        WITH RECURSIVE {HEADS},
        found AS (
            SELECT h.head, ed.event_id, e.occurred_at
            FROM event_documents ed JOIN events e ON e.id = ed.event_id JOIN heads h ON h.doc = ed.document_id
            WHERE {AGENT} AND e.action = 'search' AND ed.role = 'shown' AND ed.rank <= %(found_rank)s
              AND (%(since)s::date IS NULL OR (e.occurred_at AT TIME ZONE %(tz)s)::date >= %(since)s::date)
        )
        SELECT tag, count(DISTINCT d.id) AS notes, count(DISTINCT f.event_id) AS found, max(f.occurred_at) AS last_found
        FROM documents d CROSS JOIN LATERAL unnest(d.tags) AS tag LEFT JOIN found f ON f.head = d.id
        WHERE {CURRENT}
        GROUP BY tag
        ORDER BY found DESC, notes DESC, tag
        """,
        {"since": since, "tz": tz, "found_rank": FOUND_RANK},
    )
    return await cur.fetchall()


def group_topics(note_tags: list[list[str]], topics: list[dict[str, Any]], *, groups: int = 3, limit: int = 40) -> dict[str, int]:
    """Gather tags that sit on the same notes into `groups` groups; the rest go to group `groups` (Other).

    Tags are nodes, and two tags on one note are linked. Greedy modularity merging
    (Clauset, Newman and Moore) joins communities while the join makes them tighter than chance,
    so each community is a topic area. The communities whose notes agents found most become
    the groups, and their colors.
    """
    tags = [topic["tag"] for topic in topics[:limit]]
    weight = {topic["tag"]: topic["found"] * 10 + topic["notes"] for topic in topics}
    known = set(tags)
    link: dict[tuple[str, str], float] = defaultdict(float)
    for tags_of_note in note_tags:
        on_note = sorted(set(tags_of_note) & known)
        for i, a in enumerate(on_note):
            for b in on_note[i + 1:]:
                link[a, b] += 1 / (len(on_note) - 1)  # each note adds the same weight to each of its tags
    total = sum(link.values())

    community = {tag: index for index, tag in enumerate(tags)}
    members = {index: {tag} for index, tag in enumerate(tags)}
    degree = defaultdict(float)
    for (a, b), w in link.items():
        degree[a] += w
        degree[b] += w
    strength = {index: degree[tag] for index, tag in enumerate(tags)}
    while total:
        between: dict[tuple[int, int], float] = defaultdict(float)
        for (a, b), w in link.items():
            x, y = sorted((community[a], community[b]))
            if x != y:
                between[x, y] += w
        gains = {pair: w / total - strength[pair[0]] * strength[pair[1]] / (2 * total * total) for pair, w in between.items()}
        if not gains or max(gains.values()) <= 0:
            break
        x, y = max(gains, key=lambda pair: (gains[pair], -pair[0], -pair[1]))
        for tag in members[y]:
            community[tag] = x
        members[x] |= members.pop(y)
        strength[x] += strength.pop(y)

    # A topic area beats a lone tag; among those, the one agents found most comes first.
    ranked = sorted(members.values(), key=lambda group: (len(group) < 2, -sum(weight[tag] for tag in group), min(group)))
    group_of = {tag: index for index, group in enumerate(ranked[:groups]) for tag in group}
    return {topic["tag"]: group_of.get(topic["tag"], groups) for topic in topics}


async def _grouping(conn: psycopg.AsyncConnection, topics: list[dict[str, Any]]) -> dict[str, int]:
    cur = await conn.execute(f"SELECT d.tags FROM documents d WHERE {CURRENT}")
    return group_topics([row["tags"] for row in await cur.fetchall()], topics)


STOP_WORDS = frozenset(
    "a an and are as at be but by can cannot could did do does doesn't don't for from get gets got has have how i if in "
    "into is isn't it its my no not of on or our should so than that the their then there this to too use used using "
    "was we were what when where which while why will with without won't you your error errors issue issues fix fixed "
    "failing fails failed problem about after again against all also always any before behind between both during each "
    "just more most only other over same some still then under via new old one two first last next".split()
)
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]*[A-Za-z0-9]|[A-Za-z0-9]")


def search_words(searches: list[tuple[str, bool]], limit: int = 30) -> list[dict[str, Any]]:
    """The words agents search with most: in how many searches each appears, and how many of those found a note."""
    counts: Counter[str] = Counter()
    hits: Counter[str] = Counter()
    spelling: dict[str, Counter[str]] = defaultdict(Counter)
    for query, found in searches:
        seen: dict[str, None] = {}  # ordered, so ties keep a stable order between runs
        for word in _WORD.findall(query or ""):
            key = word.lower().strip(".:/")
            if key in STOP_WORDS or (len(key) < 3 and not any(c.isdigit() for c in key)) or key.isdigit():
                continue
            spelling[key][word] += 1
            seen[key] = None
        for key in seen:
            counts[key] += 1
            hits[key] += int(found)
    return [
        {"word": spelling[key].most_common(1)[0][0], "key": key, "searches": count, "found": hits[key]}
        for key, count in counts.most_common(limit)
    ]


@endpoint("GET /api/analytics", "view")
async def analytics(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    tz = await _timezone(conn, request)
    today = await _today(conn, tz)
    try:
        days = int(request.query_params.get("days", "90"))
    except ValueError:
        days = 90
    days = days if days in RANGES else 90
    since = today - timedelta(days=days - 1)
    params = {"tz": tz, "since": since}
    in_range = "(e.occurred_at AT TIME ZONE %(tz)s)::date >= %(since)s"

    cur = await conn.execute(
        f"""
        SELECT e.client,
               count(*) FILTER (WHERE e.action = 'search') AS searches,
               count(*) FILTER (WHERE e.action = 'search' AND EXISTS (
                   SELECT 1 FROM event_documents ed WHERE ed.event_id = e.id AND ed.role = 'shown')) AS found,
               count(*) FILTER (WHERE e.action = 'get') AS opened,
               count(*) FILTER (WHERE e.action = 'publish') AS saved,
               count(*) FILTER (WHERE e.action = 'publish' AND e.input->>'replaces' IS NOT NULL) AS corrected
        FROM events e
        WHERE {AGENT} AND {in_range} AND e.action IN ('search', 'get', 'publish')
        GROUP BY e.client
        ORDER BY searches DESC, opened DESC
        """,
        params,
    )
    by_tool = [{"tool": tool_name(row.pop("client")), **row} for row in await cur.fetchall()]
    totals = {key: sum(row[key] for row in by_tool) for key in ("searches", "found", "opened", "saved", "corrected")}

    cur = await conn.execute(
        f"""
        SELECT d.source->>'client' AS saved_in, e.client AS opened_from, count(*) AS opens
        FROM events e
        JOIN event_documents ed ON ed.event_id = e.id AND ed.role = 'opened'
        JOIN documents d ON d.id = ed.document_id
        WHERE {AGENT} AND e.action = 'get' AND {in_range}
        GROUP BY 1, 2
        ORDER BY opens DESC
        """,
        params,
    )
    flows = [{"from": tool_name(row["saved_in"]), "to": tool_name(row["opened_from"]), "opens": row["opens"]} for row in await cur.fetchall()]

    cur = await conn.execute(
        f"""
        SELECT extract(hour FROM e.occurred_at AT TIME ZONE %(tz)s)::int AS hour, count(*) AS searches
        FROM events e WHERE {AGENT} AND e.action = 'search' AND {in_range}
        GROUP BY 1
        """,
        params,
    )
    hours = [0] * 24
    for row in await cur.fetchall():
        hours[row["hour"]] = row["searches"]

    cur = await conn.execute(
        f"""
        SELECT e.input->>'query' AS query,
               EXISTS (SELECT 1 FROM event_documents ed WHERE ed.event_id = e.id AND ed.role = 'shown') AS found
        FROM events e WHERE {AGENT} AND e.action = 'search' AND {in_range}
        ORDER BY e.id DESC
        LIMIT 20000
        """,
        params,
    )
    words = search_words([(row["query"] or "", row["found"]) for row in await cur.fetchall()])

    # Groups come from all time, so a tag keeps its color whatever the range.
    group_of = await _grouping(conn, await _topics(conn, since=None))
    topics = await _topics(conn, since, tz)
    for topic in topics:
        topic["group"] = group_of.get(topic["tag"], 3)

    # The calendar always shows the last 13 weeks, Sunday to Saturday.
    first_day = today - timedelta(days=(today.weekday() + 1) % 7) - timedelta(weeks=12)
    calendar = await _search_days(conn, tz, first_day)

    return {
        "days": days,
        "since": since,
        "today": today,
        "totals": {**totals, "cross_tool_opens": sum(flow["opens"] for flow in flows if flow["from"] != flow["to"])},
        "by_tool": by_tool,
        "flows": flows,
        "hours": hours,
        "words": words,
        "topics": topics,
        "tag_groups": group_of,
        "calendar": {
            "start": first_day,
            "days": [calendar.get(first_day + timedelta(days=offset), {}).get("found", 0)
                     for offset in range((today - first_day).days + 1)],
        },
    }


# --- Connect tools ---------------------------------------------------------------------------


def _mcp_url(request: Request) -> str:
    return os.environ.get("PS_PUBLIC_URL") or f"{request.url.scheme}://{request.headers.get('host', 'localhost:8080')}/mcp"


async def _tokens(conn: psycopg.AsyncConnection) -> list[dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT t.id, t.label, t.created_at, t.last_used_at, u.handle
        FROM api_tokens t JOIN users u ON u.id = t.user_id
        WHERE t.revoked_at IS NULL
        ORDER BY t.created_at, t.id
        """
    )
    return [{**row, "id": str(row["id"]), "tool": tool_name(row["label"])} for row in await cur.fetchall()]


@endpoint("GET /api/tools", "view")
async def tools(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    return {"url": _mcp_url(request), "tokens": await _tokens(conn), "known": TOOL_NAMES}


@endpoint("POST /api/tokens", "create_token")
async def create_token(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    data = await request.body()
    if len(data) > 4096:  # a tool name needs a few bytes
        raise Problem(413, "That request is too large.", Outcome.INVALID)
    try:
        body = json.loads(data or b"{}")
    except (ValueError, RecursionError):
        body = {}
    raw = body.get("label") if isinstance(body, dict) else None
    label = re.sub(r"[^a-z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-")[:40]
    events.current().input = {"label": label}
    if not label:
        raise Problem(400, "Give the tool a name, such as cursor.", Outcome.INVALID)
    token = await auth.create_token(conn, await auth.owner_handle(conn), label)
    cur = await conn.execute("SELECT id, user_id FROM api_tokens WHERE token_hash = %s", (auth.hash_token(token),))
    created = await cur.fetchone()
    event = events.current()
    event.user_id, event.token_id, event.client = created["user_id"], created["id"], label
    return {"id": str(created["id"]), "label": label, "tool": tool_name(label), "token": token, "url": _mcp_url(request)}


@endpoint("POST /api/tokens/{id}/revoke", "revoke_token")
async def revoke_token(request: Request, conn: psycopg.AsyncConnection) -> dict[str, Any]:
    try:
        token_id = UUID(request.path_params["id"])
    except ValueError:
        token_id = None
    row = None
    if token_id is not None:
        cur = await conn.execute(
            "UPDATE api_tokens SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL RETURNING id, user_id, label",
            (token_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise Problem(404, "That token doesn't exist or was already revoked.", Outcome.NOT_FOUND)
    event = events.current()
    event.user_id, event.token_id, event.client = row["user_id"], row["id"], row["label"]
    return {"revoked": str(row["id"])}


# --- Pages -----------------------------------------------------------------------------------


async def page(request: Request) -> Response:
    """Every page is the same app; it reads the address and draws the right one."""
    html = (STATIC_DIR / "index.html").read_text().replace("{{version}}", __version__)
    return HTMLResponse(html, headers={"cache-control": "no-cache"})


async def not_found(request: Request, exc: Exception) -> Response:
    if request.url.path.startswith("/api/"):
        return JSON({"error": "No such endpoint."}, status_code=404)
    return await page(request)


def create_web_app() -> ASGIApp:
    routes = [
        Route("/api/status", status),
        Route("/api/home", home),
        Route("/api/notes", notes),
        Route("/api/notes/{id}", note, methods=["GET"]),
        Route("/api/notes/{id}", delete_note, methods=["DELETE"]),
        Route("/api/analytics", analytics),
        Route("/api/tools", tools),
        Route("/api/tokens", create_token, methods=["POST"]),
        Route("/api/tokens/{id}/revoke", revoke_token, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=STATIC_DIR)),
        Route("/", page),
        Route("/notes", page),
        Route("/notes/{id}", page),
        Route("/analytics", page),
        Route("/connect", page),
    ]
    app = Starlette(routes=routes, exception_handlers={404: not_found})
    return LocalOnly(app)
