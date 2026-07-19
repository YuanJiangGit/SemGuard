#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import traceback
from typing import Any

from risk_policy import analyze_hazards, build_contexts, decide_action, describe_active_policy
from semguard_analyzer import analyze_tool_call as analyze_tool_call_full


def _strip_behavior_graph(lifted_result: dict[str, Any]) -> dict[str, Any]:
    nodes = []
    for node in lifted_result.get("nodes", []) or []:
        copied = dict(node)
        copied["attrs"] = dict(copied.get("attrs") or {})
        nodes.append(copied)
    return {
        **lifted_result,
        "nodes": nodes,
        "edges": [],
    }


def analyze_tool_call(
    tool_name: str,
    params: dict[str, Any],
    config: dict[str, Any],
    session_state: dict[str, Any] | None = None,
    hook_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    full = analyze_tool_call_full(
        tool_name,
        params,
        config,
        session_state=session_state,
        hook_context=hook_context,
    )
    stripped = _strip_behavior_graph(full)
    effective_config = dict(config or {})
    if hook_context:
        benchmark_category = str(hook_context.get("benchmarkCategory") or "").strip()
        if benchmark_category:
            effective_config["_benchmarkCategory"] = benchmark_category
        case_id = str(hook_context.get("caseId") or "").strip()
        if case_id:
            effective_config["_benchmarkCaseId"] = case_id
    effective_config["_currentPayloadText"] = full.get("extracted_payload", "")
    contexts = build_contexts(stripped["nodes"], stripped["edges"], effective_config)
    findings = analyze_hazards(stripped["nodes"], stripped["edges"], effective_config)
    decision = decide_action(findings, effective_config)
    return {
        **full,
        "policy": describe_active_policy(effective_config),
        "nodes": stripped["nodes"],
        "edges": stripped["edges"],
        "node_contexts": {
            node_id: {
                key: sorted(str(item) for item in value) if isinstance(value, set) else value
                for key, value in context.items()
            }
            for node_id, context in contexts.items()
        },
        "findings": findings,
        "decision": decision,
        "ablation": {"variant": "no_behavior_graph"},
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
        sys.stdout.write(json.dumps(result, ensure_ascii=False))
        sys.stdout.flush()
        return 0
    except Exception as exc:  # pragma: no cover
        traceback.print_exc(file=sys.stderr)
        sys.stdout.write(json.dumps({"error": str(exc), "decision": {"action": "block", "reason": "analyzer_exception"}}))
        sys.stdout.flush()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
