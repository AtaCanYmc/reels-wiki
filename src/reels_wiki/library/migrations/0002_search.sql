-- LB-3: lexical search. Both tables hold text normalized by core.text.normalize_search, written by the
-- store (the normalization lives in Python, so it cannot run in triggers). The store rebuilds them when
-- meta.normalization_version differs from the code's version.
CREATE VIRTUAL TABLE items_fts USING fts5(
  item_id UNINDEXED, title, statement, entities, tags, details,
  tokenize = 'unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE evidence_fts USING fts5(
  evidence_id UNINDEXED, source_id UNINDEXED, body,
  tokenize = 'unicode61 remove_diacritics 2');
-- bm25 column weights for items_fts (title, statement, entities, tags, details). Changed only through the
-- retrieval gate (LB-4), together with fts_policy_version.
INSERT OR REPLACE INTO meta (key, value) VALUES ('fts_policy_version', '1');
INSERT OR REPLACE INTO meta (key, value) VALUES ('fts_item_weights', '4,5,2,2,1');
INSERT OR REPLACE INTO meta (key, value) VALUES ('normalization_version', '0');
