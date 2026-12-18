CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS profiles (
    space text NOT NULL, owner text NOT NULL, revision bigint NOT NULL DEFAULT 0,
    PRIMARY KEY(space, owner)
);
CREATE TABLE IF NOT EXISTS sessions (
    space text NOT NULL, owner text NOT NULL, session text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(space, owner, session)
);
-- One row stores a message pair or confirmation. Only completed pairs enter history.
CREATE TABLE IF NOT EXISTS requests (
    request_id text PRIMARY KEY, space text NOT NULL, owner text NOT NULL, session text NOT NULL,
    idem text NOT NULL, fingerprint text NOT NULL, kind text NOT NULL, config text NOT NULL,
    revision bigint NOT NULL, state text NOT NULL CHECK(state IN ('running','completed','cancelled','failed','limited')),
    created_at timestamptz NOT NULL DEFAULT now(), question text NOT NULL,
    answer text NOT NULL DEFAULT '', result jsonb, trace jsonb NOT NULL DEFAULT '{}',
    UNIQUE(space,owner,idem),
    FOREIGN KEY(space,owner,session) REFERENCES sessions
);
CREATE UNIQUE INDEX IF NOT EXISTS one_turn ON requests(space,owner,session) WHERE state='running';
CREATE INDEX IF NOT EXISTS history ON requests(space,owner,session,created_at DESC);
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id text PRIMARY KEY, space text NOT NULL, owner text NOT NULL, session text NOT NULL,
    draft jsonb NOT NULL, state text NOT NULL CHECK(state IN ('pending','obsolete','sending','sent')),
    ticket jsonb, FOREIGN KEY(space,owner,session) REFERENCES sessions
);
CREATE UNIQUE INDEX IF NOT EXISTS one_draft ON proposals(space,owner,session) WHERE state='pending';
