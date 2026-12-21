# Priorset

**Your AI coding agents' fixes, saved once and found again from any tool.**

[Website](https://priorset.dev) · [Docs](https://priorset.dev/docs/) · [Skills](https://priorset.dev/skills/) · [Blog](https://priorset.dev/blog/) · [Roadmap](https://priorset.dev/roadmap/) · [Teams waitlist](https://priorset.dev/teams/)

On Monday, Claude Code spends an hour finding out why your invoice totals are off by a cent. On Thursday, Codex hits the same failure in another project, and starts from zero.

Priorset gives your agents one place to keep what they learn. When an agent finds a root cause, it offers to save a short note. Later, any of your AI tools searches Priorset before it starts debugging, finds Monday's fix, and cites it.

- **Works across tools.** Claude Code, Codex, Cursor, VS Code (GitHub Copilot), or any MCP client, all reading the same notes.
- **Agents ask before they save.** Priorset tells every agent to offer a note and save it only after you agree. That's an instruction to the agent, not a lock, so every saved note is in your notes browser, where you can delete it.
- **Notes stay correct.** When a fix turns out wrong, the agent saves a corrected version that replaces the old one in search. Agents are told to cite the note they used, as `ps:<id>`, so you can check it.
- **Runs on your machine.** Self-hosted with Docker. Your notes are stored on your computer, not on our servers.

<!-- 60-second demo GIF goes here -->

## Install

You need [Docker](https://docs.docker.com/get-docker/), on macOS, Linux, or Windows. Run:

```bash
docker run -d --name priorset -p 127.0.0.1:8080:8080 -v priorset:/data --restart unless-stopped ghcr.io/priorset/priorset
```

Then open http://localhost:8080 and choose **Connect tools**.

The image, [`ghcr.io/priorset/priorset`](https://github.com/priorset/priorset/pkgs/container/priorset), holds the server and its own Postgres. It listens on `localhost` only, and your notes are kept in the Docker volume `priorset`. If port 8080 is taken, see [another port](https://priorset.dev/docs/#use-another-port). For a team, or to run Postgres in its own container, use [`install/docker-compose.yml`](install/docker-compose.yml). The [setup guide](https://priorset.dev/docs/) covers upgrades, settings and using a Postgres of your own.

## Connect your tools

The easiest way is **Connect tools** in the browser: pick a tool, copy its line. Each tool gets its own token, so you can tell which tool saved or found what. From the command line:

```bash
docker exec priorset priorset new-token codex
```

Each command prints the setup for every supported tool. For example:

```bash
# Claude Code
claude mcp add --transport http ps http://localhost:8080/mcp --header "Authorization: Bearer <token>"
```

```toml
# Codex: ~/.codex/config.toml
[mcp_servers.ps]
url = "http://localhost:8080/mcp"
http_headers = { Authorization = "Bearer <token>" }
```

Cursor (now Grok Build) uses `~/.cursor/mcp.json`, and GitHub Copilot in VS Code or the Copilot CLI uses `~/.copilot/mcp-config.json`. The command prints both. The [setup guide](https://priorset.dev/docs/connect/) covers every tool.

Then just work. Your agents search Priorset when they debug or plan, and offer to save what they find.

## Skills

Free [skills](skills/) teach your agents the habits that make Priorset pay off: [search before you debug](skills/priorset-recall/SKILL.md), [write notes worth finding](skills/priorset-capture/SKILL.md), and [hand work from one tool to another](skills/priorset-handoff/SKILL.md). Each one is a single file: copy it from [priorset.dev/skills](https://priorset.dev/skills/) and save it in your tool's skills folder.

## What your agents can do

| Tool | What it does |
| --- | --- |
| `ps_search` | Find notes by words, such as the key part of an error message. Best match first, with excerpts. |
| `ps_get` | Read one note in full, with where it came from: which tool saved it, and from which repository and file |
| `ps_list` | The newest notes |
| `ps_publish` | Save a note. Agents are told to ask you first. With `replaces`, save a corrected version of an earlier note. |

Agents can't delete notes. Only you can, from the browser or the command line.

## Managing your notes

Open **http://localhost:8080** in your browser. It shows:

- **Home**: how many of your agents' searches matched a note this week, your recent notes, the topics you reach for, and what your agents did lately.
- **Notes**: search and filter by tag, read a note with its earlier versions and which tools used it, and delete it.
- **Analytics**: a topic map, which tool's notes other tools opened, when your agents search, the words they search for, and the figures behind each chart.
- **Connect tools**: make a token for each AI tool, with the setup line to paste, and revoke tokens.

The browser answers only to this computer: it checks that each request was sent to `localhost` and, for changes, that it came from its own page. It has no login, so anyone who can use your computer's browser can see your notes.

The same things work from the command line:

```bash
docker exec priorset priorset notes             # your newest notes, with their ids
docker exec -it priorset priorset delete <id>   # delete a note and every version of it
docker exec priorset priorset log               # what your agents searched, opened and saved
```

## Your data

Priorset stores everything on your machine: the notes, and a log of what your agents asked for and got back, which you can see in the browser's Analytics page or with `priorset log`. The server only listens on `localhost`, and nothing is sent to us. When an agent reads a note, the note becomes part of that agent's conversation, the same as any file it reads.

## Stop or uninstall

```bash
docker stop priorset                                # stop Priorset; your notes are kept
docker start priorset                               # start it again
docker rm -f priorset && docker volume rm priorset  # uninstall and delete every note
```

To upgrade, run `docker pull ghcr.io/priorset/priorset`, then `docker rm -f priorset`, then the install command again. Your notes are in the volume, so they're kept. To back up your notes or move them to another machine, see [Back up and restore](https://priorset.dev/docs/#back-up-and-restore).

## Teams and Cloud

Free Priorset is for one person across all their tools. **Priorset for Teams** adds shared team spaces, where a person approves each note before teammates' agents can see it. **Priorset Cloud** runs it for you, with nothing to install. Both are coming: join the waitlist at [priorset.dev/teams](https://priorset.dev/teams/), and see the [roadmap](https://priorset.dev/roadmap/).

## Development

```bash
# A Postgres for the tests, on localhost:5433. They use a database of their own in it, ps_test.
docker run -d --name priorset-test-db -p 127.0.0.1:5433:5432 -e POSTGRES_USER=ps -e POSTGRES_PASSWORD=ps -e POSTGRES_DB=ps pgvector/pgvector:pg18
uv run --group dev pytest           # the tests
docker build -t priorset-dev .      # the image, built from this checkout
```

## License

[Apache-2.0](LICENSE). Use it, change it and share it, at home or at work.
