// router/tier2-bandit.js
// LinUCB contextual bandit. Inference only — updates happen offline in
// learner/train_bandit.py. We do, however, refresh params from SQLite
// periodically so the router uses freshly-trained policies without restart.

const tier1 = require("./tier1-gbdt");
const tier0 = require("./tier0-heuristic");
const store = require("./store");

const ALPHA = parseFloat(process.env.CCR_BANDIT_ALPHA || "1.0"); // exploration coef
const REFRESH_INTERVAL_MS = 60_000; // reload params every minute

let params = null;
let scaler = null; // {mean: [d], std: [d]} — z-score normalization
let lastRefresh = 0;
let nObservations = 0;

function maybeRefresh() {
  const now = Date.now();
  if (now - lastRefresh < REFRESH_INTERVAL_MS && params !== null) return;
  lastRefresh = now;

  const fresh = store.loadBanditParams();
  if (!fresh) return; // not trained yet

  // Validate all arms present
  const arms = ["S", "M", "L"];
  if (!arms.every((a) => fresh[a])) return;
  params = fresh;
  nObservations = Math.min(...arms.map((a) => fresh[a].n));

  // Scaler is stored in meta as JSON {mean: [...], std: [...]}
  const scalerJson = store.loadMeta("bandit_scaler");
  if (scalerJson) {
    try {
      scaler = JSON.parse(scalerJson);
    } catch (_) {
      scaler = null;
    }
  }
}

// ---------- numeric primitives (d~15, no need for a real lib) ---------------

function scale(x) {
  if (!scaler) return x;
  return x.map((v, i) => {
    const std = scaler.std[i] || 1;
    return (v - scaler.mean[i]) / std;
  });
}

function matVec(M, v) {
  const d = v.length;
  const out = new Array(d).fill(0);
  for (let i = 0; i < d; i++) {
    const row = M[i];
    let s = 0;
    for (let j = 0; j < d; j++) s += row[j] * v[j];
    out[i] = s;
  }
  return out;
}

function dot(a, b) {
  let s = 0;
  for (let i = 0; i < a.length; i++) s += a[i] * b[i];
  return s;
}

// ---------- selection -------------------------------------------------------

function ucbScores(vector) {
  const x = scale(vector);
  const out = {};
  for (const arm of ["S", "M", "L"]) {
    const p = params[arm];
    const Ax = matVec(p.A_inv, x);
    const theta = matVec(p.A_inv, p.b);
    const mean = dot(theta, x);
    const variance = dot(x, Ax);
    const bonus = ALPHA * Math.sqrt(Math.max(variance, 0));
    out[arm] = { mean, bonus, score: mean + bonus };
  }
  return out;
}

function argmaxArm(scores) {
  let best = "S";
  let bestScore = -Infinity;
  for (const arm of ["S", "M", "L"]) {
    if (scores[arm].score > bestScore) {
      bestScore = scores[arm].score;
      best = arm;
    }
  }
  return best;
}

// ---------- public classify -------------------------------------------------

function classify(features, vector) {
  maybeRefresh();

  if (!params) {
    // Cold start: defer to tier1, which itself falls back to tier0.
    const t1 = tier1.classify(features, vector);
    return { tier: t1.tier, fallback: "tier1" };
  }

  // Hard constraints still apply — bandit doesn't get to violate them.
  if (features.thinking_budget > 0) return { tier: "L", forced: "thinking" };
  if (features.total_tokens > 40000)
    return { tier: "L", forced: "long_context" };

  const scores = ucbScores(vector);
  const chosen = argmaxArm(scores);

  // Was this primarily an exploration choice (bonus > mean delta)?
  const sortedMeans = Object.values(scores)
    .map((s) => s.mean)
    .sort((a, b) => b - a);
  const meanGap = sortedMeans[0] - sortedMeans[1];
  const wasExplore = scores[chosen].bonus > meanGap;

  return {
    tier: chosen,
    scores,
    was_explore: wasExplore,
    fallback: false,
    n_observations: nObservations,
  };
}

module.exports = { classify };
