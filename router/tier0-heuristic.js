// router/tier0-heuristic.js
// Hand-coded routing policy. Always available — cold-start and fallback.
// Returns 'S' | 'M' | 'L'.

const { SPEC } = require("./digest");

const TH = SPEC.thresholds;

function classify(f) {
  // Hard constraints — L-tier truly required
  if (f.thinking_budget > 32000) return "L";
  if (f.total_tokens > 120000) return "L";

  // Extended thinking with large context → L
  if (f.thinking_budget > 0 && f.total_tokens > 80000) return "L";

  // Extended thinking with moderate context → M (saves cost vs always L)
  if (f.thinking_budget > 0) return "M";

  // Large context without thinking → M (relaxed from 40k → 100k for L)
  if (f.total_tokens > 100000) return "L";
  if (f.total_tokens > 60000) return "M";

  // Tool-result continuations are almost always trivial folding.
  if (f.last_is_tool_result && f.total_tokens < 20000) return "S";

  // Subagent-shaped requests: short system, few tools, small context.
  if (
    f.system_tokens < TH.subagent_max_system &&
    f.num_tools <= 3 &&
    f.total_tokens < 8000
  ) {
    return "S";
  }

  // Error-context requests want a real coder, not a fast one.
  if (f.has_error_text && f.num_tools > 100) return "L";
  if (f.has_error_text && f.num_tools > 5) return "M";

  // Many tools + non-trivial context = medium at least.
  if (f.num_tools > 15 && f.total_tokens > 15000) return "M";

  // Pure conversation with code: standard workhorse.
  if (f.has_code_block) return "M";

  // Short text-only chat with no tools: featherweight.
  if (f.num_tools === 0 && f.recent_turn_length < 400) return "S";

  return "M";
}

module.exports = { classify };
