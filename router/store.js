// router/store.js
// Thin SQLite wrapper for the router. Uses better-sqlite3 (synchronous, fast).
// All operations swallow errors and log to stderr — the router must never crash
// the user's coding session because of a logging hiccup.

const path = require("path");
const fs = require("fs");

let Database;
try {
  Database = require("better-sqlite3");
} catch (_) {
  console.error("[ccr-router] better-sqlite3 not installed; logging disabled");
  Database = null;
}

const DB_PATH =
  process.env.CCR_LEARNING_DB ||
  path.join(
    process.env.HOME || process.env.USERPROFILE || ".",
    ".claude-code-router",
    "learning",
    "db.sqlite"
  );

let db = null;
let stmts = {};

function safeInit() {
  if (!Database) return null;
  try {
    fs.mkdirSync(path.dirname(DB_PATH), { recursive: true });
    db = new Database(DB_PATH);
    db.pragma("journal_mode = WAL");
    db.pragma("synchronous = NORMAL");
    db.pragma("foreign_keys = ON");

    const schemaPath = path.join(__dirname, "..", "learner", "schema.sql");
    if (fs.existsSync(schemaPath)) {
      db.exec(fs.readFileSync(schemaPath, "utf8"));
    }

    stmts.insertDecision = db.prepare(`
      INSERT INTO decisions
        (ts, conv_id, request_hash, features_json, policy,
        chosen_tier, chosen_model, ucb_scores_json, was_explore)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    `);
    stmts.loadBandit = db.prepare(`SELECT * FROM bandit_arms`);
    stmts.loadMeta = db.prepare(`SELECT value FROM meta WHERE key = ?`);
    return db;
  } catch (e) {
    console.error("[ccr-router] db init failed:", e.message);
    db = null;
    return null;
  }
}

safeInit();

function logDecision(row) {
  if (!db) return;
  try {
    stmts.insertDecision.run(
      row.ts,
      row.conv_id || null,
      row.request_hash,
      JSON.stringify(row.features),
      row.policy,
      row.chosen_tier,
      row.chosen_model,
      row.ucb_scores ? JSON.stringify(row.ucb_scores) : null,
      row.was_explore ? 1 : 0
    );
  } catch (e) {
    console.error("[ccr-router] log failed:", e.message);
  }
}

function loadBanditParams() {
  if (!db) return null;
  try {
    const rows = stmts.loadBandit.all();
    if (!rows.length) return null;
    const out = {};
    for (const r of rows) {
      out[r.arm] = {
        d: r.d,
        A_inv: JSON.parse(r.A_inv_json),
        b: JSON.parse(r.b_json),
        n: r.n_updates,
      };
    }
    return out;
  } catch (e) {
    console.error("[ccr-router] bandit load failed:", e.message);
    return null;
  }
}

function loadMeta(key) {
  if (!db) return null;
  try {
    const row = stmts.loadMeta.get(key);
    return row ? row.value : null;
  } catch (_) {
    return null;
  }
}

module.exports = { logDecision, loadBanditParams, loadMeta, DB_PATH };
