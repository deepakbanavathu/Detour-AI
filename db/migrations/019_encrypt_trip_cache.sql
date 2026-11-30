-- Security review (v0.17): a trip's cached pack and the targets of alert links held the trip's start and end
-- coordinates in the clear, beside the encrypted pins. Both are now stored encrypted by the API (pgcrypto, the same
-- key as the pins). This file adds the columns and removes the readable copies already stored.

-- the cached pack and its edge lists, encrypted
ALTER TABLE client.corridor ADD COLUMN IF NOT EXISTS pack_enc BYTEA;
ALTER TABLE client.corridor ADD COLUMN IF NOT EXISTS pack_edges_enc BYTEA;

-- The readable copies are a cache: each is built again, encrypted, the next time its live route page is opened.
-- (A page that is open across this change is told "no pack built for this trip yet" by its status check until reloaded.)
-- The old columns stay, always empty, so an older API version still runs against this database.
UPDATE client.corridor SET pack = NULL, pack_edges = NULL, pack_built_at = NULL
WHERE pack IS NOT NULL OR pack_edges IS NOT NULL;

-- where an alert link leads, encrypted (a Maps or Waze link carries the destination)
ALTER TABLE client.short_link ADD COLUMN IF NOT EXISTS target_enc BYTEA;
ALTER TABLE client.short_link ALTER COLUMN target_url DROP NOT NULL;

-- An expired link cannot be opened any more, so where it led is erased. Links still alive keep working as they are
-- and are erased by the worker once they expire.
UPDATE client.short_link SET target_url = NULL
WHERE expires_at <= now() AND target_url IS NOT NULL;
