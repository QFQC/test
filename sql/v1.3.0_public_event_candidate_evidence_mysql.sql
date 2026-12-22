-- Metadata-only candidate fingerprint registry for explicit CNINFO PDF observations.
-- Never store candidate values, normalized values, units, source text, evidence quotes,
-- extracted text, or PDF bytes.
CREATE TABLE IF NOT EXISTS stock_public_event_candidate_evidence (
    id CHAR(36) NOT NULL,
    event_id CHAR(64) NOT NULL,
    observation_id CHAR(36) NOT NULL,
    code VARCHAR(10) NOT NULL,
    source VARCHAR(50) NOT NULL,
    source_event_id VARCHAR(128) NOT NULL,
    document_sha256 CHAR(64) NOT NULL,
    candidate_fingerprint_sha256 CHAR(64) NOT NULL,
    field_name VARCHAR(64) NOT NULL,
    page_number INT NULL,
    character_start INT NULL,
    character_end INT NULL,
    page_text_sha256 CHAR(64) NULL,
    evidence_quote_sha256 CHAR(64) NULL,
    normalization_schema VARCHAR(64) NOT NULL,
    normalization_status VARCHAR(48) NULL,
    recorded_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_public_event_candidate_fingerprint (candidate_fingerprint_sha256),
    KEY idx_public_event_candidate_evidence_observation (observation_id, field_name),
    CONSTRAINT fk_public_event_candidate_evidence_event
        FOREIGN KEY (event_id) REFERENCES stock_public_events(id) ON DELETE RESTRICT,
    CONSTRAINT fk_public_event_candidate_evidence_observation
        FOREIGN KEY (observation_id) REFERENCES stock_public_event_document_observations(id) ON DELETE RESTRICT,
    CONSTRAINT ck_public_event_candidate_evidence_page
        CHECK (page_number IS NULL OR page_number > 0),
    CONSTRAINT ck_public_event_candidate_evidence_start
        CHECK (character_start IS NULL OR character_start >= 0),
    CONSTRAINT ck_public_event_candidate_evidence_end
        CHECK (character_end IS NULL OR character_end >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0040_v1_3_0_public_event_candidate_evidence', REPEAT('0', 64));
