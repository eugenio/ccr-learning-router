"""review.py - quick CLI for reviewing routing decisions.

Renamed from inspect.py to avoid shadowing the Python stdlib `inspect` module,
which Python 3.13+ imports transitively during venv creation.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

DB_PATH = Path(
    os.environ.get(
        "CCR_LEARNING_DB",
        Path.home() / ".claude-code-router" / "learning" / "db.sqlite",
    )
)


def cmd_summary(db, args):
    n = db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    n_outcomes = db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0]
    print(f"decisions: {n}")
    print(f"outcomes:  {n_outcomes} ({100 * n_outcomes / max(n, 1):.1f}% labeled)")

    print("\ntier distribution:")
    for tier, c in db.execute("SELECT chosen_tier, COUNT(*) FROM decisions GROUP BY chosen_tier"):
        print(f"  {tier}: {c:>6} ({100 * c / n:.1f}%)")

    print("\npolicy distribution:")
    for policy, c in db.execute("SELECT policy, COUNT(*) FROM decisions GROUP BY policy"):
        print(f"  {policy:<20} {c}")

    print("\noverride rate (labeled decisions only):")
    rows = db.execute(
        "SELECT override_action, COUNT(*) FROM outcomes GROUP BY override_action"
    ).fetchall()
    for action, c in rows:
        print(f"  {action or 'unknown':<12} {c}")

    print("\nmean reward by chosen tier:")
    for tier, mean_r, n_r in db.execute(
        """
        SELECT d.chosen_tier, AVG(o.reward), COUNT(*)
        FROM decisions d JOIN outcomes o ON o.decision_id = d.id
        GROUP BY d.chosen_tier
        """
    ):
        print(f"  {tier}: mean={mean_r:.3f}  n={n_r}")


def cmd_recent(db, args):
    rows = db.execute(
        """
        SELECT d.id, d.ts, d.chosen_tier, d.policy,
               o.override_action, o.reward
        FROM decisions d LEFT JOIN outcomes o ON o.decision_id = d.id
        ORDER BY d.id DESC LIMIT ?
        """,
        (args.n,),
    ).fetchall()
    for did, ts, tier, policy, override, reward in rows:
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
        ov = f"override={override}" if override and override != "none" else ""
        rw = f"r={reward:.2f}" if reward is not None else "r=?"
        print(f"#{did:<6} {when}  {tier}  [{policy:<15}] {rw}  {ov}")


def cmd_dump(db, args):
    row = db.execute("SELECT features_json FROM decisions WHERE id = ?", (args.id,)).fetchone()
    if not row:
        print(f"no decision {args.id}", file=sys.stderr)
        return 1
    print(json.dumps(json.loads(row[0]), indent=2))


def cmd_label(db, args):
    """Manual override: force a weak_label on a decision."""
    if args.label not in ("S", "M", "L"):
        print("label must be S, M, or L", file=sys.stderr)
        return 1
    db.execute(
        """
        INSERT OR REPLACE INTO outcomes
          (decision_id, labeled_at, weak_label, reward, override_action, upstream_error)
        VALUES (?, ?, ?, 1.0, 'none', 0)
        """,
        (args.id, time.time(), args.label),
    )
    db.commit()
    print(f"labeled decision {args.id} as {args.label}")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("summary")
    p_recent = sub.add_parser("recent")
    p_recent.add_argument("-n", type=int, default=20)
    p_dump = sub.add_parser("dump")
    p_dump.add_argument("id", type=int)
    p_label = sub.add_parser("label")
    p_label.add_argument("id", type=int)
    p_label.add_argument("label")

    args = ap.parse_args()
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA journal_mode=WAL")
    return {
        "summary": cmd_summary,
        "recent": cmd_recent,
        "dump": cmd_dump,
        "label": cmd_label,
    }[args.cmd](db, args) or 0


if __name__ == "__main__":
    sys.exit(main())
