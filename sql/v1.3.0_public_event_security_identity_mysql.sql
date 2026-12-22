-- A source announcement may be associated with more than one security.
-- Keep immutable per-security records while preserving the provider's global event ID.
ALTER TABLE stock_public_events
    DROP INDEX uq_stock_public_event_source_id,
    ADD UNIQUE KEY uq_stock_public_event_source_event_code
        (source, source_event_id, code);

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0036_v1_3_0_public_event_security_identity', REPEAT('0', 64));
