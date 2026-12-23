-- Persist source-confirmed rights allotment settlement and waiver/refund outcomes.
-- Guard every DDL change so release verification can replay this migration safely.
SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD COLUMN waived_quantity INT NOT NULL DEFAULT 0 AFTER status',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND column_name='waived_quantity');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD COLUMN allotted_quantity INT NULL AFTER waived_quantity',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND column_name='allotted_quantity');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD COLUMN refund_amount DECIMAL(20,4) NULL AFTER allotted_quantity',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND column_name='refund_amount');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD COLUMN allotment_fact_id VARCHAR(36) NULL AFTER refund_amount',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND column_name='allotment_fact_id');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD COLUMN allotment_review_id VARCHAR(36) NULL AFTER allotment_fact_id',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND column_name='allotment_review_id');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD COLUMN allotment_document_sha256 CHAR(64) NULL AFTER allotment_review_id',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND column_name='allotment_document_sha256');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD COLUMN settled_at DATETIME NULL AFTER allotment_document_sha256',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND column_name='settled_at');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0, 'SELECT 1',
 'ALTER TABLE paper_rights_issue_subscriptions DROP CHECK ck_paper_rights_subscription_status')
 FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions'
 AND constraint_name='ck_paper_rights_subscription_status' AND constraint_type='CHECK');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD CONSTRAINT ck_paper_rights_subscription_status CHECK (status IN (''pending_allotment'',''allotted'',''partially_allotted'',''not_allotted''))',
 'SELECT 1') FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND constraint_name='ck_paper_rights_subscription_status');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD CONSTRAINT ck_paper_rights_subscription_waived CHECK (waived_quantity >= 0 AND waived_quantity <= unsubscribed_quantity)',
 'SELECT 1') FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND constraint_name='ck_paper_rights_subscription_waived');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE paper_rights_issue_subscriptions ADD CONSTRAINT ck_paper_rights_subscription_settlement CHECK ((status = ''pending_allotment'' AND allotted_quantity IS NULL AND refund_amount IS NULL AND settled_at IS NULL) OR (status != ''pending_allotment'' AND allotted_quantity IS NOT NULL AND allotted_quantity >= 0 AND allotted_quantity <= subscribed_quantity AND refund_amount IS NOT NULL AND refund_amount >= 0 AND settled_at IS NOT NULL AND waived_quantity = unsubscribed_quantity))',
 'SELECT 1') FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='paper_rights_issue_subscriptions' AND constraint_name='ck_paper_rights_subscription_settlement');
PREPARE rights_stmt FROM @ddl; EXECUTE rights_stmt; DEALLOCATE PREPARE rights_stmt;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0051_v1_3_0_paper_rights_issue_allotment_settlement', REPEAT('0', 64));
