-- Step 4: remember which model wrote each passage (for comparing models later).
-- Migrations must be safe to run again and again ("idempotent"): IF NOT EXISTS.
ALTER TABLE passages ADD COLUMN IF NOT EXISTS model TEXT;
