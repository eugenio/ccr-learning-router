#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
LEARN_DIR="${CCR_LEARNING_HOME:-$HOME/.claude-code-router/learning}"
VENV="${CCR_LEARNING_VENV:-$LEARN_DIR/venv}"

# shellcheck disable=SC1090
source "$VENV/bin/activate"

echo "[retrain] $(date -Iseconds) — labeling outcomes"
python3 "$HERE/learner/label_outcomes.py" || true

echo "[retrain] $(date -Iseconds) — training GBDT"
python3 "$HERE/learner/train_gbdt.py" || echo "GBDT training skipped"

echo "[retrain] $(date -Iseconds) — updating LinUCB"
python3 "$HERE/learner/train_bandit.py" || echo "bandit update skipped"

deactivate
echo "[retrain] done"
