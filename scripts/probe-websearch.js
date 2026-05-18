#!/usr/bin/env node
// scripts/probe-websearch.js
//
// Probes whether cortecs correctly routes a web-search request to Gemini and
// whether grounding metadata / cost is returned. Mirrors the Real-world Probe
// Notes from the feature integration discussion.
//
// Usage:
//   node scripts/probe-websearch.js                    # native googleSearch
//   node scripts/probe-websearch.js web_search_options # OpenAI-style
//   node scripts/probe-websearch.js plain              # no tools baseline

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

async function probe(variant) {
  const { url, key } = loadCortecsKey();
  const body = {
    model: "gemini-2.5-flash",
    messages: [
      {
        role: "user",
        content: "What are today's top news headlines?",
      },
    ],
    max_tokens: 512,
    stream: false,
  };

  if (variant === "googleSearch") {
    body.tools = [{ googleSearch: {} }];
  } else if (variant === "web_search_options") {
    body.tools = [{ name: "web_search_preview", web_search_options: {} }];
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
    return { ok: false, variant, status: res.status, elapsedMs, error: text.slice(0, 800) };
  }

  const json = JSON.parse(text);
  return {
    ok: true,
    variant,
    status: res.status,
    elapsedMs,
    model: json.model || null,
    content: json.choices?.[0]?.message?.content || null,
    usage: json.usage || null,
    cost: json.cost || null,
    has_grounding:
      json.vertex_ai_grounding_metadata !== undefined ||
      (json.choices?.[0]?.message?.grounding_metadata !== undefined),
    raw_grounding: json.vertex_ai_grounding_metadata || json.choices?.[0]?.message?.grounding_metadata || null,
  };
}

(async () => {
  const variant = process.argv[2] || "googleSearch";
  if (!["googleSearch", "web_search_options", "plain"].includes(variant)) {
    console.error("Usage: node scripts/probe-websearch.js [googleSearch|web_search_options|plain]");
    process.exit(1);
  }

  console.log(`Probing variant: ${variant}`);
  console.log(`Endpoint: cortecs (key loaded, not logged)`);
  console.log("");

  const result = await probe(variant);
  console.log(JSON.stringify(result, null, 2));

  console.log("\n=== Verdict ===");
  if (!result.ok) {
    console.log(`❌ Request failed: HTTP ${result.status}`);
    console.log(`   Error: ${result.error}`);
  } else {
    console.log(`✅ HTTP ${result.status} in ${result.elapsedMs}ms`);
    console.log(`   Model returned: ${result.model || "unknown"}`);
    console.log(`   Cost (micro-EUR): ${JSON.stringify(result.cost)}`);
    console.log(`   Grounding returned: ${result.has_grounding ? "YES" : "NO"}`);
    if (result.has_grounding) {
      console.log("   Raw grounding snippet:");
      console.log(JSON.stringify(result.raw_grounding, null, 2).slice(0, 600));
    }
    if (result.content) {
      console.log("\n   Content preview:");
      console.log(result.content.slice(0, 400));
    }
  }
})().catch((e) => {
  console.error("Probe failed:", e.message);
  process.exit(1);
});
