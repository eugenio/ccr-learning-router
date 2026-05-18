"""features.py — Python feature extraction.

Mirrors router/digest.js. Used by trainers when re-deriving features from
stored decisions or evaluating new requests offline. Parity is tested in
tests/test_digest.js (the JS side dumps a fixture, this side asserts equality).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

SPEC_PATH = Path(__file__).parent / "features.json"
SPEC = json.loads(SPEC_PATH.read_text())

FEATURE_NAMES = [f["name"] for f in SPEC["features"]]
TIERS = SPEC["tiers"]

CODE_FENCE_RE = re.compile(r"```|^\s{4}\S", re.MULTILINE)
ERROR_RE = re.compile(
    r"\b(error|exception|traceback|stack trace|undefined is not|cannot read|EADDR|ECONN)\b",
    re.IGNORECASE,
)


def _approx_tokens(s: str | None) -> int:
    return -(-len(s) // 4) if isinstance(s, str) else 0  # ceil div


def _collect_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        t = block.get("type")
        if t == "text":
            parts.append(block.get("text") or "")
        elif t == "tool_result":
            inner = block.get("content")
            if isinstance(inner, str):
                parts.append(inner)
            elif isinstance(inner, list):
                parts.append(" ".join(x.get("text", "") for x in inner if isinstance(x, dict)))
    return " ".join(parts)


def _is_all_tool_results(msg: dict) -> bool:
    if not msg or msg.get("role") != "user":
        return False
    c = msg.get("content")
    if not isinstance(c, list) or not c:
        return False
    return all(isinstance(b, dict) and b.get("type") == "tool_result" for b in c)


def extract_features(body: dict) -> dict[str, float | int]:
    body = body or {}
    messages = body.get("messages") or []
    tools = body.get("tools") or []
    last = messages[-1] if messages else {}

    # System text
    system_text = ""
    sys = body.get("system")
    if isinstance(sys, str):
        system_text = sys
    elif isinstance(sys, list):
        system_text = " ".join(b.get("text", "") for b in sys if isinstance(b, dict))

    # Recent user turn
    recent = ""
    for m in reversed(messages):
        if m.get("role") != "user" or _is_all_tool_results(m):
            continue
        recent = _collect_text(m.get("content"))
        break

    lens = [len(_collect_text(m.get("content"))) for m in messages]
    mean_len = sum(lens) / len(lens) if lens else 0.0
    max_len = max(lens) if lens else 0.0

    body_str = json.dumps(body, separators=(",", ":"))
    has_images = '"type":"image"' in body_str

    # Web search detection — three shapes:
    #   1. Gemini native:         tools: [{ googleSearch: {} }]
    #   2. OpenAI web_search:     tools: [{ type: "web_search_preview" }]
    #   3. OpenAI function call:  tools: [{ type:"function", function:{name:"web_search"} }]
    has_web_search_body = bool(
        re.search(r'"googleSearch"|"web_search_options"|"web_search_preview"', body_str)
    )
    has_web_search_fn = any(
        isinstance(t, dict)
        and t.get("type") == "function"
        and isinstance(t.get("function"), dict)
        and re.search(r"\bweb_search\b", t["function"].get("name", ""), re.IGNORECASE)
        for t in tools
    )
    has_web_search = has_web_search_body or has_web_search_fn
    tool_names = {t.get("name") for t in tools if isinstance(t, dict) and t.get("name")}
    num_tool_results_hist = sum(1 for m in messages if _is_all_tool_results(m))

    return {
        "total_tokens": -(-len(body_str) // 4),
        "num_tools": len(tools),
        "num_messages": len(messages),
        "system_tokens": _approx_tokens(system_text),
        "last_is_tool_result": 1 if _is_all_tool_results(last) else 0,
        "thinking_budget": (body.get("thinking") or {}).get("budget_tokens", 0) or 0,
        "has_images": 1 if has_images else 0,
        "has_web_search": 1 if has_web_search else 0,
        "recent_turn_length": len(recent),
        "has_code_block": 1 if CODE_FENCE_RE.search(recent or "") else 0,
        "has_error_text": 1 if ERROR_RE.search(recent or "") else 0,
        "num_tool_results_hist": num_tool_results_hist,
        "mean_message_length": mean_len,
        "max_message_length": float(max_len),
        "distinct_tool_names": len(tool_names),
        "turn_index": sum(1 for m in messages if m.get("role") == "user"),
    }


def to_vector(features: dict) -> list[float]:
    """Deterministic vector ordering per spec."""
    out: list[float] = []
    for f in SPEC["features"]:
        v = features.get(f["name"], f["default"])
        out.append(float(v) if isinstance(v, (int, float)) else float(f["default"]))
    return out


def hash_features(features: dict) -> str:
    buckets = {
        "total_tokens": features["total_tokens"] // 500,
        "num_tools": features["num_tools"],
        "last_is_tool_result": features["last_is_tool_result"],
        "thinking_budget": 1 if features["thinking_budget"] > 0 else 0,
        "has_code_block": features["has_code_block"],
        "has_error_text": features["has_error_text"],
        "has_web_search": features["has_web_search"],
    }
    return hashlib.sha1(json.dumps(buckets, sort_keys=True).encode()).hexdigest()[:16]
