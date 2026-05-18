// router/digest.js
// Extract feature vector from a Claude Code request body.
// MUST stay in sync with learner/features.py — verified by tests/test_digest.js.

const fs = require("fs");
const path = require("path");
const crypto = require("crypto");

const SPEC_PATH = path.join(__dirname, "..", "learner", "features.json");
const SPEC = JSON.parse(fs.readFileSync(SPEC_PATH, "utf8"));

const CODE_FENCE_RE = /```|^\s{4}\S/m;
const ERROR_RE = /\b(error|exception|traceback|stack trace|undefined is not|cannot read|EADDR|ECONN)\b/i;

// Detect web-search tooling in the request body.
// Three shapes exist in the wild:
//   1. Gemini native:         tools: [{ googleSearch: {} }]
//   2. OpenAI web_search:     tools: [{ type: "web_search_preview" }]
//   3. OpenAI function call:  tools: [{ type:"function", function:{name:"web_search"} }]
const WEB_SEARCH_RE_BODY = /"googleSearch"|"web_search_options"|"web_search_preview"/;
const WEB_SEARCH_FN_NAMES = /\bweb_search\b/i;

const approxTokens = (s) => (typeof s === "string" ? Math.ceil(s.length / 4) : 0);

const collectText = (content) => {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .map((b) => {
      if (b.type === "text") return b.text || "";
      if (b.type === "tool_result") {
        const inner = b.content;
        if (typeof inner === "string") return inner;
        if (Array.isArray(inner)) {
          return inner.map((x) => x.text || "").join(" ");
        }
      }
      return "";
    })
    .join(" ");
};

const isAllToolResults = (msg) =>
  msg &&
  msg.role === "user" &&
  Array.isArray(msg.content) &&
  msg.content.length > 0 &&
  msg.content.every((c) => c.type === "tool_result");

function extractFeatures(body) {
  body = body || {};
  const messages = Array.isArray(body.messages) ? body.messages : [];
  const tools = Array.isArray(body.tools) ? body.tools : [];

  const last = messages[messages.length - 1];

  // System prompt length (string or array-of-blocks form)
  let systemText = "";
  if (typeof body.system === "string") systemText = body.system;
  else if (Array.isArray(body.system)) {
    systemText = body.system.map((b) => b.text || "").join(" ");
  }

  // Last *textual* user turn (skip pure tool-result turns)
  let recentUserText = "";
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role !== "user") continue;
    if (isAllToolResults(m)) continue;
    recentUserText = collectText(m.content);
    break;
  }

  // Message length stats
  const lens = messages.map((m) => collectText(m.content).length);
  const meanLen = lens.length ? lens.reduce((a, b) => a + b, 0) / lens.length : 0;
  const maxLen = lens.length ? Math.max(...lens) : 0;

  // Image detection
  const bodyStr = JSON.stringify(body);
  const hasImages = bodyStr.indexOf('"type":"image"') !== -1;

  // Web search detection — three shapes:
  //   1. Gemini native:         tools: [{ googleSearch: {} }]
  //   2. OpenAI web_search:     tools: [{ type: "web_search_preview" }]
  //   3. OpenAI function call:  tools: [{ type:"function", function:{name:"web_search"} }]
  const hasWebSearchBody = WEB_SEARCH_RE_BODY.test(bodyStr);
  const hasWebSearchFn = tools.some(
    (t) =>
      t &&
      t.type === "function" &&
      t.function &&
      WEB_SEARCH_FN_NAMES.test(t.function.name || "")
  );
  const hasWebSearch = hasWebSearchBody || hasWebSearchFn ? 1 : 0;

  // Tool stats
  const toolNames = new Set(tools.map((t) => t.name).filter(Boolean));
  const numToolResultsHist = messages.reduce(
    (n, m) => n + (isAllToolResults(m) ? 1 : 0),
    0
  );

  return {
    total_tokens: Math.ceil(bodyStr.length / 4),
    num_tools: tools.length,
    num_messages: messages.length,
    system_tokens: approxTokens(systemText),
    last_is_tool_result: isAllToolResults(last) ? 1 : 0,
    thinking_budget: (body.thinking && body.thinking.budget_tokens) || 0,
    has_images: hasImages ? 1 : 0,
    has_web_search: hasWebSearch,
    recent_turn_length: recentUserText.length,
    has_code_block: CODE_FENCE_RE.test(recentUserText) ? 1 : 0,
    has_error_text: ERROR_RE.test(recentUserText) ? 1 : 0,
    num_tool_results_hist: numToolResultsHist,
    mean_message_length: meanLen,
    max_message_length: maxLen,
    distinct_tool_names: toolNames.size,
    turn_index: messages.filter((m) => m.role === "user").length,
  };
}

// Vector ordered per spec — deterministic ordering for ML models
function toVector(features) {
  return SPEC.features.map((f) => {
    const v = features[f.name];
    return typeof v === "number" ? v : f.default;
  });
}

function hashFeatures(features) {
  // Coarse hash for caching/dedup. Buckets continuous features.
  const buckets = {
    total_tokens: Math.floor(features.total_tokens / 500),
    num_tools: features.num_tools,
    last_is_tool_result: features.last_is_tool_result,
    thinking_budget: features.thinking_budget > 0 ? 1 : 0,
    has_code_block: features.has_code_block,
    has_error_text: features.has_error_text,
    has_web_search: features.has_web_search,
  };
  return crypto
    .createHash("sha1")
    .update(JSON.stringify(buckets))
    .digest("hex")
    .slice(0, 16);
}

module.exports = { extractFeatures, toVector, hashFeatures, SPEC };
