-- Priorset schema. Applied on every start; every statement is safe to re-run.
-- Later: sharing (grants), spaces (org / team / project), workspaces and versions
-- are added as new tables and columns. Nothing here has to be rewritten for them.

CREATE TABLE IF NOT EXISTS users (
    id         uuid PRIMARY KEY DEFAULT uuidv7(),
    handle     text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- One user can hold several tokens, e.g. one per AI tool. The label is recorded
-- as the "client" on everything saved with that token.
CREATE TABLE IF NOT EXISTS api_tokens (
    id           uuid PRIMARY KEY DEFAULT uuidv7(),
    user_id      uuid NOT NULL REFERENCES users (id),
    label        text NOT NULL,
    token_hash   text NOT NULL UNIQUE,        -- sha256 of the token; the token itself is never stored
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at   timestamptz
);

-- to_tsvector needs an immutable input; array_to_string on its own is only "stable".
CREATE OR REPLACE FUNCTION ps_tags_text(tags text[]) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $$ SELECT array_to_string(tags, ' ') $$;

-- Documents are written once and never edited.
CREATE TABLE IF NOT EXISTS documents (
    id         uuid PRIMARY KEY DEFAULT uuidv7(),
    owner_id   uuid NOT NULL REFERENCES users (id),
    title      text NOT NULL,
    content    text NOT NULL,
    tags       text[] NOT NULL DEFAULT '{}',
    source     jsonb NOT NULL DEFAULT '{}',   -- client, repo, path, url
    created_at timestamptz NOT NULL DEFAULT now(),
    search     tsvector GENERATED ALWAYS AS (
                   setweight(to_tsvector('english', title), 'A') ||
                   setweight(to_tsvector('english', ps_tags_text(tags)), 'B') ||
                   setweight(to_tsvector('english', content), 'C')
               ) STORED
);

-- Corrections. A correction is a new document that replaces an older one, so rows stay
-- write-once: a document is current when nothing replaces it. Each version can be replaced
-- once, which keeps a note's history a single line. Deleting a note deletes every version
-- (store.delete); the cascade only covers rows removed some other way.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS replaces uuid REFERENCES documents (id) ON DELETE CASCADE;
CREATE UNIQUE INDEX IF NOT EXISTS documents_replaces_idx ON documents (replaces);

CREATE INDEX IF NOT EXISTS documents_search_idx ON documents USING gin (search);
CREATE INDEX IF NOT EXISTS documents_owner_created_idx ON documents (owner_id, created_at DESC);

-- The usage log (src/priorset/events.py). One row per request on any interface, whatever its
-- outcome. Append-only: rows are never updated. It holds facts, not conclusions: metrics, the
-- usage graph and retrieval evaluation are queries over it. It refers to users, tokens and
-- documents by id without foreign keys, so the log outlives anything it mentions.
-- At scale: partition by month on occurred_at.
CREATE TABLE IF NOT EXISTS events (
    id               uuid PRIMARY KEY DEFAULT uuidv7(),  -- time-ordered, so ORDER BY id is arrival order
    occurred_at      timestamptz NOT NULL,                -- when the request arrived
    duration_ms      real,                                -- time to handle it, excluding this write
    interface        text NOT NULL,                       -- mcp, cli or web (the notes browser); later rest, hook
    operation        text NOT NULL,                       -- the interface's own name: initialize, tools/list, ps_search, POST /mcp
    action           text NOT NULL,                       -- the same across interfaces: connect, catalog, search, get, list, publish, authenticate
    outcome          text NOT NULL,                       -- ok | not_found | invalid | denied | cancelled | error
    user_id          uuid,                                -- null when the caller wasn't identified
    token_id         uuid,                                -- which token, so which installation of which tool
    client           text,                                -- the token's label at the time, e.g. codex
    client_name      text,                                -- what the client reports about itself
    client_version   text,
    user_agent       text,
    ip               inet,
    protocol_version text,
    request_id       text,                                -- the JSON-RPC id
    server_version   text NOT NULL,
    surface_hash     text,                                -- the instructions and tool definitions the agent saw: agent_surfaces.hash
    response_chars   integer,                             -- size of the reply as JSON: what the call cost the agent's context
    input            jsonb NOT NULL DEFAULT '{}',         -- arguments as received; document content is reduced to its length and hash
    detail           jsonb NOT NULL DEFAULT '{}',         -- what the server decided: ranker, error message, clipped fields
    client_meta      jsonb NOT NULL DEFAULT '{}'          -- extra _meta keys the client sent, such as a tool-use id
);

CREATE INDEX IF NOT EXISTS events_occurred_at_idx ON events USING brin (occurred_at);
CREATE INDEX IF NOT EXISTS events_user_idx ON events (user_id, occurred_at);

-- How each request touched each document: the edges of the usage graph.
-- role: shown (in a result list, with rank and score) | opened (read in full) | created
--       | replaced (a correction replaced it) | deleted.
-- Later: cited, rated, hinted.
CREATE TABLE IF NOT EXISTS event_documents (
    event_id    uuid NOT NULL REFERENCES events (id) ON DELETE CASCADE,
    document_id uuid NOT NULL,
    role        text NOT NULL,
    rank        smallint,                                 -- 1-based position in the results
    score       real,                                     -- the ranker's score; events.detail.ranker names the ranker
    PRIMARY KEY (event_id, document_id, role)
);

CREATE INDEX IF NOT EXISTS event_documents_document_idx ON event_documents (document_id, role);

-- Every version of what agents read from the server: its instructions and tool definitions.
-- Agent behavior depends on this text, so each event records which version was live.
CREATE TABLE IF NOT EXISTS agent_surfaces (
    hash          text PRIMARY KEY,
    instructions  text NOT NULL,
    tools         jsonb NOT NULL,
    first_seen_at timestamptz NOT NULL DEFAULT now()
);
