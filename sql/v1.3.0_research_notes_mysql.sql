-- Owner-isolated research notes with source evidence references.
CREATE TABLE IF NOT EXISTS stock_research_notes (
    id CHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    code VARCHAR(10) NOT NULL,
    title VARCHAR(200) NOT NULL,
    body MEDIUMTEXT NOT NULL,
    tags_json JSON NOT NULL,
    evidence_json JSON NOT NULL,
    is_archived TINYINT(1) NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    KEY idx_research_notes_owner_code_updated (owner_id,code,is_archived,updated_at),
    KEY idx_research_notes_owner_updated (owner_id,is_archived,updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0026_v1_3_0_research_notes', REPEAT('0', 64));
