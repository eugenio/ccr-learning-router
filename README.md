# ccr-learning-router

A self-improving custom router for [claude-code-router](https://github.com/musistudio/claude-code-router).
Routes requests across three model tiers (S/M/L) using progressively more sophisticated decision policies.

## Tiers of the routing *policy* (not to be confused with model tiers)

| Policy | What it is | When it activates |
|---|---|---|
| **Tier 0** | Hand-coded heuristic over digest features | Always available; cold-start fallback |
| **Tier 1** | Gradient-boosted decision tree (sklearn) trained on labeled history | After ≥500 labeled decisions |
| **Tier 2** | LinUCB contextual bandit, updated from outcome rewards | After ≥1500 logged outcomes |

Select policy via `CCR_TIER=0|1|2`. The router falls back automatically if the requested
policy's artifacts aren't ready (e.g. `CCR_TIER=2` with no bandit params → uses Tier 1 → uses Tier 0).

## Data flow

```
   ┌────────────┐    decision    ┌─────────────┐
   │ custom-    │───────────────▶│  SQLite     │
   │ router.js  │                │  decisions  │
   └────────────┘                │  outcomes   │
        ▲                        │  models     │
        │  hot-reloaded params   │  bandit     │
        │                        └─────────────┘
        │                               ▲
        │                               │ writes labels & params
   ┌────┴───────────────────────────────┴────┐
   │  Python learners (cron-driven)          │
   │   label_outcomes.py → train_gbdt.py     │
   │                    → train_bandit.py    │
   └─────────────────────────────────────────┘
```

The router never blocks on a learner. Learners never block the router. They communicate only via SQLite (WAL mode).

## Layout

```
router/         JS, runs in the CCR process
  custom-router.js   entrypoint, dispatches by CCR_TIER
  digest.js          feature extraction (mirrors learner/features.py)
  store.js           SQLite I/O
  tier0-heuristic.js
  tier1-gbdt.js      runs a GBDT exported as JSON
  tier2-bandit.js    LinUCB inference + online update
learner/        Python, runs offline (cron / on-demand)
  schema.sql
  features.json      authoritative feature spec
  features.py        feature extraction, must match digest.js
  label_outcomes.py  weak-supervision labeler
  train_gbdt.py      fits sklearn GBDT, exports to JSON
  train_bandit.py    updates LinUCB matrices from new outcomes
scripts/
  install.sh
  retrain.sh         cron entrypoint
  review.py          CLI for reviewing decisions (named avoiding stdlib `inspect`)
tests/
```

## Installation

```bash
./scripts/install.sh   # creates ~/.claude-code-router/learning/{db.sqlite, models/}
```

Then in `~/.claude-code-router/config.json`:

```json
{
  "CUSTOM_ROUTER_PATH": "/path/to/ccr-learning-router/router/custom-router.js"
}
```

And in your shell:

```bash
export CCR_TIER=0                # start here
export CCR_LEARNING_DB=~/.claude-code-router/learning/db.sqlite
export CCR_LEARNING_MODELS=~/.claude-code-router/learning/models
```

## Lifecycle

1. Start with `CCR_TIER=0`. Use Claude Code normally for ~2 weeks.
1. Run `scripts/retrain.sh` (or wire it to cron, daily). It will:
   - Run the labeler over new decisions
   - Train the GBDT if enough labels exist
   - Update the LinUCB if enough outcomes exist
1. When you see "GBDT trained on N=X" in logs and X≥500, switch to `CCR_TIER=1`.
1. When LinUCB has ≥1500 outcomes, switch to `CCR_TIER=2`.

## Reward signal

The bandit needs a scalar reward per decision. We compose it from:

- `+1.0` baseline (decision was accepted, no override)
- `−2.0` if user issued `/model` to upgrade within the same conversation (we picked too small)
- `−0.3` if user issued `/model` to downgrade (we picked too big)
- `−1.0` if the request errored upstream (tool-call malformation, refusal, etc.)
- `−0.001 × completion_tokens` cost penalty, normalized per tier so L isn't *always* penalized hardest

These weights are in `learner/features.json` and can be tuned without touching code.
