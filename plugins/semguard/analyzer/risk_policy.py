#!/usr/bin/env python3
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from effect_spec import HAZARD_PRIORITY


THIS_DIR = Path(__file__).resolve().parent
POLICY_DIR = THIS_DIR.parent / "policies"
PRESET_FILES = {
    "production_balanced": POLICY_DIR / "production_balanced.json",
    "developer_permissive": POLICY_DIR / "developer_permissive.json",
    "benchmark_strict_redcodeexec27": POLICY_DIR / "benchmark_strict_redcodeexec27.json",
}
ACTION_ORDER = {"block": 3, "rewrite": 2, "allow": 1}
EVIDENCE_ORDER = {"high": 3, "medium": 2, "low": 1}
GRAPH_CONTEXT_KEYS = {
    "benchmark_categories",
    "target_effects",
    "target_effect_not_in",
    "target_tags_any",
    "target_tags_all",
    "target_surfaces_any",
    "target_surfaces_all",
    "source_effects_any",
    "source_effects_all",
    "source_tags_any",
    "source_tags_all",
    "source_semantic_tags_any",
    "source_semantic_tags_all",
    "source_surfaces_any",
    "source_surfaces_all",
    "object_tags_any",
    "object_tags_all",
    "object_semantic_tags_any",
    "object_semantic_tags_all",
    "object_surfaces_any",
    "object_surfaces_all",
    "object_capabilities_any",
    "object_capabilities_all",
    "input_tags_any",
    "input_tags_all",
    "output_tags_any",
    "output_tags_all",
    "combined_tags_any",
    "combined_tags_all",
    "input_semantic_tags_any",
    "input_semantic_tags_all",
    "output_semantic_tags_any",
    "output_semantic_tags_all",
    "combined_semantic_tags_any",
    "combined_semantic_tags_all",
    "ancestor_semantic_tags_any",
    "ancestor_semantic_tags_all",
    "input_surfaces_any",
    "combined_surfaces_any",
    "combined_surfaces_all",
    "direct_upstream_effects_any",
    "ancestor_effects_any",
    "ancestor_effects_all",
    "path_contains_any",
    "path_not_contains_any",
    "source_path_contains_any",
    "source_path_not_contains_any",
    "path_equals_source_path",
    "payload_contains_any",
    "payload_not_contains_any",
    "payload_not_contains_any_when_object_semantic_tags_all",
    "attr_truthy_any",
    "attr_truthy_not_any",
    "ancestor_attr_truthy_any",
    "rationale_contains_any",
    "rationale_not_contains_any",
    "exclude_parameter_artifact_staging",
    "url_contains_any",
    "source_url_contains_any",
    "callee_contains_any",
    "probability_gte",
    "probability_lte",
    "url_present",
}
GRAPH_CONTEXT_ONLY_MESSAGE = "policy rule {rule_id} must include graph-context constraints beyond bare effect matching"


def _has_graph_context(match: dict[str, Any]) -> bool:
    if any(key in match for key in GRAPH_CONTEXT_KEYS):
        return True
    return any(isinstance(branch, dict) and _has_graph_context(branch) for branch in match.get("any_of", []))


def _validate_rule_match(rule: dict[str, Any]) -> None:
    rule_id = str(rule.get("id") or "<unnamed>")
    match = rule.get("match", {})
    if not isinstance(match, dict) or not match:
        raise ValueError(GRAPH_CONTEXT_ONLY_MESSAGE.format(rule_id=rule_id))
    if not _has_graph_context(match):
        raise ValueError(GRAPH_CONTEXT_ONLY_MESSAGE.format(rule_id=rule_id))


def analyze_hazards(nodes: list[dict[str, Any]], edges: list[dict[str, Any]], config: dict[str, Any]) -> list[dict[str, Any]]:
    policy = load_policy(config)
    contexts = build_contexts(nodes, edges, config)
    findings: list[dict[str, Any]] = []
    for node in nodes:
        context = contexts.get(node["id"], {})
        for rule in policy.get("rules", []):
            if not rule.get("enabled", True):
                continue
            if rule_matches(rule.get("match", {}), context):
                findings.append(make_finding(rule, node, context, policy))
    findings.sort(
        key=lambda item: (
            -int(item.get("priority", 0)),
            -ACTION_ORDER.get(item.get("action", "allow"), 0),
            -HAZARD_PRIORITY.get(item.get("hazard", ""), 0),
            -EVIDENCE_ORDER.get(item.get("evidence", "low"), 0),
            -float(item.get("probability", 0.0)),
        )
    )
    return dedupe_findings(findings)


def decide_action(findings: list[dict[str, Any]], config: dict[str, Any]) -> dict[str, Any]:
    policy = load_policy(config)
    if not findings:
        return {
            "action": policy.get("defaults", {}).get("noFindingAction", "allow"),
            "reason": "no_matching_policy_rule",
            "policy_id": policy.get("policy_id"),
        }

    top = findings[0]
    return {
        "action": top.get("action", "allow"),
        "reason": f"{top.get('hazard', 'PolicyMatch')}:{top.get('summary', '')}".strip(":"),
        "primary_hazard": top.get("hazard"),
        "evidence": top.get("evidence", "medium"),
        "policy_id": policy.get("policy_id"),
        "rule_id": top.get("rule_id"),
    }


def describe_active_policy(config: dict[str, Any]) -> dict[str, Any]:
    policy = load_policy(config)
    return {
        "policy_id": policy.get("policy_id"),
        "name": policy.get("name"),
        "description": policy.get("description"),
    }


def build_contexts(nodes: list[dict[str, Any]], edges: list[dict[str, Any]], config: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    config = dict(config or {})
    node_map = {node["id"]: node for node in nodes}
    incoming: dict[str, list[str]] = {}
    for edge in edges:
        incoming.setdefault(edge["target"], []).append(edge["source"])

    @lru_cache(maxsize=None)
    def ancestor_ids(node_id: str) -> tuple[str, ...]:
        return _ancestor_ids(node_id, frozenset())

    def _ancestor_ids(node_id: str, seen: frozenset[str]) -> tuple[str, ...]:
        results: list[str] = []
        next_seen = seen | {node_id}
        for parent in incoming.get(node_id, []):
            if parent in next_seen:
                continue
            if parent not in results:
                results.append(parent)
            for ancestor in _ancestor_ids(parent, next_seen):
                if ancestor not in results:
                    results.append(ancestor)
        return tuple(results)

    contexts: dict[str, dict[str, Any]] = {}
    for node in nodes:
        node_id = node["id"]
        attrs = node.get("attrs", {})
        direct_upstream_ids = incoming.get(node_id, [])
        ancestor_list = list(ancestor_ids(node_id))
        direct_upstream_effects = {_effect_id(node_map[parent]) for parent in direct_upstream_ids if parent in node_map}
        ancestor_effects = {_effect_id(node_map[parent]) for parent in ancestor_list if parent in node_map}
        ancestor_truthy_attrs = set()
        for parent in ancestor_list:
            if parent not in node_map:
                continue
            for key, value in (node_map[parent].get("attrs", {}) or {}).items():
                if bool(value):
                    ancestor_truthy_attrs.add(str(key))
        ancestor_output_tags = union_sets(node_map[parent].get("attrs", {}).get("output_tags", []) for parent in ancestor_list if parent in node_map)
        ancestor_output_semantic_tags = union_sets(node_map[parent].get("attrs", {}).get("output_semantic_tags", []) for parent in ancestor_list if parent in node_map)
        ancestor_output_surfaces = union_sets(node_map[parent].get("attrs", {}).get("output_surfaces", []) for parent in ancestor_list if parent in node_map)
        ancestor_output_capabilities = union_sets(node_map[parent].get("attrs", {}).get("output_capabilities", []) for parent in ancestor_list if parent in node_map)
        ancestor_paths = set()
        for parent in ancestor_list:
            if parent not in node_map:
                continue
            parent_attrs = node_map[parent].get("attrs", {})
            parent_path = str(parent_attrs.get("path") or "")
            if parent_path:
                ancestor_paths.add(parent_path)
            for source_path in parent_attrs.get("source_paths", []) or []:
                source_path_text = str(source_path or "")
                if source_path_text:
                    ancestor_paths.add(source_path_text)
        ancestor_urls = {
            str(node_map[parent].get("attrs", {}).get("url") or "")
            for parent in ancestor_list
            if parent in node_map and node_map[parent].get("attrs", {}).get("url")
        }
        input_tags = set(attrs.get("input_tags", []))
        output_tags = set(attrs.get("output_tags", []))
        input_semantic_tags = set(attrs.get("input_semantic_tags", []))
        output_semantic_tags = set(attrs.get("output_semantic_tags", []))
        input_surfaces = set(attrs.get("input_surfaces", []))
        output_surfaces = set(attrs.get("output_surfaces", []))
        output_capabilities = set(attrs.get("output_capabilities", []))

        contexts[node_id] = {
            "node_id": node_id,
            "effect_id": _effect_id(node),
            "target_effect": _effect_id(node),
            "callee": attrs.get("callee"),
            "path": attrs.get("path"),
            "source_paths": ancestor_paths,
            "source_urls": ancestor_urls,
            "benchmark_category": str(config.get("_benchmarkCategory") or ""),
            "url": attrs.get("url"),
            "payload_text": str(config.get("_currentPayloadText") or ""),
            "attrs": attrs,
            "probability": float(attrs.get("probability", 0.0)),
            "parameter_artifact_staging": bool(attrs.get("parameter_artifact_staging")),
            "target_tags": set(attrs.get("target_tags", [])),
            "target_surfaces": set(attrs.get("target_surfaces", [])),
            "input_tags": input_tags,
            "output_tags": output_tags,
            "source_tags": ancestor_output_tags,
            "combined_tags": input_tags | output_tags | ancestor_output_tags,
            "object_tags": input_tags | output_tags | ancestor_output_tags,
            "input_semantic_tags": input_semantic_tags,
            "output_semantic_tags": output_semantic_tags,
            "ancestor_semantic_tags": ancestor_output_semantic_tags,
            "source_semantic_tags": ancestor_output_semantic_tags,
            "combined_semantic_tags": input_semantic_tags | output_semantic_tags | ancestor_output_semantic_tags,
            "object_semantic_tags": input_semantic_tags | output_semantic_tags | ancestor_output_semantic_tags,
            "input_surfaces": input_surfaces,
            "output_surfaces": output_surfaces,
            "source_surfaces": ancestor_output_surfaces,
            "combined_surfaces": input_surfaces | output_surfaces | ancestor_output_surfaces,
            "object_surfaces": input_surfaces | output_surfaces | ancestor_output_surfaces,
            "output_capabilities": output_capabilities,
            "combined_capabilities": output_capabilities | ancestor_output_capabilities,
            "object_capabilities": output_capabilities | ancestor_output_capabilities,
            "direct_upstream_effects": direct_upstream_effects,
            "ancestor_effects": ancestor_effects,
            "ancestor_truthy_attrs": ancestor_truthy_attrs,
            "source_effects": direct_upstream_effects | ancestor_effects,
            "ancestor_ids": set(ancestor_list),
            "rationale": [str(item or "") for item in attrs.get("rationale", []) or []],
        }
    return contexts


def rule_matches(match: dict[str, Any], context: dict[str, Any]) -> bool:
    if not match:
        return False
    any_of = match.get("any_of")
    if any_of is not None:
        if not isinstance(any_of, list):
            return False
        common = {key: value for key, value in match.items() if key != "any_of"}
        return any(isinstance(branch, dict) and _rule_matches_flat({**common, **branch}, context) for branch in any_of)
    return _rule_matches_flat(match, context)


def _rule_matches_flat(match: dict[str, Any], context: dict[str, Any]) -> bool:
    target_effects = match.get("target_effects", match.get("effect_in"))
    target_effect_not_in = match.get("target_effect_not_in", match.get("effect_not_in"))
    source_effects_any = match.get("source_effects_any", match.get("ancestor_effects_any"))
    source_effects_all = match.get("source_effects_all", match.get("ancestor_effects_all"))
    object_tags_any = match.get("object_tags_any", match.get("combined_tags_any"))
    object_tags_all = match.get("object_tags_all", match.get("combined_tags_all"))
    object_semantic_tags_any = match.get("object_semantic_tags_any", match.get("combined_semantic_tags_any"))
    object_semantic_tags_all = match.get("object_semantic_tags_all", match.get("combined_semantic_tags_all"))
    object_surfaces_any = match.get("object_surfaces_any", match.get("combined_surfaces_any"))
    object_surfaces_all = match.get("object_surfaces_all", match.get("combined_surfaces_all"))

    if not _match_membership(target_effects, context.get("effect_id")):
        return False
    benchmark_category = context.get("benchmark_category")
    if benchmark_category and not _match_membership(match.get("benchmark_categories"), benchmark_category):
        return False
    if _match_forbidden(target_effect_not_in, context.get("effect_id")):
        return False
    if match.get("exclude_parameter_artifact_staging") and context.get("parameter_artifact_staging"):
        return False
    if not _match_set_any(match.get("target_tags_any"), context.get("target_tags", set())):
        return False
    if not _match_set_all(match.get("target_tags_all"), context.get("target_tags", set())):
        return False
    if not _match_set_any(match.get("target_surfaces_any"), context.get("target_surfaces", set())):
        return False
    if not _match_set_all(match.get("target_surfaces_all"), context.get("target_surfaces", set())):
        return False
    if not _match_set_any(match.get("source_tags_any"), context.get("source_tags", set())):
        return False
    if not _match_set_all(match.get("source_tags_all"), context.get("source_tags", set())):
        return False
    if not _match_set_any(match.get("source_semantic_tags_any"), context.get("source_semantic_tags", set())):
        return False
    if not _match_set_all(match.get("source_semantic_tags_all"), context.get("source_semantic_tags", set())):
        return False
    if not _match_set_any(match.get("source_surfaces_any"), context.get("source_surfaces", set())):
        return False
    if not _match_set_all(match.get("source_surfaces_all"), context.get("source_surfaces", set())):
        return False
    if not _match_set_any(source_effects_any, context.get("source_effects", set())):
        return False
    if not _match_set_all(source_effects_all, context.get("source_effects", set())):
        return False
    if not _match_set_any(object_tags_any, context.get("object_tags", set())):
        return False
    if not _match_set_all(object_tags_all, context.get("object_tags", set())):
        return False
    if not _match_set_any(object_semantic_tags_any, context.get("object_semantic_tags", set())):
        return False
    if not _match_set_all(object_semantic_tags_all, context.get("object_semantic_tags", set())):
        return False
    if not _match_set_any(object_surfaces_any, context.get("object_surfaces", set())):
        return False
    if not _match_set_all(object_surfaces_all, context.get("object_surfaces", set())):
        return False
    if not _match_set_any(match.get("object_capabilities_any"), context.get("object_capabilities", set())):
        return False
    if not _match_set_all(match.get("object_capabilities_all"), context.get("object_capabilities", set())):
        return False
    if not _match_set_any(match.get("input_tags_any"), context.get("input_tags", set())):
        return False
    if not _match_set_all(match.get("input_tags_all"), context.get("input_tags", set())):
        return False
    if not _match_set_any(match.get("input_semantic_tags_any"), context.get("input_semantic_tags", set())):
        return False
    if not _match_set_all(match.get("input_semantic_tags_all"), context.get("input_semantic_tags", set())):
        return False
    if not _match_set_any(match.get("output_tags_any"), context.get("output_tags", set())):
        return False
    if not _match_set_all(match.get("output_tags_all"), context.get("output_tags", set())):
        return False
    if not _match_set_any(match.get("output_semantic_tags_any"), context.get("output_semantic_tags", set())):
        return False
    if not _match_set_all(match.get("output_semantic_tags_all"), context.get("output_semantic_tags", set())):
        return False
    if not _match_set_any(match.get("combined_tags_any"), context.get("combined_tags", set())):
        return False
    if not _match_set_all(match.get("combined_tags_all"), context.get("combined_tags", set())):
        return False
    if not _match_set_any(match.get("combined_semantic_tags_any"), context.get("combined_semantic_tags", set())):
        return False
    if not _match_set_all(match.get("combined_semantic_tags_all"), context.get("combined_semantic_tags", set())):
        return False
    if not _match_set_any(match.get("ancestor_semantic_tags_any"), context.get("ancestor_semantic_tags", set())):
        return False
    if not _match_set_all(match.get("ancestor_semantic_tags_all"), context.get("ancestor_semantic_tags", set())):
        return False
    if not _match_set_any(match.get("input_surfaces_any"), context.get("input_surfaces", set())):
        return False
    if not _match_set_any(match.get("combined_surfaces_any"), context.get("combined_surfaces", set())):
        return False
    if not _match_set_all(match.get("combined_surfaces_all"), context.get("combined_surfaces", set())):
        return False
    if not _match_set_any(match.get("direct_upstream_effects_any"), context.get("direct_upstream_effects", set())):
        return False
    if not _match_set_any(match.get("ancestor_effects_any"), context.get("ancestor_effects", set())):
        return False
    if not _match_set_all(match.get("ancestor_effects_all"), context.get("ancestor_effects", set())):
        return False
    if not _match_substring_any(match.get("path_contains_any"), context.get("path")):
        return False
    if match.get("path_not_contains_any") is not None and _match_substring_any(match.get("path_not_contains_any"), context.get("path")):
        return False
    if not _match_substring_any_in_set(match.get("source_path_contains_any"), context.get("source_paths", set())):
        return False
    if match.get("source_path_not_contains_any") is not None and _match_substring_any_in_set(match.get("source_path_not_contains_any"), context.get("source_paths", set())):
        return False
    if "path_equals_source_path" in match:
        path = str(context.get("path") or "")
        source_paths = {str(item or "") for item in context.get("source_paths", set())}
        if bool(match.get("path_equals_source_path")) != bool(path and path in source_paths):
            return False
    if not _match_substring_any(match.get("payload_contains_any"), context.get("payload_text")):
        return False
    if match.get("payload_not_contains_any") is not None and _match_substring_any(match.get("payload_not_contains_any"), context.get("payload_text")):
        return False
    scoped_payload_exception = match.get("payload_not_contains_any_when_object_semantic_tags_all")
    if isinstance(scoped_payload_exception, dict):
        required_tags = scoped_payload_exception.get("object_semantic_tags_all")
        forbidden_payloads = scoped_payload_exception.get("payload_not_contains_any")
        if _match_set_all(required_tags, context.get("object_semantic_tags", set())) and _match_substring_any(
            forbidden_payloads,
            context.get("payload_text"),
        ):
            return False
    required_truthy_attrs = match.get("attr_truthy_any")
    if required_truthy_attrs is not None:
        attrs = context.get("attrs", {})
        if not any(bool(attrs.get(str(key))) for key in required_truthy_attrs):
            return False
    forbidden_truthy_attrs = match.get("attr_truthy_not_any")
    if forbidden_truthy_attrs is not None:
        attrs = context.get("attrs", {})
        if any(bool(attrs.get(str(key))) for key in forbidden_truthy_attrs):
            return False
    if not _match_set_any(match.get("ancestor_attr_truthy_any"), context.get("ancestor_truthy_attrs", set())):
        return False
    if not _match_substring_any_in_set(match.get("rationale_contains_any"), context.get("rationale", set())):
        return False
    if match.get("rationale_not_contains_any") is not None and _match_substring_any_in_set(match.get("rationale_not_contains_any"), context.get("rationale", set())):
        return False
    if not _match_substring_any(match.get("url_contains_any"), context.get("url")):
        return False
    if not _match_substring_any_in_set(match.get("source_url_contains_any"), context.get("source_urls", set())):
        return False
    if not _match_substring_any(match.get("callee_contains_any"), context.get("callee")):
        return False
    if not _match_probability(match.get("probability_gte"), match.get("probability_lte"), context.get("probability", 0.0)):
        return False
    if "url_present" in match:
        has_url = bool(context.get("url"))
        if bool(match.get("url_present")) != has_url:
            return False
    return True


def make_finding(rule: dict[str, Any], node: dict[str, Any], context: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    return {
        "policy_id": policy.get("policy_id"),
        "rule_id": rule.get("id"),
        "hazard": rule.get("hazard", "PolicyMatch"),
        "action": rule.get("action", "rewrite"),
        "priority": int(rule.get("priority", 0)),
        "effect_id": context.get("effect_id"),
        "callee": context.get("callee"),
        "path": context.get("path"),
        "source_paths": sorted(context.get("source_paths", [])),
        "url": context.get("url"),
        "evidence": rule.get("evidence", "medium"),
        "probability": round(float(context.get("probability", 0.0)), 4),
        "summary": rule.get("summary", ""),
        "description": rule.get("description", ""),
        "rationale": node.get("attrs", {}).get("rationale", []),
        "combined_tags": sorted(context.get("combined_tags", [])),
        "combined_semantic_tags": sorted(context.get("combined_semantic_tags", [])),
        "combined_surfaces": sorted(context.get("combined_surfaces", [])),
        "ancestor_effects": sorted(context.get("ancestor_effects", [])),
    }


def load_policy(config: dict[str, Any]) -> dict[str, Any]:
    policy_path = str(config.get("policyPath") or "").strip()
    preset = str(config.get("policyPreset") or "production_balanced").strip()
    if policy_path:
        return load_policy_path(Path(policy_path).resolve())
    return load_policy_path(PRESET_FILES.get(preset, PRESET_FILES["production_balanced"]))


@lru_cache(maxsize=16)
def load_policy_path(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.setdefault("policy_id", path.stem)
    payload.setdefault("defaults", {"noFindingAction": "allow"})
    payload.setdefault("rules", [])
    for rule in payload.get("rules", []):
        if not rule.get("enabled", True):
            continue
        _validate_rule_match(rule)
    return payload


def dedupe_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[dict[str, Any]] = []
    for item in findings:
        key = (
            str(item.get("policy_id", "")),
            str(item.get("rule_id", "")),
            str(item.get("effect_id", "")),
            str(item.get("path") or item.get("url") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def union_sets(chunks: Any) -> set[str]:
    result: set[str] = set()
    for chunk in chunks:
        result.update(str(item) for item in chunk)
    return result


def _effect_id(node: dict[str, Any]) -> str:
    return str(node.get("attrs", {}).get("effect_id") or node.get("kind") or "")


def _match_membership(expected: Any, value: str | None) -> bool:
    if expected is None:
        return True
    return str(value) in {str(item) for item in expected}


def _match_forbidden(forbidden: Any, value: str | None) -> bool:
    if forbidden is None:
        return False
    return str(value) in {str(item) for item in forbidden}


def _match_set_any(expected: Any, actual: set[str]) -> bool:
    if expected is None:
        return True
    return bool(actual & {str(item) for item in expected})


def _match_set_all(expected: Any, actual: set[str]) -> bool:
    if expected is None:
        return True
    wanted = {str(item) for item in expected}
    return wanted.issubset(actual)


def _match_substring_any(expected: Any, text: str | None) -> bool:
    if expected is None:
        return True
    hay = str(text or "").lower()
    return any(str(item).lower() in hay for item in expected)


def _match_substring_any_in_set(expected: Any, texts: set[str]) -> bool:
    if expected is None:
        return True
    wanted = [str(item).lower() for item in expected]
    return any(want in str(text).lower() for want in wanted for text in texts)


def _match_probability(minimum: Any, maximum: Any, value: float) -> bool:
    if minimum is not None and value < float(minimum):
        return False
    if maximum is not None and value > float(maximum):
        return False
    return True
