-- Add append-only correction links to CNINFO candidate review attestations.
-- Historical review rows remain immutable and are never deleted.
ALTER TABLE stock_public_event_candidate_reviews
    ADD COLUMN supersedes_review_id CHAR(36) NULL AFTER reviewed_at,
    ADD UNIQUE KEY uq_public_event_candidate_review_successor (supersedes_review_id),
    ADD CONSTRAINT fk_public_event_candidate_review_supersedes
        FOREIGN KEY (supersedes_review_id)
        REFERENCES stock_public_event_candidate_reviews(id)
        ON DELETE RESTRICT,
    ADD CONSTRAINT ck_public_event_candidate_review_not_self
        CHECK (supersedes_review_id IS NULL OR supersedes_review_id <> id);

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0042_v1_3_0_candidate_review_corrections', REPEAT('0', 64));
