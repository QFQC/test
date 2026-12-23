-- V1.3.0 per-watchlist stock notes and persistent list display preferences.
CREATE TABLE IF NOT EXISTS user_watchlist_stock_notes (
 watchlist_id BIGINT UNSIGNED NOT NULL,
 stock_code VARCHAR(20) NOT NULL,
 note VARCHAR(500) NOT NULL,
 updated_at DATETIME(6) NOT NULL,
 PRIMARY KEY (watchlist_id,stock_code),
 CONSTRAINT fk_watchlist_note_member FOREIGN KEY (watchlist_id,stock_code)
   REFERENCES user_watchlist_stocks(watchlist_id,stock_code) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS user_watchlist_preferences (
 watchlist_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
 sort_by VARCHAR(16) NOT NULL DEFAULT 'code-asc',
 visible_columns_json TEXT NOT NULL,
 updated_at DATETIME(6) NOT NULL,
 CONSTRAINT fk_watchlist_preferences_list FOREIGN KEY (watchlist_id)
   REFERENCES user_watchlists(id) ON DELETE CASCADE,
 CONSTRAINT ck_watchlist_preferences_sort CHECK (sort_by IN ('code-asc','code-desc','name-asc','added-desc'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0054_v1_3_0_watchlist_notes_preferences', REPEAT('0', 64));
