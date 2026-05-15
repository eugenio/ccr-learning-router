"""train_bandit.py — Update LinUCB matrices from newly-observed outcomes.

LinUCB maintains per-arm:
  A_a = λI + Σ x_t x_t^T   (for all rounds where arm a was chosen)
  b_a =       Σ r_t x_t

This script is *incremental*: it processes only outcomes that haven't been
folded in yet (tracked via meta.last_bandit_decision_id).

Features are standardized using running mean/std stored in meta. We refresh
the scaler periodically (every N=500 new outcomes) and rebuild the matrices
from scratch when we do (otherwise the A matrix encodes stale-scale data).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from features import FEATURE_NAMES, SPEC, TIERS

DB_PATH = Path(
    os.environ.get(
        "CCR_LEARNING_DB",
        Path.home() / ".claude-code-router" / "learning" / "db.sqlite",
    )
)
MIN_OUTCOMES = SPEC["thresholds"]["min_outcomes_for_bandit"]

LAMBDA = 1.0  # ridge prior on A (regularization)
RESCALE_EVERY = 500  # rebuild scaler every N new outcomes
D = len(FEATURE_NAMES)


def _meta_get(db: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row else default


def _meta_set(db: sqlite3.Connection, key: str, value: object) -> None:
    db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(value)))


def load_training_set(db: sqlite3.Connection, since_id: int) -> list[Any]:
    """Return list of (decision_id, x, arm, reward) for outcomes > since_id."""
    rows = db.execute(
        """
        SELECT d.id, d.features_json, d.chosen_tier, o.reward
        FROM decisions d
        JOIN outcomes o ON o.decision_id = d.id
        WHERE o.reward IS NOT NULL AND d.id > ?
        ORDER BY d.id ASC
        """,
        (since_id,),
    ).fetchall()
    samples = []
    for did, fj, arm, r in rows:
        f = json.loads(fj)
        x = np.array([float(f.get(n, 0)) for n in FEATURE_NAMES], dtype=np.float64)
        samples.append((did, x, arm, float(r)))
    return samples


def fit_scaler(db: sqlite3.Connection) -> dict[str, Any] | None:
    """Compute mean/std over ALL labeled feature rows. Updated rarely."""
    rows = db.execute(
        """
        SELECT d.features_json
        FROM decisions d
        JOIN outcomes o ON o.decision_id = d.id
        """
    ).fetchall()
    if len(rows) < 50:
        return None
    X = np.zeros((len(rows), D), dtype=np.float64)  # noqa: N806
    for i, (fj,) in enumerate(rows):
        f = json.loads(fj)
        for j, n in enumerate(FEATURE_NAMES):
            X[i, j] = float(f.get(n, 0))
    mean = X.mean(axis=0).tolist()
    std = X.std(axis=0)
    std[std < 1e-6] = 1.0  # avoid div by zero
    return {"mean": mean, "std": std.tolist()}


def load_arms(db: sqlite3.Connection) -> dict[str, Any]:
    """Load current per-arm matrices, or initialize fresh ones."""
    arms = {}
    for tier in TIERS:
        row = db.execute(
            "SELECT d, A_inv_json, b_json, n_updates FROM bandit_arms WHERE arm = ?",
            (tier,),
        ).fetchone()
        if row:
            d_, A_inv_json, b_json, n = row  # noqa: N806
            arms[tier] = {
                "A_inv": np.array(json.loads(A_inv_json)),
                "b": np.array(json.loads(b_json)),
                "n": n,
            }
        else:
            arms[tier] = {
                "A_inv": np.eye(D) / LAMBDA,
                "b": np.zeros(D),
                "n": 0,
            }
    return arms


def save_arms(db: sqlite3.Connection, arms: dict[str, Any]) -> None:
    now = time.time()
    for tier, s in arms.items():
        db.execute(
            """
            INSERT OR REPLACE INTO bandit_arms
                (arm, d, A_inv_json, b_json, n_updates, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                tier,
                D,
                json.dumps(s["A_inv"].tolist()),
                json.dumps(s["b"].tolist()),
                int(s["n"]),
                now,
            ),
        )


def apply_update(arm: dict[str, Any], x: np.ndarray, r: float) -> None:
    """Sherman-Morrison rank-1 update of A_inv, plus b accumulation."""
    A_inv = arm["A_inv"]  # noqa: N806
    Ax = A_inv @ x  # noqa: N806
    denom = 1.0 + float(x @ Ax)
    if denom > 1e-12:
        arm["A_inv"] = A_inv - np.outer(Ax, Ax) / denom
    arm["b"] = arm["b"] + r * x
    arm["n"] += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-outcomes", type=int, default=MIN_OUTCOMES)
    ap.add_argument("--force-rescale", action="store_true")
    args = ap.parse_args()

    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA journal_mode=WAL")

    total_outcomes = db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0]
    if total_outcomes < args.min_outcomes:
        print(f"insufficient outcomes: have {total_outcomes}, need {args.min_outcomes}")
        return 1

    last_id = int(_meta_get(db, "last_bandit_decision_id", 0) or 0)
    last_rescale_id = int(_meta_get(db, "last_rescale_decision_id", 0) or 0)

    # Need to rescale features? Rebuild from scratch when scaler shifts.
    rescale = (
        args.force_rescale
        or (last_id - last_rescale_id) >= RESCALE_EVERY
        or (_meta_get(db, "bandit_scaler") is None)
    )

    if rescale:
        print("refitting feature scaler and rebuilding bandit from scratch")
        scaler = fit_scaler(db)
        if scaler is None:
            print("not enough data to fit scaler")
            return 1
        _meta_set(db, "bandit_scaler", json.dumps(scaler))
        # Reset arms
        arms = {tier: {"A_inv": np.eye(D) / LAMBDA, "b": np.zeros(D), "n": 0} for tier in TIERS}
        since_id = 0
        _meta_set(db, "last_rescale_decision_id", total_outcomes)
    else:
        scaler = json.loads(_meta_get(db, "bandit_scaler"))
        arms = load_arms(db)
        since_id = last_id

    mean = np.array(scaler["mean"])
    std = np.array(scaler["std"])
    std[std < 1e-6] = 1.0

    samples = load_training_set(db, since_id)
    if not samples:
        print("no new outcomes to fold in")
        return 0

    max_id = since_id
    for did, x, arm_label, r in samples:
        if arm_label not in arms:
            continue
        x_scaled = (x - mean) / std
        apply_update(arms[arm_label], x_scaled, r)
        max_id = max(max_id, did)

    save_arms(db, arms)
    _meta_set(db, "last_bandit_decision_id", max_id)
    db.commit()

    print(
        f"updated bandit with {len(samples)} new outcomes; "
        f"per-arm n = " + ", ".join(f"{t}={arms[t]['n']}" for t in TIERS)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
