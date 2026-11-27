-- Every proposal of every round, with its votes: the winner, the losers and the ones the
-- guardrail dropped. An audit trail of how each passage was chosen (and what the UI swipes through).
CREATE TABLE IF NOT EXISTS proposals (
    id                 BIGSERIAL PRIMARY KEY,
    story_id           BIGINT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    round_id           BIGINT NOT NULL,
    base_version       INT    NOT NULL,
    agent_id           TEXT   NOT NULL,
    role               TEXT   NOT NULL,
    model              TEXT,
    text               TEXT   NOT NULL,            -- as the agent wrote it (before any editing)
    score              REAL,
    votes              JSONB  NOT NULL DEFAULT '[]',  -- [{voter, role, score, weight, reason}]
    status             TEXT   NOT NULL CHECK (status IN ('won', 'lost', 'dropped')),
    reason             TEXT,                       -- why the guardrail dropped it
    committed_version  INT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS proposals_by_round ON proposals (story_id, round_id);
