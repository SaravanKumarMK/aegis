-- A reset that was asked for but has not yet succeeded. Start and break refuse
-- (and re-send the reset) while it is set, so a lost reset job cannot leave the
-- next visitor on a half-patched testbed. Only a successful reset clears it.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS reset_required boolean NOT NULL DEFAULT false;

-- Pending-job lookups (has_pending_job, the staleness sweep) read only live rows.
CREATE INDEX IF NOT EXISTS jobs_live_idx ON jobs (kind) WHERE status IN ('queued', 'running');
