#!/usr/bin/env bash
set -euo pipefail

# Install ccr-learning-router into ~/.claude-code-router/learning

HERE="$(cd "$(dirname "$0")/.." && pwd)"
LEARN_DIR="${CCR_LEARNING_HOME:-$HOME/.claude-code-router/learning}"
DB_PATH="${CCR_LEARNING_DB:-$LEARN_DIR/db.sqlite}"
MODELS_DIR="${CCR_LEARNING_MODELS:-$LEARN_DIR/models}"

mkdir -p "$LEARN_DIR" "$MODELS_DIR"

# --- Node deps for the router -----------------------------------------------
# better-sqlite3 is the only runtime dep. Install into the project, not globally.
cd "$HERE/router"
if [ ! -d node_modules ]; then
  echo ">> installing better-sqlite3 for router/"
  if command -v npm >/dev/null 2>&1; then
    npm init -y > /dev/null
    npm install better-sqlite3 --save
  else
    echo "!! npm not found; install Node.js first" >&2
    exit 1
  fi
fi
cd "$HERE"

# --- Python deps for the learners -------------------------------------------
if command -v python3 >/dev/null 2>&1; then
  if [ ! -d "$LEARN_DIR/venv" ]; then
    echo ">> creating venv at $LEARN_DIR/venv"
    python3 -m venv "$LEARN_DIR/venv"
  fi
  # shellcheck disable=SC1090
  source "$LEARN_DIR/venv/bin/activate"
  pip install --upgrade pip > /dev/null
  pip install numpy scikit-learn > /dev/null
  deactivate
else
  echo "!! python3 not found" >&2
  exit 1
fi

# --- Init the database ------------------------------------------------------
if [ ! -f "$DB_PATH" ]; then
  echo ">> initializing $DB_PATH"
  sqlite3 "$DB_PATH" < "$HERE/learner/schema.sql"
else
  echo ">> applying schema to existing DB (idempotent)"
  sqlite3 "$DB_PATH" < "$HERE/learner/schema.sql"
fi

cat <<EOF

✅ Installed.

Add to your shell rc:
  export CCR_TIER=0
  export CCR_LEARNING_DB="$DB_PATH"
  export CCR_LEARNING_MODELS="$MODELS_DIR"
  export CCR_LEARNING_VENV="$LEARN_DIR/venv"

In ~/.claude-code-router/config.json:
  "CUSTOM_ROUTER_PATH": "$HERE/router/custom-router.js"

Then restart CCR:
  ccr restart

Cron entry for retraining (every 6h):
  0 */6 * * * $HERE/scripts/retrain.sh >> $LEARN_DIR/retrain.log 2>&1
EOF
