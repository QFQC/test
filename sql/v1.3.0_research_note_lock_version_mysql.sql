-- Add a monotonic optimistic-lock token to owner-scoped research notes.
-- Safe for existing rows: every existing note starts at version 1.
ALTER TABLE stock_research_notes
    ADD COLUMN lock_version INT UNSIGNED NOT NULL DEFAULT 1;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0035_v1_3_0_research_note_lock_version', REPEAT('0', 64));
