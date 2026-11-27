-- Phase 1 of persona agents.
--
-- characters: one CHARACTER SHEET per character in a story. The sheet IS the identity of that
-- character's persona agent: whichever persona worker picks up a job for "Sam" becomes Sam.
-- traits: {"height": {"value": "6 ft", "locked": true, "source": "reader"}} - traits a reader set
-- in the chat are LOCKED and beat anything a model invents.
CREATE TABLE IF NOT EXISTS characters (
    id           BIGSERIAL PRIMARY KEY,
    story_id     BIGINT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    name         TEXT   NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
    description  TEXT   NOT NULL DEFAULT '',
    personality  TEXT   NOT NULL DEFAULT '',
    voice        TEXT   NOT NULL DEFAULT '',
    goal         TEXT   NOT NULL DEFAULT '',
    traits       JSONB  NOT NULL DEFAULT '{}',
    created_by   TEXT   NOT NULL DEFAULT 'character agent',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS characters_unique_name ON characters (story_id, lower(name));

-- The story's chat: readers talking to the agents, and the agents answering.
CREATE TABLE IF NOT EXISTS chat_messages (
    id          BIGSERIAL PRIMARY KEY,
    story_id    BIGINT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    user_id     BIGINT REFERENCES users(id),
    author      TEXT   NOT NULL,              -- a nickname, or an agent's id
    role        TEXT,                         -- NULL for readers; the agent's role for agents
    text        TEXT   NOT NULL CHECK (length(text) BETWEEN 1 AND 600),
    intent      TEXT,                         -- what the host agent understood
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chat_by_story ON chat_messages (story_id, id);
