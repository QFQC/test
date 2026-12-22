-- Owner-isolated, versioned personal workspace layouts.
CREATE TABLE IF NOT EXISTS stock_workspace_layouts (
    id CHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    name VARCHAR(80) NOT NULL,
    layout_json JSON NOT NULL,
    is_default TINYINT(1) NOT NULL DEFAULT 0,
    version INT NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_workspace_layout_owner_name (owner_id,name),
    KEY idx_workspace_layout_owner_default (owner_id,is_default,updated_at),
    CONSTRAINT ck_workspace_layout_default CHECK (is_default IN (0,1)),
    CONSTRAINT ck_workspace_layout_version CHECK (version >= 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0032_v1_3_0_workspace_layouts', REPEAT('0', 64));
