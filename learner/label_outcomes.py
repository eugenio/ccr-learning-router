"""label_outcomes.py — derive outcomes from logged decisions.

The router only writes the decision row. This script scans recent decisions and
attaches an outcome by combining three signals:

1. /model override events in the same conversation (the user upgraded/downgraded
   us → strong evidence the chosen tier was wrong).
2. Token cost of the response (only available if CCR's log file is parseable —
   we read ~/.claude-code-router/claude-code-router.log).
3. Upstream errors (4xx/5xx from cortecs.ai, surfaced in CCR logs).

For decisions older than `STALE_AFTER_SEC` with no explicit signal, we accept
the original tier as correct (weak positive label).

Run from cron every ~30 min, or call directly. Idempotent.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

from features import SPEC

DB_PATH = Path(
    os.environ.get(
        "CCR_LEARNING_DB",
        Path.home() / ".claude-code-router" / "learning" / "db.sqlite",
    )
)


def find_latest_ccr_log() -> Path:
    """CCR writes timestamped logs under ~/.claude-code-router/logs/.
    Fall back to the legacy flat file if the directory doesn't exist."""
    logs_dir = Path.home() / ".claude-code-router" / "logs"
    if logs_dir.exists():
        log_files = sorted(
            [p for p in logs_dir.iterdir() if p.suffix == ".log" and p.stat().st_size > 0],
            key=lambda p: p.stat().st_mtime,
        )
        if log_files:
            return log_files[-1]  # most recent
    return Path.home() / ".claude-code-router" / "claude-code-router.log"


CCR_LOG_PATH = Path(
    os.environ.get(
        "CCR_LOG_PATH",
        str(find_latest_ccr_log()),
    )
)

# After this much wall-clock time, an unsignalled decision is assumed accepted.
STALE_AFTER_SEC = 60 * 30

REWARD = SPEC["reward"]
TIERS = SPEC["tiers"]
TIER_RANK = {t: i for i, t in enumerate(TIERS)}

# --- log parsing -------------------------------------------------------------
# CCR log lines vary by version. We look for two patterns:
#   /model switch:    "model command: provider,model"
#   upstream error:   "upstream error" or "status=4|5"
MODEL_SWITCH_RE = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}).*?/model\s+(?P<provider>[\w.-]+),(?P<model>[\w./:-]+)"
)
ERROR_RE = re.compile(r"upstream\s*error|status=[45]\d\d", re.IGNORECASE)


def parse_log_events(log_path: Path, since_unix: float) -> list[dict]:
    """Best-effort extraction of /model switches and errors from CCR's log file."""
    if not log_path.exists():
        return []
    events = []
    try:
        with log_path.open("r", errors="replace") as f:
            for line in f:
                m = MODEL_SWITCH_RE.search(line)
                if m:
                    events.append(
                        {
                            "kind": "model_switch",
                            "ts": _iso_to_unix(m.group("ts")),
                            "provider": m.group("provider"),
                            "model": m.group("model"),
                        }
                    )
                    continue
                if ERROR_RE.search(line):
                    ts = _extract_iso(line)
                    if ts:
                        events.append({"kind": "error", "ts": ts})
    except OSError:
        return []
    return [e for e in events if float(e["ts"]) >= since_unix]


def _extract_iso(line: str) -> float | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})", line)
    return _iso_to_unix(m.group(1)) if m else None


def _iso_to_unix(s: str) -> float:
    s = s.replace(" ", "T")
    try:
        return time.mktime(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0.0


# --- reward composition ------------------------------------------------------


def compose_reward(
    chosen_tier: str,
    override_action: str | None,
    upstream_error: bool,
    completion_tokens: int | None,
) -> float:
    r: float = float(REWARD["baseline"])
    # Incentive to prefer cheaper/faster tiers (S > M > L)
    r += float(REWARD.get("tier_bonus", {}).get(chosen_tier, 0.0))
    if override_action == "upgrade":
        r += float(REWARD["upgrade_override"])
    elif override_action == "downgrade":
        r += float(REWARD["downgrade_override"])
    if upstream_error:
        r += float(REWARD["upstream_error"])
    if completion_tokens:
        r += float(REWARD["cost_coeff"]) * completion_tokens
    return r


def infer_weak_label(chosen: str, override_action: str | None) -> str:
    """What should the policy have done?"""
    if override_action == "upgrade":
        return str(TIERS[min(TIER_RANK[chosen] + 1, len(TIERS) - 1)])
    if override_action == "downgrade":
        return str(TIERS[max(TIER_RANK[chosen] - 1, 0)])
    return chosen


# --- main loop ---------------------------------------------------------------


def label_pending(db: sqlite3.Connection, dry_run: bool = False) -> int:
    now = time.time()

    # Find decisions without outcomes, old enough to label.
    cutoff = now - STALE_AFTER_SEC
    rows = db.execute(
        """
        SELECT d.id, d.ts, d.conv_id, d.chosen_tier, d.chosen_model
        FROM decisions d
        LEFT JOIN outcomes o ON o.decision_id = d.id
        WHERE o.decision_id IS NULL AND d.ts <= ?
        ORDER BY d.ts ASC
        LIMIT 5000
        """,
        (cutoff,),
    ).fetchall()
    if not rows:
        return 0

    # Pull log events covering the same window
    events_since = min(r[1] for r in rows) - 60
    events = parse_log_events(CCR_LOG_PATH, events_since)
    # Index by approximate time bucket
    by_ts = sorted(events, key=lambda e: e["ts"])

    inserts = []
    for decision_id, ts, _conv_id, chosen_tier, _chosen_model in rows:
        override_action: str | None = None
        upstream_error = False

        # Look ±2 minutes after the decision for switch/error events
        window = [e for e in by_ts if ts - 5 <= e["ts"] <= ts + 120]
        for e in window:
            if e["kind"] == "error":
                upstream_error = True
            elif e["kind"] == "model_switch":
                switched = f"{e['provider']},{e['model']}"
                # Compare against chosen by matching tier (lookup via spec)
                switched_tier = _tier_of(switched)
                if switched_tier and switched_tier != chosen_tier:
                    rank_diff = TIER_RANK[switched_tier] - TIER_RANK[chosen_tier]
                    override_action = "upgrade" if rank_diff > 0 else "downgrade"

        reward = compose_reward(chosen_tier, override_action, upstream_error, None)
        weak_label = infer_weak_label(chosen_tier, override_action)

        inserts.append(
            (
                decision_id,
                now,
                None,  # completion_tokens (not parsed from logs in this version)
                1 if upstream_error else 0,
                override_action or "none",
                reward,
                weak_label,
            )
        )

    if dry_run:
        print(f"would label {len(inserts)} decisions", file=sys.stderr)
        return len(inserts)

    db.executemany(
        """
        INSERT INTO outcomes
          (decision_id, labeled_at, completion_tokens, upstream_error,
           override_action, reward, weak_label)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        inserts,
    )
    db.commit()
    return len(inserts)


def _tier_of(provider_model: str) -> str | None:
    for tier, pm in SPEC["tier_models"].items():
        if pm == provider_model:
            return str(tier)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA journal_mode=WAL")
    n = label_pending(db, dry_run=args.dry_run)
    print(f"labeled {n} decisions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
