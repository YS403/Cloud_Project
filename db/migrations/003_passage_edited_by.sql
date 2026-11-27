-- Step 5a: which editor agent polished a passage (NULL = committed unedited).
ALTER TABLE passages ADD COLUMN IF NOT EXISTS edited_by TEXT;
