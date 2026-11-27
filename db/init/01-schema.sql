-- StoryCloud database schema. PostgreSQL runs every file in /docker-entrypoint-initdb.d
-- once, the first time the data volume is empty.
--
-- PostgreSQL is the SOURCE OF TRUTH: anything a user would want to find again later lives here.
-- Redis (messaging, live updates) can be wiped at any time without losing a story.

CREATE TABLE users (
    id          BIGSERIAL PRIMARY KEY,
    nickname    TEXT NOT NULL UNIQUE CHECK (length(nickname) BETWEEN 2 AND 30),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE stories (
    id            BIGSERIAL PRIMARY KEY,
    title         TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 100),
    genre         TEXT NOT NULL DEFAULT 'any',
    premise       TEXT NOT NULL CHECK (length(premise) BETWEEN 10 AND 600),
    status        TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'paused', 'finished')),
    -- how many passages are committed; the commit rule below compares against this
    version       INT  NOT NULL DEFAULT 0,
    max_passages  INT  NOT NULL DEFAULT 40,
    created_by    BIGINT REFERENCES users(id),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per committed passage. The primary key (story_id, version) means there can never
-- be two different "passage 8"s for the same story: the database itself refuses it.
CREATE TABLE passages (
    story_id    BIGINT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    version     INT    NOT NULL CHECK (version > 0),
    text        TEXT   NOT NULL,
    agent_id    TEXT   NOT NULL,          -- which agent instance wrote it
    role        TEXT   NOT NULL,          -- plot, dialogue, ...
    node        TEXT,                     -- which machine it ran on
    score       REAL,                     -- the critics' average score
    round_id    BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (story_id, version)
);

-- Readers' suggestions; the most upvoted open idea is handed to the agents next.
CREATE TABLE ideas (
    id               BIGSERIAL PRIMARY KEY,
    story_id         BIGINT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    user_id          BIGINT REFERENCES users(id),
    text             TEXT   NOT NULL CHECK (length(text) BETWEEN 3 AND 300),
    votes            INT    NOT NULL DEFAULT 0,
    status           TEXT   NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'used', 'dismissed')),
    used_in_version  INT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ideas_open ON ideas (story_id, votes DESC) WHERE status = 'open';

-- One vote per user per idea (the primary key enforces it).
CREATE TABLE idea_votes (
    idea_id  BIGINT NOT NULL REFERENCES ideas(id) ON DELETE CASCADE,
    user_id  BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (idea_id, user_id)
);

-- Lets a returning user pick up where they left off.
CREATE TABLE follows (
    user_id            BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    story_id           BIGINT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    last_read_version  INT    NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, story_id)
);
