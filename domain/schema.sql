CREATE SCHEMA IF NOT EXISTS domain;

CREATE TABLE IF NOT EXISTS domain.accounts (
    tenant_id text PRIMARY KEY,
    name text NOT NULL,
    plan text NOT NULL,
    region text NOT NULL,
    storage_used_gib integer NOT NULL,
    storage_limit_gib integer NOT NULL
);

CREATE TABLE IF NOT EXISTS domain.statuses (
    service_id text NOT NULL,
    region text NOT NULL,
    status text NOT NULL,
    incident_id text,
    description text NOT NULL,
    PRIMARY KEY (service_id, region)
);

CREATE SEQUENCE IF NOT EXISTS domain.ticket_seq START 1000;

CREATE TABLE IF NOT EXISTS domain.tickets (
    ticket_id text PRIMARY KEY DEFAULT ('T' || nextval('domain.ticket_seq')::text),
    space text,
    proposal_id text,
    user_id text NOT NULL,
    tenant_id text NOT NULL REFERENCES domain.accounts,
    service_id text NOT NULL,
    subject text NOT NULL,
    description text NOT NULL,
    priority text NOT NULL,
    status text NOT NULL DEFAULT 'open',
    -- Only immutable fixture tickets are visible in every space.
    CHECK ((space IS NULL) = (proposal_id IS NULL)),
    UNIQUE (space, user_id, proposal_id)
);
