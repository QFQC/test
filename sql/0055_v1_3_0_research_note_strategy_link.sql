-- Optional owner-validated strategy association for AI-generated research notes.
ALTER TABLE stock_research_notes
    ADD COLUMN strategy_id CHAR(36) NULL AFTER code,
    ADD INDEX idx_research_note_strategy (strategy_id),
    ADD CONSTRAINT fk_research_note_strategy
        FOREIGN KEY (strategy_id) REFERENCES stock_strategy_definitions(id)
        ON DELETE SET NULL;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0055_v1_3_0_research_note_strategy_link', REPEAT('0', 64));
