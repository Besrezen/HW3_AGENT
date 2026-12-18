CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS kb_documents (
    document_id text NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    title text NOT NULL,
    body text NOT NULL,
    scope text NOT NULL CHECK (scope IN ('public', 'tenant', 'operator')),
    tenant_id text,
    status text NOT NULL CHECK (status IN ('current', 'obsolete')),
    source_kind text NOT NULL,
    index_version text NOT NULL,
    PRIMARY KEY (document_id, version),
    CHECK ((scope = 'public') = (tenant_id IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS kb_one_current_version
    ON kb_documents (document_id) WHERE status = 'current';

CREATE TABLE IF NOT EXISTS kb_chunks (
    document_id text NOT NULL,
    version integer NOT NULL,
    chunk_id text PRIMARY KEY,
    start_char integer NOT NULL,
    end_char integer NOT NULL,
    embedding vector NOT NULL,
    lexemes tsvector NOT NULL,
    FOREIGN KEY (document_id, version) REFERENCES kb_documents (document_id, version),
    CHECK (start_char >= 0 AND end_char > start_char)
);

CREATE TABLE IF NOT EXISTS memory_facts (
    memory_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    space text NOT NULL,
    tenant_id text NOT NULL,
    user_id text NOT NULL,
    key text NOT NULL,
    version integer NOT NULL DEFAULT 1,
    value text,
    deleted boolean NOT NULL DEFAULT false,
    UNIQUE (space, tenant_id, user_id, key),
    CHECK (deleted = (value IS NULL))
);

CREATE TABLE IF NOT EXISTS memory_vectors (
    memory_id uuid PRIMARY KEY REFERENCES memory_facts (memory_id) ON DELETE CASCADE,
    version integer NOT NULL,
    embedding vector NOT NULL
);
