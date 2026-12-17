-- KN-2: add 'unsupported_url' to extraction_rejections.reason. SQLite cannot alter a CHECK constraint,
-- so the table is rebuilt (it has no inbound foreign keys; rows are copied unchanged).
CREATE TABLE extraction_rejections_new (
  rejection_id    INTEGER PRIMARY KEY,
  run_id          TEXT NOT NULL REFERENCES processing_runs(run_id) ON DELETE CASCADE,
  candidate_index INTEGER NOT NULL,
  reason          TEXT NOT NULL CHECK (reason IN ('schema','no_evidence','unknown_evidence','out_of_chunk','duplicate','unsupported_number','unsupported_timestamp','unsupported_url','empty_statement','over_limit')),
  detail          TEXT,
  payload_json    TEXT NOT NULL,
  created_at      TEXT NOT NULL);
INSERT INTO extraction_rejections_new SELECT rejection_id, run_id, candidate_index, reason, detail, payload_json, created_at
  FROM extraction_rejections;
DROP TABLE extraction_rejections;
ALTER TABLE extraction_rejections_new RENAME TO extraction_rejections;
CREATE INDEX ix_rejections_run ON extraction_rejections(run_id);
