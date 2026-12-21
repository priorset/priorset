# Priorset skills

Skills teach your AI tools to use Priorset well: when to search, how to write notes other agents will find, and how to hand work from one tool to another. Each is a folder with a `SKILL.md` file, in the open [Agent Skills](https://agentskills.io) format. They are free, versioned, and need no sign-up.

| Skill | What it teaches |
| --- | --- |
| [priorset-recall](priorset-recall/SKILL.md) | Search Priorset before debugging or planning, check that a note still applies, and cite it |
| [priorset-capture](priorset-capture/SKILL.md) | Offer to save findings, and write notes that are easy to find |
| [priorset-handoff](priorset-handoff/SKILL.md) | Continue an unfinished investigation in another AI tool |

To add one, copy its file from **[priorset.dev/skills](https://priorset.dev/skills/)** and save it in your tool's skills folder: the page lists the folder for Claude Code, Codex, Cursor (Grok Build) and GitHub Copilot. The blog explains the workflows behind them: [priorset.dev/blog](https://priorset.dev/blog/).

Changes are listed in each skill's `CHANGELOG.md`, and the version is in its `metadata.version`.
