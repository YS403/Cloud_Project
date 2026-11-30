-- "Finish story" no longer cuts a story off: it moves to 'ending', the agents write ONE last
-- passage that resolves it, and that commit sets 'finished'. Idempotent (drop + re-add).
ALTER TABLE stories DROP CONSTRAINT IF EXISTS stories_status_check;
ALTER TABLE stories ADD CONSTRAINT stories_status_check
    CHECK (status IN ('running', 'paused', 'ending', 'finished'));
