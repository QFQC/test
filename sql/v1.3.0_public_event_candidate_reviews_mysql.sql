-- Append-only human review attestations for metadata-only CNINFO candidate evidence.
-- Never store candidate values, source text, evidence quotes, PDF bytes, or extracted text.
CREATE TABLE IF NOT EXISTS stock_public_event_candidate_reviews (
    id CHAR(36) NOT NULL,
    event_id CHAR(64) NOT NULL,
    observation_id CHAR(36) NOT NULL,
    code VARCHAR(10) NOT NULL,
    source VARCHAR(50) NOT NULL,
    source_event_id VARCHAR(128) NOT NULL,
    document_sha256 CHAR(64) NOT NULL,
    candidate_fingerprint_sha256 CHAR(64) NOT NULL,
    field_name VARCHAR(64) NOT NULL,
    decision VARCHAR(32) NOT NULL,
    reason_code VARCHAR(48) NOT NULL,
    reviewer_user_id VARCHAR(64) NOT NULL,
    reviewed_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    KEY idx_public_event_candidate_reviews_event_time (event_id, reviewed_at),
    KEY idx_public_event_candidate_reviews_fingerprint (candidate_fingerprint_sha256, reviewed_at),
    CONSTRAINT fk_public_event_candidate_review_event
        FOREIGN KEY (event_id) REFERENCES stock_public_events(id) ON DELETE RESTRICT,
    CONSTRAINT fk_public_event_candidate_review_observation
        FOREIGN KEY (observation_id) REFERENCES stock_public_event_document_observations(id) ON DELETE RESTRICT,
    CONSTRAINT ck_public_event_candidate_review_decision
        CHECK (decision IN ('confirmed_in_document','rejected_in_document','ambiguous')),
    CONSTRAINT ck_public_event_candidate_review_source
        CHECK (source = 'cninfo_public')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0039_v1_3_0_public_event_candidate_reviews', REPEAT('0', 64));
