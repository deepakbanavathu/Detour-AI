-- Reports: a fourth way one can be made.
--
-- A voice note in the chat can name a place ("water at Tolichowki flyover"). When the person answers Yes, the report is
-- put on the road nearest that place's point. Its position came from a name, not from a pin, so it is recorded as NOTE:
-- nobody can tell otherwise whether reports placed by name are refuted more often than pinned ones. A voice note that
-- names no place, an area or a road ends with the person sharing a pin, and that report is a CHAT report like any other.
-- Nothing decides anything from this column; it is there to be counted. This only widens the check: no row changes.

ALTER TABLE client.report DROP CONSTRAINT IF EXISTS report_via_check;
ALTER TABLE client.report ADD CONSTRAINT report_via_check CHECK (via IN ('TAP', 'VOICE', 'CHAT', 'NOTE'));
COMMENT ON COLUMN client.report.via IS 'how the report was made: TAP or VOICE on the live route page, CHAT with a pin, NOTE from a place named in a voice note; NULL when not recorded';
