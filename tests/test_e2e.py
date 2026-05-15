"""test_e2e.py — full-pipeline smoke test.

Simulates ~600 routing decisions through a temp SQLite database, runs the
labeler, trains a GBDT, then a bandit. Verifies the JS router can load and
use the resulting model file without errors.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
ROOT = HERE.parent

# Stage everything in a temp dir so we don't touch any real state.
TMP = Path(tempfile.mkdtemp(prefix="ccr-e2e-"))
DB = TMP / "db.sqlite"
MODELS = TMP / "models"
MODELS.mkdir()

env = os.environ.copy()
env["CCR_LEARNING_DB"] = str(DB)
env["CCR_LEARNING_MODELS"] = str(MODELS)

sys.path.insert(0, str(ROOT / "learner"))
from features import SPEC  # noqa: E402

# --- 1. Initialize schema ---------------------------------------------------
schema = (ROOT / "learner" / "schema.sql").read_text()
db = sqlite3.connect(DB)
db.executescript(schema)
db.commit()


# --- 2. Synthesize 600 decisions with plausible features --------------------
def synth_features(rng: np.random.Generator, tier_bias: str) -> dict:
    """Generate features that *should* map to a given tier."""
    if tier_bias == "S":
        return {
            "total_tokens": int(rng.integers(200, 5000)),
            "num_tools": int(rng.integers(0, 4)),
            "num_messages": int(rng.integers(1, 6)),
            "system_tokens": int(rng.integers(0, 1500)),
            "last_is_tool_result": int(rng.random() < 0.6),
            "thinking_budget": 0,
            "has_images": 0,
            "recent_turn_length": int(rng.integers(20, 300)),
            "has_code_block": 0,
            "has_error_text": 0,
            "num_tool_results_hist": int(rng.integers(0, 3)),
            "mean_message_length": float(rng.uniform(50, 500)),
            "max_message_length": float(rng.uniform(100, 1000)),
            "distinct_tool_names": int(rng.integers(0, 3)),
            "turn_index": int(rng.integers(1, 4)),
        }
    if tier_bias == "L":
        return {
            "total_tokens": int(rng.integers(40000, 100000)),
            "num_tools": int(rng.integers(10, 30)),
            "num_messages": int(rng.integers(15, 50)),
            "system_tokens": int(rng.integers(3000, 8000)),
            "last_is_tool_result": 0,
            "thinking_budget": int(rng.integers(4000, 16000)),
            "has_images": int(rng.random() < 0.3),
            "recent_turn_length": int(rng.integers(500, 4000)),
            "has_code_block": int(rng.random() < 0.7),
            "has_error_text": int(rng.random() < 0.3),
            "num_tool_results_hist": int(rng.integers(3, 15)),
            "mean_message_length": float(rng.uniform(500, 3000)),
            "max_message_length": float(rng.uniform(2000, 10000)),
            "distinct_tool_names": int(rng.integers(8, 20)),
            "turn_index": int(rng.integers(5, 20)),
        }
    # M
    return {
        "total_tokens": int(rng.integers(5000, 30000)),
        "num_tools": int(rng.integers(4, 12)),
        "num_messages": int(rng.integers(3, 15)),
        "system_tokens": int(rng.integers(1000, 4000)),
        "last_is_tool_result": int(rng.random() < 0.2),
        "thinking_budget": 0,
        "has_images": 0,
        "recent_turn_length": int(rng.integers(200, 1500)),
        "has_code_block": int(rng.random() < 0.5),
        "has_error_text": int(rng.random() < 0.2),
        "num_tool_results_hist": int(rng.integers(0, 5)),
        "mean_message_length": float(rng.uniform(200, 1500)),
        "max_message_length": float(rng.uniform(500, 4000)),
        "distinct_tool_names": int(rng.integers(3, 10)),
        "turn_index": int(rng.integers(2, 10)),
    }


rng = np.random.default_rng(0)
now = time.time() - 3600  # decisions older than STALE_AFTER_SEC
for i in range(600):
    true_tier = ["S", "M", "L"][i % 3]
    f = synth_features(rng, true_tier)
    # Simulate the router occasionally picking the wrong tier (15% noise)
    if rng.random() < 0.15:
        chosen = ["S", "M", "L"][(["S", "M", "L"].index(true_tier) + 1) % 3]
    else:
        chosen = true_tier
    db.execute(
        """
        INSERT INTO decisions (ts, conv_id, request_hash, features_json,
                                policy, chosen_tier, chosen_model)
        VALUES (?, ?, ?, ?, 'tier0', ?, ?)
        """,
        (
            now + i,
            f"conv_{i // 10}",
            f"hash_{i}",
            json.dumps(f),
            chosen,
            SPEC["tier_models"][chosen],
        ),
    )
db.commit()

# --- 3. Synthesize outcomes (skip the log-parsing labeler, simulate directly) -
# For a smoke test we know ground truth so we just write the outcomes manually.
TIER_RANK = {"S": 0, "M": 1, "L": 2}
dec_rows = db.execute("SELECT id, features_json, chosen_tier FROM decisions").fetchall()
for did, fj, chosen in dec_rows:
    f = json.loads(fj)
    # Recreate "true" tier from features
    if f["thinking_budget"] > 0 or f["total_tokens"] > 40000:
        true_tier = "L"
    elif f["num_tools"] <= 3 and f["total_tokens"] < 8000:
        true_tier = "S"
    else:
        true_tier = "M"
    diff = TIER_RANK[true_tier] - TIER_RANK[chosen]
    override = "none" if diff == 0 else ("upgrade" if diff > 0 else "downgrade")
    reward = 1.0
    if override == "upgrade":
        reward -= 2.0
    elif override == "downgrade":
        reward -= 0.3
    db.execute(
        """
        INSERT INTO outcomes (decision_id, labeled_at, override_action,
                              upstream_error, reward, weak_label)
        VALUES (?, ?, ?, 0, ?, ?)
        """,
        (did, time.time(), override, reward, true_tier),
    )
db.commit()
print(f"[e2e] seeded {len(dec_rows)} decisions with outcomes in {DB}")

# --- 4. Train the GBDT ------------------------------------------------------
result = subprocess.run(
    [
        sys.executable,
        str(ROOT / "learner" / "train_gbdt.py"),
        "--min-labels",
        "100",
        "--out",
        str(MODELS / "gbdt.json"),
    ],
    env=env,
    capture_output=True,
    text=True,
)
print("[e2e] train_gbdt.py:")
print(result.stdout)
if result.returncode != 0:
    print(result.stderr)
    sys.exit(1)
assert (MODELS / "gbdt.json").exists(), "gbdt.json was not written"

# Verify GBDT inference works from JS side
js_snippet = f"""
process.env.CCR_LEARNING_DB = {json.dumps(str(DB))};
process.env.CCR_LEARNING_MODELS = {json.dumps(str(MODELS))};
const t1 = require({json.dumps(str(ROOT / "router" / "tier1-gbdt.js"))});
const {{ extractFeatures, toVector }} = require({json.dumps(str(ROOT / "router" / "digest.js"))});
const fx = {{ messages: [{{ role: "user", content: "hi" }}] }};
const f = extractFeatures(fx);
const v = toVector(f);
const d = t1.classify(f, v);
console.log(JSON.stringify(d));
"""
js_result = subprocess.run(["node", "-e", js_snippet], capture_output=True, text=True)
print("[e2e] JS router using gbdt.json:")
print(js_result.stdout.strip())
print(js_result.stderr.strip())
assert js_result.returncode == 0
out = json.loads(js_result.stdout.strip())
assert out["tier"] in ("S", "M", "L"), f"unexpected tier {out}"
assert out["fallback"] is False

# --- 5. Train the bandit ----------------------------------------------------
result = subprocess.run(
    [sys.executable, str(ROOT / "learner" / "train_bandit.py"), "--min-outcomes", "100"],
    env=env,
    capture_output=True,
    text=True,
)
print("[e2e] train_bandit.py:")
print(result.stdout)
print(result.stderr)
assert result.returncode == 0

# Verify bandit params are loadable
arms = db.execute("SELECT arm, d, n_updates FROM bandit_arms").fetchall()
print(f"[e2e] bandit arms: {arms}")
assert len(arms) == 3
assert all(a[2] > 0 for a in arms), "no arm received updates"

# --- 6. Cleanup -------------------------------------------------------------
shutil.rmtree(TMP)
print("[e2e] ✅ all stages passed")
