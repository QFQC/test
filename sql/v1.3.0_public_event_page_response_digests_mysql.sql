-- Add metadata-only per-page response fingerprints to existing CNINFO scan manifests.
-- This stores SHA-256 values only; no source response bodies or announcement content.
ALTER TABLE stock_public_event_scans
    ADD COLUMN page_response_digests_json TEXT NULL
    AFTER page_response_sha256;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0041_v1_3_0_public_event_page_response_digests', REPEAT('0', 64));
