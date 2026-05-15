// router/tier1-gbdt.js
// Inference for a sklearn GradientBoostingClassifier exported as JSON.
// Falls back to tier0 if no model file is found.

const fs = require("fs");
const path = require("path");
const tier0 = require("./tier0-heuristic");

const MODEL_DIR =
  process.env.CCR_LEARNING_MODELS ||
  path.join(
    process.env.HOME || process.env.USERPROFILE || ".",
    ".claude-code-router",
    "learning",
    "models"
  );

const MODEL_PATH = path.join(MODEL_DIR, "gbdt.json");

let model = null;
let mtime = 0;

// Hot-reload model file if it changed on disk. Cheap stat call.
function maybeReload() {
  try {
    const stat = fs.statSync(MODEL_PATH);
    if (stat.mtimeMs === mtime) return;
    model = JSON.parse(fs.readFileSync(MODEL_PATH, "utf8"));
    mtime = stat.mtimeMs;
    console.error(
      `[ccr-router] tier1 model loaded: ${model.n_trees} trees, n=${model.trained_on}`
    );
  } catch (_) {
    // No model file yet → leave model null, fall back to tier0
  }
}

function walkTree(tree, x) {
  let node = tree[0];
  // Iterative descent. Each non-leaf has {f, t, l, r}; leaves have {v}.
  while (node.l !== undefined) {
    node = x[node.f] <= node.t ? tree[node.l] : tree[node.r];
  }
  return node.v;
}

function softmax(z) {
  const m = Math.max(...z);
  const exps = z.map((v) => Math.exp(v - m));
  const s = exps.reduce((a, b) => a + b, 0);
  return exps.map((e) => e / s);
}

function predictProba(x) {
  // For multiclass GBC: scores[c] = init[c] + lr * sum(trees_for_class_c(x))
  const scores = [...model.init]; // copy
  for (let i = 0; i < model.trees.length; i++) {
    const c = model.tree_class[i];
    scores[c] += model.learning_rate * walkTree(model.trees[i], x);
  }
  return softmax(scores);
}

function classify(features, vector) {
  maybeReload();
  if (!model) return { tier: tier0.classify(features), fallback: true };
  const proba = predictProba(vector);
  let best = 0;
  for (let i = 1; i < proba.length; i++) if (proba[i] > proba[best]) best = i;
  return {
    tier: model.classes[best],
    proba,
    fallback: false,
  };
}

module.exports = { classify, MODEL_PATH };
