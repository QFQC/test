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
