"""Command line: `priorset serve`, `new-token`, `notes`, `delete` and `log`."""

import argparse
import asyncio
import json
import os
import re
import time
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict

from priorset import auth, db, events, store
from priorset.events import Outcome

SETUP = """\
Token for @{handle} ({label}). It is shown only once; Priorset stores just a hash.

    {token}

Claude Code:

    claude mcp add --transport http ps {url} --header "Authorization: Bearer {token}"

Codex (CLI, IDE extension or the ChatGPT desktop app): add this to ~/.codex/config.toml

    [mcp_servers.ps]
    url = "{url}"
    http_headers = {{ Authorization = "Bearer {token}" }}

Cursor (now Grok Build): add this to ~/.cursor/mcp.json

    {{
      "mcpServers": {{
        "ps": {{ "url": "{url}", "headers": {{ "Authorization": "Bearer {token}" }} }}
      }}
    }}

VS Code (GitHub Copilot) and Copilot CLI: add this to ~/.copilot/mcp-config.json

    {{
      "mcpServers": {{
        "ps": {{ "type": "http", "url": "{url}", "headers": {{ "Authorization": "Bearer {token}" }}, "tools": ["*"] }}
      }}
    }}

Use this token in one tool, and make another token for each other tool, so you can tell
which tool saved or found what.

Setup help for every tool: https://priorset.dev/docs/connect/
Skills that teach your agents to use Priorset: https://priorset.dev/skills/
"""


def main() -> None:
    parser = argparse.ArgumentParser(prog="priorset")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="Run the MCP server")
    new_token = commands.add_parser("new-token", help="Create a token for one AI tool and print its setup")
    new_token.add_argument("tool", help="Which tool will use it, e.g. claude-code, codex, cursor or vscode")
    notes = commands.add_parser("notes", help="List the newest notes, with their ids")
    notes.add_argument("-n", "--limit", type=int, default=20, help="How many notes (default 20)")
    delete = commands.add_parser("delete", help="Delete a note and every version of it")
    delete.add_argument("id", help="The note's id, with or without the ps: prefix")
    delete.add_argument("-y", "--yes", action="store_true", help="Don't ask for confirmation")
    log = commands.add_parser("log", help="Show the latest requests from the usage log, oldest first")
    log.add_argument("-n", "--limit", type=int, default=30, help="How many events (default 30)")
    log.add_argument("--json", action="store_true", help="Print every field, one JSON object per line")
    args = parser.parse_args()

    try:
        conninfo_to_dict(db.database_url())
    except psycopg.ProgrammingError as error:
        raise SystemExit(f"Priorset: DATABASE_URL isn't a valid connection string ({str(error).strip()}).") from None
    try:
        _run(args)
    except psycopg.OperationalError as error:
        raise SystemExit(f"Priorset: can't use the database at {_where()}: {_reason(error)}") from None


def _where() -> str:
    """Host, port and database name; never the password."""
    parts = conninfo_to_dict(db.database_url())
    return f"{parts.get('host', 'localhost')}:{parts.get('port', 5432)}/{parts.get('dbname', '')}"


def _reason(error: psycopg.OperationalError) -> str:
    """The server's answer, e.g. 'Connection refused' or 'password authentication failed for user "ps"'."""
    text = str(error).strip()
    failed = [line for line in text.splitlines() if "failed: " in line]
    if failed:
        return failed[-1].rsplit("failed: ", 1)[-1].removeprefix("FATAL:").strip()
    return text.splitlines()[0] if text else type(error).__name__


def _run(args: argparse.Namespace) -> None:
    db.migrate()

    if args.command == "serve":
        import uvicorn

        from priorset.server import create_app

        # Only this computer by default: the notes browser has no login. The image sets PS_HOST=0.0.0.0,
        # because inside a container the server must accept Docker's forwarded connections.
        uvicorn.run(create_app(), host=os.environ.get("PS_HOST", "127.0.0.1"), port=int(os.environ.get("PS_PORT", "8080")))
    elif args.command == "new-token":
        label = re.sub(r"[^a-z0-9_-]+", "-", args.tool.strip().lower()).strip("-")[:40]
        if not label:
            raise SystemExit("Priorset: name the tool the token is for, such as codex.")
        handle, token = asyncio.run(_new_token(label))
        url = os.environ.get("PS_PUBLIC_URL", "http://localhost:8080/mcp")
        print(SETUP.format(handle=handle, label=label, token=token, url=url))
        if "PS_PUBLIC_URL" not in os.environ:
            print("These lines assume Priorset is at localhost:8080. If you published it on another port, change the\n"
                  "port in each line, or use Connect tools in the browser, which always shows the right address.")
    elif args.command == "notes":
        rows = asyncio.run(_notes(args.limit))
        if not rows:
            print("No notes yet.")
        for row in rows:
            when = row["created_at"].astimezone().strftime("%Y-%m-%d")
            print(f"{store.cite_as(row['id'])}  {when}  @{row['owner']:<10} {_clip(row['title'], 70)}")
    elif args.command == "delete":
        raise SystemExit(asyncio.run(_delete(args.id, assume_yes=args.yes)))
    elif args.command == "log":
        rows = asyncio.run(_recent_events(args.limit))
        for row in rows:
            print(json.dumps(row, default=str) if args.json else format_event(row))


async def _new_token(label: str) -> tuple[str, str]:
    """A token for this Priorset's owner: the same person the browser makes tokens for."""
    async with db.connection() as conn:
        handle = await auth.owner_handle(conn)
        return handle, await auth.create_token(conn, handle, label)


async def _notes(limit: int) -> list[dict[str, Any]]:
    async with db.connection() as conn:
        return await store.operator_notes(conn, limit)


async def _delete(note_id: str, *, assume_yes: bool) -> int:
    """Delete a note and its versions after showing what will go. Logged like any other request."""
    started = time.monotonic()
    event = events.Event(interface="cli", operation="delete", action="delete", input={"id": note_id})
    status = 0
    with events.activate(event):
        async with db.connection() as conn:
            deleted = await store.delete(conn, None, note_id)
            if not deleted:
                event.fail(Outcome.NOT_FOUND, f"Not found: {note_id}")
                print(f"No note with id {note_id}.")
                status = 1
            else:
                print("This deletes:" if not assume_yes else "Deleted:")
                for note in deleted:
                    print(f"  {note['cite_as']}  {_clip(note['title'], 70)}")
                if not assume_yes and input("Delete for good? [y/N] ").strip().lower() not in ("y", "yes"):
                    await conn.rollback()
                    event.documents.clear()
                    event.fail(Outcome.CANCELLED, "not confirmed")
                    print("Nothing deleted.")
                elif not assume_yes:
                    print("Deleted.")
    event.duration_ms = (time.monotonic() - started) * 1000
    await events.record(event)
    return status


async def _recent_events(limit: int) -> list[dict[str, Any]]:
    async with db.connection() as conn:
        return await events.recent(conn, limit)


def format_event(row: dict[str, Any]) -> str:
    """One line per event: when, which tool, what happened, how long it took, and a summary."""
    when = row["occurred_at"].astimezone().strftime("%Y-%m-%d %H:%M:%S")
    took = f"{row['duration_ms']:.0f}ms" if row["duration_ms"] is not None else ""
    return f"{when}  {row['client'] or '-':<12} {row['action']:<12} {row['outcome']:<9} {took:>6}  {_summary(row)}".rstrip()


def _summary(row: dict[str, Any]) -> str:
    given, documents = row["input"], row["documents"]
    first: dict[str, Any] = {}  # the first document of each role: shown, opened, created, replaced, deleted
    for document in documents:
        first.setdefault(document["role"], document)
    shown = sum(1 for document in documents if document["role"] == "shown")

    match row["action"]:
        case "search":
            text = f'"{_clip(given.get("query", ""), 60)}" -> {shown} shown'
            if first.get("shown"):
                text += f', top: "{_clip(first["shown"]["title"] or "", 50)}"'
        case "get":
            document = first.get("opened")
            text = f'ps:{document["id"]} "{_clip(document["title"] or "", 50)}"' if document else str(given.get("id", ""))
        case "list":
            listed = (row.get("detail") or {}).get("listed", shown)
            text = f"{listed} note{'' if listed == 1 else 's'}"
        case "publish":
            document = first.get("created")
            text = f'ps:{document["id"]} "{_clip(document["title"] or "", 50)}"' if document else f'"{_clip(given.get("title", ""), 50)}"'
            if given.get("replaces"):
                text += f" (replaces {given['replaces']})"
        case "delete":
            removed = [document for document in documents if document["role"] == "deleted"]
            text = f"{len(removed)} deleted: {given.get('id', '')}"
        case "connect":
            text = " ".join(part for part in (row["client_name"], row["client_version"]) if part)
        case "authenticate":
            text = row["operation"]
        case _:
            text = ""
    if row["outcome"] != "ok" and row["detail"].get("error"):
        text = f"{text}  [{_clip(row['detail']['error'], 80)}]".strip()
    return text


def _clip(text: str, length: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= length else text[: length - 1] + "…"


if __name__ == "__main__":
    main()
