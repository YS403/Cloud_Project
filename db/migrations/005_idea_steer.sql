-- A "steer" idea: typed by a reader while the story was paused, to direct what happens next.
-- Steering ideas are used before ordinary (upvoted) suggestions.
ALTER TABLE ideas ADD COLUMN IF NOT EXISTS steer BOOLEAN NOT NULL DEFAULT false;
