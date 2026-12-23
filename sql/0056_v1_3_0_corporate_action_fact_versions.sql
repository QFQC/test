-- Append-only manually confirmed CNINFO corporate-action fact versions.
CREATE TABLE IF NOT EXISTS stock_public_event_corporate_action_facts (
    id CHAR(36) NOT NULL PRIMARY KEY,
    event_id VARCHAR(64) NOT NULL,
    observation_id CHAR(36) NOT NULL,
    review_id CHAR(36) NOT NULL,
    code VARCHAR(10) NOT NULL,
    source VARCHAR(50) NOT NULL,
    source_event_id VARCHAR(128) NOT NULL,
    document_sha256 CHAR(64) NOT NULL,
    candidate_fingerprint_sha256 CHAR(64) NOT NULL,
    field_name VARCHAR(64) NOT NULL,
    normalized_value VARCHAR(128) NOT NULL,
    unit VARCHAR(32) NULL,
    basis VARCHAR(32) NULL,
    effective_date DATE NOT NULL,
    recorded_at DATETIME NOT NULL,
    reviewer_user_id VARCHAR(64) NOT NULL,
    supersedes_fact_id CHAR(36) NULL,
    UNIQUE KEY uq_public_event_fact_review (review_id),
    UNIQUE KEY uq_public_event_fact_version_successor (supersedes_fact_id),
    CONSTRAINT fk_public_event_fact_event
        FOREIGN KEY (event_id) REFERENCES stock_public_events(id) ON DELETE RESTRICT,
    CONSTRAINT fk_public_event_fact_observation
        FOREIGN KEY (observation_id) REFERENCES stock_public_event_document_observations(id) ON DELETE RESTRICT,
    CONSTRAINT fk_public_event_fact_review
        FOREIGN KEY (review_id) REFERENCES stock_public_event_candidate_reviews(id) ON DELETE RESTRICT,
    CONSTRAINT fk_public_event_fact_supersedes
        FOREIGN KEY (supersedes_fact_id) REFERENCES stock_public_event_corporate_action_facts(id) ON DELETE RESTRICT,
    CONSTRAINT ck_public_event_fact_source CHECK (source = 'cninfo_public'),
    CONSTRAINT ck_public_event_fact_not_self CHECK (supersedes_fact_id IS NULL OR supersedes_fact_id <> id),
    INDEX idx_public_event_fact_versions_event_field (event_id, field_name, effective_date),
    INDEX idx_public_event_fact_versions_fingerprint (candidate_fingerprint_sha256)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0056_v1_3_0_corporate_action_fact_versions', REPEAT('0', 64));
