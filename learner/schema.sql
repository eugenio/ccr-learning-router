-- ccr-learning-router schema
-- Designed for concurrent read (router) + write (router + learner).
-- Run with PRAGMA journal_mode=WAL.

PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

-- Every routing decision the router makes.
-- Features are stored as a JSON blob to keep schema additions cheap.
CREATE TABLE IF NOT EXISTS decisions (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  ts              REAL NOT NULL,                     -- unix seconds, fractional
  conv_id         TEXT,                              -- conversation/user id if available
  request_hash    TEXT NOT NULL,                     -- digest hash for dedup/cache
  features_json   TEXT NOT NULL,                     -- {feature_name: value, ...}
  policy          TEXT NOT NULL,                     -- 'tier0' | 'tier1' | 'tier2'
  chosen_tier     TEXT NOT NULL CHECK (chosen_tier IN ('S','M','L')),
  chosen_model    TEXT NOT NULL,                     -- "provider,model"
  -- Tier 2 exploration bookkeeping
  ucb_scores_json TEXT,                              -- {S: ..., M: ..., L: ...}
  was_explore     INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_decisions_ts   ON decisions(ts);
CREATE INDEX IF NOT EXISTS idx_decisions_conv ON decisions(conv_id);
CREATE INDEX IF NOT EXISTS idx_decisions_hash ON decisions(request_hash);

-- Outcomes are attached asynchronously by the labeler.
-- A decision may have zero or one outcome row.
CREATE TABLE IF NOT EXISTS outcomes (
  decision_id        INTEGER PRIMARY KEY REFERENCES decisions(id) ON DELETE CASCADE,
  labeled_at         REAL NOT NULL,
  completion_tokens  INTEGER,
  upstream_error     INTEGER DEFAULT 0,
  override_action    TEXT CHECK (override_action IN ('upgrade','downgrade','none') OR override_action IS NULL),
  reward             REAL,                            -- composite reward
  -- For Tier 1 training only: weak-supervision label = "what tier *should* have been chosen".
  -- Either propagated from chosen_tier (if accepted) or shifted by override.
  weak_label         TEXT CHECK (weak_label IN ('S','M','L'))
);

-- LinUCB state, one row per arm. Updated by train_bandit.py, read by router.
-- A_inv and b are stored as JSON arrays. d = number of features.
CREATE TABLE IF NOT EXISTS bandit_arms (
  arm        TEXT PRIMARY KEY CHECK (arm IN ('S','M','L')),
  d          INTEGER NOT NULL,
  A_inv_json TEXT NOT NULL,    -- d×d matrix as nested array
  b_json     TEXT NOT NULL,    -- d vector as flat array
  n_updates  INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL
);

-- Lightweight key/value store for metadata: model version, last train time, etc.
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
