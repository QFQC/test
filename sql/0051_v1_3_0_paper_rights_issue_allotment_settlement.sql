-- Persist source-confirmed rights allotment settlement and waiver/refund outcomes.
ALTER TABLE paper_rights_issue_subscriptions
    DROP CHECK ck_paper_rights_subscription_status,
    ADD COLUMN waived_quantity INT NOT NULL DEFAULT 0 AFTER status,
    ADD COLUMN allotted_quantity INT NULL AFTER waived_quantity,
    ADD COLUMN refund_amount DECIMAL(20,4) NULL AFTER allotted_quantity,
    ADD COLUMN allotment_fact_id VARCHAR(36) NULL AFTER refund_amount,
    ADD COLUMN allotment_review_id VARCHAR(36) NULL AFTER allotment_fact_id,
    ADD COLUMN allotment_document_sha256 CHAR(64) NULL AFTER allotment_review_id,
    ADD COLUMN settled_at DATETIME NULL AFTER allotment_document_sha256,
    ADD CONSTRAINT ck_paper_rights_subscription_status
        CHECK (status IN ('pending_allotment','allotted','partially_allotted','not_allotted')),
    ADD CONSTRAINT ck_paper_rights_subscription_waived
        CHECK (waived_quantity >= 0 AND waived_quantity <= unsubscribed_quantity),
    ADD CONSTRAINT ck_paper_rights_subscription_settlement
        CHECK (
            (status = 'pending_allotment' AND allotted_quantity IS NULL
             AND refund_amount IS NULL AND settled_at IS NULL)
            OR
            (status != 'pending_allotment' AND allotted_quantity IS NOT NULL
             AND allotted_quantity >= 0 AND allotted_quantity <= subscribed_quantity
             AND refund_amount IS NOT NULL AND refund_amount >= 0
             AND settled_at IS NOT NULL AND waived_quantity = unsubscribed_quantity)
        );

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0051_v1_3_0_paper_rights_issue_allotment_settlement', REPEAT('0', 64));
