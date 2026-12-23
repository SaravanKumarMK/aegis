-- Aegis control plane, first schema. Forward-only: never edit once applied.

CREATE EXTENSION IF NOT EXISTS vector;

-- Exactly one row. Holding the testbed is a guarded update of this row, so two
-- visitors can never both hold it, whatever the number of API instances.
CREATE TABLE IF NOT EXISTS sessions (
    id              smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    session_id      text,
    token_hash      text,
    testbed_id      text,
    current_run_id  text,
    started_at      timestamptz,
    last_seen_at    timestamptz
);
INSERT INTO sessions (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS runs (
    id              text PRIMARY KEY,
    session_id      text,
    testbed_id      text NOT NULL,
    status          text NOT NULL,
    attempt         integer NOT NULL DEFAULT 1,
    outcome         text,
    headline        text,
    error           text,
    diagnosis       jsonb,
    patch           jsonb,
    test_result     jsonb,
    verification    jsonb,
    learnings       jsonb,
    status_history  jsonb NOT NULL DEFAULT '[]'::jsonb,
    model_calls     integer NOT NULL DEFAULT 0,
    event_seq       integer NOT NULL DEFAULT 0,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    ended_at        timestamptz,
    broken_at       timestamptz,
    detected_at     timestamptz,
    approved_at     timestamptz,
    fixed_at        timestamptz
);
CREATE INDEX IF NOT EXISTS runs_status_idx ON runs (status);
CREATE INDEX IF NOT EXISTS runs_testbed_idx ON runs (testbed_id);

CREATE TABLE IF NOT EXISTS run_events (
    id       bigserial PRIMARY KEY,
    run_id   text NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    seq      integer NOT NULL,
    at       timestamptz NOT NULL DEFAULT now(),
    agent    text NOT NULL,
    kind     text NOT NULL,
    title    text NOT NULL,
    message  text NOT NULL,
    detail   jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (run_id, seq)
);
CREATE INDEX IF NOT EXISTS run_events_agent_idx ON run_events (agent);

CREATE TABLE IF NOT EXISTS probe_samples (
    run_id      text NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    at          double precision NOT NULL,
    ok          boolean NOT NULL,
    latency_ms  double precision NOT NULL,
    failed      jsonb NOT NULL DEFAULT '[]'::jsonb,
    PRIMARY KEY (run_id, at)
);

CREATE TABLE IF NOT EXISTS jobs (
    id           text PRIMARY KEY,
    kind         text NOT NULL,
    payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
    status       text NOT NULL DEFAULT 'queued',
    attempts     integer NOT NULL DEFAULT 0,
    error        text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    started_at   timestamptz,
    finished_at  timestamptz
);
CREATE INDEX IF NOT EXISTS jobs_queued_idx ON jobs (created_at) WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS daily_usage (
    day    date NOT NULL,
    key    text NOT NULL,
    count  integer NOT NULL DEFAULT 0,
    PRIMARY KEY (day, key)
);

-- Written by the API only, and only after the run is terminal.
CREATE TABLE IF NOT EXISTS run_reveals (
    run_id       text PRIMARY KEY REFERENCES runs (id) ON DELETE CASCADE,
    service      text NOT NULL,
    file         text NOT NULL,
    fault_type   text NOT NULL,
    description  text NOT NULL,
    diff         text NOT NULL,
    method       text NOT NULL,
    attempts     integer NOT NULL,
    revealed_at  timestamptz NOT NULL DEFAULT now()
);
