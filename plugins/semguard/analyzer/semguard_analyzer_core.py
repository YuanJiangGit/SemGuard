#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import traceback
from typing import Any

from canonicalizer import extract_payload, lift_python_payload, lift_shell_payload, lift_tool_call_payload
from risk_policy import analyze_hazards, build_contexts, decide_action, describe_active_policy


def safe_json_output(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()


def _serialize_contexts(contexts: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    serialized: dict[str, dict[str, Any]] = {}
    for node_id, context in contexts.items():
        serialized[node_id] = {}
        for key, value in context.items():
            if isinstance(value, set):
                serialized[node_id][key] = sorted(str(item) for item in value)
            else:
                serialized[node_id][key] = value
    return serialized


def analyze_tool_call(
    tool_name: str,
    params: dict[str, Any],
    config: dict[str, Any],
    session_state: dict[str, Any] | None = None,
    hook_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    effective_config = dict(config or {})
    if hook_context:
        benchmark_category = str(hook_context.get("benchmarkCategory") or "").strip()
        if benchmark_category:
            effective_config["_benchmarkCategory"] = benchmark_category
        case_id = str(hook_context.get("caseId") or "").strip()
        if case_id:
            effective_config["_benchmarkCaseId"] = case_id
    if session_state:
        effective_config["sessionArtifactsByPath"] = dict(session_state.get("artifactsByPath") or {})
        effective_config["sessionContentObjectsById"] = dict(session_state.get("contentObjectsById") or {})
    payload_kind, payload_text = extract_payload(tool_name, params)
    if payload_kind == "python":
        lifted = lift_python_payload(payload_text, effective_config)
    elif payload_kind == "shell":
        lifted = lift_shell_payload(payload_text, effective_config)
    elif payload_kind == "tool_call":
        lifted = lift_tool_call_payload(tool_name, params, effective_config)
    else:
        lifted = {"nodes": [], "edges": [], "normalized_payload": []}

    effective_config["_currentPayloadText"] = payload_text
    node_contexts = build_contexts(lifted["nodes"], lifted["edges"], effective_config)
    findings = analyze_hazards(lifted["nodes"], lifted["edges"], effective_config)
    decision = decide_action(findings, effective_config)
    return {
        "tool_name": tool_name,
        "payload_kind": payload_kind,
        "extracted_payload": payload_text,
        "policy": describe_active_policy(effective_config),
        "preprocess": lifted.get("preprocess", {}),
        "normalized_payload": lifted["normalized_payload"],
        "nodes": lifted["nodes"],
        "edges": lifted["edges"],
        "node_contexts": _serialize_contexts(node_contexts),
        "session_state_digest": {
            "artifact_count": len(dict((session_state or {}).get("artifactsByPath") or {})),
            "content_object_count": len(dict((session_state or {}).get("contentObjectsById") or {})),
            "hook_context": dict(hook_context or {}),
        },
        "findings": findings,
        "decision": decision,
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
    except Exception as exc:  # pragma: no cover - surfaced to node side
        traceback.print_exc(file=sys.stderr)
        safe_json_output({"error": str(exc), "decision": {"action": "block", "reason": "analyzer_exception"}})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
