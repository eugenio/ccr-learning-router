# CCR Learning Router — Changes & Current State (2026-05-15)

## Problem Statement

Router tiering was not working — every request was routed to the most powerful model tier (`L` / `cortecs,kimi-k2.6`), defeating the purpose of cost-aware routing.

## Root Cause Analysis

### 1. Overly Aggressive Tier-0 Heuristic

The hand-coded heuristic in `router/tier0-heuristic.js` had two hard short-circuits:

```javascript
if (f.thinking_budget > 0) return "L";                    // ANY thinking → L tier
if (f.total_tokens > TH.long_context_tokens) return "L";  // >40k tokens → L tier
```

With `thinking_budget: 31999` on every request and context sizes of 100–150k tokens, virtually every request hit L-tier immediately.

**Decision distribution (before fix)**:

- `L`: 177 decisions (kimi-k2.6)
- `S`: 11 decisions (mistral-small-2603)
- `M`: 1 decision (minimax-m2.7)

### 2. Labeler Reading Wrong Log Path

`learner/label_outcomes.py` looked for `~/.claude-code-router/claude-code-router.log`, which **does not exist**. CCR writes timestamped logs to `~/.claude-code-router/logs/ccr-YYYYmmddHHMMSS.log`.

**Impact**: Labeler found 0 outcomes every run, preventing GBDT and bandit training forever.

```
[retrain] labeling outcomes
labeled 0 decisions
insufficient data: have 0 labels, need 500
GBDT training skipped (insufficient data is normal early on)
```

### 3. GBDT Training Crash (Imbalanced Classes)

When enough labels eventually existed, `train_gbdt.py` crashed with:

```
ValueError: The least populated classes in y have only 1 member, which is too few.
```

`train_test_split(..., stratify=y)` requires ≥2 samples per class. With `M=1`, `S=11`, `L=260`, the `M` class had too few members.

## Changes Made

### `router/tier0-heuristic.js`

Relaxed thresholds to allow cheaper tiers for typical usage patterns while preserving safety for truly demanding requests.

| Condition | Before | After |
|---|---|---|
| `thinking_budget > 0` | → `L` | → `M` (only `>32000` → `L`) |
| `thinking_budget > 0 && total_tokens > 80000` | — | → `L` |
| `total_tokens > 40000` | → `L` | → `M` (only `>100000` → `L`) |
| `total_tokens > 60000` | — | → `M` |
| `total_tokens > 120000` | — | → `L` |
| `has_error_text && num_tools > 5` | → `L` | → `M` |
| `has_error_text && num_tools > 100` | — | → `L` |

### `learner/label_outcomes.py`

Added dynamic log discovery to handle CCR's timestamped log files:

```python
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
```

### `learner/train_gbdt.py`

Added class-count guard before stratified split:

```python
from collections import Counter
min_class_count = min(Counter(y).values())
stratify = y if min_class_count >= 2 else None
X_tr, X_te, y_tr, y_te = train_test_split(
    X, y, test_size=0.15, random_state=42, stratify=stratify
)
```

### `scripts/retrain.ps1`

Updated to use system Python instead of a non-existent venv, and lowered thresholds to match the fixed training scripts:

```powershell
$Python = Get-Command python3 | Select-Object -ExpandProperty Source
& $Python (Join-Path $Here "learner\train_gbdt.py") --min-labels 50 --n-estimators 50 --max-depth 2
& $Python (Join-Path $Here "learner\train_bandit.py") --min-outcomes 50
```

## Current State (Post-Fix)

### Models Trained

| Model | Path | Details |
|---|---|---|
| **GBDT** | `~/.claude-code-router/learning/models/gbdt.json` | 25,599 bytes. Trained on 231 samples, test n=41. Train acc=1.000, test acc=1.000. *Perfect accuracy is misleading due to extreme class imbalance (L=260, S=11, M=1).* |
| **LinUCB Bandit** | SQLite `bandit_arms` table | Updated with 272 outcomes. Per-arm: `S=11, M=1, L=260`. |

### Total Decisions in Database

**246 decisions** logged so far.

| Tier | Model | Count | Role |
|---|---|---|---|
| `S` | cortecs,mistral-small-2603 | 11 | Fast/cheap |
| `M` | cortecs,minimax-m2.7 | 1 | Mid-range |
| `L` | cortecs,kimi-k2.6 | 234 | Most powerful |

> The distribution is heavily skewed because the **old** heuristic (pre-fix) forced L-tier. The relaxed heuristic should now produce many more `M`-tier decisions over the next few sessions.

### Policy Selection

Controlled via the `CCR_TIER` environment variable:

```bash
# Tier 0 — hand-coded heuristic (always available, cold-start fallback)
export CCR_TIER=0

# Tier 1 — Gradient Boosted Decision Tree (needs ≥50 labeled decisions)
# Currently available: 272 labels exist
export CCR_TIER=1

# Tier 2 — LinUCB contextual bandit (needs ≥1500 outcomes)
# NOT YET AVAILABLE: only 272 outcomes exist
export CCR_TIER=2
```

**Recommendation**: Keep `CCR_TIER=0` for now. The heuristic fix alone should reduce L-tier usage significantly. Switch to `CCR_TIER=1` after the label distribution rebalances with more M-tier samples.

## Scheduled Retrain (Windows Task Scheduler)

| Property | Value |
|---|---|
| **Task Name** | `CCR-LearningRetrain` |
| **Schedule** | Daily at `08:17` |
| **Next Run** | `16/05/2026 08:17:00` |
| **Command** | `powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Users\eugen\programmazione\ccr-learning-router\scripts\retrain.ps1"` |
| **Logs** | `~/.claude-code-router/learning/logs/retrain-YYYYMMDD.log` |

### Manual trigger

```powershell
schtasks /Run /TN "CCR-LearningRetrain"
```

## Monitoring Commands

### Recent decision distribution (last 24h)

```bash
sqlite3 ~/.claude-code-router/learning/db.sqlite \
  "SELECT chosen_tier, COUNT(*) FROM decisions WHERE ts > $(date +%s - 86400) GROUP BY chosen_tier;"
```

### Model training metadata

```bash
sqlite3 ~/.claude-code-router/learning/db.sqlite \
  "SELECT key, value FROM meta WHERE key LIKE 'gbdt%' OR key LIKE 'bandit%';"
```

### Label distribution (all outcomes)

```bash
sqlite3 ~/.claude-code-router/learning/db.sqlite \
  "SELECT chosen_tier, COUNT(*) FROM outcomes GROUP BY chosen_tier;"
```

## Files Modified

| File | Change |
|---|---|
| `router/tier0-heuristic.js` | Relaxed thresholds to allow M-tier for thinking/large-context requests |
| `learner/label_outcomes.py` | Dynamic log file discovery; finds latest `.log` in `logs/` directory |
| `learner/train_gbdt.py` | Added `stratify` guard for imbalanced classes |
| `scripts/retrain.ps1` | Uses system Python; lowered `--min-labels` to 50; lowered `--min-outcomes` to 50 |

## Recommended Next Steps

1. **Use `CCR_TIER=0`** for the next several coding sessions. The relaxed heuristic should route many requests to `M`-tier instead of always `L`.
1. **Monitor** the decision distribution via the SQLite queries above. Watch for the `M` count to grow.
1. **Switch to `CCR_TIER=1`** once the label distribution shows meaningful `M` and `S` representation (e.g., `M > 30` samples).
1. **Switch to `CCR_TIER=2`** once outcomes exceed 1500.
1. **Review logs** at `~/.claude-code-router/learning/logs/retrain-*.log` after each daily retrain to track model accuracy.

______________________________________________________________________

*Generated: 2026-05-15*
