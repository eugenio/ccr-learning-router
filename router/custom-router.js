// router/custom-router.js
// CCR custom router entrypoint. Selects a routing policy based on CCR_TIER,
// classifies the request, logs the decision, returns "provider,model" string.

const { extractFeatures, toVector, hashFeatures, SPEC } = require("./digest");
const tier0 = require("./tier0-heuristic");
const tier1 = require("./tier1-gbdt");
const tier2 = require("./tier2-bandit");
const store = require("./store");

const TIER_MODELS = SPEC.tier_models;
const WEB_SEARCH_MODELS = SPEC.web_search_models || {
  native: "cortecs,gemini-2.5-flash",
  fallback: "cortecs,minimax-m2.7",
};

// Inline subagent override — bypasses everything, by design.
const SUBAGENT_RE = /<CCR-SUBAGENT-MODEL>(.+?)<\/CCR-SUBAGENT-MODEL>/;

function getRecentText(body) {
  const msgs = body.messages || [];
  for (let i = msgs.length - 1; i >= 0; i--) {
    const c = msgs[i].content;
    if (typeof c === "string") return c;
    if (Array.isArray(c)) {
      const t = c.find((x) => x.type === "text");
      if (t) return t.text || "";
    }
  }
  return "";
}

module.exports = async function router(req, config) {
  const POLICY = (config && config.tier) || process.env.CCR_TIER || "0";
  let result;
  try {
    const body = req.body || {};

    // 1. Subagent override takes absolute precedence
    const m = SUBAGENT_RE.exec(getRecentText(body));
    if (m) return m[1];

    // 2. Feature extraction
    const features = extractFeatures(body);
    const vector = toVector(features);
    const requestHash = hashFeatures(features);

    // 3. Dispatch by policy tier
    let decision;
    let policyTag;
    if (POLICY === "2") {
      decision = tier2.classify(features, vector);
      policyTag = decision.fallback ? `tier2->${decision.fallback}` : "tier2";
    } else if (POLICY === "1") {
      decision = tier1.classify(features, vector);
      policyTag = decision.fallback ? "tier1->tier0" : "tier1";
    } else {
      decision = { tier: tier0.classify(features) };
      policyTag = "tier0";
    }

    const tier = decision.tier;

    // 3.5 Web search capability override — native Gemini googleSearch.
    // If the request body requests web search grounding, we MUST use a model
    // that advertises that capability. This is orthogonal to tier policy.
    const chosenModel = features.has_web_search ? WEB_SEARCH_MODELS.native : TIER_MODELS[tier];
    if (features.has_web_search) {
      policyTag = `web_search->${tier}`;
    }

    // 4. Log async-fire-and-forget. logDecision swallows errors.
    store.logDecision({
      ts: Date.now() / 1000,
      conv_id: body.metadata && body.metadata.user_id,
      request_hash: requestHash,
      features,
      policy: policyTag,
      chosen_tier: tier,
      chosen_model: chosenModel,
      ucb_scores: decision.scores || null,
      was_explore: decision.was_explore || false,
    });

    result = chosenModel;
  } catch (e) {
    // Catastrophic failure: route to M-tier and log.
    console.error("[ccr-router] dispatch failed:", e.message);
    result = TIER_MODELS.M;
  }

  return result;
};
