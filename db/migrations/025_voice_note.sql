-- Voice notes sent in the chat, waiting to be heard.
--
-- With VOICE_NOTES on, a voice note from a subscriber is queued here so the webhook can answer at once; a loop of its
-- own takes the row, fetches the recording into memory and has it turned into words. The recording is never stored.
-- This table holds the provider's id for it (encrypted, and erased when the note is finished), not the sound and not
-- the words. A finished row keeps only when it came, how long it was and how it ended. Deleted with the subscriber.

CREATE TABLE IF NOT EXISTS client.voice_note (
  note_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  sub_id     BIGINT NOT NULL REFERENCES client.subscriber ON DELETE CASCADE,
  channel    TEXT NOT NULL CHECK (channel IN ('WHATSAPP','TELEGRAM')),
  msg_key    BYTEA NOT NULL UNIQUE,                  -- HMAC of the provider's message number: a redelivery is recognised, the number is not kept
  media_enc  BYTEA,                                  -- pgp_sym_encrypt(the provider's id for the recording); NULL once the note is finished
  seconds    INT,                                    -- as the provider stated it; WhatsApp does not say
  status     TEXT NOT NULL DEFAULT 'QUEUED' CHECK (status IN ('QUEUED','HEARING','DONE')),
  attempts   SMALLINT NOT NULL DEFAULT 0,
  outcome    TEXT,                                   -- how it ended, in one word; never what was said
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  done_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS voice_note_queue ON client.voice_note (created_at) WHERE status = 'QUEUED';
CREATE INDEX IF NOT EXISTS voice_note_sub_day ON client.voice_note (sub_id, created_at);
