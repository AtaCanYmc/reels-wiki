-- library.sqlite schema version 1 (AR-5, LB-1). Timestamps are ISO-8601 UTC text; durations in ms.
-- Search tables (FTS5) and embeddings arrive in later migrations (LB-3, LB-5).

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE sources (
  source_id        TEXT PRIMARY KEY,
  platform         TEXT NOT NULL CHECK (platform IN ('instagram','youtube','tiktok','local','other')),
  native_id        TEXT NOT NULL,
  canonical_url    TEXT,
  legacy_shortcode TEXT UNIQUE,
  creator          TEXT,
  title            TEXT,
  published_at     TEXT,
  duration_ms      INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
  media_sha256     TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  tombstoned_at    TEXT,
  UNIQUE (platform, native_id));

CREATE TABLE captures (
  capture_id    TEXT PRIMARY KEY,
  source_id     TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
  client        TEXT NOT NULL CHECK (client IN ('extension','telegram','ig_export','cli','mcp','http','obsidian','import')),
  captured_at   TEXT NOT NULL,
  raw_url       TEXT NOT NULL,
  collection    TEXT,
  user_note     TEXT,
  job_shortcode TEXT,
  UNIQUE (source_id, client, captured_at));
CREATE INDEX ix_captures_source ON captures(source_id, captured_at);

CREATE TABLE processing_runs (
  run_id           TEXT PRIMARY KEY,
  source_id        TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
  capture_id       TEXT REFERENCES captures(capture_id) ON DELETE SET NULL,
  parent_run_id    TEXT REFERENCES processing_runs(run_id) ON DELETE SET NULL,
  kind             TEXT NOT NULL CHECK (kind IN ('extract','synthesize','reprocess','embed','migrate','import')),
  status           TEXT NOT NULL CHECK (status IN ('running','committed','failed','superseded')),
  pipeline_version TEXT NOT NULL,
  extraction_mode  TEXT,
  contract_version INTEGER,
  config_sha256    TEXT,
  job_shortcode    TEXT,
  lease_token      TEXT,
  stages_json      TEXT NOT NULL DEFAULT '[]',
  tokens_in        INTEGER NOT NULL DEFAULT 0,
  tokens_out       INTEGER NOT NULL DEFAULT 0,
  cost_micros      INTEGER NOT NULL DEFAULT 0,
  duration_ms      INTEGER,
  error            TEXT,
  started_at       TEXT NOT NULL,
  finished_at      TEXT);
CREATE INDEX ix_runs_source ON processing_runs(source_id, started_at);
CREATE UNIQUE INDEX ux_runs_job_token ON processing_runs(job_shortcode, lease_token, kind) WHERE lease_token IS NOT NULL;

CREATE TABLE artifacts (
  artifact_id    TEXT PRIMARY KEY,
  source_id      TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
  run_id         TEXT NOT NULL REFERENCES processing_runs(run_id) DEFERRABLE INITIALLY DEFERRED,
  schema_version INTEGER NOT NULL CHECK (schema_version IN (1,2,3)),
  storage_path   TEXT NOT NULL,
  json_sha256    TEXT NOT NULL,
  is_current     INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0,1)),
  created_at     TEXT NOT NULL,
  UNIQUE (source_id, json_sha256));
CREATE UNIQUE INDEX ux_artifacts_current ON artifacts(source_id) WHERE is_current = 1;
CREATE INDEX ix_artifacts_run ON artifacts(run_id);

CREATE TABLE evidence (
  evidence_id       TEXT PRIMARY KEY,
  source_id         TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
  first_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id) DEFERRABLE INITIALLY DEFERRED,
  run_id            TEXT NOT NULL REFERENCES processing_runs(run_id) DEFERRABLE INITIALLY DEFERRED,
  modality          TEXT NOT NULL CHECK (modality IN ('metadata','caption','subtitle','transcript','ocr','visual')),
  start_ms          INTEGER CHECK (start_ms IS NULL OR start_ms >= 0),
  end_ms            INTEGER CHECK (end_ms IS NULL OR (start_ms IS NOT NULL AND end_ms >= start_ms)),
  timing_source     TEXT NOT NULL CHECK (timing_source IN ('none','vtt','srt','subtitle','whisper','groq','decoder_pts','requested')),
  frame_pts_ms      INTEGER,
  frame_sha256      TEXT,
  text              TEXT NOT NULL,
  search_text       TEXT NOT NULL,
  language          TEXT,
  confidence        REAL CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
  speaker           TEXT,
  producer          TEXT NOT NULL,
  model             TEXT,
  model_revision    TEXT,
  parent_ids        TEXT NOT NULL DEFAULT '[]',
  legacy_id         TEXT,
  CHECK ((timing_source = 'none') = (start_ms IS NULL)));
CREATE INDEX ix_evidence_source ON evidence(source_id, modality, start_ms);
CREATE INDEX ix_evidence_run ON evidence(run_id);
CREATE INDEX ix_evidence_first_artifact ON evidence(first_artifact_id);

CREATE TABLE artifact_evidence (
  artifact_id   TEXT NOT NULL REFERENCES artifacts(artifact_id) ON DELETE CASCADE,
  evidence_id   TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE CASCADE,
  segment_order INTEGER NOT NULL CHECK (segment_order >= 0),
  PRIMARY KEY (artifact_id, evidence_id),
  UNIQUE (artifact_id, segment_order));
CREATE INDEX ix_artifact_evidence_evidence ON artifact_evidence(evidence_id);

CREATE TABLE knowledge_items (
  item_id          TEXT PRIMARY KEY,
  source_id        TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
  run_id           TEXT NOT NULL REFERENCES processing_runs(run_id) DEFERRABLE INITIALLY DEFERRED,
  contract_version INTEGER NOT NULL,
  kind             TEXT NOT NULL CHECK (kind IN ('product','brand','idea','technique','concept','business_idea','design_reference','fact','how_to')),
  assertion        TEXT NOT NULL CHECK (assertion IN ('source_claim','opinion','observation','instruction')),
  title            TEXT NOT NULL,
  statement        TEXT NOT NULL,
  details          TEXT,
  language         TEXT,
  confidence       REAL CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
  review_status    TEXT NOT NULL DEFAULT 'unreviewed' CHECK (review_status IN ('unreviewed','accepted','edited','rejected')),
  lifecycle        TEXT NOT NULL DEFAULT 'active' CHECK (lifecycle IN ('active','superseded','needs_review')),
  superseded_by    TEXT REFERENCES knowledge_items(item_id) ON DELETE SET NULL,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL);
CREATE INDEX ix_items_source ON knowledge_items(source_id, lifecycle);
CREATE INDEX ix_items_kind ON knowledge_items(kind, lifecycle, review_status);
CREATE INDEX ix_items_run ON knowledge_items(run_id);

CREATE TABLE item_overrides (
  item_id    TEXT PRIMARY KEY REFERENCES knowledge_items(item_id) ON DELETE CASCADE,
  title      TEXT, statement TEXT, details TEXT, kind TEXT, tags_json TEXT,
  updated_at TEXT NOT NULL);

CREATE TABLE item_evidence (
  item_id     TEXT NOT NULL REFERENCES knowledge_items(item_id) ON DELETE CASCADE,
  evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE CASCADE,
  role        TEXT NOT NULL DEFAULT 'supports' CHECK (role IN ('supports','context','contradicts')),
  ordinal     INTEGER NOT NULL,
  PRIMARY KEY (item_id, evidence_id));
CREATE INDEX ix_item_evidence_evidence ON item_evidence(evidence_id);

CREATE TABLE item_tags (
  item_id TEXT NOT NULL REFERENCES knowledge_items(item_id) ON DELETE CASCADE,
  tag     TEXT NOT NULL,
  PRIMARY KEY (item_id, tag));
CREATE INDEX ix_item_tags_tag ON item_tags(tag);

CREATE TABLE entities (
  entity_id       TEXT PRIMARY KEY,
  type            TEXT NOT NULL CHECK (type IN ('product','brand','person','organization','tool','place','concept')),
  canonical_name  TEXT NOT NULL,
  normalized_name TEXT NOT NULL,
  url             TEXT,
  created_at      TEXT NOT NULL,
  UNIQUE (type, normalized_name));

CREATE TABLE entity_aliases (
  entity_id        TEXT NOT NULL REFERENCES entities(entity_id) ON DELETE CASCADE,
  normalized_alias TEXT NOT NULL,
  alias            TEXT NOT NULL,
  PRIMARY KEY (entity_id, normalized_alias));
CREATE INDEX ix_alias_lookup ON entity_aliases(normalized_alias);

CREATE TABLE item_entities (
  item_id   TEXT NOT NULL REFERENCES knowledge_items(item_id) ON DELETE CASCADE,
  entity_id TEXT NOT NULL REFERENCES entities(entity_id) ON DELETE CASCADE,
  PRIMARY KEY (item_id, entity_id));
CREATE INDEX ix_item_entities_entity ON item_entities(entity_id);

CREATE TABLE relations (
  relation_id  TEXT PRIMARY KEY,
  subject_type TEXT NOT NULL CHECK (subject_type IN ('item','entity','source')),
  subject_id   TEXT NOT NULL,
  predicate    TEXT NOT NULL CHECK (predicate IN ('mentions','about','related_to','same_as','contradicts','derived_from')),
  object_type  TEXT NOT NULL CHECK (object_type IN ('item','entity','source')),
  object_id    TEXT NOT NULL,
  origin       TEXT NOT NULL CHECK (origin IN ('model','user','rule')),
  run_id       TEXT REFERENCES processing_runs(run_id) ON DELETE SET NULL,
  confidence   REAL,
  state        TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','rejected')),
  created_at   TEXT NOT NULL,
  UNIQUE (subject_type, subject_id, predicate, object_type, object_id));
CREATE INDEX ix_relations_subject ON relations(subject_type, subject_id);
CREATE INDEX ix_relations_object ON relations(object_type, object_id);

CREATE TABLE relation_evidence (
  relation_id TEXT NOT NULL REFERENCES relations(relation_id) ON DELETE CASCADE,
  evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE CASCADE,
  PRIMARY KEY (relation_id, evidence_id));

-- Polymorphic endpoints (decision D10): triggers check inserts and clean up on delete.
CREATE TRIGGER trg_relations_check_ins BEFORE INSERT ON relations BEGIN
  SELECT RAISE(ABORT, 'relation subject does not exist') WHERE
    (NEW.subject_type = 'item' AND NOT EXISTS (SELECT 1 FROM knowledge_items WHERE item_id = NEW.subject_id)) OR
    (NEW.subject_type = 'entity' AND NOT EXISTS (SELECT 1 FROM entities WHERE entity_id = NEW.subject_id)) OR
    (NEW.subject_type = 'source' AND NOT EXISTS (SELECT 1 FROM sources WHERE source_id = NEW.subject_id));
  SELECT RAISE(ABORT, 'relation object does not exist') WHERE
    (NEW.object_type = 'item' AND NOT EXISTS (SELECT 1 FROM knowledge_items WHERE item_id = NEW.object_id)) OR
    (NEW.object_type = 'entity' AND NOT EXISTS (SELECT 1 FROM entities WHERE entity_id = NEW.object_id)) OR
    (NEW.object_type = 'source' AND NOT EXISTS (SELECT 1 FROM sources WHERE source_id = NEW.object_id));
END;
CREATE TRIGGER trg_items_del_rel AFTER DELETE ON knowledge_items BEGIN
  DELETE FROM relations WHERE (subject_type = 'item' AND subject_id = OLD.item_id) OR (object_type = 'item' AND object_id = OLD.item_id);
END;
CREATE TRIGGER trg_entities_del_rel AFTER DELETE ON entities BEGIN
  DELETE FROM relations WHERE (subject_type = 'entity' AND subject_id = OLD.entity_id) OR (object_type = 'entity' AND object_id = OLD.entity_id);
END;
CREATE TRIGGER trg_sources_del_rel AFTER DELETE ON sources BEGIN
  DELETE FROM relations WHERE (subject_type = 'source' AND subject_id = OLD.source_id) OR (object_type = 'source' AND object_id = OLD.source_id);
END;

CREATE TABLE reviews (
  review_id   TEXT PRIMARY KEY,
  target_type TEXT NOT NULL CHECK (target_type IN ('item','relation','entity')),
  target_id   TEXT NOT NULL,
  source_id   TEXT REFERENCES sources(source_id) ON DELETE CASCADE,
  action      TEXT NOT NULL CHECK (action IN ('accept','reject','edit','restore','merge','unmerge')),
  before_json TEXT, after_json TEXT,
  actor       TEXT NOT NULL CHECK (actor IN ('user','rule')),
  created_at  TEXT NOT NULL);
CREATE INDEX ix_reviews_target ON reviews(target_type, target_id, created_at);

CREATE TABLE extraction_rejections (
  rejection_id    INTEGER PRIMARY KEY,
  run_id          TEXT NOT NULL REFERENCES processing_runs(run_id) ON DELETE CASCADE,
  candidate_index INTEGER NOT NULL,
  reason          TEXT NOT NULL CHECK (reason IN ('schema','no_evidence','unknown_evidence','out_of_chunk','duplicate','unsupported_number','unsupported_timestamp','empty_statement','over_limit')),
  detail          TEXT,
  payload_json    TEXT NOT NULL,
  created_at      TEXT NOT NULL);
CREATE INDEX ix_rejections_run ON extraction_rejections(run_id);
