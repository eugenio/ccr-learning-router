#!/usr/bin/env node
// scripts/probe-reasoning.js
//
// Hits cortecs directly (bypassing CCR) to verify whether a given model
// returns a non-empty `reasoning_content` field when the request carries
// `reasoning: {effort: "high", enabled: true}`. This is the empirical check
// for "does this model actually think when asked to".
//
// Usage:
//   node scripts/probe-reasoning.js kimi-k2.6
//   node scripts/probe-reasoning.js mistral-small-2603
//   node scripts/probe-reasoning.js                       # defaults to kimi-k2.6
//
// Notes:
//   - Reads the cortecs API key from ~/.claude-code-router/config.json.
//   - Sends a small arithmetic prompt that benefits from CoT.
//   - Prints whether reasoning was returned, its length, and a preview.
//   - The API key is never logged.

const fs = require("fs");
const os = require("os");
const path = require("path");

const CONFIG_PATH = path.join(os.homedir(), ".claude-code-router", "config.json");

function loadCortecsKey() {
  const cfg = JSON.parse(fs.readFileSync(CONFIG_PATH, "utf8"));
  const provider = (cfg.Providers || []).find((p) => p.name === "cortecs");
  if (!provider) throw new Error("cortecs provider not found in CCR config");
  if (!provider.api_key) throw new Error("cortecs api_key missing");
  return { url: provider.api_base_url, key: provider.api_key };
}

async function probe(model, withReasoning) {
  const { url, key } = loadCortecsKey();
  const body = {
    model,
    messages: [
      {
        role: "user",
        content:
          "What is 17 * 23? Think step by step before giving the final number.",
      },
    ],
    max_tokens: 512,
    stream: false,
  };
  if (withReasoning) {
    body.reasoning = { effort: "high", enabled: true };
  }

  const t0 = Date.now();
  const res = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${key}`,
    },
    body: JSON.stringify(body),
  });
  const elapsedMs = Date.now() - t0;
  const text = await res.text();

  if (!res.ok) {
    return { ok: false, status: res.status, elapsedMs, error: text.slice(0, 500) };
  }

  const json = JSON.parse(text);
  const msg = json.choices && json.choices[0] && json.choices[0].message;
  const reasoning = msg && msg.reasoning_content;
  const content = msg && msg.content;

  return {
    ok: true,
    status: res.status,
    elapsedMs,
    has_reasoning: typeof reasoning === "string" && reasoning.length > 0,
    reasoning_len: reasoning ? reasoning.length : 0,
    reasoning_preview: reasoning ? reasoning.slice(0, 200) : null,
    content_preview: typeof content === "string" ? content.slice(0, 200) : null,
    usage: json.usage,
  };
}

(async () => {
  const model = process.argv[2] || "kimi-k2.6";
  console.log(`Probing model: ${model}`);
  console.log(`Endpoint: cortecs (key loaded, not logged)`);
  console.log("");

  console.log("=== A. WITHOUT reasoning field ===");
  const a = await probe(model, false);
  console.log(JSON.stringify(a, null, 2));
  console.log("");

  console.log("=== B. WITH reasoning: {effort: 'high', enabled: true} ===");
  const b = await probe(model, true);
  console.log(JSON.stringify(b, null, 2));
  console.log("");

  console.log("=== Verdict ===");
  if (!a.ok && !b.ok) {
    console.log(`Both requests failed; model "${model}" may not exist on cortecs.`);
  } else if (b.ok && b.has_reasoning) {
    console.log(`✅ Model "${model}" DOES think when asked: returned ${b.reasoning_len} chars of reasoning_content.`);
  } else if (b.ok && !b.has_reasoning) {
    console.log(`⚠️  Model "${model}" accepted the reasoning field but returned no reasoning_content. Likely the underlying model has no reasoning mode (silently ignored).`);
  } else {
    console.log(`❌ Request B failed: status=${b.status} error=${b.error}`);
  }
})().catch((e) => {
  console.error("Probe failed:", e.message);
  process.exit(1);
});
