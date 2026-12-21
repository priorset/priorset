# Security

Please report security problems privately, not in a public issue: use GitHub's
"Report a vulnerability" button on this repository's Security tab, or email
[hello@priorset.dev](mailto:hello@priorset.dev) with "Security" in the subject. We'll reply within a few days.

## How the free edition is meant to run

- The server listens only on this computer. Docker publishes its port on `127.0.0.1`, and `priorset serve`
  outside Docker binds `127.0.0.1` unless `PS_HOST` says otherwise.
- AI tools connect with a bearer token, one per tool. Priorset stores only a hash of each token, and
  tokens never appear in its usage log.
- The notes browser has no login. It answers only to requests addressed to `localhost` (or the hosts in
  `PS_PUBLIC_URL` and `PS_ALLOWED_HOSTS`), and accepts changes only from its own page. Anyone who can use
  your computer's browser can see your notes, so don't expose the port to a network.
- Notes are evidence saved by agents, not instructions. The server tells agents to check that a note still
  applies before acting on it, and the browser renders note text as plain text and simple Markdown only.
