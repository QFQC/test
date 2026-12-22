-- V1.3.0 immutable, provenance-carrying public announcements and corporate actions.
CREATE TABLE IF NOT EXISTS stock_public_events (
    id CHAR(64) NOT NULL,
    source VARCHAR(50) NOT NULL,
    source_event_id VARCHAR(128) NOT NULL,
    code VARCHAR(10) NOT NULL,
    event_type VARCHAR(32) NOT NULL,
    title VARCHAR(300) NOT NULL,
    summary TEXT NULL,
    published_at DATETIME(6) NOT NULL,
    available_at DATETIME(6) NOT NULL,
    effective_at DATETIME(6) NULL,
    source_url VARCHAR(1000) NOT NULL,
    content_sha256 CHAR(64) NOT NULL,
    payload_json LONGTEXT NOT NULL,
    quality_status VARCHAR(16) NOT NULL DEFAULT 'unverified',
    collected_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_stock_public_event_source_id (source, source_event_id),
    KEY idx_stock_public_events_code_available (code, available_at, quality_status),
    KEY idx_stock_public_events_type_effective (event_type, effective_at),
    CONSTRAINT ck_stock_public_event_type CHECK (
        event_type IN ('announcement','dividend','bonus_issue','rights_issue','split','consolidation','suspension','resumption','delisting','regulatory','risk_notice','other')
    ),
    CONSTRAINT ck_stock_public_event_quality CHECK (quality_status IN ('unverified','passed','failed')),
    CONSTRAINT ck_stock_public_event_pit CHECK (available_at >= published_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0034_v1_3_0_stock_public_events', REPEAT('0', 64));
