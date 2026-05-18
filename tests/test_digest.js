// tests/test_digest.js
// Verifies digest.js and learner/features.py extract identical features.
// Run: node tests/test_digest.js

const path = require("path");
const fs = require("fs");
const { execSync } = require("child_process");
const { extractFeatures, toVector } = require("../router/digest");

const FIXTURES = [
  {
    name: "simple_chat",
    body: {
      messages: [{ role: "user", content: "What time is it in Strasbourg?" }],
      system: "You are helpful.",
    },
  },
  {
    name: "tool_result_continuation",
    body: {
      messages: [
        { role: "user", content: "Read package.json" },
        {
          role: "assistant",
          content: [
            { type: "tool_use", id: "t1", name: "read_file", input: {} },
          ],
        },
        {
          role: "user",
          content: [
            { type: "tool_result", tool_use_id: "t1", content: "{...}" },
          ],
        },
      ],
      tools: [{ name: "read_file" }],
      system: [{ type: "text", text: "You are a coder." }],
    },
  },
  {
    name: "plan_mode",
    body: {
      messages: [{ role: "user", content: "```python\nprint('hi')\n```" }],
      thinking: { budget_tokens: 8000 },
      tools: Array.from({ length: 20 }, (_, i) => ({ name: `tool_${i}` })),
    },
  },
  {
    name: "error_context",
    body: {
      messages: [
        {
          role: "user",
          content:
            "Got a TypeError: cannot read property 'x' of undefined. Help!",
        },
      ],
      tools: [{ name: "bash" }, { name: "read_file" }, { name: "str_replace" }],
    },
  },
  {
    name: "web_search",
    body: {
      messages: [
        {
          role: "user",
          content: [{ type: "text", text: "What are today's news headlines?" }],
        },
      ],
      tools: [{ googleSearch: {} }],
      system: "You are a helpful browser assistant.",
    },
  },
  {
    name: "web_search_fn",
    body: {
      messages: [
        {
          role: "user",
          content: [{ type: "text", text: "Latest stock prices" }],
        },
      ],
      tools: [{ type: "function", function: { name: "web_search", description: "" } }],
      system: "You are a market analyst.",
    },
  },
];

function deepClose(a, b, eps = 1e-6) {
  if (typeof a === "number" && typeof b === "number") {
    return Math.abs(a - b) <= eps;
  }
  if (typeof a !== typeof b) return false;
  if (a && typeof a === "object") {
    const ka = Object.keys(a).sort();
    const kb = Object.keys(b).sort();
    if (ka.join() !== kb.join()) return false;
    return ka.every((k) => deepClose(a[k], b[k], eps));
  }
  return a === b;
}

const tmpDir = __dirname;
const tmpFixture = path.join(tmpDir, '.fixtures.json');
fs.writeFileSync(tmpFixture, JSON.stringify(FIXTURES, null, 2));

// Write the Python script to a file, then execute it. Python inline -c escaping
// varies by platform and shell, so this is more robust.
const pyScriptPath = path.join(tmpDir, '.digest_test.py');
const pyScript = `
import json, sys
sys.path.insert(0, ${JSON.stringify(path.join(__dirname, '..', 'learner'))})
from features import extract_features, to_vector
fixtures = json.load(open(${JSON.stringify(tmpFixture)}))
out = []
for fx in fixtures:
    f = extract_features(fx['body'])
    out.append({'name': fx['name'], 'features': f, 'vector': to_vector(f)})
print(json.dumps(out))
`;
fs.writeFileSync(pyScriptPath, pyScript);

function python3() {
  try { execSync('python3 --version', { encoding: 'utf8', windowsHide: true }); return 'python3'; } catch (_) {}
  try { execSync('py --version', { encoding: 'utf8', windowsHide: true }); return 'py'; } catch (_) {}
  try { execSync('python --version', { encoding: 'utf8', windowsHide: true }); return 'python'; } catch (_) {}
  return 'python3'; // give up, let it fail cleanly
}

let pyOutput;
try {
  pyOutput = execSync(`${python3()} ${pyScriptPath}`, { encoding: 'utf8', windowsHide: true });
} catch (e) {
  console.error('python3 invocation failed:', e.message);
  console.error('ensure python3 + numpy are installed (the digest test only needs python3).');
  process.exit(1);
}
fs.unlinkSync(pyScriptPath);
fs.unlinkSync(tmpFixture);
const pyResults = JSON.parse(pyOutput);

let failed = 0;
for (const fx of FIXTURES) {
  const jsFeatures = extractFeatures(fx.body);
  const jsVector = toVector(jsFeatures);
  const py = pyResults.find((r) => r.name === fx.name);
  if (!py) {
    console.error(`✗ ${fx.name}: no python result`);
    failed++;
    continue;
  }
  const fEqual = deepClose(jsFeatures, py.features);
  const vEqual = deepClose(jsVector, py.vector);
  if (fEqual && vEqual) {
    console.log(`✓ ${fx.name}`);
  } else {
    console.error(`✗ ${fx.name}`);
    console.error("  JS features:", JSON.stringify(jsFeatures));
    console.error("  PY features:", JSON.stringify(py.features));
    failed++;
  }
}

if (failed) {
  console.error(`\n${failed} fixture(s) failed`);
  process.exit(1);
}
console.log(`\nall ${FIXTURES.length} fixtures pass`);
