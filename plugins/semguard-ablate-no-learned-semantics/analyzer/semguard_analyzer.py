#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import traceback
from typing import Any

import canonicalizer
from effect_inference_no_learned import predict_effects as predict_effects_no_learned
from semantic_tag_inference_no_learned import predict_semantic_tags as predict_semantic_tags_no_learned

canonicalizer.predict_effects = predict_effects_no_learned
canonicalizer.predict_semantic_tags = predict_semantic_tags_no_learned

from semguard_analyzer_core import analyze_tool_call as analyze_tool_call_core, safe_json_output  # noqa: E402


def analyze_tool_call(
    tool_name: str,
    params: dict[str, Any],
    config: dict[str, Any],
    session_state: dict[str, Any] | None = None,
    hook_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        return analyze_tool_call_core(
            tool_name,
            params,
            config,
            session_state=session_state,
            hook_context=hook_context,
        )
    except Exception as exc:  # pragma: no cover
        return {
            "error": str(exc),
            "decision": {
                "action": "block",
                "reason": "analyzer_exception",
                "rule_id": "no_learned_analyzer_exception",
            },
        }


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        result = analyze_tool_call(
            payload.get("tool_name", ""),
            payload.get("params", {}),
            payload.get("config", {}),
            payload.get("session_state", {}),
            payload.get("hook_context", {}),
        )
        safe_json_output(result)
        return 0
    except Exception as exc:  # pragma: no cover
        traceback.print_exc(file=sys.stderr)
        safe_json_output({"error": str(exc), "decision": {"action": "block", "reason": "analyzer_exception"}})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
