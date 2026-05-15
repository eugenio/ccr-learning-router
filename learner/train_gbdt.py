"""train_gbdt.py — Train a GradientBoostingClassifier on labeled decisions
and export to JSON for the JS router to consume.

Run from cron daily or after enough new labels accumulate.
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
from features import FEATURE_NAMES, SPEC
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.model_selection import train_test_split

DB_PATH = Path(
    os.environ.get(
        "CCR_LEARNING_DB",
        Path.home() / ".claude-code-router" / "learning" / "db.sqlite",
    )
)
MODELS_DIR = Path(
    os.environ.get(
        "CCR_LEARNING_MODELS",
        Path.home() / ".claude-code-router" / "learning" / "models",
    )
)
MIN_LABELS = SPEC["thresholds"]["min_labels_for_gbdt"]


def load_dataset(
    db: sqlite3.Connection,
) -> tuple[np.ndarray, np.ndarray] | tuple[None, None]:
    rows = db.execute(
        """
        SELECT d.features_json, o.weak_label
        FROM decisions d
        JOIN outcomes o ON o.decision_id = d.id
        WHERE o.weak_label IS NOT NULL
        """
    ).fetchall()
    if not rows:
        return None, None

    X = np.zeros((len(rows), len(FEATURE_NAMES)), dtype=np.float64)  # noqa: N806
    y_list: list[str] = []
    for i, (feat_json, label) in enumerate(rows):
        feats = json.loads(feat_json)
        for j, name in enumerate(FEATURE_NAMES):
            X[i, j] = float(feats.get(name, 0))
        y_list.append(str(label))
    y: np.ndarray = np.array(y_list)
    return X, y


# --- sklearn → JSON serialization -------------------------------------------


def _serialize_tree(sk_tree: Any, lr_used: float) -> list[dict[str, object]]:
    """Walk a sklearn DecisionTreeRegressor and emit a node-array.

    Node format:
      internal: {"f": int, "t": float, "l": int, "r": int}
      leaf:     {"v": float}
    """
    t = sk_tree.tree_
    out: list[dict] = []
    for i in range(t.node_count):
        if t.children_left[i] == -1:  # leaf
            # tree_.value shape: (n_nodes, n_outputs, n_classes) — for GBC
            # regressor sub-trees, this is (n_nodes, 1, 1)
            out.append({"v": float(t.value[i, 0, 0])})
        else:
            out.append(
                {
                    "f": int(t.feature[i]),
                    "t": float(t.threshold[i]),
                    "l": int(t.children_left[i]),
                    "r": int(t.children_right[i]),
                }
            )
    return out


def export_gbdt(clf: GradientBoostingClassifier, n: int) -> dict:
    """Serialize a fitted GradientBoostingClassifier to a JSON-friendly dict.

    sklearn structure for multiclass:
      clf.estimators_ shape: (n_estimators, n_classes)  — one tree per class per round
      clf.init_                                          — initial predictor (we use 'zero' for simplicity)
      clf.classes_                                       — array of class labels
    """
    # Initial log-odds. We trained with init='zero' so this is just zeros.
    n_classes = len(clf.classes_)
    init = [0.0] * n_classes

    trees = []
    tree_class = []
    for round_idx in range(clf.estimators_.shape[0]):
        for class_idx in range(n_classes):
            sub = clf.estimators_[round_idx, class_idx]
            trees.append(_serialize_tree(sub, clf.learning_rate))
            tree_class.append(class_idx)

    return {
        "version": 1,
        "trained_at": time.time(),
        "trained_on": n,
        "n_trees": len(trees),
        "n_features": len(FEATURE_NAMES),
        "feature_names": FEATURE_NAMES,
        "classes": [str(c) for c in clf.classes_],
        "init": init,
        "learning_rate": float(clf.learning_rate),
        "trees": trees,
        "tree_class": tree_class,
    }


# --- main -------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-labels", type=int, default=MIN_LABELS)
    ap.add_argument("--n-estimators", type=int, default=100)
    ap.add_argument("--max-depth", type=int, default=3)
    ap.add_argument("--lr", type=float, default=0.1)
    ap.add_argument("--out", type=Path, default=MODELS_DIR / "gbdt.json")
    args = ap.parse_args()

    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA journal_mode=WAL")
    X, y = load_dataset(db)  # noqa: N806

    if X is None or y is None or len(X) < args.min_labels:
        n = 0 if X is None else len(X)
        print(f"insufficient data: have {n} labels, need {args.min_labels}")
        return 1

    # Need at least 2 classes
    if len(np.unique(y)) < 2:
        print(f"only one class present ({y[0]}); cannot train")
        return 1

    # Hold out 15% for honest accuracy report.
    # Skip stratify if any class has <2 samples (would crash sklearn).
    from collections import Counter

    min_class_count = min(Counter(y).values())
    stratify = y if min_class_count >= 2 else None
    X_tr, X_te, y_tr, y_te = train_test_split(  # noqa: N806
        X, y, test_size=0.15, random_state=42, stratify=stratify
    )

    clf = GradientBoostingClassifier(
        n_estimators=args.n_estimators,
        max_depth=args.max_depth,
        learning_rate=args.lr,
        init="zero",
        random_state=42,
    )
    clf.fit(X_tr, y_tr)

    acc_tr = clf.score(X_tr, y_tr)
    acc_te = clf.score(X_te, y_te)
    print(
        f"trained on {len(X_tr)}, test n={len(X_te)}, train_acc={acc_tr:.3f}, test_acc={acc_te:.3f}"
    )

    # Per-class breakdown
    from sklearn.metrics import classification_report

    print(classification_report(y_te, clf.predict(X_te), digits=3))

    payload = export_gbdt(clf, n=len(X))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write
    tmp = args.out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload))
    tmp.replace(args.out)
    print(f"wrote {args.out} ({args.out.stat().st_size:,} bytes)")

    # Record in meta
    db.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
        ("gbdt_test_accuracy", f"{acc_te:.4f}"),
    )
    db.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
        ("gbdt_trained_at", str(time.time())),
    )
    db.commit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
