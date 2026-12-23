-- Optional owner-validated strategy association for AI-generated research notes.
SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_research_notes ADD COLUMN strategy_id CHAR(36) NULL AFTER code',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_research_notes' AND column_name='strategy_id');
PREPARE research_stmt FROM @ddl; EXECUTE research_stmt; DEALLOCATE PREPARE research_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_research_notes ADD INDEX idx_research_note_strategy (strategy_id)',
 'SELECT 1') FROM information_schema.statistics WHERE table_schema=DATABASE()
 AND table_name='stock_research_notes' AND index_name='idx_research_note_strategy');
PREPARE research_stmt FROM @ddl; EXECUTE research_stmt; DEALLOCATE PREPARE research_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_research_notes ADD CONSTRAINT fk_research_note_strategy FOREIGN KEY (strategy_id) REFERENCES stock_strategy_definitions(id) ON DELETE SET NULL',
 'SELECT 1') FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='stock_research_notes' AND constraint_name='fk_research_note_strategy');
PREPARE research_stmt FROM @ddl; EXECUTE research_stmt; DEALLOCATE PREPARE research_stmt;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0055_v1_3_0_research_note_strategy_link', REPEAT('0', 64));
