CREATE TABLE IF NOT EXISTS radar_items (id TEXT PRIMARY KEY, source TEXT NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, published_at TEXT, first_seen TEXT NOT NULL, topic TEXT NOT NULL, signal TEXT, UNIQUE(source,url));
CREATE INDEX IF NOT EXISTS radar_items_time ON radar_items(first_seen);
CREATE INDEX IF NOT EXISTS radar_items_topic ON radar_items(topic,first_seen);
CREATE TABLE IF NOT EXISTS radar_fetches (id TEXT PRIMARY KEY, source TEXT NOT NULL, fetched_at TEXT NOT NULL, status TEXT NOT NULL, fetched INTEGER NOT NULL, inserted INTEGER NOT NULL, error TEXT, etag TEXT, modified TEXT);
CREATE INDEX IF NOT EXISTS radar_fetches_source ON radar_fetches(source,fetched_at);
CREATE TABLE IF NOT EXISTS radar_deliveries (id TEXT PRIMARY KEY, channel TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT);

CREATE TABLE IF NOT EXISTS radar_issuer_audit (symbol TEXT PRIMARY KEY, run_id TEXT NOT NULL, trigger TEXT NOT NULL, checked_at TEXT NOT NULL, status TEXT NOT NULL, candidates INTEGER NOT NULL, details TEXT NOT NULL, approved_urls TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS radar_calendar_events (event_key TEXT PRIMARY KEY, symbol TEXT NOT NULL, event_date TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, run_id TEXT NOT NULL, trigger TEXT NOT NULL, calendar_existing_id TEXT, superseded_by TEXT);

CREATE TABLE IF NOT EXISTS radar_hourly_runs (slot TEXT PRIMARY KEY, run_id TEXT NOT NULL, trigger TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, invocation_id TEXT NOT NULL DEFAULT '');

CREATE TABLE IF NOT EXISTS radar_public_digests (period_days INTEGER NOT NULL, report_date DATE NOT NULL, generated_at TIMESTAMP NOT NULL, report_text TEXT NOT NULL, public_count INTEGER NOT NULL, PRIMARY KEY(period_days,report_date));
