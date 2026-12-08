-- Reports: how each one was made.
--
-- A report can come from the chat, from a tap on the live route page, or (when VOICE_REPORTS is on) from a spoken word
-- on that page. Until now the three looked the same once stored, so nobody could tell whether spoken reports are
-- refuted more often than tapped ones. Nothing decides anything from this column; it is there to be counted.
-- Reports made before this migration, and any caller that does not say, stay NULL.

ALTER TABLE client.report ADD COLUMN IF NOT EXISTS via TEXT CHECK (via IN ('TAP', 'VOICE', 'CHAT'));
COMMENT ON COLUMN client.report.via IS 'how the report was made: TAP or VOICE on the live route page, CHAT; NULL when not recorded';
