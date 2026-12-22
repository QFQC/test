-- Durable scan manifest for explicitly invoked CNINFO public-event queries.
-- These rows describe requested scope and observed response hashes only;
-- they do not attest official source completeness or announcement coverage.
CREATE TABLE IF NOT EXISTS stock_public_event_scans (
    id CHAR(36) NOT NULL,
    source VARCHAR(50) NOT NULL,
    code VARCHAR(10) NOT NULL,
    requested_start_date DATE NOT NULL,
    requested_end_date DATE NOT NULL,
    started_at DATETIME(6) NOT NULL,
    finished_at DATETIME(6) NOT NULL,
    reported_total_pages INT NULL,
    pages_scanned INT NOT NULL,
    page_size INT NOT NULL,
    max_pages INT NOT NULL,
    fetched_count INT NOT NULL,
    saved_count INT NOT NULL,
    page_scan_status VARCHAR(16) NOT NULL,
    failure_stage VARCHAR(40) NULL,
    failure_type VARCHAR(100) NULL,
    query_scope_sha256 CHAR(64) NOT NULL,
    page_response_sha256 CHAR(64) NOT NULL,
    query_parameters_json TEXT NOT NULL,
    PRIMARY KEY (id),
    KEY idx_public_event_scans_code_started (code, started_at),
    KEY idx_public_event_scans_source_period (source, requested_start_date, requested_end_date),
    CONSTRAINT ck_public_event_scan_period CHECK (requested_start_date <= requested_end_date),
    CONSTRAINT ck_public_event_scan_pages CHECK (pages_scanned >= 0 AND page_size > 0 AND max_pages > 0),
    CONSTRAINT ck_public_event_scan_counts CHECK (fetched_count >= 0 AND saved_count >= 0),
    CONSTRAINT ck_public_event_scan_status CHECK (page_scan_status IN ('complete','partial','failed'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0037_v1_3_0_public_event_scan_manifests', REPEAT('0', 64));


-- Metadata-only observations for explicitly retrieved CNINFO PDFs.
-- Never store PDF bytes, extracted text, evidence quotes, or fact candidates.
CREATE TABLE IF NOT EXISTS stock_public_event_document_observations (
    id CHAR(36) NOT NULL,
    event_id VARCHAR(64) NOT NULL,
    code VARCHAR(10) NOT NULL,
    source VARCHAR(50) NOT NULL,
    source_event_id VARCHAR(128) NOT NULL,
    document_url VARCHAR(1000) NOT NULL,
    document_sha256 CHAR(64) NOT NULL,
    document_retrieved_at DATETIME(6) NOT NULL,
    parse_completed_at DATETIME(6) NOT NULL,
    page_count INT NOT NULL,
    pages_extracted INT NOT NULL,
    max_pages INT NOT NULL,
    text_characters INT NOT NULL,
    text_extraction_status VARCHAR(24) NOT NULL,
    extractor VARCHAR(32) NOT NULL,
    extractor_evidence_schema VARCHAR(64) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    KEY idx_public_event_documents_event_retrieved (event_id, document_retrieved_at),
    KEY idx_public_event_documents_code_source_id (code, source, source_event_id),
    CONSTRAINT fk_public_event_document_observation_event
        FOREIGN KEY (event_id) REFERENCES stock_public_events(id) ON DELETE RESTRICT,
    CONSTRAINT ck_public_event_document_pages
        CHECK (page_count >= 0 AND pages_extracted >= 0 AND max_pages > 0),
    CONSTRAINT ck_public_event_document_characters CHECK (text_characters >= 0),
    CONSTRAINT ck_public_event_document_status
        CHECK (text_extraction_status IN ('text_extracted','truncated','no_embedded_text'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0038_v1_3_0_public_event_document_observations', REPEAT('0', 64));
