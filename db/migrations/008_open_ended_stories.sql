-- Stories have no fixed length any more: they run until a reader presses "Finish story".
-- max_passages stays for tests and optional caps; NULL = no limit.
ALTER TABLE stories ALTER COLUMN max_passages DROP NOT NULL;
ALTER TABLE stories ALTER COLUMN max_passages DROP DEFAULT;
