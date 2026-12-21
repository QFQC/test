-- Mark champions promoted before this migration as already past the new
-- post-promotion observation window. Only promotions created after this
-- migration enter the active champion probation monitor.
INSERT IGNORE INTO ml_stock_pool_model_audit
    (owner_id,pool_id,horizon_days,action,from_version_id,to_version_id,
     reason,snapshot_json,idempotency_key)
SELECT
    l.owner_id,
    l.pool_id,
    l.horizon_days,
    'promotion_observation_completed',
    l.previous_version_id,
    l.champion_version_id,
    'V1.2.1 upgrade backfill: preserve existing active champion state',
    JSON_OBJECT(
        'legacy_backfill', TRUE,
        'backfilled_at', CURRENT_TIMESTAMP(6)
    ),
    SHA2(
        CONCAT(
            l.owner_id, ':', l.pool_id, ':', l.horizon_days,
            ':promotion-observation-complete:', l.champion_version_id
        ),
        256
    )
FROM ml_stock_pool_model_lifecycle l
WHERE l.rollout_state='active'
  AND l.champion_version_id IS NOT NULL
  AND EXISTS (
      SELECT 1
      FROM ml_stock_pool_model_audit promoted
      WHERE promoted.owner_id=l.owner_id
        AND promoted.pool_id=l.pool_id
        AND promoted.horizon_days=l.horizon_days
        AND promoted.action='promoted'
        AND promoted.to_version_id=l.champion_version_id
  )
  AND NOT EXISTS (
      SELECT 1
      FROM ml_stock_pool_model_audit completed
      WHERE completed.owner_id=l.owner_id
        AND completed.pool_id=l.pool_id
        AND completed.horizon_days=l.horizon_days
        AND completed.action='promotion_observation_completed'
        AND completed.to_version_id=l.champion_version_id
  );

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0019_v1_2_1_promotion_observation', REPEAT('0',64));
