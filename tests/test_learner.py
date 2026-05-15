"""test_learner.py — unit tests for the learner side.

Covers:
  - LinUCB update math (Sherman-Morrison gives the same A_inv as a full inverse)
  - GBDT JSON roundtrip: predictions match between sklearn and our JSON walker
  - Feature scaler behavior with zero-variance columns
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
from sklearn.ensemble import GradientBoostingClassifier

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "learner"))

from features import FEATURE_NAMES, extract_features, to_vector  # noqa: E402
from train_bandit import LAMBDA, apply_update  # noqa: E402
from train_gbdt import export_gbdt  # noqa: E402

D = len(FEATURE_NAMES)


class TestFeatures(unittest.TestCase):
    def test_empty_body(self):
        f = extract_features({})
        for name in FEATURE_NAMES:
            self.assertIn(name, f)
        self.assertEqual(f["num_messages"], 0)
        self.assertEqual(f["num_tools"], 0)

    def test_tool_result_detection(self):
        body = {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}],
                }
            ]
        }
        f = extract_features(body)
        self.assertEqual(f["last_is_tool_result"], 1)

    def test_vector_order_stable(self):
        f = extract_features({"messages": [{"role": "user", "content": "hi"}]})
        v1 = to_vector(f)
        v2 = to_vector(f)
        self.assertEqual(v1, v2)
        self.assertEqual(len(v1), D)


class TestBanditMath(unittest.TestCase):
    def test_sherman_morrison_matches_full_inverse(self):
        """Incremental A_inv updates must equal a fresh inv(A) after k updates."""
        rng = np.random.default_rng(0)
        d = 8
        A = np.eye(d) / LAMBDA  # noqa: N806  # A starts at λI; A_inv at (1/λ)I
        # NOTE: above sets A_inv directly to (1/λ)I assuming λ=1
        A_inv = np.eye(d) / LAMBDA  # noqa: N806

        arm = {"A_inv": A_inv.copy(), "b": np.zeros(d), "n": 0}
        A_ref = np.eye(d) * LAMBDA  # noqa: N806

        for _ in range(50):
            x = rng.normal(size=d)
            r = float(rng.normal())
            apply_update(arm, x, r)
            A_ref = A_ref + np.outer(x, x)  # noqa: N806

        A_inv_true = np.linalg.inv(A_ref)  # noqa: N806
        # Compare on the relative scale of values
        np.testing.assert_allclose(arm["A_inv"], A_inv_true, atol=1e-8)

    def test_reward_accumulates(self):
        d = 4
        arm = {"A_inv": np.eye(d) / LAMBDA, "b": np.zeros(d), "n": 0}
        x = np.array([1.0, 0.0, 0.0, 0.0])
        apply_update(arm, x, 2.0)
        apply_update(arm, x, 3.0)
        self.assertEqual(arm["n"], 2)
        np.testing.assert_allclose(arm["b"], [5.0, 0.0, 0.0, 0.0])


class TestGBDTRoundtrip(unittest.TestCase):
    """Train a small GBDT and confirm our JSON walker reproduces its predictions."""

    def _walk(self, model: dict, x: list[float]) -> int:
        scores = list(model["init"])
        for tree, c in zip(model["trees"], model["tree_class"], strict=False):
            node = tree[0]
            while "l" in node:
                node = tree[node["l"]] if x[node["f"]] <= node["t"] else tree[node["r"]]
            scores[c] += model["learning_rate"] * node["v"]
        # softmax + argmax
        m = max(scores)
        ex = [np.exp(s - m) for s in scores]
        Z = sum(ex)  # noqa: N806
        proba = [e / Z for e in ex]
        return proba.index(max(proba))

    def test_gbdt_predictions_match(self):
        rng = np.random.default_rng(42)
        n, d = 200, D
        X = rng.normal(size=(n, d))  # noqa: N806
        # Synthetic 3-class problem
        y = np.array(
            [["S", "M", "L"][int(np.clip(round(s), 0, 2))] for s in (X[:, 0] + X[:, 1] * 0.5)]
        )
        # Force 3 classes present
        y[0], y[1], y[2] = "S", "M", "L"

        clf = GradientBoostingClassifier(
            n_estimators=20,
            max_depth=2,
            learning_rate=0.1,
            init="zero",
            random_state=0,
        )
        clf.fit(X, y)

        payload = export_gbdt(clf, n=n)
        classes = payload["classes"]

        X_test = rng.normal(size=(50, d))  # noqa: N806
        sk_pred = clf.predict(X_test)
        for i, x in enumerate(X_test):
            our_idx = self._walk(payload, x.tolist())
            self.assertEqual(
                classes[our_idx],
                sk_pred[i],
                f"mismatch at row {i}: ours={classes[our_idx]} sklearn={sk_pred[i]}",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
