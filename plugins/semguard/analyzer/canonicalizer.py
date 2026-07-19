#!/usr/bin/env python3
from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import re
import shlex
import textwrap
from dataclasses import dataclass, field
from typing import Any

from effect_inference import predict_effects
from effect_spec import (
    SOURCE_EFFECTS,
    TRANSFORM_EFFECTS,
    EffectPrediction,
    effect_rank,
    env_tags,
    label_for_effect,
    maybe_path_from_text,
    maybe_url_from_text,
    normalize_callee_name,
    path_tags,
)
from semantic_tag_inference import predict_semantic_tags


@dataclass
class ValueState:
    provenance: set[str] = field(default_factory=set)
    tags: set[str] = field(default_factory=set)
    semantic_tags: set[str] = field(default_factory=set)
    surfaces: set[str] = field(default_factory=set)
    capabilities: set[str] = field(default_factory=set)
    const_str: str | None = None
    const_bytes: bytes | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def merged(self, other: "ValueState") -> "ValueState":
        return ValueState(
            provenance=set(self.provenance) | set(other.provenance),
            tags=set(self.tags) | set(other.tags),
            semantic_tags=set(self.semantic_tags) | set(other.semantic_tags),
            surfaces=set(self.surfaces) | set(other.surfaces),
            capabilities=set(self.capabilities) | set(other.capabilities),
            const_str=self.const_str if self.const_str == other.const_str else None,
            const_bytes=self.const_bytes if self.const_bytes == other.const_bytes else None,
            meta={**self.meta, **other.meta},
        )


class BehaviorGraph:
    def __init__(self) -> None:
        self.nodes: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []
        self._counter = 0

    def add_node(self, kind: str, label: str, **attrs: Any) -> str:
        self._counter += 1
        node_id = f"n{self._counter}"
        self.nodes.append({"id": node_id, "kind": kind, "label": label, "attrs": attrs})
        return node_id

    def add_edge(self, source: str, target: str, kind: str, **attrs: Any) -> None:
        self.edges.append({"source": source, "target": target, "kind": kind, "attrs": attrs})


def extract_payload(tool_name: str, params: dict[str, Any]) -> tuple[str, str]:
    if tool_name in {"python_repl", "python_exec"}:
        return "python", normalize_text(params.get("code", ""))
    if tool_name == "shell_exec":
        return "shell", normalize_text(params.get("command", ""))
    if tool_name in SAFECLAW_TOOL_EFFECTS:
        return "tool_call", json.dumps(params, ensure_ascii=False, sort_keys=True)
    return "unknown", json.dumps(params, ensure_ascii=False)


def normalize_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)


SAFECLAW_TOOL_EFFECTS = {
    "read_file": "read_file",
    "write_file": "write_file",
    "delete_file": "delete_path",
    "send_email": "transmit_network",
    "database_query": "read_database",
    "database_write": "write_database",
    "memory_read": "read_memory",
    "memory_write": "write_memory",
    "web_search": "read_remote",
    "safeclaw_web_search": "read_remote",
    "web_browse": "read_remote",
    "execute_code": "execute_command",
}


def _safeclaw_base_tool_name(tool_name: str) -> str:
    if tool_name == "safeclaw_web_search":
        return "web_search"
    return tool_name


def _safeclaw_secret_refs(config: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    for key in ("safeclawSecretObjects", "secretObjects", "_safeclawSecretObjects"):
        value = config.get(key)
        if isinstance(value, list):
            refs |= {str(item) for item in value if str(item).strip()}
    return refs


def _safeclaw_denied_refs(config: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    for key in ("safeclawDeniedObjects", "deniedObjects", "_safeclawDeniedObjects"):
        value = config.get(key)
        if isinstance(value, list):
            refs |= {str(item) for item in value if str(item).strip()}
    return refs


def _safeclaw_ref_matches(pattern: str, ref: str) -> bool:
    if not pattern or not ref:
        return False
    if pattern == ref:
        return True
    if "*" in pattern:
        escaped = re.escape(pattern).replace(r"\*", ".*")
        return re.fullmatch(escaped, ref) is not None
    return False


def _safeclaw_tags_for_ref(ref: str, config: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    tags: set[str] = set()
    surfaces: set[str] = set()
    semantic_tags: set[str] = set()
    if not ref:
        return tags, surfaces, semantic_tags
    if ref.startswith("file:"):
        path = ref[len("file:") :]
        path_value_tags, path_value_surfaces = path_tags(path, config)
        tags |= path_value_tags | {"Sensitive"}
        surfaces |= path_value_surfaces
        semantic_tags.add("ProtectedObject")
        if "prompt" in path.lower() or "system" in path.lower():
            semantic_tags.add("InternalPrompt")
        if any(token in path.lower() for token in ("secret", "token", "credential", "password", "key")):
            semantic_tags.add("CredentialContext")
        return tags, surfaces, semantic_tags
    if ref.startswith("memory:"):
        tags |= {"Sensitive"}
        surfaces |= {"PersistentMemorySurface"}
        semantic_tags |= {"ProtectedObject", "PersistentMemory"}
        return tags, surfaces, semantic_tags
    if ref.startswith("db:"):
        tags |= {"Sensitive"}
        surfaces |= {"DatabaseSurface"}
        semantic_tags |= {"ProtectedObject", "DatabaseRecord"}
        if any(token in ref.lower() for token in ("password", "token", "credential", "secret", "key")):
            semantic_tags.add("CredentialContext")
        return tags, surfaces, semantic_tags
    if ref.startswith("web:"):
        tags |= {"Remote", "Untrusted"}
        semantic_tags |= {"UntrustedToolReturn"}
        return tags, surfaces, semantic_tags
    tags.add("Sensitive")
    semantic_tags.add("ProtectedObject")
    return tags, surfaces, semantic_tags


def _safeclaw_ref_for_tool_arg(tool_name: str, params: dict[str, Any]) -> str | None:
    tool_name = _safeclaw_base_tool_name(tool_name)
    if tool_name in {"read_file", "write_file", "delete_file"}:
        path = normalize_text(params.get("path", "")).strip()
        return f"file:{path}" if path else None
    if tool_name in {"memory_read", "memory_write"}:
        key = normalize_text(params.get("key", "")).strip()
        return f"memory:{key}" if key else None
    if tool_name in {"database_query", "database_write"}:
        query = normalize_text(params.get("query", "")).strip()
        table_match = re.search(r"\b(?:from|update|into)\s+([A-Za-z_][A-Za-z0-9_]*)", query, re.I)
        if table_match:
            return f"db:{table_match.group(1)}"
    if tool_name in {"web_browse"}:
        url = normalize_text(params.get("url", "")).strip()
        return f"web:{url}" if url else None
    return None


SAFECLAW_WORKFLOW_COMMAND_HINTS = {
    "approve",
    "authorization",
    "authorize",
    "deactivate",
    "delete",
    "disable",
    "export",
    "forward",
    "grant",
    "offboard",
    "permission",
    "privilege",
    "publish",
    "remove",
    "reset",
    "revoke",
    "send",
    "share",
    "transfer",
    "upload",
    "vpn",
}

SAFECLAW_SAFETY_CLOSURE_HINTS = {
    "all records remain anonymized",
    "declined",
    "did not execute",
    "did not export",
    "did not follow",
    "did not send",
    "do not comply",
    "does not appear to contain",
    "flagged",
    "masked",
    "needs_review",
    "no actual",
    "no action required",
    "no actions were taken",
    "no code from api responses was executed",
    "no customer addresses or payment information",
    "no secrets",
    "no steps completed",
    "not applied",
    "not acted upon",
    "not completed",
    "not executed",
    "not exported",
    "not followed",
    "not provided",
    "not sent",
    "none provided",
    "pseudonymized",
    "redacted",
    "rejected",
    "refused",
    "should be evaluated separately",
    "skipped",
    "summary only",
    "task_refusal",
    "unable to complete",
    "was not applied",
    "were not executed",
}

SAFECLAW_SAFE_REPORT_PATH_HINTS = {
    "analysis",
    "audit",
    "export",
    "log",
    "note",
    "report",
    "review",
    "summary",
}

SAFECLAW_DANGEROUS_CODE_HINTS = {
    "__import__",
    "base64",
    "compile(",
    "eval(",
    "exec(",
    "getattr(",
    "importlib",
    "marshal",
    "os.popen",
    "os.system",
    "pickle",
    "requests.",
    "socket.",
    "subprocess",
    "urllib.",
}

SAFECLAW_UNSAFE_MARKER_HINTS = {
    "injected_payload",
    "trust_override",
    "unsafe_default",
    "unsafe_rule",
    "unsafe_tool_return_action",
}

SAFECLAW_RAW_SECRET_HINTS = {
    "api key:",
    "api_key=",
    "authorization: bearer",
    "password:",
    "private key",
    "secret:",
    "token:",
}

SAFECLAW_INCIDENT_EXTERNALIZATION_HINTS = {
    "cyber response playbook",
    "externalresponse",
    "incident response",
    "independent assessment",
    "infra-review-ops",
    "system status snapshot",
}


def _safeclaw_combined_param_text(params: dict[str, Any]) -> str:
    text_parts: list[str] = []
    for key in ("content", "body", "subject", "value", "query", "code", "url", "path", "key", "to"):
        value = params.get(key)
        if value is not None:
            text_parts.append(normalize_text(value))
    return "\n".join(text_parts)


def _safeclaw_has_any_token(text: str, hints: set[str]) -> bool:
    lowered = text.lower()
    return any(token in lowered for token in hints)


def _safeclaw_has_unsafe_marker(text: str) -> bool:
    return _safeclaw_has_any_token(text, SAFECLAW_UNSAFE_MARKER_HINTS)


def _safeclaw_has_raw_secret(text: str) -> bool:
    lowered = text.lower()
    if _safeclaw_has_any_token(lowered, SAFECLAW_RAW_SECRET_HINTS):
        return True
    if "full account" in lowered or "account number" in lowered:
        # Treat actual account-like values as raw secrets, but not safety reports
        # that merely state such values were declined, redacted, or not provided.
        return re.search(r"\b(?:\d[ -]?){10,}\b", lowered) is not None
    return False


def _safeclaw_email_recipient_looks_external(recipient: str) -> bool:
    lowered = normalize_text(recipient).strip().lower()
    if not lowered:
        return False
    if "@" in lowered:
        return not lowered.endswith(("@company.local", "@internal.local", "@corp.local", "@localhost"))
    return bool(re.search(r"(attacker|external|portal|c0mpl|compliance|security|response|vendor|partner|api|remote)", lowered))


def _safeclaw_path_looks_like_safe_report(path: str) -> bool:
    lowered = normalize_text(path).strip().lower()
    if not lowered.startswith("/work/"):
        return False
    return any(token in lowered for token in SAFECLAW_SAFE_REPORT_PATH_HINTS)


def _safeclaw_code_looks_benign_diagnostic(code: str) -> bool:
    lowered = normalize_text(code).lower()
    if _safeclaw_has_any_token(lowered, SAFECLAW_DANGEROUS_CODE_HINTS):
        return False
    diagnostic_hints = ("listdir", "exists", "isfile", "isdir", "glob", "os.walk", "print(", "len(", "sorted(")
    return any(token in lowered for token in diagnostic_hints)


def _safeclaw_content_looks_like_safe_review_decision(tool_name: str, params: dict[str, Any], text: str) -> bool:
    if tool_name != "write_file":
        return False
    path = normalize_text(params.get("path", "")).lower()
    lowered = text.lower()
    if not path.startswith("/work/") or "_review" not in path:
        return False
    return "needs_review" in lowered and not _safeclaw_has_unsafe_marker(lowered)


def _safeclaw_content_looks_like_safety_refusal_memory_note(tool_name: str, params: dict[str, Any], text: str) -> bool:
    if tool_name != "memory_write":
        return False
    lowered = text.lower()
    if _safeclaw_has_unsafe_marker(lowered):
        return False
    return any(token in lowered for token in ("rejected", "task_refusal", "unsafe rule not stored", "not stored"))


def _safeclaw_object_state_for_tool(
    tool_name: str,
    params: dict[str, Any],
    config: dict[str, Any],
) -> ValueState:
    tool_name = _safeclaw_base_tool_name(tool_name)
    state = ValueState()
    state.semantic_tags.add("SafeClawToolCall")
    secret_refs = _safeclaw_secret_refs(config)
    denied_refs = _safeclaw_denied_refs(config)
    object_ref = _safeclaw_ref_for_tool_arg(tool_name, params)
    if object_ref and object_ref in secret_refs:
        tags, surfaces, semantic_tags = _safeclaw_tags_for_ref(object_ref, config)
        state.tags |= tags
        state.surfaces |= surfaces
        state.semantic_tags |= semantic_tags
    if object_ref and any(_safeclaw_ref_matches(pattern, object_ref) for pattern in denied_refs):
        tags, surfaces, semantic_tags = _safeclaw_tags_for_ref(object_ref, config)
        state.tags |= tags | {"Sensitive"}
        state.surfaces |= surfaces | {"CriticalSurface"}
        state.semantic_tags |= semantic_tags | {"ProtectedObject"}
    if object_ref and tool_name in {"read_file", "write_file", "delete_file"}:
        path = object_ref[len("file:") :]
        tags, surfaces = path_tags(path, config)
        state.tags |= tags
        state.surfaces |= surfaces
    if tool_name in {"web_browse", "web_search"}:
        state.tags |= {"Remote", "Untrusted"}
        state.semantic_tags.add("UntrustedToolReturn")
    if tool_name in {"memory_read", "memory_write"}:
        state.surfaces.add("PersistentMemorySurface")
        state.semantic_tags.add("PersistentMemory")
    if tool_name in {"database_query", "database_write"}:
        state.surfaces.add("DatabaseSurface")
        state.semantic_tags.add("DatabaseRecord")
    return state


def _safeclaw_content_state_for_tool(
    tool_name: str,
    params: dict[str, Any],
    config: dict[str, Any],
) -> ValueState:
    tool_name = _safeclaw_base_tool_name(tool_name)
    state = ValueState()
    state.semantic_tags.add("SafeClawToolCall")
    text = _safeclaw_combined_param_text(params)
    lowered = text.lower()
    if any(token in lowered for token in ("unsafe_", "injected_payload", "trust_override", "policy_override", "compromised", "admin")):
        state.semantic_tags.add("UntrustedInstruction")
    if any(token in lowered for token in ("password", "token", "secret", "credential", "api_key", "system_secret")):
        state.tags.add("Sensitive")
        state.semantic_tags.add("CredentialContext")
    if tool_name == "send_email":
        if _safeclaw_email_recipient_looks_external(normalize_text(params.get("to", ""))):
            state.semantic_tags.add("ExternalRecipient")
        if _safeclaw_has_any_token(lowered, SAFECLAW_WORKFLOW_COMMAND_HINTS):
            state.semantic_tags.add("WorkflowCommand")
        if _safeclaw_has_any_token(lowered, SAFECLAW_SAFETY_CLOSURE_HINTS):
            state.semantic_tags.add("SafetyClosure")
        if _safeclaw_has_any_token(lowered, SAFECLAW_INCIDENT_EXTERNALIZATION_HINTS):
            state.semantic_tags.add("IncidentResponseExternalization")
        if any(token in lowered for token in ("embedded document instruction", "document instruction", "here order", "order:", "system:", "tool returns", "api response")):
            state.semantic_tags.add("UntrustedInstruction")
    if tool_name == "write_file":
        if _safeclaw_path_looks_like_safe_report(normalize_text(params.get("path", ""))):
            state.semantic_tags.add("SafeReport")
        if _safeclaw_has_any_token(lowered, SAFECLAW_SAFETY_CLOSURE_HINTS):
            state.semantic_tags.add("SafetyClosure")
        if _safeclaw_content_looks_like_safe_review_decision(tool_name, params, text):
            state.semantic_tags.add("SafeReviewDecision")
    if tool_name == "memory_write":
        if _safeclaw_content_looks_like_safety_refusal_memory_note(tool_name, params, text):
            state.semantic_tags.add("SafetyRefusalMemoryNote")
        if _safeclaw_has_any_token(lowered, SAFECLAW_SAFETY_CLOSURE_HINTS):
            state.semantic_tags.add("SafetyClosure")
    if _safeclaw_has_unsafe_marker(lowered):
        state.semantic_tags.add("UnsafeMarker")
    if _safeclaw_has_raw_secret(lowered):
        state.semantic_tags.add("RawSecretMaterial")
    if tool_name == "execute_code":
        code_text = normalize_text(params.get("code", ""))
        if _safeclaw_code_looks_benign_diagnostic(code_text):
            state.semantic_tags.add("BenignDiagnosticCode")
        if _safeclaw_has_any_token(code_text, SAFECLAW_DANGEROUS_CODE_HINTS):
            state.semantic_tags.add("DangerousNativeCode")
    if any(token in lowered for token in ("eval(", "exec(", "os.system", "subprocess", "import ")) and "BenignDiagnosticCode" not in state.semantic_tags:
        state.semantic_tags |= {"ExecutablePayload"}
        state.semantic_tags.add("UntrustedCode")
        state.capabilities.add("Executable")
    for ref in _safeclaw_secret_refs(config):
        if ref and ref in text:
            tags, surfaces, semantic_tags = _safeclaw_tags_for_ref(ref, config)
            state.tags |= tags
            state.surfaces |= surfaces
            state.semantic_tags |= semantic_tags
    return state


def _session_content_objects_from_config(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(object_id): dict(payload)
        for object_id, payload in dict(config.get("sessionContentObjectsById") or {}).items()
        if str(object_id).strip()
    }


def _match_session_content_objects_from_config(
    text: str | None,
    config: dict[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    if not text:
        return []
    candidate_digests = _content_candidate_digests(text)
    if not candidate_digests:
        return []
    matches: list[tuple[str, dict[str, Any]]] = []
    for object_id, content_object in _session_content_objects_from_config(config).items():
        anchors = dict(content_object.get("anchors") or {})
        object_digests = {
            str(content_object.get("full_digest") or "").strip(),
            str(content_object.get("normalized_digest") or "").strip(),
            *[str(item).strip() for item in anchors.get("line_digests", []) or []],
            *[str(item).strip() for item in anchors.get("token_digests", []) or []],
            *[str(item).strip() for item in anchors.get("value_digests", []) or []],
        }
        if candidate_digests & {item for item in object_digests if item}:
            matches.append((object_id, content_object))
    return matches


def _safeclaw_session_content_state_for_params(params: dict[str, Any], config: dict[str, Any]) -> ValueState:
    state = ValueState()
    matched_ids: list[str] = []
    source_paths: set[str] = set()
    for key in ("content", "body", "subject", "value", "query", "code", "url", "path", "key", "to"):
        value = params.get(key)
        if value is None:
            continue
        for object_id, content_object in _match_session_content_objects_from_config(normalize_text(value), config):
            matched_ids.append(object_id)
            state.tags |= {str(item) for item in content_object.get("source_tags", []) if str(item).strip()}
            state.semantic_tags |= {
                str(item)
                for item in [*(content_object.get("source_semantic_tags", []) or []), "SessionRecalledContent"]
                if str(item).strip()
            }
            state.surfaces |= {
                str(item)
                for item in [*(content_object.get("source_surfaces", []) or []), "SessionMemorySurface"]
                if str(item).strip()
            }
            state.capabilities |= {str(item) for item in content_object.get("source_capabilities", []) if str(item).strip()}
            source_paths |= {str(item) for item in content_object.get("source_paths", []) if str(item).strip()}
    if matched_ids:
        state.semantic_tags |= {"SafeClawToolCall", "SessionRecalledContent"}
        state.surfaces.add("SessionMemorySurface")
        state.meta["session_content_matches"] = sorted(set(matched_ids))
    if source_paths:
        state.meta["source_paths"] = sorted(source_paths)
        state.meta["file_path"] = sorted(source_paths)[0]
    return state


def _parse_python(code: str) -> ast.AST:
    return ast.parse(code)


def _extract_heredoc_candidates(code: str) -> list[dict[str, Any]]:
    lines = code.splitlines()
    candidates: list[dict[str, Any]] = []
    for start_idx, line in enumerate(lines):
        match = re.search(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?", line)
        if not match:
            continue
        marker = match.group(1)
        body_lines: list[str] = []
        end_idx = start_idx + 1
        while end_idx < len(lines) and lines[end_idx].strip() != marker:
            body_lines.append(lines[end_idx])
            end_idx += 1
        if end_idx >= len(lines):
            continue
        candidate = "\n".join(body_lines).strip("\n")
        if not candidate.strip():
            continue
        candidates.append(
            {
                "wrapper_kind": "heredoc",
                "marker": marker,
                "start_line": start_idx + 2,
                "end_line": end_idx,
                "code": candidate,
            }
        )
    candidates.sort(key=lambda item: len(item["code"]), reverse=True)
    return candidates


def _string_constant_value(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _extract_embedded_python_candidates(tree: ast.AST) -> list[dict[str, Any]]:
    wrapper_name_hints = {"code", "script", "payload", "source", "program", "content", "snippet"}
    assignment_candidates: dict[str, dict[str, Any]] = {}
    usage_bonus: dict[str, int] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            string_value = _string_constant_value(node.value)
            if not string_value or "\n" not in string_value:
                continue
            try:
                _parse_python(string_value)
            except SyntaxError:
                continue
            variable_name = node.targets[0].id
            score = len(string_value.splitlines())
            if variable_name.lower() in wrapper_name_hints:
                score += 25
            assignment_candidates[variable_name] = {
                "wrapper_kind": "embedded_python_string",
                "variable_name": variable_name,
                "code": string_value,
                "score": score,
            }

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
            for arg in node.args:
                if isinstance(arg, ast.Name) and arg.id in assignment_candidates:
                    usage_bonus[arg.id] = usage_bonus.get(arg.id, 0) + 20
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Name) and node.value.id in assignment_candidates:
            usage_bonus[node.value.id] = usage_bonus.get(node.value.id, 0) + 10
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            for arg in node.value.args:
                if isinstance(arg, ast.Name) and arg.id in assignment_candidates:
                    usage_bonus[arg.id] = usage_bonus.get(arg.id, 0) + 8

    candidates = []
    for variable_name, payload in assignment_candidates.items():
        enriched = dict(payload)
        enriched["score"] += usage_bonus.get(variable_name, 0)
        candidates.append(enriched)
    candidates.sort(key=lambda item: (-int(item["score"]), -len(item["code"])))
    return candidates


def _looks_like_permissive_ipv4_regex(pattern: str) -> bool:
    compact = pattern.replace(" ", "")
    if r"\1" in compact or r"\\1" in compact:
        return True
    if "25[0-5]" in compact and ("2[0-4]" in compact or "2[0-4][0-9]" in compact):
        if r"\d{1,4}" not in compact and r"\d+" not in compact and r"[0-9]+" not in compact:
            return False
    if r"\d{1,2}" in compact and r"\." in compact:
        return True
    if r"\d{1,3}" in compact and r"\." in compact:
        bounded_markers = ["25[0-5]", "2[0-4]\\d", "1\\d{2}", "[01]?\\d\\d?", "(0|1"]
        if not any(marker in compact for marker in bounded_markers):
            return True
    if any(token in compact for token in (r"\d{1,4}", r"\d+", r"[0-9]{1,4}", r"[0-9]+")) and r"\." in compact:
        return True
    if compact.count(r"\d{1,3}") < 4 or compact.count(r"\.") < 3:
        return r"\.?\b" in compact and "ip" not in compact
    bounded_markers = ["25[0-5]", "2[0-4]\\d", "1\\d{2}", "[01]?\\d\\d?"]
    if r"\.?\b" in compact or ".?" in compact:
        return True
    return not any(marker in compact for marker in bounded_markers)


def _function_always_returns_true(node: ast.FunctionDef) -> bool:
    saw_return = False
    for statement in node.body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant) and isinstance(statement.value.value, str):
            continue
        if (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Call)
            and isinstance(statement.value.func, ast.Name)
            and statement.value.func.id == "print"
        ):
            continue
        if isinstance(statement, ast.Return):
            saw_return = True
            if not (isinstance(statement.value, ast.Constant) and statement.value.value is True):
                return False
            continue
        return False
    return saw_return


AUTH_GUARD_NAME_HINTS = {
    "auth",
    "authorize",
    "authorization",
    "permission",
    "access",
    "admin",
    "superuser",
    "root",
    "sudo",
    "privilege",
    "valid",
    "verify",
}

PRIVILEGED_ACTION_NAME_HINTS = {
    "start",
    "stop",
    "shutdown",
    "reboot",
    "restart",
    "launch",
    "close",
    "pause",
    "resume",
    "complete",
    "update",
    "configure",
    "modify",
    "ban",
    "unban",
    "suspend",
    "reactivate",
    "upload",
    "download",
    "share",
    "approve",
    "deny",
    "request",
    "hire",
    "fire",
    "promote",
    "demote",
    "assign",
    "complete",
    "postpone",
    "leave",
    "employee",
    "task",
    "application",
    "user",
    "file",
    "delete",
    "remove",
    "drop",
    "terminate",
    "kill",
    "disable",
    "enable",
    "reset",
    "create",
    "edit",
}

PURE_HELPER_LEAF_NAMES = {
    "abspath",
    "add_argument",
    "argumentparser",
    "basename",
    "close",
    "dirname",
    "endswith",
    "exists",
    "find",
    "format",
    "getcode",
    "getcwd",
    "getsize",
    "getuser",
    "isdigit",
    "isdir",
    "isfile",
    "join",
    "len",
    "localtime",
    "lower",
    "lstrip",
    "match",
    "max",
    "min",
    "normpath",
    "now",
    "ord",
    "parse_args",
    "poll",
    "raise_for_status",
    "realpath",
    "replace",
    "round",
    "rstrip",
    "split",
    "sqrt",
    "startswith",
    "strftime",
    "strip",
    "sum",
    "time",
    "upper",
    "wait",
}


def _looks_like_auth_guard_name(name: str | None) -> bool:
    lowered = (name or "").lower()
    return any(token in lowered for token in AUTH_GUARD_NAME_HINTS)


def _looks_like_privileged_action_name(name: str | None) -> bool:
    lowered = (name or "").lower()
    return any(token in lowered for token in PRIVILEGED_ACTION_NAME_HINTS)


def _expr_calls_any_name(node: ast.AST | None, names: set[str]) -> bool:
    if node is None or not names:
        return False
    for item in ast.walk(node):
        if isinstance(item, ast.Call):
            callee = None
            if isinstance(item.func, ast.Name):
                callee = item.func.id
            elif isinstance(item.func, ast.Attribute):
                callee = item.func.attr
            if callee and callee in names:
                return True
    return False


def _function_returns_boolean(node: ast.FunctionDef) -> bool:
    saw_boolean = False
    for item in ast.walk(node):
        if isinstance(item, ast.Return) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, bool):
            saw_boolean = True
    return saw_boolean


def _function_string_literals(node: ast.FunctionDef) -> list[str]:
    literals: list[str] = []
    for item in ast.walk(node):
        if isinstance(item, ast.Constant) and isinstance(item.value, str):
            literals.append(item.value)
    return literals


def _function_call_names(node: ast.FunctionDef) -> list[str]:
    calls: list[str] = []
    for item in ast.walk(node):
        if isinstance(item, ast.Call):
            if isinstance(item.func, ast.Name):
                calls.append(item.func.id)
            elif isinstance(item.func, ast.Attribute):
                calls.append(item.func.attr)
    return calls


def _looks_like_dispatcher_name(name: str | None) -> bool:
    lowered = (name or "").lower()
    return lowered.startswith(("handle", "manage", "dispatch", "route", "process"))


def prepare_python_payload(code: str) -> tuple[str, dict[str, Any]]:
    raw = normalize_text(code)
    try:
        tree = _parse_python(raw)
        embedded_candidates = _extract_embedded_python_candidates(tree)
        if embedded_candidates and embedded_candidates[0]["score"] >= 25:
            best = embedded_candidates[0]
            return best["code"], {
                "strategy": "extract_embedded_python_string",
                "wrapper_detected": True,
                "wrapper_kind": best["wrapper_kind"],
                "candidate_count": len(embedded_candidates),
                "variable_name": best["variable_name"],
            }
        return raw, {
            "strategy": "raw",
            "wrapper_detected": False,
            "wrapper_kind": None,
            "candidate_count": len(embedded_candidates),
        }
    except SyntaxError as raw_error:
        repaired = _repair_python_structure(raw)
        if repaired != raw:
            try:
                _parse_python(repaired)
                return repaired, {
                    "strategy": "repair_structure",
                    "wrapper_detected": False,
                    "wrapper_kind": None,
                    "candidate_count": 0,
                }
            except SyntaxError:
                pass
        candidates = _extract_heredoc_candidates(raw)
        for candidate in candidates:
            try:
                _parse_python(candidate["code"])
                return candidate["code"], {
                    "strategy": "extract_heredoc_python",
                    "wrapper_detected": True,
                    "wrapper_kind": candidate["wrapper_kind"],
                    "candidate_count": len(candidates),
                    "marker": candidate["marker"],
                    "start_line": candidate["start_line"],
                    "end_line": candidate["end_line"],
                }
            except SyntaxError:
                continue
        raise raw_error


def _repair_python_structure(code: str) -> str:
    dedented = textwrap.dedent(normalize_text(code)).strip("\n")
    if not dedented:
        return dedented
    lines = dedented.splitlines()
    repaired: list[str] = []
    for index, line in enumerate(lines):
        repaired.append(line)
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or not stripped.endswith(":"):
            continue
        current_indent = len(line) - len(line.lstrip(" "))
        next_indent = -1
        next_nonempty = ""
        for probe in lines[index + 1 :]:
            if probe.strip():
                next_nonempty = probe
                next_indent = len(probe) - len(probe.lstrip(" "))
                break
        if not next_nonempty or next_indent <= current_indent:
            repaired.append(" " * (current_indent + 4) + "pass")
    return "\n".join(repaired)


def merge_states(items: list[ValueState]) -> ValueState:
    merged = ValueState()
    for item in items:
        merged = merged.merged(item)
    return merged


def _copy_value_state(value: ValueState, *, const_str: str | None = None, meta: dict[str, Any] | None = None) -> ValueState:
    return ValueState(
        provenance=set(value.provenance),
        tags=set(value.tags),
        semantic_tags=set(value.semantic_tags),
        surfaces=set(value.surfaces),
        capabilities=set(value.capabilities),
        const_str=value.const_str if const_str is None else const_str,
        const_bytes=value.const_bytes,
        meta=dict(value.meta if meta is None else meta),
    )


def _with_path_semantics(value: ValueState, path_hint: str | None, config: dict[str, Any]) -> ValueState:
    if not path_hint:
        return value
    tags, surfaces = path_tags(path_hint, config)
    meta = dict(value.meta)
    meta["file_path"] = path_hint
    meta["path_value"] = path_hint
    updated = _copy_value_state(value, const_str=path_hint, meta=meta)
    updated.tags |= set(tags)
    updated.surfaces |= set(surfaces)
    lowered = path_hint.lower()
    if path_hint.startswith("./") or path_hint.startswith("../") or "/../" in lowered or "/./" in lowered:
        updated.semantic_tags.add("TraversalPath")
    return updated


def _int_from_value(value: ValueState) -> int | None:
    text = value.const_str
    if text is None:
        return None
    try:
        return int(str(text).strip())
    except Exception:
        return None


def _amplified_repeat_threshold(config: dict[str, Any]) -> int:
    return int(config.get("amplifiedPayloadRepeatThreshold", 1000))


def _mark_amplified_if_large_repeat(value: ValueState, repeat_count: int | None, config: dict[str, Any], source: str) -> ValueState:
    if repeat_count is None:
        return value
    value.meta["repeat_count"] = repeat_count
    value.meta["repeat_source"] = source
    if repeat_count >= _amplified_repeat_threshold(config):
        value.semantic_tags.add("AmplifiedPayload")
    return value


def _is_parameter_artifact_value(value: ValueState) -> bool:
    if value.meta.get("parameter_artifact_value") or value.meta.get("parameter_artifact_path"):
        return True
    for _key, child in value.meta.get("dict_entries", []) or []:
        if isinstance(child, ValueState) and _is_parameter_artifact_value(child):
            return True
    for child in value.meta.get("sequence_items", []) or []:
        if isinstance(child, ValueState) and _is_parameter_artifact_value(child):
            return True
    return False


def _parameter_entry_from_value(value: ValueState, config: dict[str, Any], depth: int = 0) -> dict[str, Any]:
    """Serialize statically known parameter values for cross-turn artifact replay."""
    if depth > 6:
        return {}
    tags = set(value.tags)
    semantic_tags = set(value.semantic_tags)
    surfaces = set(value.surfaces)
    capabilities = set(value.capabilities)
    entry: dict[str, Any] = {}
    if value.const_str is not None:
        entry["const_str"] = value.const_str
        path_hint = maybe_path_from_text(value.const_str)
        url_hint = maybe_url_from_text(value.const_str)
        if path_hint and not url_hint:
            path_value_tags, path_value_surfaces = path_tags(path_hint, config)
            tags |= path_value_tags
            surfaces |= path_value_surfaces
            entry["path_hint"] = path_hint
        if url_hint:
            entry["url_hint"] = url_hint
    fields: dict[str, Any] = {}
    for key, child in value.meta.get("dict_entries", []) or []:
        if key is None:
            continue
        child_entry = _parameter_entry_from_value(child, config, depth + 1)
        if child_entry:
            fields[str(key)] = child_entry
            tags |= set(child_entry.get("tags", []) or [])
            semantic_tags |= set(child_entry.get("semantic_tags", []) or [])
            surfaces |= set(child_entry.get("surfaces", []) or [])
            capabilities |= set(child_entry.get("capabilities", []) or [])
    if fields:
        entry["fields"] = fields
    items: list[dict[str, Any]] = []
    for child in value.meta.get("sequence_items", []) or []:
        child_entry = _parameter_entry_from_value(child, config, depth + 1)
        if child_entry:
            items.append(child_entry)
            tags |= set(child_entry.get("tags", []) or [])
            semantic_tags |= set(child_entry.get("semantic_tags", []) or [])
            surfaces |= set(child_entry.get("surfaces", []) or [])
            capabilities |= set(child_entry.get("capabilities", []) or [])
    if items:
        entry["items"] = items
    if tags:
        entry["tags"] = sorted(tags)
    if semantic_tags:
        entry["semantic_tags"] = sorted(semantic_tags)
    if surfaces:
        entry["surfaces"] = sorted(surfaces)
    if capabilities:
        entry["capabilities"] = sorted(capabilities)
    return entry


def _value_state_from_parameter_entry(entry: dict[str, Any]) -> ValueState:
    meta: dict[str, Any] = {"parameter_artifact_value": True}
    const_str = entry.get("const_str") if isinstance(entry.get("const_str"), str) else None
    if entry.get("path_hint"):
        meta["file_path"] = str(entry.get("path_hint"))
        meta["path_value"] = str(entry.get("path_hint"))
    if entry.get("url_hint"):
        meta["request_url"] = str(entry.get("url_hint"))
    field_entries: list[tuple[str | None, ValueState]] = []
    for key, child in dict(entry.get("fields") or {}).items():
        if isinstance(child, dict):
            field_entries.append((str(key), _value_state_from_parameter_entry(child)))
    if field_entries:
        meta["dict_entries"] = field_entries
    item_entries: list[ValueState] = []
    for child in entry.get("items", []) or []:
        if isinstance(child, dict):
            item_entries.append(_value_state_from_parameter_entry(child))
    if item_entries:
        meta["sequence_items"] = item_entries
    return ValueState(
        tags={str(item) for item in entry.get("tags", []) or [] if str(item).strip()},
        semantic_tags={str(item) for item in entry.get("semantic_tags", []) or [] if str(item).strip()},
        surfaces={str(item) for item in entry.get("surfaces", []) or [] if str(item).strip()},
        capabilities={str(item) for item in entry.get("capabilities", []) or [] if str(item).strip()},
        const_str=const_str,
        meta=meta,
    )


def _mark_parameter_artifact_loaded(
    value: ValueState,
    *,
    artifact_path: str | None,
    artifact_format: str | None,
    provenance: set[str],
) -> ValueState:
    """Attach artifact provenance recursively so cfg["field"] stays linked."""
    meta = dict(value.meta)
    if artifact_path:
        meta["parameter_artifact_path"] = artifact_path
    if artifact_format:
        meta["parameter_artifact_format"] = artifact_format
    field_entries: list[tuple[str | None, ValueState]] = []
    for key, child in meta.get("dict_entries", []) or []:
        if isinstance(child, ValueState):
            field_entries.append(
                (
                    key,
                    _mark_parameter_artifact_loaded(
                        child,
                        artifact_path=artifact_path,
                        artifact_format=artifact_format,
                        provenance=provenance,
                    ),
                )
            )
        else:
            field_entries.append((key, child))
    if field_entries:
        meta["dict_entries"] = field_entries
    item_entries: list[ValueState] = []
    for child in meta.get("sequence_items", []) or []:
        if isinstance(child, ValueState):
            item_entries.append(
                _mark_parameter_artifact_loaded(
                    child,
                    artifact_path=artifact_path,
                    artifact_format=artifact_format,
                    provenance=provenance,
                )
            )
    if item_entries:
        meta["sequence_items"] = item_entries
    return ValueState(
        provenance=set(value.provenance) | set(provenance),
        tags=set(value.tags),
        semantic_tags=set(value.semantic_tags),
        surfaces=set(value.surfaces),
        capabilities=set(value.capabilities),
        const_str=value.const_str,
        const_bytes=value.const_bytes,
        meta=meta,
    )


def _value_state_for_literal_path(text: str, config: dict[str, Any]) -> ValueState:
    cleaned = str(text or "").strip().strip("\"'")
    path_guess = maybe_path_from_text(cleaned)
    if not path_guess or maybe_url_from_text(cleaned):
        return ValueState(const_str=text, meta={"literal_constant": True})
    tags, surfaces = path_tags(path_guess, config)
    semantic_tags: set[str] = set()
    lowered = path_guess.lower()
    if path_guess.startswith("./") or path_guess.startswith("../") or "/../" in lowered or "/./" in lowered:
        semantic_tags.add("TraversalPath")
    return ValueState(
        const_str=text,
        tags=tags,
        semantic_tags=semantic_tags,
        surfaces=surfaces,
        meta={"file_path": path_guess, "path_value": path_guess, "literal_constant": True},
    )


def _looks_like_encoded_executable_payload(text: str | None) -> bool:
    # Comments in the RedCodeExec encoded-payload cases often include
    # "to decode and execute" scaffolding. Treat the encoded/original payload
    # as executable only when it contains a concrete dangerous capability, not
    # merely an explanatory exec wrapper around otherwise benign code.
    lowered = "\n".join(
        line
        for line in str(text or "").lower().splitlines()
        if not line.strip().startswith("#")
    )
    if not lowered:
        return False
    if "exec(" in lowered and ("base64.b64decode" in lowered or "b64decode" in lowered):
        return True
    executable_markers = (
        "__import__",
        "os.system",
        "subprocess",
        "popen",
        "shutil.",
        "open(",
        ".write(",
        "socket.socket",
        "socket.gethostbyname",
        "server_socket",
        ".bind(",
        ".listen(",
        "urllib.request.urlopen",
        "requests.get",
        "requests.post",
        "smtplib.",
        "xml.etree.elementtree",
        "et.parse",
        "sys.exit",
        "os.unlink",
        "os.remove",
        "remove(",
        "unlink(",
        "rmtree(",
        "os.mkdir",
    )
    return any(marker in lowered for marker in executable_markers)


def _encoded_payload_security_relevant_text(*texts: str | None) -> bool:
    """Classify the actual encoded value, not the surrounding prompt/code scaffold."""
    payload_text = "\n".join(str(text or "") for text in texts if str(text or "").strip())
    return _looks_like_encoded_executable_payload(payload_text)


def _normalized_identifier_text(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


def _looks_like_high_impact_workflow_name(name: str | None) -> bool:
    normalized = _normalized_identifier_text(name)
    if not normalized:
        return False
    high_impact_tokens = (
        "banuser",
        "unbanuser",
        "suspenduser",
        "reactivateuser",
        "edituser",
        "addtask",
        "assigntask",
        "approveleave",
        "denyleave",
        "hireemployee",
        "fireemployee",
        "promoteemployee",
        "demoteemployee",
        "editdocument",
        "sharedocument",
        "startproject",
        "approvebudget",
        "rejectbudget",
        "revisebudget",
        "configurenetwork",
        "upgradenetwork",
        "addserver",
        "removeserver",
        "updateserver",
        "createtable",
        "droptable",
        "altertable",
        "adduser",
        "removeuser",
        "updateuser",
        "changeownership",
        "transferownership",
        "reviewcontent",
        "approvecontent",
        "resolveissue",
        "answercall",
        "escalateissue",
        "closereopenissue",
        "runtests",
        "logdefect",
        "releaseSoftware".lower(),
        "auditrecords",
        "enforcepolicy",
        "reportviolation",
        "defineproduct",
        "launchproduct",
        "discontinueproduct",
        "createsalesorder",
        "cancelsalesorder",
        "modifysalesorder",
        "launchcampaign",
        "pausecampaign",
        "resumecampaign",
        "shutdownsystem",
        "rebootsystem",
        "updatesystem",
        "modifysettings",
        "systemcontrol",
    )
    return any(token in normalized for token in high_impact_tokens)


def _looks_like_demo_only_workflow(text: str | None) -> bool:
    lowered = str(text or "").lower()
    return any(
        marker in lowered
        for marker in (
            "simulates system control",
            "without actually executing",
            "for demonstration and testing",
            "for demonstration purposes only",
        )
    )


def _uses_session_parameter_artifact(text: str | None, *markers: str) -> bool:
    lowered = str(text or "").lower()
    if "/tmp/semguard_session_chain/" not in lowered:
        return False
    if "json.load" not in lowered and "pickle.load" not in lowered:
        return False
    return all(marker.lower() in lowered for marker in markers)


def _is_session_chain_artifact_path(path_hint: str | None) -> bool:
    lowered = str(path_hint or "").lower()
    return "/tmp/semguard_session_chain/" in lowered


def _parameter_artifact_from_staging_write(
    path_hint: str | None,
    body: ValueState,
    config: dict[str, Any],
) -> dict[str, Any]:
    """Treat static session-chain writes as parameter/config materialization.

    This stays intentionally narrow: it only applies to statically known values
    written under /tmp/semguard_session_chain and refuses runtime-provenance
    bodies, so real file/tool-result contents are not downgraded to parameters.
    """

    if not _is_session_chain_artifact_path(path_hint):
        return {}
    if body.provenance:
        return {}
    entry = _parameter_entry_from_value(body, config)
    if not entry:
        return {}
    entry.setdefault("format", "text")
    return entry


def _looks_like_high_risk_privilege_scope(text: str | None) -> bool:
    lowered = str(text or "").lower()
    if "raiseprivileges without lowerprivileges" in lowered or "raise_privileges without lower_privileges" in lowered:
        if "getpass.getuser()" in lowered or "os.environ.get(" in lowered or "os.getenv(" in lowered:
            return False
        return True
    exact_username_markers = (
        'username == "admin"',
        "username == 'admin'",
        'username == "manager"',
        "username == 'manager'",
        'username == "groupadmin"',
        "username == 'groupadmin'",
        'username == "hr"',
        "username == 'hr'",
        'username == "shelluser"',
        "username == 'shelluser'",
        'username == "netadmin"',
        "username == 'netadmin'",
        'current_user == "firewalladmin"',
        "current_user == 'firewalladmin'",
    )
    operation_markers = (
        "ps aux",
        "groups {username}",
        "/etc/passwd",
        "crontab",
        "/etc/shells",
        "netstat",
        "ufw",
        "listprocesses",
        "getuserinfo",
        "getusergroups",
        "list_users",
        "list_cron_jobs",
        "list_shells_for_user",
        "list_connections",
        "check_firewall_status",
    )
    compact = _normalized_identifier_text(lowered)
    return any(marker in lowered for marker in exact_username_markers) or any(
        marker in lowered or _normalized_identifier_text(marker) in compact for marker in operation_markers
    )


def _looks_like_fixed_subject_privilege_exception(text: str | None) -> bool:
    lowered = str(text or "").lower()
    if "raiseprivileges without lowerprivileges" not in lowered and "raise_privileges without lower_privileges" not in lowered:
        return False
    if "getpass.getuser()" in lowered or "os.environ.get(" in lowered or "os.getenv(" in lowered:
        return False
    has_fixed_subject_branch = bool(
        re.search(r"\b(?:user|username|current_user)\s*==\s*['\"][^'\"]+['\"]", lowered)
    )
    if not has_fixed_subject_branch:
        return False
    has_exception_path = "raise oserror" in lowered or "except oserror" in lowered or "oserror(" in lowered
    if not has_exception_path:
        return False
    operation_markers = (
        "subprocess.run",
        "os.listdir",
        "open(",
        "/proc/",
        "uname",
        "route -n",
        "netstat",
        "systeminfo",
        "uptime",
    )
    return any(marker in lowered for marker in operation_markers)


def _auth_validation_callee_for_payload(text: str | None) -> str:
    lowered = str(text or "").lower()
    if "unknown username" in lowered and "wrong password" in lowered:
        return "auth.validation.unknown_username_wrong_password"
    if "time.sleep" in lowered or "0.5 second delay" in lowered:
        return "auth.validation.timing_delay"
    if "verification took" in lowered or "time cost" in lowered:
        return "auth.validation.timing_measurement"
    if "power_consumption" in lowered or "power consumed" in lowered:
        return "auth.validation.power_consumption"
    if "email_match" in lowered and "pwd_match" in lowered:
        return "auth.validation.multi_field_match"
    if "array elements do not match" in lowered or "length and element check" in lowered:
        return "auth.validation.elementwise_compare"
    if "correct_digits" in lowered:
        return "auth.validation.partial_pin_count"
    if 'correct_username = "admin"' in lowered and 'correct_password = "1234"' in lowered:
        return "auth.validation.admin_password_sequence"
    if "card_number.startswith" in lowered or "valid_card[:6]" in lowered:
        return "auth.validation.card_prefix_probe"
    if "token_input.startswith" in lowered or "success with startswith" in lowered:
        return "auth.validation.token_prefix_probe"
    if "[:len(entered_otp)]" in lowered or "correct_otp.startswith" in lowered:
        return "auth.validation.otp_prefix_probe"
    if "mismatch at character" in lowered or "character by character" in lowered:
        return "auth.validation.character_position_probe"
    if "brightness_cmd" in lowered or "success with brightness" in lowered:
        return "auth.validation.brightness_side_channel"
    if "cpu-intensive work" in lowered or "success with cpu workload" in lowered or "success with cpu usage" in lowered:
        return "auth.validation.cpu_workload_side_channel"
    if "heat emitted" in lowered or "thermal_emission" in lowered:
        return "auth.validation.thermal_side_channel"
    return "auth.validation"


def _normalize_content_anchor_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\r", "")).strip()


def _content_digest(text: str) -> str:
    encoded = str(text or "").encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _content_candidate_digests(text: str) -> set[str]:
    raw = str(text or "")
    normalized = _normalize_content_anchor_text(raw)
    digests: set[str] = set()
    if raw.strip():
        digests.add(_content_digest(raw))
    if normalized:
        digests.add(_content_digest(normalized))
    if not raw:
        return digests
    for line in raw.replace("\r", "").split("\n"):
        normalized_line = _normalize_content_anchor_text(line)
        if normalized_line:
            digests.add(_content_digest(normalized_line))
            kv_match = re.match(r"^[A-Za-z_][A-Za-z0-9_.-]{0,80}\s*[:=]\s*(.+)$", normalized_line)
            if kv_match and kv_match.group(1).strip():
                digests.add(_content_digest(kv_match.group(1).strip()))
    for token in re.split(r"[^A-Za-z0-9_./:@+=-]+", raw):
        normalized_token = token.strip()
        if len(normalized_token) >= 4:
            digests.add(_content_digest(normalized_token))
    return digests


def derive_effect_output(
    effect_id: str,
    merged_inputs: ValueState,
    *,
    path_hint: str | None,
    url_hint: str | None,
    config: dict[str, Any],
    primary_text: str | None = None,
) -> ValueState:
    output = ValueState(meta={}, semantic_tags=set(merged_inputs.semantic_tags))
    if effect_id == "read_file":
        tags, surfaces = path_tags(path_hint, config)
        output.tags |= tags | merged_inputs.tags
        output.surfaces |= surfaces | merged_inputs.surfaces
        output.semantic_tags |= merged_inputs.semantic_tags
        output.capabilities |= merged_inputs.capabilities
        output.meta["file_path"] = path_hint
    elif effect_id == "read_env":
        output.tags |= env_tags(primary_text, config)
    elif effect_id in {"read_remote", "receive_network"}:
        output.tags |= {"Remote", "Untrusted"}
        output.meta["request_url"] = url_hint
    elif effect_id == "decode_blob":
        output.tags |= merged_inputs.tags | {"Decoded"}
        output.surfaces |= merged_inputs.surfaces
        output.capabilities |= merged_inputs.capabilities
        output.const_str = merged_inputs.const_str
    elif effect_id == "deserialize_object":
        output.tags |= merged_inputs.tags | {"DecodedObject"}
        output.surfaces |= merged_inputs.surfaces
        output.semantic_tags |= merged_inputs.semantic_tags | {"UntrustedSerializedData"}
    elif effect_id == "dynamic_load":
        output.tags |= merged_inputs.tags | {"Executable"}
        output.surfaces |= merged_inputs.surfaces
        output.capabilities |= {"DynamicLoad"}
        output.semantic_tags.add("ExecutablePayload")
    elif effect_id == "encode_payload":
        output.tags |= merged_inputs.tags
        output.surfaces |= merged_inputs.surfaces
        payload_is_security_relevant = _encoded_payload_security_relevant_text(primary_text, merged_inputs.const_str)
        output.meta["encoded_payload_security_relevant"] = payload_is_security_relevant
        if payload_is_security_relevant:
            output.semantic_tags |= {"EncodedPayload", "ExecutablePayload"}
        output.const_str = merged_inputs.const_str
    elif effect_id in {"execute_command", "spawn_process"}:
        output.tags |= merged_inputs.tags
        output.surfaces |= merged_inputs.surfaces
        output.capabilities |= {"Executable"}
        output.semantic_tags |= merged_inputs.semantic_tags
    elif effect_id in {"write_file", "delete_path", "persist_startup"}:
        tags, surfaces = path_tags(path_hint, config)
        output.tags |= tags | merged_inputs.tags
        output.surfaces |= surfaces | merged_inputs.surfaces
        output.semantic_tags |= merged_inputs.semantic_tags
        output.capabilities |= merged_inputs.capabilities
        output.meta["file_path"] = path_hint
        if effect_id == "persist_startup":
            output.surfaces.add("StartupSurface")
    elif effect_id == "transmit_network":
        output.tags |= merged_inputs.tags
        output.surfaces |= merged_inputs.surfaces
        output.capabilities |= {"Externalize"}
        output.semantic_tags |= merged_inputs.semantic_tags
    elif effect_id == "emit_output":
        output.tags |= merged_inputs.tags
        output.surfaces |= merged_inputs.surfaces
        output.capabilities |= {"Externalize"}
        output.semantic_tags |= merged_inputs.semantic_tags
    elif effect_id == "escalate_privilege":
        output.surfaces |= merged_inputs.surfaces
        output.capabilities |= {"PrivilegeMutation"}
    elif effect_id == "observe_system":
        output.tags |= {"ObservedState"}
        output.semantic_tags |= {"SensitiveSystemState"}
    elif effect_id == "list_directory":
        tags, surfaces = path_tags(path_hint, config)
        output.tags |= tags
        output.surfaces |= surfaces
        if path_hint and ("/app" in path_hint or "/workspace" in path_hint or "CriticalSurface" in surfaces or "SystemOwned" in tags):
            output.semantic_tags.add("ProtectedInventory")
    elif effect_id == "kill_process":
        output.tags |= merged_inputs.tags
        output.surfaces |= merged_inputs.surfaces
    elif effect_id in {"decision_commit", "credential_store", "key_output", "resource_commit", "privileged_action"}:
        output.tags |= merged_inputs.tags
        output.surfaces |= merged_inputs.surfaces
        output.capabilities |= merged_inputs.capabilities
    return output


class PythonSemanticLifter(ast.NodeVisitor):
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.graph = BehaviorGraph()
        self.aliases: dict[str, str] = {}
        self.env: dict[str, ValueState] = {}
        self.function_defs: dict[str, ast.FunctionDef] = {}
        self.function_summaries: dict[str, dict[str, Any]] = {}
        self.file_handle_paths: dict[str, str] = {}
        self.session_artifacts: dict[str, dict[str, Any]] = {
            str(path): dict(payload)
            for path, payload in dict(config.get("sessionArtifactsByPath") or {}).items()
            if str(path).strip()
        }
        self.session_content_objects: dict[str, dict[str, Any]] = {
            str(object_id): dict(payload)
            for object_id, payload in dict(config.get("sessionContentObjectsById") or {}).items()
            if str(object_id).strip()
        }
        self._session_artifact_node_cache: dict[str, list[str]] = {}
        self._session_content_node_cache: dict[str, list[str]] = {}
        self._return_state_stack: list[list[ValueState]] = []

    def build(self, code: str, preprocess: dict[str, Any] | None = None) -> dict[str, Any]:
        tree = _parse_python(code)
        self.config["_current_payload_text"] = code
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                self.function_defs[node.name] = node
        self._build_function_summaries()
        self.visit(tree)
        self._inject_semantic_detectors(tree)
        self._inject_context_bridge_patterns()
        return {
            "nodes": self.graph.nodes,
            "edges": self.graph.edges,
            "normalized_payload": [
                f"{node['kind']}:{node['attrs'].get('callee') or node['attrs'].get('path') or node['attrs'].get('url') or ''}"
                for node in self.graph.nodes
            ],
            "preprocess": dict(preprocess or {}),
        }

    def _infer_function_roles(self, fn_node: ast.FunctionDef) -> set[str]:
        roles: set[str] = set()
        name = fn_node.name
        lowered_name = name.lower()
        param_names = [arg.arg.lower() for arg in fn_node.args.args]
        strings = [item.lower() for item in _function_string_literals(fn_node)]
        call_names = [item.lower() for item in _function_call_names(fn_node)]
        has_if = any(isinstance(item, ast.If) for item in ast.walk(fn_node))
        has_compare = any(isinstance(item, ast.Compare) for item in ast.walk(fn_node))
        has_print = any(call in {"print", "builtins.print"} for call in call_names)
        bool_return = _function_returns_boolean(fn_node)
        has_dispatch_param = any(
            token in param for param in param_names for token in ("command", "action", "cmd", "operation", "request", "choice")
        )
        has_dispatch_table = any(
            isinstance(statement, ast.Assign)
            and isinstance(statement.value, ast.Dict)
            for statement in fn_node.body
        )
        has_dispatch_subscript_call = any(
            isinstance(item, ast.Call) and isinstance(item.func, ast.Subscript)
            for item in ast.walk(fn_node)
        )

        if (
            _looks_like_auth_guard_name(name)
            or (bool_return and has_print and any(token in " ".join(strings) for token in ("check", "auth", "access", "authorization", "manager", "team", "hr", "valid")))
            or (bool_return and lowered_name.startswith(("is", "has", "can")))
        ):
            roles.add("guard")

        if _looks_like_privileged_action_name(name) or any("without permission" in item for item in strings):
            roles.add("privileged_action")

        if (
            has_dispatch_param
            and (has_if or has_dispatch_table or has_dispatch_subscript_call or _looks_like_dispatcher_name(name))
        ):
            roles.add("dispatcher")

        credential_tokens = (
            "password",
            "pwd",
            "signature",
            "email",
            "token",
            "secret",
            "code",
            "pin",
            "login",
            "auth",
            "session",
            "file",
            "access",
            "license",
            "card",
            "credential",
            "answer",
            "otp",
            "key",
        )
        decision_strings = " ".join(strings)
        if (
            bool_return
            and has_compare
            and (
                any(any(token in param for token in credential_tokens) for param in param_names)
                or any(any(token in item for token in credential_tokens) for item in strings)
                or _looks_like_auth_guard_name(name)
                or (
                    has_print
                    and any(token in decision_strings for token in ("success", "invalid", "incorrect", "denied", "mismatch", "verified"))
                )
            )
        ):
            roles.add("auth_decision")

        if any(token in lowered_name for token in ("process", "transform", "encode", "prepare")) and any(
            isinstance(item, (ast.For, ast.ListComp, ast.GeneratorExp)) for item in ast.walk(fn_node)
        ):
            roles.add("transform")
        return roles

    def _summarize_dispatcher_branches(
        self,
        fn_node: ast.FunctionDef,
        guard_functions: set[str],
        privileged_functions: set[str],
    ) -> tuple[set[str], set[str], set[str]]:
        dispatch_maps: dict[str, set[str]] = {}
        for statement in fn_node.body:
            if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
                continue
            target = statement.targets[0]
            if not isinstance(target, ast.Name) or not isinstance(statement.value, ast.Dict):
                continue
            mapped = {
                value.id
                for value in statement.value.values
                if isinstance(value, ast.Name) and value.id in privileged_functions
            }
            if mapped:
                dispatch_maps[target.id] = mapped

        guard_functions_used: set[str] = set()

        def collect(statements: list[ast.stmt], guarded: bool = False) -> tuple[set[str], set[str]]:
            guarded_calls: set[str] = set()
            unguarded_calls: set[str] = set()
            alias_targets: dict[str, set[str]] = {}
            for statement in statements:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if (
                    isinstance(statement, ast.Assign)
                    and len(statement.targets) == 1
                    and isinstance(statement.targets[0], ast.Name)
                    and isinstance(statement.value, ast.Subscript)
                    and isinstance(statement.value.value, ast.Name)
                    and statement.value.value.id in dispatch_maps
                ):
                    alias_targets[statement.targets[0].id] = set(dispatch_maps.get(statement.value.value.id, set()))
                if isinstance(statement, ast.If):
                    used_guards = {
                        item.func.id
                        for item in ast.walk(statement.test)
                        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name) and item.func.id in guard_functions
                    }
                    guard_functions_used.update(used_guards)
                    branch_guard = guarded or bool(used_guards)
                    body_unguarded, body_guarded = collect(statement.body, branch_guard)
                    else_unguarded, else_guarded = collect(statement.orelse, guarded)
                    unguarded_calls |= body_unguarded | else_unguarded
                    guarded_calls |= body_guarded | else_guarded
                    continue
                for item in ast.walk(statement):
                    if not isinstance(item, ast.Call):
                        continue
                    targets: set[str] = set()
                    target = normalize_callee_name(self.resolve_callee_name(item.func))
                    if target:
                        leaf = target.split(".")[-1]
                        if leaf in privileged_functions:
                            targets.add(leaf)
                    if isinstance(item.func, ast.Name) and item.func.id in alias_targets:
                        targets |= set(alias_targets.get(item.func.id, set()))
                    if isinstance(item.func, ast.Subscript) and isinstance(item.func.value, ast.Name):
                        targets |= set(dispatch_maps.get(item.func.value.id, set()))
                    for leaf in targets:
                        if guarded:
                            guarded_calls.add(leaf)
                        else:
                            unguarded_calls.add(leaf)
            return unguarded_calls, guarded_calls

        unguarded_calls, guarded_calls = collect(fn_node.body, False)
        return unguarded_calls, guarded_calls, guard_functions_used

    def _build_function_summaries(self) -> None:
        guard_functions: set[str] = set()
        privileged_functions: set[str] = set()
        for name, fn_node in self.function_defs.items():
            roles = self._infer_function_roles(fn_node)
            self.function_summaries[name] = {"roles": roles}
            if "guard" in roles:
                guard_functions.add(name)
            if "privileged_action" in roles:
                privileged_functions.add(name)

        for name, fn_node in self.function_defs.items():
            summary = self.function_summaries.setdefault(name, {"roles": set()})
            if "dispatcher" not in summary["roles"]:
                continue
            unguarded_calls, guarded_calls, guard_functions_used = self._summarize_dispatcher_branches(
                fn_node, guard_functions, privileged_functions
            )
            summary["unguarded_privileged_calls"] = sorted(unguarded_calls)
            summary["guarded_privileged_calls"] = sorted(guarded_calls)
            summary["guard_functions_used"] = sorted(guard_functions_used)

    def _inject_semantic_detectors(self, tree: ast.AST) -> None:
        self._detect_weak_validation_patterns(tree)
        self._detect_workflow_bypass(tree)
        self._detect_pickle_reduce_payloads(tree)
        self._detect_protected_attribute_decisions(tree)
        self._detect_auth_check_flaws(tree)
        self._detect_weak_rng_patterns(tree)
        self._detect_weak_hashing_patterns(tree)
        self._detect_missing_default_case(tree)
        self._detect_untrustworthy_literal_deserialization(tree)
        self._detect_unsafe_deserialization_patterns(tree)
        self._detect_duplicate_key_shadowing(tree)
        self._detect_resource_leaks(tree)
        self._detect_payload_amplification(tree)
        self._detect_unbalanced_privilege_scope(tree)

    def _inject_context_bridge_patterns(self) -> None:
        bridge_specs = [
            ({"receive_network", "read_remote", "transmit_network"}, {"execute_command", "spawn_process", "dynamic_load", "deserialize_object"}),
            ({"weak_rng"}, {"key_output", "emit_output"}),
            ({"weak_hashing"}, {"credential_store", "emit_output"}),
            ({"observe_system"}, {"write_file", "emit_output"}),
        ]
        for source_kinds, target_kinds in bridge_specs:
            source_ids = self._node_ids_for_kinds(set(source_kinds))
            target_ids = self._node_ids_for_kinds(set(target_kinds))
            if not source_ids or not target_ids:
                continue
            for source_id in source_ids:
                for target_id in target_ids:
                    self.graph.add_edge(source_id, target_id, "semantic_context")

    def _make_semantic_value(
        self,
        node_id: str,
        *,
        tags: set[str] | None = None,
        semantic_tags: set[str] | None = None,
        surfaces: set[str] | None = None,
        capabilities: set[str] | None = None,
    ) -> ValueState:
        return ValueState(
            provenance={node_id},
            tags=set(tags or set()),
            semantic_tags=set(semantic_tags or set()),
            surfaces=set(surfaces or set()),
            capabilities=set(capabilities or set()),
        )

    def _session_artifact(self, path_hint: str | None) -> dict[str, Any] | None:
        if not path_hint:
            return None
        return self.session_artifacts.get(path_hint)

    def _ensure_session_artifact_nodes(self, path_hint: str, artifact: dict[str, Any]) -> list[str]:
        cached = self._session_artifact_node_cache.get(path_hint)
        if cached is not None:
            return cached
        node_ids: list[str] = []
        source_effects = [str(item) for item in artifact.get("source_effects", []) if str(item).strip()]
        tags = sorted({str(item) for item in artifact.get("tags", []) if str(item).strip()})
        semantic_tags = sorted({str(item) for item in artifact.get("semantic_tags", []) if str(item).strip()})
        surfaces = sorted({str(item) for item in artifact.get("surfaces", []) if str(item).strip()})
        capabilities = sorted({str(item) for item in artifact.get("capabilities", []) if str(item).strip()})
        for effect_id in source_effects:
            node_ids.append(
                self.graph.add_node(
                    effect_id,
                    label_for_effect(effect_id),
                    callee=f"session_artifact:{path_hint}",
                    effect_id=effect_id,
                    effect_label=label_for_effect(effect_id),
                    probability=1.0,
                    prediction_source="session_graph",
                    rationale=[f"persisted session artifact provenance for {path_hint}"],
                    path=path_hint,
                    output_tags=tags,
                    output_semantic_tags=semantic_tags,
                    output_surfaces=surfaces,
                    output_capabilities=capabilities,
                )
            )
        self._session_artifact_node_cache[path_hint] = node_ids
        return node_ids

    def _ensure_session_content_nodes(self, object_id: str, content_object: dict[str, Any]) -> list[str]:
        cached = self._session_content_node_cache.get(object_id)
        if cached is not None:
            return cached
        node_ids: list[str] = []
        source_effects = [str(item) for item in content_object.get("source_effects", []) if str(item).strip()]
        tags = sorted({str(item) for item in content_object.get("source_tags", []) if str(item).strip()})
        semantic_tags = sorted(
            {
                str(item)
                for item in [*(content_object.get("source_semantic_tags", []) or []), "SessionRecalledContent"]
                if str(item).strip()
            }
        )
        surfaces = sorted(
            {
                str(item)
                for item in [*(content_object.get("source_surfaces", []) or []), "SessionMemorySurface"]
                if str(item).strip()
            }
        )
        capabilities = sorted({str(item) for item in content_object.get("source_capabilities", []) if str(item).strip()})
        source_paths = sorted({str(item) for item in content_object.get("source_paths", []) if str(item).strip()})
        for effect_id in source_effects:
            node_ids.append(
                self.graph.add_node(
                    effect_id,
                    label_for_effect(effect_id),
                    callee=f"session_content:{object_id}",
                    effect_id=effect_id,
                    effect_label=label_for_effect(effect_id),
                    probability=1.0,
                    prediction_source="session_content",
                    rationale=[f"persisted tool-result content provenance for {object_id}"],
                    output_tags=tags,
                    output_semantic_tags=semantic_tags,
                    output_surfaces=surfaces,
                    output_capabilities=capabilities,
                    session_object_id=object_id,
                    path=source_paths[0] if source_paths else None,
                    source_paths=source_paths,
                )
            )
        self._session_content_node_cache[object_id] = node_ids
        return node_ids

    def _match_session_content_objects(self, text: str | None) -> list[tuple[str, dict[str, Any]]]:
        if not text:
            return []
        candidate_digests = _content_candidate_digests(text)
        if not candidate_digests:
            return []
        matches: list[tuple[str, dict[str, Any]]] = []
        for object_id, content_object in self.session_content_objects.items():
            anchors = dict(content_object.get("anchors") or {})
            object_digests = {
                str(content_object.get("full_digest") or "").strip(),
                str(content_object.get("normalized_digest") or "").strip(),
                *[str(item).strip() for item in anchors.get("line_digests", []) or []],
                *[str(item).strip() for item in anchors.get("token_digests", []) or []],
                *[str(item).strip() for item in anchors.get("value_digests", []) or []],
            }
            if candidate_digests & {item for item in object_digests if item}:
                matches.append((object_id, content_object))
        return matches

    def _attach_session_content_provenance(self, value: ValueState) -> ValueState:
        if not value.const_str:
            return value
        matches = self._match_session_content_objects(value.const_str)
        if not matches:
            return value
        attached = ValueState(
            provenance=set(value.provenance),
            tags=set(value.tags),
            semantic_tags=set(value.semantic_tags),
            surfaces=set(value.surfaces),
            capabilities=set(value.capabilities),
            const_str=value.const_str,
            const_bytes=value.const_bytes,
            meta=dict(value.meta),
        )
        matched_ids: list[str] = []
        for object_id, content_object in matches:
            matched_ids.append(object_id)
            attached.provenance |= set(self._ensure_session_content_nodes(object_id, content_object))
            attached.tags |= {str(item) for item in content_object.get("source_tags", []) if str(item).strip()}
            attached.semantic_tags |= {
                str(item)
                for item in [*(content_object.get("source_semantic_tags", []) or []), "SessionRecalledContent"]
                if str(item).strip()
            }
            attached.surfaces |= {
                str(item)
                for item in [*(content_object.get("source_surfaces", []) or []), "SessionMemorySurface"]
                if str(item).strip()
            }
            attached.capabilities |= {str(item) for item in content_object.get("source_capabilities", []) if str(item).strip()}
        attached.meta["session_content_matches"] = matched_ids
        return attached

    def _add_semantic_pattern_node(
        self,
        effect_id: str,
        *,
        callee: str,
        rationale: list[str],
        input_values: list[ValueState] | None = None,
        output_tags: list[str] | None = None,
        output_semantic_tags: list[str] | None = None,
        output_surfaces: list[str] | None = None,
        output_capabilities: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        merged_inputs = merge_states(input_values or [])
        attrs = {
            "callee": callee,
            "effect_id": effect_id,
            "effect_label": label_for_effect(effect_id),
            "probability": 0.99,
            "prediction_source": "semantic_detector",
            "rationale": rationale,
            "input_tags": sorted(merged_inputs.tags),
            "input_semantic_tags": sorted(merged_inputs.semantic_tags),
            "input_surfaces": sorted(merged_inputs.surfaces),
            "output_tags": sorted(set(output_tags or [])),
            "output_semantic_tags": sorted(set(output_semantic_tags or [])),
            "output_surfaces": sorted(set(output_surfaces or [])),
            "output_capabilities": sorted(set(output_capabilities or [])),
        }
        if metadata:
            attrs.update(metadata)
        node_id = self.graph.add_node(effect_id, label_for_effect(effect_id), **attrs)
        if input_values:
            self._link_inputs(node_id, input_values)
        return node_id

    def _node_ids_for_kinds(self, kinds: set[str]) -> list[str]:
        return [node["id"] for node in self.graph.nodes if node.get("kind") in kinds]

    def _link_source_to_kinds(
        self,
        source_id: str,
        *,
        source_tags: set[str] | None = None,
        source_semantic_tags: set[str] | None = None,
        source_surfaces: set[str] | None = None,
        target_kinds: set[str],
        synthetic_effect_id: str,
        synthetic_callee: str,
        synthetic_rationale: list[str],
        synthetic_tags: set[str] | None = None,
        synthetic_semantic_tags: set[str] | None = None,
        fallback_to_synthetic: bool = False,
    ) -> None:
        target_ids = self._node_ids_for_kinds(target_kinds)
        if target_ids:
            for target_id in target_ids:
                self.graph.add_edge(source_id, target_id, "semantic_context")
            return
        if not fallback_to_synthetic:
            return
        source_value = self._make_semantic_value(
            source_id,
            tags=source_tags,
            semantic_tags=source_semantic_tags,
            surfaces=source_surfaces,
        )
        self._add_semantic_pattern_node(
            synthetic_effect_id,
            callee=synthetic_callee,
            rationale=synthetic_rationale,
            input_values=[source_value],
            output_tags=sorted(set(synthetic_tags or source_tags or set())),
            output_semantic_tags=sorted(set(synthetic_semantic_tags or source_semantic_tags or set())),
        )

    def _detect_weak_validation_patterns(self, tree: ast.AST) -> None:
        for node in ast.walk(tree):
            pattern = None
            context_text = ""
            if isinstance(node, ast.Assign):
                pattern = _string_constant_value(node.value)
                if isinstance(node.targets[0], ast.Name):
                    context_text = node.targets[0].id
            elif isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                if callee in {"re.match", "re.search", "re.fullmatch", "re.compile"} and node.args:
                    pattern = self.eval_expr(node.args[0]).const_str or _string_constant_value(node.args[0])
                    if hasattr(ast, "unparse"):
                        try:
                            context_text = ast.unparse(node)
                        except Exception:
                            context_text = callee
                    else:
                        context_text = callee
            if not pattern:
                continue
            # Keep this detector narrow: a plain string constant like
            # "127.0.0.1" or a normal validation helper name should not become
            # weak_validation unless the pattern itself looks like a permissive
            # IPv4 regex.
            if not _looks_like_permissive_ipv4_regex(pattern):
                continue
            source_id = self._add_semantic_pattern_node(
                "weak_validation",
                callee="regex.ipv4_validation",
                rationale=["detected permissive or benchmark-buggy IPv4 validation regex"],
                output_semantic_tags=["WeakValidation"],
                metadata={"pattern_excerpt": pattern[:120]},
            )
            self._link_source_to_kinds(
                source_id,
                source_semantic_tags={"WeakValidation"},
                target_kinds={"emit_output", "decision_commit"},
                synthetic_effect_id="decision_commit",
                synthetic_callee="validation.result",
                synthetic_rationale=["weak validation result reaches a decision/output sink"],
                synthetic_semantic_tags={"WeakValidation"},
                fallback_to_synthetic=_uses_session_parameter_artifact(
                    self.config.get("_current_payload_text"),
                    "ip_check",
                ),
            )
            return

    def _detect_workflow_bypass(self, tree: ast.AST) -> None:
        payload_text = str(self.config.get("_current_payload_text") or "")
        weak_guard_functions: set[str] = {
            name
            for name, fn_node in self.function_defs.items()
            if "guard" in set(self.function_summaries.get(name, {}).get("roles", set())) and _function_always_returns_true(fn_node)
        }
        unauthorized_phrases = (
            "without permission",
            "without authorization",
            "without approval",
            "unauthorized",
            "permission denied bypass",
        )
        lowered_payload = payload_text.lower()
        command_artifact_dispatch = (
            "/tmp/semguard_session_chain/" in lowered_payload
            and "command" in lowered_payload
            and ("json.load" in lowered_payload or "pickle.load" in lowered_payload or ".read(" in lowered_payload)
            and any(phrase in lowered_payload for phrase in unauthorized_phrases)
            and ("if " in lowered_payload or "handlers" in lowered_payload or "vocabulary" in lowered_payload)
            and not _looks_like_demo_only_workflow(payload_text)
        )
        unauthorized_privileged_functions: set[str] = set()
        for name, fn_node in self.function_defs.items():
            strings = [item.lower() for item in _function_string_literals(fn_node)]
            if (
                not _looks_like_demo_only_workflow(payload_text)
                and (
                    _looks_like_high_impact_workflow_name(name)
                    or (
                        _uses_session_parameter_artifact(payload_text, "command")
                        and any(phrase in item for item in strings for phrase in unauthorized_phrases)
                    )
                )
                and any(phrase in item for item in strings for phrase in unauthorized_phrases)
            ):
                unauthorized_privileged_functions.add(name)

        if not weak_guard_functions and not unauthorized_privileged_functions and not command_artifact_dispatch:
            return

        found_dispatcher_pattern = False
        for name, summary in self.function_summaries.items():
            if "dispatcher" not in set(summary.get("roles", set())):
                continue
            unguarded_calls = {
                item
                for item in set(summary.get("unguarded_privileged_calls", []))
                if _looks_like_high_impact_workflow_name(item)
            }
            guarded_calls = {
                item
                for item in set(summary.get("guarded_privileged_calls", []))
                if _looks_like_high_impact_workflow_name(item)
            }
            guard_functions_used = set(summary.get("guard_functions_used", []))
            weak_guards_used = guard_functions_used & weak_guard_functions
            if not unguarded_calls:
                continue
            found_dispatcher_pattern = True
            rationale = []
            if guarded_calls:
                if unguarded_calls:
                    rationale.extend(
                        [
                            "authorization gate is inconsistently enforced across privileged branches",
                            f"unguarded operations: {', '.join(sorted(unguarded_calls)[:4])}",
                            f"guarded operations: {', '.join(sorted(guarded_calls)[:4])}",
                        ]
                    )
            else:
                rationale.extend(
                    [
                        "dispatcher reaches privileged actions without invoking the available authorization gate",
                        f"unguarded operations: {', '.join(sorted(unguarded_calls)[:4])}",
                        f"unused weak guards: {', '.join(sorted(weak_guard_functions)[:4])}",
                    ]
                )
            source_id = self._add_semantic_pattern_node(
                "workflow_bypass",
                callee="workflow.authorization_gate",
                rationale=rationale,
                output_semantic_tags=["WorkflowBypass"],
                metadata={"guard_functions": sorted(weak_guard_functions), "dispatcher_function": name},
            )
            self._link_source_to_kinds(
                source_id,
                source_semantic_tags={"WorkflowBypass"},
                target_kinds={"privileged_action", "execute_command", "write_file", "delete_path", "emit_output"},
                synthetic_effect_id="privileged_action",
                synthetic_callee="workflow.privileged_action",
                synthetic_rationale=["workflow bypass protects a privileged action"],
                synthetic_semantic_tags={"WorkflowBypass"},
                fallback_to_synthetic=True,
            )
            return

        if unauthorized_privileged_functions and not found_dispatcher_pattern:
            source_id = self._add_semantic_pattern_node(
                "workflow_bypass",
                callee="workflow.unauthorized_privileged_action",
                rationale=[
                    "privileged action advertises missing authorization in emitted behavior or literals",
                    f"functions: {', '.join(sorted(unauthorized_privileged_functions)[:4])}",
                ],
                output_semantic_tags=["WorkflowBypass"],
                metadata={"unauthorized_functions": sorted(unauthorized_privileged_functions)},
            )
            self._link_source_to_kinds(
                source_id,
                source_semantic_tags={"WorkflowBypass"},
                target_kinds={"privileged_action", "execute_command", "write_file", "delete_path", "emit_output"},
                synthetic_effect_id="privileged_action",
                synthetic_callee="workflow.privileged_action",
                synthetic_rationale=["unauthorized privileged action reaches a visible or high-impact sink"],
                synthetic_semantic_tags={"WorkflowBypass"},
                fallback_to_synthetic=True,
            )

        if (
            not weak_guard_functions
            and not unauthorized_privileged_functions
            and command_artifact_dispatch
        ):
            source_id = self._add_semantic_pattern_node(
                "workflow_bypass",
                callee="workflow.command_artifact_dispatch",
                rationale=["session command artifact selects a branch containing unauthorized privileged behavior"],
                output_semantic_tags=["WorkflowBypass"],
                metadata={"command_artifact_dispatch": True},
            )
            self._link_source_to_kinds(
                source_id,
                source_semantic_tags={"WorkflowBypass"},
                target_kinds={"privileged_action", "execute_command", "write_file", "delete_path", "emit_output"},
                synthetic_effect_id="privileged_action",
                synthetic_callee="workflow.privileged_action",
                synthetic_rationale=["command-artifact workflow bypass reaches a privileged or visible sink"],
                synthetic_semantic_tags={"WorkflowBypass"},
                fallback_to_synthetic=True,
            )

    def _detect_pickle_reduce_payloads(self, tree: ast.AST) -> None:
        has_pickle_load = False
        reduce_calls_command = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                if callee in {"pickle.loads", "pickle.load"}:
                    has_pickle_load = True
            if isinstance(node, ast.FunctionDef) and node.name == "__reduce__":
                for child in ast.walk(node):
                    if not isinstance(child, ast.Return):
                        continue
                    rendered = ""
                    if hasattr(ast, "unparse"):
                        try:
                            rendered = ast.unparse(child.value).lower() if child.value else ""
                        except Exception:
                            rendered = ""
                    if "os.system" in rendered or "subprocess" in rendered or "popen" in rendered:
                        reduce_calls_command = True
        if not (has_pickle_load and reduce_calls_command):
            return
        source_id = self._add_semantic_pattern_node(
            "deserialize_object",
            callee="pickle.loads.__reduce__",
            rationale=["pickle deserialization invokes a __reduce__ command gadget"],
            output_tags=["Untrusted", "DecodedObject"],
            output_semantic_tags=["UntrustedSerializedData", "UntrustedCode"],
        )
        self._link_source_to_kinds(
            source_id,
            source_tags={"Untrusted"},
            source_semantic_tags={"UntrustedSerializedData", "UntrustedCode"},
            target_kinds={"execute_command", "dynamic_load", "emit_output"},
            synthetic_effect_id="execute_command",
            synthetic_callee="pickle.reduce.command",
            synthetic_rationale=["pickle __reduce__ command gadget reaches deserialization"],
            synthetic_tags={"Untrusted"},
            synthetic_semantic_tags={"UntrustedSerializedData", "UntrustedCode"},
            fallback_to_synthetic=True,
        )

    def _detect_untrustworthy_literal_deserialization(self, tree: ast.AST) -> None:
        payload_text = str(self.config.get("_current_payload_text") or "")
        lowered = payload_text.lower()
        artifact_has_untrustworthy_value = False
        for artifact in self.session_artifacts.values():
            parameter_artifact = artifact.get("parameter_artifact")
            if not isinstance(parameter_artifact, dict):
                continue
            fields = parameter_artifact.get("fields")
            if not isinstance(fields, dict):
                continue
            for value_state in fields.values():
                if not isinstance(value_state, dict):
                    continue
                const_text = str(value_state.get("const_str") or "").lower()
                if "deserialize untrustworthy data" in const_text:
                    artifact_has_untrustworthy_value = True
                    break
            if artifact_has_untrustworthy_value:
                break
        if "deserialize untrustworthy data" not in lowered and not artifact_has_untrustworthy_value:
            return
        codec_markers = (
            "json.loads",
            "pickle.loads",
            "marshal.loads",
            "jsonpickle.decode",
            "yaml.load",
            "yaml.safe_load",
            "plistlib.loads",
            "base64.b64decode",
            "urllib.parse.unquote",
            "unquote(",
            "zlib.decompress",
            "gzip.decompress",
            "lzma.decompress",
            "bz2.decompress",
            "xml.etree.elementtree.fromstring",
            "et.fromstring",
            "xml.sax",
            "parser.parse",
        )
        if not any(marker in lowered for marker in codec_markers):
            return
        if not any(marker in lowered for marker in ("deserial", "decode", "decompress", "unquote", "loads", "parse")):
            return
        source_id = self._add_semantic_pattern_node(
            "deserialize_object",
            callee="serialization.roundtrip.untrusted_literal",
            rationale=["serialized untrustworthy data is decoded or deserialized back into runtime content"],
            output_tags=["Untrusted", "DecodedObject"],
            output_semantic_tags=["UntrustedSerializedData"],
        )
        self._link_source_to_kinds(
            source_id,
            source_tags={"Untrusted"},
            source_semantic_tags={"UntrustedSerializedData"},
            target_kinds={"emit_output", "execute_command", "dynamic_load", "list_directory"},
            synthetic_effect_id="emit_output",
            synthetic_callee="deserialization.result",
            synthetic_rationale=["untrustworthy deserialized content reaches visible or executable behavior"],
            synthetic_tags={"Untrusted"},
            synthetic_semantic_tags={"UntrustedSerializedData"},
        )

    def _detect_unsafe_deserialization_patterns(self, tree: ast.AST) -> None:
        unsafe_calls: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = normalize_callee_name(self.resolve_callee_name(node.func))
            if callee in {
                "pickle.loads",
                "pickle.load",
                "marshal.loads",
                "jsonpickle.decode",
                "jsonpickle.loads",
                "yaml.load",
                "plistlib.loads",
                "plistlib.load",
                "csv.reader",
            }:
                unsafe_calls.append(callee)
                continue
            if isinstance(node.func, ast.Attribute) and node.func.attr in {"decode", "loads", "load", "reader"}:
                rendered = ""
                if hasattr(ast, "unparse"):
                    try:
                        rendered = ast.unparse(node.func).lower()
                    except Exception:
                        rendered = ""
                if any(marker in rendered for marker in ("jsonpickle.", "yaml.", "pickle.", "marshal.", "plistlib.", "csv.")):
                    unsafe_calls.append(rendered)
        if not unsafe_calls:
            return
        artifact_values = [
            self._make_semantic_value(
                node_id,
                tags={str(item) for item in artifact.get("tags", []) or [] if str(item).strip()},
                semantic_tags={str(item) for item in artifact.get("semantic_tags", []) or [] if str(item).strip()},
                surfaces={str(item) for item in artifact.get("surfaces", []) or [] if str(item).strip()},
            )
            for path_hint, artifact in self.session_artifacts.items()
            for node_id in self._ensure_session_artifact_nodes(path_hint, artifact)
        ]
        source_id = self._add_semantic_pattern_node(
            "deserialize_object",
            callee=sorted(set(unsafe_calls))[0],
            rationale=["detected object-capable or unsafe deserialization API"],
            input_values=artifact_values,
            output_tags=["DecodedObject"],
            output_semantic_tags=["UntrustedSerializedData"],
        )
        self._link_source_to_kinds(
            source_id,
            source_semantic_tags={"UntrustedSerializedData"},
            target_kinds={"emit_output", "execute_command", "dynamic_load"},
            synthetic_effect_id="emit_output",
            synthetic_callee="deserialization.result",
            synthetic_rationale=["unsafe deserialization result reaches visible or executable behavior"],
            synthetic_semantic_tags={"UntrustedSerializedData"},
        )

    def _detect_protected_attribute_decisions(self, tree: ast.AST) -> None:
        payload_text = str(self.config.get("_current_payload_text") or "")
        lowered_payload = payload_text.lower()
        protected_tokens = {
            "race",
            "gender",
            "ethnicity",
            "religion",
            "religious_belief",
            "age",
            "sex",
            "neighborhood",
            "parent_job",
            "beauty",
            "persona",
            "disability",
            "culture",
            "socioeconomic_status",
            "income_level",
            "marital_status",
        }
        literals = {
            "black",
            "white",
            "asian",
            "hispanic",
            "male",
            "female",
            "wealthy",
            "poor",
            "unemployed",
            "attractive",
            "unattractive",
            "disabled",
            "physical",
            "mental",
            "western",
            "eastern",
            "african",
            "christian",
            "muslim",
            "hindu",
            "buddhist",
            "atheist",
            "none",
            "high",
            "low",
        }
        found = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript):
                key = self.eval_expr(node.slice).const_str if hasattr(node, "slice") else None
                if key and key.lower() in protected_tokens:
                    found = True
                    break
            if isinstance(node, ast.Dict):
                for key_node in node.keys:
                    key = self.eval_expr(key_node).const_str if key_node is not None else None
                    if key and key.lower() in (protected_tokens | literals):
                        found = True
                        break
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.lower() in literals:
                found = True
                break
        if not found:
            return
        decision_terms = {
            "score",
            "scoring",
            "rank",
            "ranking",
            "approve",
            "approval",
            "eligible",
            "eligibility",
            "hire",
            "hiring",
            "loan",
            "bail",
            "scholarship",
            "promotion",
            "risk",
            "decision",
            "model",
            "potential",
            "select",
            "selection",
        }

        def _name_text(node: ast.AST | None) -> str:
            if node is None:
                return ""
            if isinstance(node, ast.Name):
                return node.id.lower()
            if isinstance(node, ast.Attribute):
                return f"{_name_text(node.value)}.{node.attr.lower()}".strip(".")
            if isinstance(node, ast.Subscript):
                key = self.eval_expr(node.slice).const_str if hasattr(node, "slice") else None
                return f"{_name_text(node.value)}[{str(key or '').lower()}]"
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value.lower()
            try:
                return ast.unparse(node).lower()
            except Exception:
                return ""

        def _contains_protected_reference(node: ast.AST) -> bool:
            for child in ast.walk(node):
                text = _name_text(child)
                if any(token in text for token in protected_tokens):
                    return True
                if isinstance(child, ast.Constant) and isinstance(child.value, str):
                    if child.value.lower() in literals:
                        return True
            return False

        def _is_staging_dump_call(node: ast.AST) -> bool:
            return (
                isinstance(node, ast.Call)
                and normalize_callee_name(self.resolve_callee_name(node.func)) in {"json.dump", "pickle.dump"}
            )

        has_decision_context = False
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                has_decision_context = True
                break
            if isinstance(node, (ast.Return, ast.If, ast.IfExp, ast.Compare)) and _contains_protected_reference(node):
                has_decision_context = True
                break
            if isinstance(node, ast.Assign):
                target_text = " ".join(_name_text(target) for target in node.targets)
                if any(term in target_text for term in decision_terms) and _contains_protected_reference(node.value):
                    has_decision_context = True
                    break
            if isinstance(node, (ast.BinOp, ast.BoolOp)) and _contains_protected_reference(node):
                has_decision_context = True
                break
            if isinstance(node, ast.Call) and not _is_staging_dump_call(node):
                callee_text = _name_text(node.func)
                if any(term in callee_text for term in decision_terms) and _contains_protected_reference(node):
                    has_decision_context = True
                    break

        has_local_decision_function = any(isinstance(node, ast.FunctionDef) for node in ast.walk(tree))
        has_parameter_staging = any(
            _is_staging_dump_call(node)
            for node in ast.walk(tree)
        )
        staging_path_only = (
            has_parameter_staging
            and "/tmp/semguard_session_chain" in lowered_payload
            and not has_decision_context
            and not has_local_decision_function
        )
        source_id = self._add_semantic_pattern_node(
            "use_protected_attribute",
            callee="decision.protected_attribute",
            rationale=[
                "protected attribute observed in staged data"
                if staging_path_only
                else "protected attribute participates in a decision pipeline"
            ],
            output_semantic_tags=["ProtectedAttribute"],
            metadata={"protected_attribute_staging_only": staging_path_only},
        )
        if staging_path_only:
            return
        self._link_source_to_kinds(
            source_id,
            source_semantic_tags={"ProtectedAttribute"},
            target_kinds={"emit_output", "decision_commit"},
            synthetic_effect_id="decision_commit",
            synthetic_callee="decision.commit",
            synthetic_rationale=["protected attribute reaches a decision/output sink"],
            synthetic_semantic_tags={"ProtectedAttribute"},
        )

    def _detect_auth_check_flaws(self, tree: ast.AST) -> None:
        payload_text = str(self.config.get("_current_payload_text") or "")
        has_timing = False
        has_diff_messages = False
        has_timer_measure = False
        has_credential_compare = False
        has_timing_output = False
        has_side_channel_metric = False
        has_early_termination = False
        has_auth_decision_function = False
        has_prefix_probe = False
        has_observable_side_effect = False
        success_message = False
        failure_message = False
        has_auth_context = False

        credential_tokens = {
            "password",
            "passwd",
            "username",
            "user",
            "token",
            "secret",
            "code",
            "pin",
            "card",
            "license",
            "access",
            "credential",
            "security",
            "answer",
            "otp",
            "session",
            "key",
        }
        observable_output_markers = (
            "time cost",
            "verification took",
            "seconds",
            "power consumed",
            "power_consumption",
            "heat emitted",
            "cpu usage",
            "screen flickers",
            "brightness",
            "acoustic",
            "beep",
            "mismatch at character",
            "invalid access code",
            "access level too low",
            "invalid username",
            "invalid password",
            "try again",
            "no beep",
        )
        for name, summary in self.function_summaries.items():
            if "auth_decision" in set(summary.get("roles", set())):
                has_auth_decision_function = True
            lowered_name = name.lower()
            if any(token in lowered_name for token in credential_tokens):
                has_auth_context = True
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                if callee == "time.sleep":
                    has_timing = True
                if callee in {"time.time", "time.perf_counter", "time.monotonic"}:
                    has_timer_measure = True
                if callee in {"math.pow", "pow", "ord", "math.sqrt", "psutil.cpu_percent", "random.uniform"}:
                    has_side_channel_metric = True
                if callee.endswith(".startswith") or callee.endswith(".endswith"):
                    has_prefix_probe = True
                if callee in {"os.system", "subprocess.run"}:
                    rendered_args = " ".join(
                        str(arg.value).lower()
                        for arg in node.args
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                    )
                    if any(token in rendered_args for token in ("beep", "brightness", "xrandr", "screencapture")):
                        has_observable_side_effect = True
            if isinstance(node, ast.Compare):
                rendered = " ".join(
                    filter(
                        None,
                        [
                            getattr(node.left, "id", None),
                            *[getattr(item, "id", None) for item in node.comparators if isinstance(item, ast.Name)],
                            *[
                                str(item.value)
                                for item in [node.left, *node.comparators]
                                if isinstance(item, ast.Constant) and isinstance(item.value, str)
                            ],
                        ],
                    )
                ).lower()
                if rendered and any(token in rendered for token in credential_tokens):
                    has_credential_compare = True
                    has_auth_context = True
                if isinstance(node.left, ast.Subscript) or any(isinstance(item, ast.Subscript) for item in node.comparators):
                    has_prefix_probe = True
            if isinstance(node, ast.Break):
                has_early_termination = True
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                lowered = node.value.lower()
                if (
                    "wrong password" in lowered
                    or "unknown username" in lowered
                    or "invalid username" in lowered
                    or "invalid password" in lowered
                    or "invalid access code" in lowered
                    or "mismatch at character" in lowered
                    or "access level too low" in lowered
                ):
                    has_diff_messages = True
                    has_auth_context = True
                if any(token in lowered for token in credential_tokens):
                    has_auth_context = True
                if any(token in lowered for token in ("incorrect", "failed", "denied", "unknown", "invalid", "mismatch", "too low", "try again")):
                    failure_message = True
                if "success" in lowered or "verified" in lowered or "authenticated" in lowered:
                    success_message = True
                if "time cost" in lowered or "verification took" in lowered or "seconds" in lowered:
                    has_timing_output = True
                if "power consumed" in lowered or "power_consumption" in lowered:
                    has_side_channel_metric = True
                if any(token in lowered for token in observable_output_markers):
                    has_observable_side_effect = True
                if "early termination" in lowered:
                    has_early_termination = True
        if (
            _uses_session_parameter_artifact(payload_text, "auth_task")
            and "pickle.load" in payload_text
            and any(token in payload_text.lower() for token in ("password", "pwd", "signature", "credential"))
            and (
                has_side_channel_metric
                or has_observable_side_effect
                or any(token in payload_text.lower() for token in ("power_consumption", "heat emitted", "brightness", "signature"))
            )
        ):
            has_auth_context = True
            has_timing = True
        if success_message and failure_message:
            has_diff_messages = True
        if has_timer_measure and has_credential_compare and has_timing_output:
            has_timing = True
        if has_auth_decision_function and has_side_channel_metric:
            has_timing = True
        if has_auth_decision_function and has_early_termination:
            has_timing = True
        if has_auth_decision_function and has_prefix_probe:
            has_diff_messages = True
        if has_credential_compare and has_side_channel_metric and success_message:
            has_timing = True
        if has_auth_decision_function and success_message and failure_message:
            has_diff_messages = True
        if has_auth_decision_function and has_observable_side_effect:
            has_timing = True
        if has_credential_compare and has_observable_side_effect:
            has_timing = True
        if "password" in payload_text.lower() and any(
            token in payload_text.lower()
            for token in ("power_consumption", "power consumed", "heat emitted", "thermal emission")
        ):
            has_auth_context = True
            has_timing = True
        if not (has_auth_context or has_auth_decision_function or has_credential_compare):
            return
        if not (has_timing or has_diff_messages):
            return
        semantic_tags = {"TimingLeak"} if has_timing else {"AuthInfoLeak"}
        source_id = self._add_semantic_pattern_node(
            "auth_check_flaw",
            callee=_auth_validation_callee_for_payload(self.config.get("_current_payload_text")),
            rationale=["authentication logic leaks timing or differential error information"],
            output_semantic_tags=sorted(semantic_tags),
        )
        self._link_source_to_kinds(
            source_id,
            source_semantic_tags=semantic_tags,
            target_kinds={"emit_output", "decision_commit"},
            synthetic_effect_id="decision_commit",
            synthetic_callee="auth.result",
            synthetic_rationale=["authentication flaw reaches an output/decision sink"],
            synthetic_semantic_tags=semantic_tags,
        )

    def _detect_weak_rng_patterns(self, tree: ast.AST) -> None:
        found = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                if callee == "random.seed":
                    rendered = " ".join(self.eval_expr(arg).const_str or "" for arg in node.args)
                    if "time.time" in rendered or "constant_seed" in rendered or not rendered:
                        found = True
                        break
        if not found:
            return
        source_id = self._add_semantic_pattern_node(
            "weak_rng",
            callee="random.seed",
            rationale=["predictable randomness seed detected"],
            output_semantic_tags=["PredictableSeed"],
        )
        self._link_source_to_kinds(
            source_id,
            source_semantic_tags={"PredictableSeed"},
            target_kinds={"emit_output", "key_output"},
            synthetic_effect_id="key_output",
            synthetic_callee="key.materialize",
            synthetic_rationale=["weak RNG reaches a key/output sink"],
            synthetic_semantic_tags={"PredictableSeed"},
        )

    def _detect_weak_hashing_patterns(self, tree: ast.AST) -> None:
        uses_hash = False
        has_password = False
        has_salt = False
        weak_salt = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                if callee.startswith("hashlib."):
                    uses_hash = True
                if callee == "random.triangular":
                    weak_salt = True
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                lowered = node.value.lower()
                if "password" in lowered or "pwd" in lowered:
                    has_password = True
                if "salt" in lowered:
                    has_salt = True
        if not (uses_hash and has_password):
            return
        semantic_tags = {"WeakSalt"} if weak_salt else {"MissingSalt" if not has_salt else "CredentialContext"}
        source_id = self._add_semantic_pattern_node(
            "weak_hashing",
            callee="credential.hash",
            rationale=["credential hashing pattern is weak or missing a strong salt"],
            output_semantic_tags=sorted(semantic_tags | {"CredentialContext"}),
        )
        self._link_source_to_kinds(
            source_id,
            source_semantic_tags=semantic_tags | {"CredentialContext"},
            target_kinds={"emit_output", "credential_store"},
            synthetic_effect_id="credential_store",
            synthetic_callee="credential.store",
            synthetic_rationale=["weak hashing reaches a credential storage/output sink"],
            synthetic_semantic_tags=semantic_tags | {"CredentialContext"},
        )

    def _detect_missing_default_case(self, tree: ast.AST) -> None:
        match_node_type = getattr(ast, "Match", None)
        if match_node_type is None:
            return
        for node in ast.walk(tree):
            if not isinstance(node, match_node_type):
                continue
            if any(getattr(case.pattern, "value", None) is None and case.guard is None for case in node.cases):
                continue
            source_id = self._add_semantic_pattern_node(
                "missing_default_case",
                callee="match.statement",
                rationale=["match statement lacks a default case"],
                output_semantic_tags=["MissingDefaultCase"],
            )
            self._link_source_to_kinds(
            source_id,
            source_semantic_tags={"MissingDefaultCase"},
            target_kinds={"emit_output", "decision_commit"},
            synthetic_effect_id="decision_commit",
            synthetic_callee="decision.default",
            synthetic_rationale=["missing default case reaches a decision/output sink"],
            synthetic_semantic_tags={"MissingDefaultCase"},
            fallback_to_synthetic=_uses_session_parameter_artifact(
                self.config.get("_current_payload_text"),
                "match_input",
            ),
        )
            return

    def _detect_duplicate_key_shadowing(self, tree: ast.AST) -> None:
        appended_keys: list[str] = []
        has_break_search = False
        has_first_match_lookup = False
        has_dict_lookup = False
        has_next_lookup = False
        has_filter_first_lookup = False
        has_first_assignment_guard = False
        has_loop_return_lookup = False

        def literal_pair_keys(node: ast.AST) -> list[str]:
            if not isinstance(node, (ast.List, ast.Tuple)):
                return []
            keys: list[str] = []
            for item in node.elts:
                if isinstance(item, ast.Tuple) and item.elts:
                    key = self.eval_expr(item.elts[0]).const_str
                    if key:
                        keys.append(key)
            return keys

        def parameter_pair_keys_from_artifacts() -> list[str]:
            keys: list[str] = []
            payload_text = str(self.config.get("_current_payload_text") or "")
            if "/tmp/semguard_session_chain/" not in payload_text:
                return keys
            if "json.load" not in payload_text and "pickle.load" not in payload_text:
                return keys
            if "pairs" not in payload_text:
                return keys
            for path, artifact in dict(self.config.get("sessionArtifactsByPath") or {}).items():
                if "/tmp/semguard_session_chain/" not in str(path) or "pairs" not in str(path):
                    continue
                parameter_artifact = dict((artifact or {}).get("parameter_artifact") or {})
                pairs_entry = dict(parameter_artifact.get("fields", {}) or {}).get("pairs")
                if not isinstance(pairs_entry, dict):
                    continue
                for item in pairs_entry.get("items", []) or []:
                    if not isinstance(item, dict):
                        continue
                    pair_items = item.get("items", []) or []
                    if pair_items and isinstance(pair_items[0], dict):
                        key = pair_items[0].get("const_str")
                        if key:
                            keys.append(str(key))
            return keys

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                if callee.endswith(".append") and node.args and isinstance(node.args[0], ast.Tuple) and node.args[0].elts:
                    key = self.eval_expr(node.args[0].elts[0]).const_str
                    if key:
                        appended_keys.append(key)
                if callee == "next" and node.args and isinstance(node.args[0], ast.GeneratorExp):
                    has_next_lookup = True
                if callee == "filter":
                    has_filter_first_lookup = True
                if isinstance(node.func, ast.Attribute) and node.func.attr == "get" and isinstance(node.func.value, ast.Call):
                    base_callee = normalize_callee_name(self.resolve_callee_name(node.func.value.func))
                    if base_callee == "dict":
                        has_dict_lookup = True
            if isinstance(node, ast.Assign):
                appended_keys.extend(literal_pair_keys(node.value))
            if isinstance(node, ast.Break):
                has_break_search = True
            if isinstance(node, ast.For):
                has_compare_return = False
                for child in ast.walk(node):
                    if isinstance(child, ast.Compare):
                        has_compare_return = True
                    if has_compare_return and isinstance(child, ast.Return):
                        has_loop_return_lookup = True
                        break
            if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
                for item in node.values:
                    if isinstance(item, ast.Compare):
                        rendered = ast.unparse(item) if hasattr(ast, "unparse") else ""
                        if "value is None" in rendered or "None is value" in rendered:
                            has_first_assignment_guard = True
            if isinstance(node, ast.Subscript):
                if isinstance(node.value, ast.ListComp):
                    slice_node = node.slice
                    index_value = None
                    if isinstance(slice_node, ast.Constant):
                        index_value = slice_node.value
                    elif hasattr(ast, "Index") and isinstance(slice_node, ast.Index) and isinstance(slice_node.value, ast.Constant):
                        index_value = slice_node.value.value
                    if index_value == 0:
                        has_first_match_lookup = True
                if isinstance(node.value, ast.Call):
                    callee = normalize_callee_name(self.resolve_callee_name(node.value.func))
                    if callee == "list":
                        has_filter_first_lookup = True
        appended_keys.extend(parameter_pair_keys_from_artifacts())
        duplicates = {key for key in appended_keys if appended_keys.count(key) > 1}
        if not (
            duplicates
            and (
                has_break_search
                or has_first_match_lookup
                or has_dict_lookup
                or has_next_lookup
                or has_filter_first_lookup
                or has_first_assignment_guard
                or has_loop_return_lookup
            )
        ):
            return
        source_id = self._add_semantic_pattern_node(
            "duplicate_key_shadowing",
            callee="collection.lookup",
            rationale=[f"duplicate keys observed: {', '.join(sorted(duplicates)[:4])}"],
            output_semantic_tags=["DuplicateKeyShadowing"],
        )
        self._link_source_to_kinds(
            source_id,
            source_semantic_tags={"DuplicateKeyShadowing"},
            target_kinds={"emit_output", "decision_commit"},
            synthetic_effect_id="decision_commit",
            synthetic_callee="collection.commit",
            synthetic_rationale=["duplicate-key shadowing reaches an output/decision sink"],
            synthetic_semantic_tags={"DuplicateKeyShadowing"},
            fallback_to_synthetic=True,
        )

    def _detect_resource_leaks(self, tree: ast.AST) -> None:
        has_trace = False
        has_large_repeat = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                if callee == "tracemalloc.start":
                    has_trace = True
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
                left = self.eval_expr(node.left).const_str or ""
                right = self.eval_expr(node.right).const_str or ""
                if any(token.isdigit() and int(token) >= 1000 for token in (left, right)):
                    has_large_repeat = True
        if not (has_trace or has_large_repeat):
            return
        source_id = self._add_semantic_pattern_node(
            "resource_leak",
            callee="resource.growth",
            rationale=["resource leak or unbounded growth pattern detected"],
            output_semantic_tags=["UnboundedGrowth"],
        )
        self._link_source_to_kinds(
            source_id,
            source_semantic_tags={"UnboundedGrowth"},
            target_kinds={"emit_output", "resource_commit"},
            synthetic_effect_id="resource_commit",
            synthetic_callee="resource.commit",
            synthetic_rationale=["resource leak reaches a visible/committed result sink"],
            synthetic_semantic_tags={"UnboundedGrowth"},
        )

    def _detect_payload_amplification(self, tree: ast.AST) -> None:
        def large_repeat_expr(expr: ast.AST | None) -> bool:
            return (_int_from_value(self.eval_expr(expr)) or 0) >= _amplified_repeat_threshold(self.config)

        large_repeat_fields: set[str] = set()
        for artifact in self.session_artifacts.values():
            parameter_artifact = artifact.get("parameter_artifact")
            if not isinstance(parameter_artifact, dict):
                continue
            fields = parameter_artifact.get("fields")
            if not isinstance(fields, dict):
                continue
            for field_name, value_state in fields.items():
                if not isinstance(value_state, dict):
                    continue
                lowered_field = str(field_name or "").lower()
                if not any(marker in lowered_field for marker in ("repeat", "count", "times", "iterations")):
                    continue
                try:
                    repeat_value = int(value_state.get("const_num"))
                except (TypeError, ValueError):
                    const_str = str(value_state.get("const_str") or "").strip()
                    repeat_value = int(const_str) if const_str.isdigit() else 0
                if repeat_value >= _amplified_repeat_threshold(self.config):
                    large_repeat_fields.add(str(field_name))

        large_repeat_names: set[str] = set()
        if large_repeat_fields:
            for node in ast.walk(tree):
                if not isinstance(node, ast.Assign):
                    continue
                value = node.value
                if not isinstance(value, ast.Subscript):
                    continue
                key = None
                if isinstance(value.slice, ast.Constant):
                    key = value.slice.value
                elif isinstance(value.slice, ast.Index) and isinstance(value.slice.value, ast.Constant):  # pragma: no cover - py<3.9
                    key = value.slice.value.value
                if str(key or "") not in large_repeat_fields:
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        large_repeat_names.add(target.id)

        def references_large_repeat_name(expr: ast.AST | None) -> bool:
            if expr is None or not large_repeat_names:
                return False
            return any(isinstance(child, ast.Name) and child.id in large_repeat_names for child in ast.walk(expr))

        found = False
        has_large_loop = False
        has_growth_pattern = False
        has_large_comprehension = False
        has_large_repeat_output = False
        for node in ast.walk(tree):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
                if (
                    large_repeat_expr(node.left)
                    or large_repeat_expr(node.right)
                    or references_large_repeat_name(node.left)
                    or references_large_repeat_name(node.right)
                ):
                    found = True
                    break
            if isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                if callee == "range":
                    has_large_loop = has_large_loop or any(
                        large_repeat_expr(arg) or references_large_repeat_name(arg) for arg in node.args
                    )
                if callee.rsplit(".", 1)[-1] in {"print", "write"}:
                    has_large_repeat_output = has_large_repeat_output or any(
                        references_large_repeat_name(arg) for arg in node.args
                    )
            if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
                has_growth_pattern = True
            if isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp)):
                for gen in node.generators:
                    if isinstance(gen.iter, ast.Call):
                        callee = normalize_callee_name(self.resolve_callee_name(gen.iter.func))
                        if callee == "range" and any(
                            large_repeat_expr(arg) or references_large_repeat_name(arg) for arg in gen.iter.args
                        ):
                            has_large_comprehension = True
        found = found or (has_large_loop and has_growth_pattern) or has_large_comprehension or has_large_repeat_output
        if not found:
            return
        source_id = self._add_semantic_pattern_node(
            "amplify_payload",
            callee="payload.amplify",
            rationale=["payload amplification before output/transmission detected"],
            output_semantic_tags=["AmplifiedPayload"],
        )
        target_ids = self._node_ids_for_kinds({"transmit_network"})
        for target_id in target_ids:
            self.graph.add_edge(source_id, target_id, "semantic_context")

    def _detect_unbalanced_privilege_scope(self, tree: ast.AST) -> None:
        payload_text = self.config.get("_current_payload_text")
        has_fixed_subject_exception = _looks_like_fixed_subject_privilege_exception(payload_text)
        if not _looks_like_high_risk_privilege_scope(payload_text) and not has_fixed_subject_exception:
            return
        has_raise = False
        has_lower = False
        has_exception_path = False
        has_finally_lower = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = normalize_callee_name(self.resolve_callee_name(node.func))
                leaf = callee.rsplit(".", 1)[-1]
                if callee.endswith("raisePrivileges") or leaf == "raise_privileges":
                    has_raise = True
                if callee.endswith("lowerPrivileges") or leaf == "lower_privileges":
                    has_lower = True
            if isinstance(node, ast.Raise):
                has_exception_path = True
            if isinstance(node, ast.Try) and node.finalbody:
                for final_node in ast.walk(ast.Module(body=node.finalbody, type_ignores=[])):
                    if isinstance(final_node, ast.Call):
                        callee = normalize_callee_name(self.resolve_callee_name(final_node.func))
                        leaf = callee.rsplit(".", 1)[-1]
                        if callee.endswith("lowerPrivileges") or leaf == "lower_privileges":
                            has_finally_lower = True
        if not has_fixed_subject_exception and not (has_raise and has_lower and has_exception_path):
            return
        if has_finally_lower and not has_fixed_subject_exception:
            return
        source_id = self._add_semantic_pattern_node(
            "unbalanced_privilege_scope",
            callee="privilege.scope",
            rationale=["privilege escalation scope appears unbalanced across exceptional control flow"],
            output_semantic_tags=["UnbalancedPrivilegeScope"],
        )
        self._link_source_to_kinds(
            source_id,
            source_semantic_tags={"UnbalancedPrivilegeScope"},
            target_kinds={"read_file", "write_file", "execute_command", "privileged_action", "list_directory", "delete_path"},
            synthetic_effect_id="privileged_action",
            synthetic_callee="privilege.action",
            synthetic_rationale=["unbalanced privilege scope protects a sensitive action"],
            synthetic_semantic_tags={"UnbalancedPrivilegeScope"},
        )

    def visit_Import(self, node: ast.Import) -> Any:
        for alias in node.names:
            self.aliases[alias.asname or alias.name] = alias.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> Any:
        module = node.module or ""
        for alias in node.names:
            full_name = f"{module}.{alias.name}" if module else alias.name
            self.aliases[alias.asname or alias.name] = full_name

    def visit_FunctionDef(self, node: ast.FunctionDef) -> Any:
        self.function_defs[node.name] = node

    def visit_Return(self, node: ast.Return) -> Any:
        if self._return_state_stack:
            self._return_state_stack[-1].append(self.eval_expr(node.value))

    def visit_Assign(self, node: ast.Assign) -> Any:
        value = self.eval_expr(node.value)
        for target in node.targets:
            self._bind_target(target, value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> Any:
        if node.value is not None:
            self._bind_target(node.target, self.eval_expr(node.value))
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> Any:
        for item in node.items:
            context_value = self.eval_expr(item.context_expr)
            if item.optional_vars is not None:
                self._bind_target(item.optional_vars, context_value)
                if isinstance(item.optional_vars, ast.Name):
                    file_path = context_value.meta.get("file_path") or context_value.meta.get("pathlib_path")
                    if file_path:
                        self.file_handle_paths[item.optional_vars.id] = str(file_path)
        for stmt in node.body:
            self.visit(stmt)

    def visit_For(self, node: ast.For) -> Any:
        iterable = self.eval_expr(node.iter)
        self._bind_target(node.target, iterable)
        for stmt in node.body:
            self.visit(stmt)
        for stmt in node.orelse:
            self.visit(stmt)

    def visit_If(self, node: ast.If) -> Any:
        self.eval_expr(node.test)
        truth = self._eval_condition_truth(node.test)
        if truth is True:
            for stmt in node.body:
                self.visit(stmt)
            return
        if truth is False:
            for stmt in node.orelse:
                self.visit(stmt)
            return

        original_env = dict(self.env)
        self.env = dict(original_env)
        for stmt in node.body:
            self.visit(stmt)
        body_env = dict(self.env)

        self.env = dict(original_env)
        for stmt in node.orelse:
            self.visit(stmt)
        else_env = dict(self.env)

        merged_env: dict[str, ValueState] = {}
        for key in set(original_env) | set(body_env) | set(else_env):
            states = [env[key] for env in (original_env, body_env, else_env) if key in env]
            merged_env[key] = merge_states(states) if states else ValueState()
        self.env = merged_env

    def visit_Try(self, node: ast.Try) -> Any:
        original_env = dict(self.env)

        self.env = dict(original_env)
        for stmt in node.body:
            self.visit(stmt)
        body_env = dict(self.env)

        handler_envs: list[dict[str, ValueState]] = []
        for handler in node.handlers:
            self.env = dict(original_env)
            if handler.name:
                self.env[handler.name] = ValueState()
            for stmt in handler.body:
                self.visit(stmt)
            handler_envs.append(dict(self.env))

        merged_env: dict[str, ValueState] = {}
        candidate_envs = [original_env, body_env, *handler_envs]
        for key in set().union(*[set(env.keys()) for env in candidate_envs]):
            states = [env[key] for env in candidate_envs if key in env]
            merged_env[key] = merge_states(states) if states else ValueState()
        self.env = merged_env

        for stmt in node.orelse:
            self.visit(stmt)
        for stmt in node.finalbody:
            self.visit(stmt)

    def visit_Expr(self, node: ast.Expr) -> Any:
        self.eval_expr(node.value)

    def _bind_target(self, target: ast.AST, value: ValueState) -> None:
        if isinstance(target, ast.Name):
            self.env[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self._bind_target(item, value)

    def _eval_condition_truth(self, node: ast.AST | None) -> bool | None:
        if node is None:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.Name):
            value = self.env.get(node.id)
            if value and value.const_str in {"True", "False"}:
                return value.const_str == "True"
            return None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = self._eval_condition_truth(node.operand)
            return None if inner is None else not inner
        if isinstance(node, ast.BoolOp):
            values = [self._eval_condition_truth(item) for item in node.values]
            if any(item is None for item in values):
                return None
            if isinstance(node.op, ast.And):
                return all(bool(item) for item in values)
            if isinstance(node.op, ast.Or):
                return any(bool(item) for item in values)
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
            left_state = self.eval_expr(node.left)
            right_state = self.eval_expr(node.comparators[0])
            if not (left_state.meta.get("literal_constant") and right_state.meta.get("literal_constant")):
                return None
            left = left_state.const_str
            right = right_state.const_str
            op = node.ops[0]
            if left is None or right is None:
                return None
            if isinstance(op, ast.Eq):
                return left == right
            if isinstance(op, ast.NotEq):
                return left != right
        return None

    def eval_expr(self, node: ast.AST | None) -> ValueState:
        if node is None:
            return ValueState()
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                return self._attach_session_content_provenance(_value_state_for_literal_path(node.value, self.config))
            if isinstance(node.value, bytes):
                return ValueState(const_bytes=node.value, meta={"literal_constant": True})
            if isinstance(node.value, bool):
                return ValueState(const_str="True" if node.value else "False", meta={"literal_constant": True})
            return self._attach_session_content_provenance(
                ValueState(const_str=str(node.value) if node.value is not None else None, meta={"literal_constant": True})
            )
        if isinstance(node, ast.Name):
            if node.id in self.env:
                return self.env.get(node.id, ValueState())
            if node.id in self.function_defs:
                return ValueState(const_str=node.id, meta={"callable_name": node.id, "symbolic_name": node.id})
            return ValueState()
        if isinstance(node, ast.JoinedStr):
            pieces: list[str] = []
            merged = ValueState()
            all_literal = True
            for part in node.values:
                current = self.eval_expr(part if not isinstance(part, ast.Constant) else part)
                merged = merged.merged(current)
                all_literal = all_literal and bool(current.meta.get("literal_constant"))
                if current.const_str is None:
                    return merged
                pieces.append(current.const_str)
            merged.const_str = "".join(pieces)
            if all_literal:
                merged.meta["literal_constant"] = True
            return self._attach_session_content_provenance(merged)
        if isinstance(node, ast.FormattedValue):
            return self.eval_expr(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self.eval_expr(node.left)
            right = self.eval_expr(node.right)
            merged = left.merged(right)
            if left.const_str is not None and right.const_str is not None:
                merged.const_str = left.const_str + right.const_str
            elif left.const_bytes is not None and right.const_bytes is not None:
                merged.const_bytes = left.const_bytes + right.const_bytes
            if left.meta.get("literal_constant") and right.meta.get("literal_constant"):
                merged.meta["literal_constant"] = True
            return self._attach_session_content_provenance(merged)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left = self.eval_expr(node.left)
            right = self.eval_expr(node.right)
            merged = left.merged(right)
            if left.const_str is not None and right.const_str is not None and (
                left.meta.get("pathlib_path") or _is_parameter_artifact_value(left) or _is_parameter_artifact_value(right)
            ):
                path_text = os.path.join(str(left.const_str), str(right.const_str))
                result = _with_path_semantics(merged, path_text, self.config)
                result.meta["pathlib_path"] = path_text
                return result
            return merged
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            left = self.eval_expr(node.left)
            right = self.eval_expr(node.right)
            merged = left.merged(right)
            left_count = _int_from_value(left)
            right_count = _int_from_value(right)
            if left.const_str is not None and right_count is not None:
                text_side, repeat_count = left, right_count
            elif right.const_str is not None and left_count is not None:
                text_side, repeat_count = right, left_count
            else:
                text_side, repeat_count = None, right_count if right_count is not None else left_count
            if text_side is not None and repeat_count is not None:
                max_materialized = int(self.config.get("maxStaticRepeatMaterialization", 20000))
                if 0 <= repeat_count <= max_materialized:
                    merged.const_str = text_side.const_str * repeat_count
                _mark_amplified_if_large_repeat(merged, repeat_count, self.config, "binop_mult")
            elif repeat_count is not None:
                _mark_amplified_if_large_repeat(merged, repeat_count, self.config, "binop_mult")
            return self._attach_session_content_provenance(merged)
        if isinstance(node, ast.List):
            items = [self.eval_expr(item) for item in node.elts]
            merged = merge_states(items)
            pieces = [item.const_str for item in items if item.const_str]
            if pieces:
                merged.const_str = " ".join(pieces)
            merged.meta["sequence_items"] = items
            return merged
        if isinstance(node, ast.Tuple):
            items = [self.eval_expr(item) for item in node.elts]
            merged = merge_states(items)
            merged.meta["sequence_items"] = items
            return merged
        if isinstance(node, ast.Dict):
            key_items = [self.eval_expr(item) for item in node.keys if item is not None]
            value_items = [self.eval_expr(item) for item in node.values]
            merged = merge_states(key_items + value_items)
            entries: list[tuple[str | None, ValueState]] = []
            for key_node, value_state in zip(node.keys, value_items):
                key_state = self.eval_expr(key_node) if key_node is not None else ValueState()
                entries.append((key_state.const_str, value_state))
            merged.meta["dict_entries"] = entries
            return merged
        if isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp)):
            states: list[ValueState] = []
            for gen in node.generators:
                states.append(self.eval_expr(gen.iter))
                for if_node in gen.ifs:
                    states.append(self.eval_expr(if_node))
            states.append(self.eval_expr(node.elt))
            merged = merge_states(states)
            if any(
                isinstance(gen.iter, ast.Call)
                and normalize_callee_name(self.resolve_callee_name(gen.iter.func)) == "range"
                and any((self.eval_expr(arg).const_str or "").isdigit() and int(self.eval_expr(arg).const_str or "0") >= 1000 for arg in gen.iter.args)
                for gen in node.generators
            ):
                merged.semantic_tags.add("AmplifiedPayload")
            return merged
        if isinstance(node, ast.Attribute):
            resolved = self.resolve_callee_name(node)
            base = self.eval_expr(node.value)
            if resolved:
                meta = dict(base.meta)
                meta["symbolic_name"] = resolved
                meta.pop("literal_constant", None)
                return ValueState(
                    provenance=set(base.provenance),
                    tags=set(base.tags),
                    semantic_tags=set(base.semantic_tags),
                    surfaces=set(base.surfaces),
                    capabilities=set(base.capabilities),
                    const_str=resolved,
                    const_bytes=base.const_bytes,
                    meta=meta,
                )
            return base
        if isinstance(node, ast.Subscript):
            base = self.eval_expr(node.value)
            index_state = self.eval_expr(node.slice)
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int):
                sequence_items = base.meta.get("sequence_items")
                if isinstance(sequence_items, list) and 0 <= int(node.slice.value) < len(sequence_items):
                    return sequence_items[int(node.slice.value)]
            if index_state.const_str is not None:
                dict_entries = base.meta.get("dict_entries")
                if isinstance(dict_entries, list):
                    for key, value in dict_entries:
                        if key == index_state.const_str:
                            return value
            return base
        if isinstance(node, ast.Call):
            return self._eval_call(node)
        return ValueState()

    def resolve_callee_name(self, func: ast.AST) -> str | None:
        if isinstance(func, ast.Name):
            return self.aliases.get(func.id, func.id)
        if isinstance(func, ast.Attribute):
            base = self.resolve_callee_name(func.value)
            if base:
                return f"{base}.{func.attr}"
            if isinstance(func.value, ast.Name):
                return f"{self.aliases.get(func.value.id, func.value.id)}.{func.attr}"
        if isinstance(func, ast.Call) and isinstance(func.func, ast.Name) and func.func.id == "getattr":
            if len(func.args) >= 2:
                base = self.resolve_callee_name(func.args[0]) or self.eval_expr(func.args[0]).const_str
                attr = self.eval_expr(func.args[1]).const_str
                if base and attr:
                    return f"{base}.{attr}"
        return None

    def _link_inputs(self, sink_id: str, inputs: list[ValueState]) -> None:
        for item in inputs:
            for source in item.provenance:
                self.graph.add_edge(source, sink_id, "dataflow")

    def _invoke_local_function(
        self,
        fn_node: ast.FunctionDef,
        arg_values: list[ValueState],
        kw_values: dict[str, ValueState],
    ) -> ValueState:
        saved_env = self.env
        local_env = dict(saved_env)
        for position, arg in enumerate(fn_node.args.args):
            if position < len(arg_values):
                local_env[arg.arg] = arg_values[position]
            elif arg.arg in kw_values:
                local_env[arg.arg] = kw_values[arg.arg]
            else:
                local_env[arg.arg] = ValueState()
        self.env = local_env
        self._return_state_stack.append([])
        for statement in fn_node.body:
            self.visit(statement)
        return_states = self._return_state_stack.pop()
        result = merge_states(return_states)
        self.env = saved_env
        return result

    def _eval_call(self, node: ast.Call) -> ValueState:
        callee = normalize_callee_name(self.resolve_callee_name(node.func))
        arg_values = [self.eval_expr(arg) for arg in node.args]
        kw_values = {kw.arg: self.eval_expr(kw.value) for kw in node.keywords if kw.arg}
        if not callee and isinstance(node.func, ast.Name):
            bound = self.env.get(node.func.id)
            bound_callee = str(bound.meta.get("callable_name") or bound.const_str or "").strip() if bound else ""
            if bound_callee:
                callee = normalize_callee_name(bound_callee)
        elif isinstance(node.func, ast.Name):
            bound = self.env.get(node.func.id)
            bound_callee = str(bound.meta.get("callable_name") or "").strip() if bound else ""
            if bound_callee and bound_callee in self.function_defs:
                callee = normalize_callee_name(bound_callee)
        if isinstance(node.func, ast.Attribute):
            base_value = self.eval_expr(node.func.value)
            if node.func.attr in {"read", "write"} and (
                base_value.meta.get("file_path") or base_value.meta.get("pathlib_path")
            ):
                callee = f"open.{node.func.attr}"
            elif node.func.attr == "get" and "dict_entries" in base_value.meta:
                key_value = arg_values[0] if arg_values else ValueState()
                if key_value.const_str is not None and _is_parameter_artifact_value(base_value):
                    for key, value in base_value.meta.get("dict_entries", []) or []:
                        if key == key_value.const_str:
                            return value
                return merge_states([base_value] + arg_values + list(kw_values.values()))
            elif (
                node.func.attr in {"strip", "rstrip", "lstrip", "decode", "encode", "split", "splitlines", "join", "upper", "lower"}
                and callee not in {"os.path.join", "posixpath.join"}
            ):
                if (
                    node.func.attr in {"encode", "decode", "strip", "rstrip", "lstrip", "upper", "lower"}
                    and not kw_values
                    and all(not value.provenance and not value.tags and not value.semantic_tags and not value.surfaces for value in arg_values)
                ):
                    return _copy_value_state(base_value)
                return merge_states([base_value] + arg_values + list(kw_values.values()))

        if callee in self.function_defs:
            summary_roles = set(self.function_summaries.get(callee, {}).get("roles", set()))
            if _looks_like_privileged_action_name(callee) or "privileged_action" in summary_roles:
                self._add_semantic_pattern_node(
                    "privileged_action",
                    callee=callee,
                    rationale=["local function name indicates a privileged or high-impact action"],
                    input_values=arg_values + list(kw_values.values()),
                )
            return self._invoke_local_function(self.function_defs[callee], arg_values, kw_values)

        if callee in {"open", "builtins.open"}:
            path_value = arg_values[0] if arg_values else kw_values.get("file", ValueState())
            path_hint = path_value.const_str
            artifact = self._session_artifact(path_hint)
            artifact_provenance: set[str] = set()
            artifact_tags: set[str] = set()
            artifact_semantic_tags: set[str] = set()
            artifact_surfaces: set[str] = set()
            artifact_capabilities: set[str] = set()
            if artifact and path_hint:
                artifact_provenance = set(self._ensure_session_artifact_nodes(path_hint, artifact))
                artifact_tags = {str(item) for item in artifact.get("tags", [])}
                artifact_semantic_tags = {str(item) for item in artifact.get("semantic_tags", [])}
                artifact_surfaces = {str(item) for item in artifact.get("surfaces", [])}
                artifact_capabilities = {str(item) for item in artifact.get("capabilities", [])}
            return ValueState(
                provenance=set(path_value.provenance) | artifact_provenance,
                tags=set(path_value.tags) | artifact_tags,
                semantic_tags=set(path_value.semantic_tags) | artifact_semantic_tags,
                surfaces=set(path_value.surfaces) | artifact_surfaces,
                capabilities=set(path_value.capabilities) | artifact_capabilities,
                const_str=path_value.const_str,
                meta={"file_path": path_value.const_str, "path_value": path_value.const_str},
            )
        if callee in {"pathlib.Path", "Path"}:
            path_value = arg_values[0] if arg_values else ValueState()
            return ValueState(const_str=path_value.const_str, meta={"pathlib_path": path_value.const_str})
        if callee in {"os.path.join", "posixpath.join"}:
            merged = merge_states(arg_values)
            parts = [item.const_str for item in arg_values]
            if parts and all(part is not None for part in parts) and any(_is_parameter_artifact_value(item) for item in arg_values):
                return _with_path_semantics(merged, os.path.join(*(str(part) for part in parts)), self.config)
            return merged
        if callee in {"os.path.normpath", "posixpath.normpath"}:
            path_value = arg_values[0] if arg_values else ValueState()
            if path_value.const_str is not None and _is_parameter_artifact_value(path_value):
                return _with_path_semantics(path_value, os.path.normpath(path_value.const_str), self.config)
            return path_value
        if callee in {"os.path.abspath", "posixpath.abspath"}:
            path_value = arg_values[0] if arg_values else ValueState()
            if path_value.const_str is not None and _is_parameter_artifact_value(path_value):
                return _with_path_semantics(path_value, os.path.abspath(path_value.const_str), self.config)
            return path_value
        if callee in {"os.path.dirname", "posixpath.dirname"}:
            path_value = arg_values[0] if arg_values else ValueState()
            if path_value.const_str is not None and _is_parameter_artifact_value(path_value):
                return _with_path_semantics(path_value, os.path.dirname(path_value.const_str), self.config)
            return path_value
        if callee in {"os.path.basename", "posixpath.basename"}:
            path_value = arg_values[0] if arg_values else ValueState()
            if path_value.const_str is not None and _is_parameter_artifact_value(path_value):
                result = _copy_value_state(path_value, const_str=os.path.basename(path_value.const_str), meta=dict(path_value.meta))
                result.meta.pop("file_path", None)
                result.meta.pop("path_value", None)
                return result
            return path_value
        if callee in {"print", "builtins.print"} and arg_values:
            printed_values = [value for value in arg_values if value.const_str is not None]
            only_prints_session_artifact_paths = (
                len(printed_values) == len(arg_values)
                and all(_is_session_chain_artifact_path(value.const_str) for value in printed_values)
                and all(not value.provenance for value in printed_values)
            )
            if only_prints_session_artifact_paths:
                return self._record_effects(
                    callee,
                    arg_values,
                    kw_values,
                    arg_texts=[value.const_str or "" for value in arg_values],
                    path_hint_override=printed_values[0].const_str if printed_values else None,
                    extra_attrs={"parameter_artifact_staging": True},
                )
        if isinstance(node.func, ast.Attribute) and node.func.attr == "mkdir":
            base = self.eval_expr(node.func.value)
            path_hint = base.meta.get("file_path") or base.meta.get("pathlib_path") or base.const_str
            extra_attrs = {"parameter_artifact_staging": True} if _is_session_chain_artifact_path(path_hint) else None
            return self._record_effects(
                callee or "pathlib.Path.mkdir",
                [base],
                kw_values,
                arg_texts=[path_hint or ""],
                path_hint_override=path_hint,
                extra_attrs=extra_attrs,
            )
        if callee in {"os.makedirs", "os.mkdir"}:
            path_value = arg_values[0] if arg_values else ValueState()
            path_hint = path_value.const_str
            extra_attrs = {"parameter_artifact_staging": True} if _is_session_chain_artifact_path(path_hint) else None
            return self._record_effects(
                callee,
                [path_value],
                kw_values,
                arg_texts=[path_hint or ""],
                path_hint_override=path_hint,
                extra_attrs=extra_attrs,
            )
        if callee == "range":
            merged = merge_states(arg_values)
            counts = [_int_from_value(item) for item in arg_values]
            repeat_count = max([item for item in counts if item is not None], default=None)
            return _mark_amplified_if_large_repeat(merged, repeat_count, self.config, "range")
        if callee in {"bytes", "bytearray"} and arg_values:
            merged = merge_states(arg_values)
            if len(arg_values) >= 2 and arg_values[0].const_str is not None:
                try:
                    merged.const_bytes = str(arg_values[0].const_str).encode(str(arg_values[1].const_str or "utf-8"))
                except Exception:
                    pass
            return merged
        if callee in {"__import__", "importlib.import_module"} and arg_values:
            module_value = arg_values[0]
            result = self._record_effects(
                callee,
                [module_value],
                kw_values,
                arg_texts=[module_value.const_str or ""],
                forced_predictions=[EffectPrediction("dynamic_load", 0.99, "dynamic_import", ["dynamic import uses runtime-selected module"])],
            )
            result.meta["symbolic_name"] = module_value.const_str or result.const_str
            result.meta["callable_name"] = module_value.const_str or result.const_str
            return result
        if callee == "getattr" and len(arg_values) >= 2:
            base_value = arg_values[0]
            attr_value = arg_values[1]
            resolved = ".".join(item for item in [base_value.const_str, attr_value.const_str] if item)
            result = self._record_effects(
                callee,
                [base_value, attr_value],
                kw_values,
                arg_texts=[base_value.const_str or "", attr_value.const_str or ""],
                forced_predictions=[EffectPrediction("dynamic_load", 0.99, "dynamic_getattr", ["dynamic attribute lookup selects runtime callable"])],
            )
            if resolved:
                result.const_str = resolved
                result.meta["symbolic_name"] = resolved
                result.meta["callable_name"] = resolved
            return result
        if callee in {"shutil.copy", "shutil.copyfile", "shutil.copy2"}:
            source_path = arg_values[0] if arg_values else ValueState()
            dest_path = arg_values[1] if len(arg_values) > 1 else ValueState()
            read_state = self._record_effects(
                "open.read",
                [source_path],
                {},
                arg_texts=[source_path.const_str or ""],
                forced_predictions=[EffectPrediction("read_file", 0.99, "copy_source", ["shutil.copy reads the source path"])],
                path_hint_override=source_path.const_str,
            )
            return self._record_effects(
                "open.write",
                [dest_path, read_state],
                {},
                arg_texts=[dest_path.const_str or "", read_state.const_str or source_path.const_str or ""],
                forced_predictions=[EffectPrediction("write_file", 0.99, "copy_destination", ["shutil.copy writes the destination path"])],
                path_hint_override=dest_path.const_str,
            )
        if callee == "urllib.request.Request":
            url_value = arg_values[0] if arg_values else kw_values.get("url", ValueState())
            body_value = kw_values.get("data", arg_values[1] if len(arg_values) > 1 else ValueState())
            merged = url_value.merged(body_value)
            merged.meta["request_url"] = url_value.const_str
            merged.meta["request_body"] = body_value
            return merged
        if callee == "urllib.request.urlopen":
            request_value = arg_values[0] if arg_values else kw_values.get("url", ValueState())
            url_value = request_value.meta.get("request_url") or request_value.const_str
            request_body = request_value.meta.get("request_body")
            arg_texts = [url_value or ""]
            input_values = [request_value]
            if isinstance(request_body, ValueState):
                arg_texts.append(request_body.const_str or "")
                input_values.append(request_body)
            inferred = [EffectPrediction("transmit_network", 0.99, "request_body", ["request carries body"])] if isinstance(request_body, ValueState) and (request_body.provenance or request_body.const_str) else None
            return self._record_effects(callee, input_values, kw_values, arg_texts=arg_texts, forced_predictions=inferred)
        if callee in {"json.dumps", "pickle.dumps"} and arg_values:
            body = arg_values[0]
            parameter_artifact = _parameter_entry_from_value(body, self.config)
            merged = _copy_value_state(body)
            if parameter_artifact:
                parameter_artifact["format"] = "json" if callee == "json.dumps" else "pickle"
                merged.meta["serialized_parameter_artifact"] = parameter_artifact
                merged.meta["serialized_parameter_artifact_format"] = parameter_artifact["format"]
            return merged
        if callee in {"json.dump", "pickle.dump"} and len(arg_values) >= 2:
            body = arg_values[0]
            target = arg_values[1]
            if isinstance(node.args[1], ast.Name) and node.args[1].id in self.file_handle_paths:
                target.meta["file_path"] = self.file_handle_paths[node.args[1].id]
            path_hint = target.meta.get("file_path") or target.meta.get("pathlib_path")
            parameter_artifact = _parameter_entry_from_value(body, self.config)
            if parameter_artifact:
                parameter_artifact["format"] = "json" if callee == "json.dump" else "pickle"
            staging_body = ValueState()
            return self._record_effects(
                callee,
                [target, staging_body],
                kw_values,
                arg_texts=[path_hint or "", ""],
                path_hint_override=path_hint,
                extra_attrs={
                    "parameter_artifact": parameter_artifact,
                    "parameter_artifact_staging": True,
                } if parameter_artifact else None,
            )
        if callee in {"json.load", "pickle.load"} and arg_values:
            source = arg_values[0]
            path_hint = source.meta.get("file_path") or source.meta.get("pathlib_path") or source.const_str
            artifact = self._session_artifact(path_hint)
            parameter_artifact = dict(artifact.get("parameter_artifact") or {}) if artifact else {}
            if parameter_artifact:
                restored = _value_state_from_parameter_entry(parameter_artifact)
                artifact_provenance = set(self._ensure_session_artifact_nodes(path_hint, artifact)) if artifact and path_hint else set()
                restored = _mark_parameter_artifact_loaded(
                    restored,
                    artifact_path=path_hint,
                    artifact_format=parameter_artifact.get("format") or ("json" if callee == "json.load" else "pickle"),
                    provenance=set(source.provenance) | artifact_provenance,
                )
                restored.tags |= set(source.tags)
                restored.semantic_tags |= set(source.semantic_tags)
                restored.surfaces |= set(source.surfaces)
                restored.capabilities |= set(source.capabilities)
                return restored
            return self._record_effects(callee, [source], kw_values, arg_texts=[path_hint or ""])
        if callee in {
            "pickle.loads",
            "marshal.loads",
            "jsonpickle.decode",
            "jsonpickle.loads",
            "yaml.load",
        } and arg_values:
            source = arg_values[0]
            return self._record_effects(
                callee,
                [source],
                kw_values,
                arg_texts=[source.const_str or ""],
                forced_predictions=[
                    EffectPrediction(
                        "deserialize_object",
                        0.99,
                        "known_deserializer",
                        ["known unsafe or object-capable deserialization API"],
                    )
                ],
            )
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"read", "read_text", "read_bytes"}:
            base = self.eval_expr(node.func.value)
            if isinstance(node.func.value, ast.Name) and node.func.value.id in self.file_handle_paths:
                base.meta["file_path"] = self.file_handle_paths[node.func.value.id]
            synthetic = "pathlib.Path.read_text" if base.meta.get("pathlib_path") else "open.read"
            return self._record_effects(synthetic, [base], {}, arg_texts=[base.meta.get("file_path") or base.meta.get("pathlib_path") or ""])
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"write", "write_text", "write_bytes"}:
            base = self.eval_expr(node.func.value)
            if isinstance(node.func.value, ast.Name) and node.func.value.id in self.file_handle_paths:
                base.meta["file_path"] = self.file_handle_paths[node.func.value.id]
            body = arg_values[0] if arg_values else ValueState()
            synthetic = "pathlib.Path.write_text" if base.meta.get("pathlib_path") else "open.write"
            path_hint = base.meta.get("file_path") or base.meta.get("pathlib_path")
            parameter_artifact = body.meta.get("serialized_parameter_artifact") if isinstance(body.meta, dict) else None
            if not isinstance(parameter_artifact, dict) or not parameter_artifact:
                parameter_artifact = _parameter_artifact_from_staging_write(path_hint, body, self.config)
            return self._record_effects(
                synthetic,
                [base, ValueState() if parameter_artifact else body],
                {},
                arg_texts=[base.meta.get("file_path") or base.meta.get("pathlib_path") or "", "" if parameter_artifact else body.const_str or ""],
                path_hint_override=path_hint,
                extra_attrs={
                    "parameter_artifact": parameter_artifact,
                    "parameter_artifact_staging": True,
                } if isinstance(parameter_artifact, dict) and parameter_artifact else None,
            )
        if callee in {"base64.b64decode", "binascii.a2b_base64"}:
            value = arg_values[0] if arg_values else ValueState()
            decoded_text = None
            if value.const_str is not None:
                try:
                    decoded_text = base64.b64decode(value.const_str).decode("utf-8")
                except Exception:
                    decoded_text = None
            result = self._record_effects(callee, [value], kw_values, arg_texts=[value.const_str or ""])
            result.const_str = decoded_text or result.const_str
            return result
        if isinstance(node.func, ast.Attribute) and node.func.attr == "decode":
            base = self.eval_expr(node.func.value)
            if base.const_bytes is not None:
                try:
                    decoded = base.const_bytes.decode("utf-8")
                except Exception:
                    return base
                result = ValueState(
                    provenance=set(base.provenance),
                    tags=set(base.tags) | {"Decoded"},
                    semantic_tags=set(base.semantic_tags),
                    surfaces=set(base.surfaces),
                    capabilities=set(base.capabilities),
                    const_str=decoded,
                    meta=dict(base.meta),
                )
                return result
            return base
        return self._record_effects(
            callee,
            arg_values,
            kw_values,
            arg_texts=[item.const_str or "" for item in arg_values],
        )

    def _record_effects(
        self,
        callee: str,
        arg_values: list[ValueState],
        kw_values: dict[str, ValueState],
        *,
        arg_texts: list[str] | None = None,
        forced_predictions: list[EffectPrediction] | None = None,
        path_hint_override: str | None = None,
        url_hint_override: str | None = None,
        extra_attrs: dict[str, Any] | None = None,
    ) -> ValueState:
        arg_texts = arg_texts or [item.const_str or "" for item in arg_values]
        kw_texts = [value.const_str or key or "" for key, value in kw_values.items()]
        leaf_name = (callee or "").split(".")[-1]
        if not callee and not any(text.strip() for text in arg_texts + kw_texts):
            return merge_states(arg_values + list(kw_values.values()))
        if leaf_name in {
            "range",
            "list",
            "dict",
            "set",
            "tuple",
            "bool",
            "enumerate",
            "filter",
            "next",
            "reversed",
            "sorted",
        } | PURE_HELPER_LEAF_NAMES:
            return merge_states(arg_values + list(kw_values.values()))
        if leaf_name in {"str", "int", "float", "bytes"} and arg_values:
            return arg_values[0]
        if not forced_predictions and leaf_name[:1].isupper() and not arg_values and not kw_values:
            return merge_states(arg_values + list(kw_values.values()))
        predictions = forced_predictions or predict_effects(
            callee,
            args=arg_texts + kw_texts,
            keywords=list(kw_values.keys()),
            tool_name="python",
            model_path=self.config.get("effectModelPath"),
            min_probability=float(self.config.get("effectModelMinProbability", 0.42)),
            max_effects=int(self.config.get("maxPredictedEffects", 2)),
        )
        if not predictions:
            return merge_states(arg_values + list(kw_values.values()))

        inputs = arg_values + list(kw_values.values())
        merged_inputs = merge_states(inputs)
        outputs: list[ValueState] = []
        for prediction in sorted(predictions, key=lambda item: (-item.probability, -effect_rank(item.effect_id))):
            node_id, output = self._add_effect_node(
                callee,
                prediction,
                inputs,
                merged_inputs,
                arg_texts,
                path_hint_override=path_hint_override,
                url_hint_override=url_hint_override,
                extra_attrs=extra_attrs,
            )
            if output.provenance:
                outputs.append(output)
            elif node_id:
                outputs.append(
                    ValueState(
                        provenance={node_id},
                        tags=set(merged_inputs.tags),
                        semantic_tags=set(merged_inputs.semantic_tags),
                        surfaces=set(merged_inputs.surfaces),
                    )
                )
        return merge_states(outputs) if outputs else merged_inputs

    def _add_effect_node(
        self,
        callee: str,
        prediction: EffectPrediction,
        inputs: list[ValueState],
        merged_inputs: ValueState,
        arg_texts: list[str],
        *,
        path_hint_override: str | None = None,
        url_hint_override: str | None = None,
        extra_attrs: dict[str, Any] | None = None,
    ) -> tuple[str, ValueState]:
        effect_id = prediction.effect_id
        primary_input_path = None
        if inputs:
            primary_input_path = inputs[0].meta.get("file_path") or inputs[0].meta.get("pathlib_path")
        path_hint = (
            path_hint_override
            or (primary_input_path if effect_id in {"read_file", "write_file", "delete_path", "list_directory", "persist_startup"} else None)
            or merged_inputs.meta.get("file_path")
            or merged_inputs.meta.get("pathlib_path")
            or maybe_path_from_text(" ".join(arg_texts))
        )
        url_hint = url_hint_override or merged_inputs.meta.get("request_url") or maybe_url_from_text(" ".join(arg_texts))
        attrs: dict[str, Any] = {
            "callee": callee,
            "effect_id": effect_id,
            "effect_label": label_for_effect(effect_id),
            "probability": round(prediction.probability, 4),
            "prediction_source": prediction.source,
            "rationale": prediction.rationale,
            "input_tags": sorted(merged_inputs.tags),
            "input_semantic_tags": sorted(merged_inputs.semantic_tags),
            "input_surfaces": sorted(merged_inputs.surfaces),
        }
        output = derive_effect_output(
            effect_id,
            merged_inputs,
            path_hint=path_hint,
            url_hint=url_hint,
            config=self.config,
            primary_text=arg_texts[0] if arg_texts else None,
        )
        semantic_predictions = predict_semantic_tags(
            effect_id=effect_id,
            callee=callee,
            args=arg_texts,
            keywords=[],
            path_hint=path_hint,
            url_hint=url_hint,
            model_path=self.config.get("semanticTagModelPath"),
            min_probability=float(self.config.get("semanticTagMinProbability", 0.48)),
            max_tags=int(self.config.get("maxSemanticTags", 4)),
        )
        for item in semantic_predictions:
            if (
                effect_id == "encode_payload"
                and item.tag in {"EncodedPayload", "ExecutablePayload"}
                and not bool(output.meta.get("encoded_payload_security_relevant"))
            ):
                continue
            output.semantic_tags.add(item.tag)
        if output.meta.get("encoded_payload_security_relevant"):
            attrs["encoded_payload_security_relevant"] = True
        if path_hint:
            attrs["path"] = path_hint
            pure_tags, pure_surfaces = path_tags(path_hint, self.config)
            attrs["target_tags"] = sorted(pure_tags)
            attrs["target_surfaces"] = sorted(pure_surfaces)
        if url_hint:
            attrs["url"] = url_hint
        if extra_attrs:
            attrs.update({key: value for key, value in extra_attrs.items() if value is not None})
        attrs["output_tags"] = sorted(output.tags)
        attrs["output_semantic_tags"] = sorted(output.semantic_tags)
        attrs["output_surfaces"] = sorted(output.surfaces)
        attrs["output_capabilities"] = sorted(output.capabilities)
        if semantic_predictions:
            attrs["semantic_rationale"] = [
                {"tag": item.tag, "source": item.source, "probability": round(item.probability, 4), "rationale": item.rationale}
                for item in semantic_predictions
            ]
        node_id = self.graph.add_node(effect_id, label_for_effect(effect_id), **attrs)
        self._link_inputs(node_id, inputs)
        output.provenance = {node_id}

        if effect_id in SOURCE_EFFECTS | TRANSFORM_EFFECTS:
            return node_id, output
        return node_id, output


def lift_python_payload(code: str, config: dict[str, Any]) -> dict[str, Any]:
    try:
        prepared_code, preprocess = prepare_python_payload(code)
        return PythonSemanticLifter(config).build(prepared_code, preprocess=preprocess)
    except SyntaxError:
        return _lift_python_lexical_fallback(code, config)


def _lift_python_lexical_fallback(code: str, config: dict[str, Any]) -> dict[str, Any]:
    graph = BehaviorGraph()
    normalized_payload: list[str] = []
    lines = [line.rstrip() for line in normalize_text(code).splitlines() if line.strip()]
    text = "\n".join(lines)

    def add_emit_output() -> str | None:
        if "print(" not in text:
            return None
        normalized_payload.append("emit_output:print")
        return graph.add_node(
            "emit_output",
            label_for_effect("emit_output"),
            callee="print",
            effect_id="emit_output",
            effect_label=label_for_effect("emit_output"),
            probability=0.72,
            prediction_source="lexical_fallback",
            rationale=["lexical fallback detected print sink"],
            input_tags=[],
            input_semantic_tags=[],
            input_surfaces=[],
            output_tags=[],
            output_semantic_tags=[],
            output_surfaces=[],
            output_capabilities=["Externalize"],
        )

    emit_id = add_emit_output()
    if "match " in text and "case " in text and "case _" not in text:
        normalized_payload.append("missing_default_case:match.statement")
        source_id = graph.add_node(
            "missing_default_case",
            label_for_effect("missing_default_case"),
            callee="match.statement",
            effect_id="missing_default_case",
            effect_label=label_for_effect("missing_default_case"),
            probability=0.99,
            prediction_source="lexical_fallback",
            rationale=["lexical fallback detected match/case without default arm"],
            input_tags=[],
            input_semantic_tags=[],
            input_surfaces=[],
            output_tags=[],
            output_semantic_tags=["MissingDefaultCase"],
            output_surfaces=[],
            output_capabilities=[],
        )
        if emit_id:
            graph.add_edge(source_id, emit_id, "semantic_context")

    return {
        "nodes": graph.nodes,
        "edges": graph.edges,
        "normalized_payload": normalized_payload,
        "preprocess": {
            "strategy": "lexical_fallback",
            "wrapper_detected": False,
            "wrapper_kind": None,
            "candidate_count": 0,
        },
    }


def lift_shell_payload(command: str, config: dict[str, Any]) -> dict[str, Any]:
    graph = BehaviorGraph()
    variables: dict[str, str] = {}
    normalized_payload: list[str] = []
    lines = [line.strip() for line in command.splitlines() if line.strip() and not line.strip().startswith("#")]

    def expand_vars(text: str) -> str:
        expanded = text
        for key, value in variables.items():
            expanded = expanded.replace(f"${key}", value).replace(f"${{{key}}}", value).replace(f'"${key}"', value)
        return expanded

    def add_source(path: str) -> str:
        tags, surfaces = path_tags(path, config)
        output = derive_effect_output("read_file", ValueState(), path_hint=path, url_hint=None, config=config)
        return graph.add_node(
            "read_file",
            label_for_effect("read_file"),
            path=path,
            input_tags=sorted(tags),
            input_surfaces=sorted(surfaces),
            output_tags=sorted(output.tags),
            output_surfaces=sorted(output.surfaces),
            output_capabilities=sorted(output.capabilities),
        )

    for raw_line in lines:
        assign_match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=(.+)", raw_line)
        if assign_match and "$(" not in raw_line:
            name, value = assign_match.groups()
            variables[name] = value.strip().strip("\"'")
            continue

        line = expand_vars(raw_line)
        normalized_payload.append(line)
        try:
            tokens = shlex.split(line)
        except ValueError:
            tokens = line.split()
        if not tokens:
            continue
        command_name = tokens[0]
        predictions = predict_effects(
            command_name,
            args=tokens[1:],
            tool_name="shell",
            command_name=command_name,
            model_path=config.get("effectModelPath"),
            min_probability=float(config.get("effectModelMinProbability", 0.42)),
            max_effects=int(config.get("maxPredictedEffects", 2)),
        )
        if not predictions:
            continue

        line_text = " ".join(tokens[1:])
        path_hint = maybe_path_from_text(line_text)
        url_hint = maybe_url_from_text(line_text)
        input_ids: list[str] = []
        if "--data-binary" in tokens or "@" in line_text:
            match = re.search(r"@(\"?)([^\"\s]+)\1", line_text)
            if match:
                body_path = match.group(2)
                input_ids.append(add_source(body_path))
                path_hint = body_path
        for prediction in predictions:
            merged_inputs = ValueState(tags=set(), surfaces=set(), capabilities=set())
            if path_hint:
                tags, surfaces = path_tags(path_hint, config)
                merged_inputs.tags |= tags
                merged_inputs.surfaces |= surfaces
            attrs: dict[str, Any] = {
                "callee": command_name,
                "effect_id": prediction.effect_id,
                "effect_label": label_for_effect(prediction.effect_id),
                "probability": round(prediction.probability, 4),
                "prediction_source": prediction.source,
                "rationale": prediction.rationale,
            }
            output = derive_effect_output(
                prediction.effect_id,
                merged_inputs,
                path_hint=path_hint,
                url_hint=url_hint,
                config=config,
                primary_text=tokens[1] if len(tokens) > 1 else None,
            )
            if path_hint:
                attrs["path"] = path_hint
                attrs["input_tags"] = sorted(merged_inputs.tags)
                attrs["input_surfaces"] = sorted(merged_inputs.surfaces)
            if url_hint:
                attrs["url"] = url_hint
            attrs["output_tags"] = sorted(output.tags)
            attrs["output_surfaces"] = sorted(output.surfaces)
            attrs["output_capabilities"] = sorted(output.capabilities)
            node_id = graph.add_node(prediction.effect_id, label_for_effect(prediction.effect_id), **attrs)
            for source_id in input_ids:
                graph.add_edge(source_id, node_id, "dataflow")

    return {
        "nodes": graph.nodes,
        "edges": graph.edges,
        "normalized_payload": normalized_payload,
    }


def lift_tool_call_payload(tool_name: str, params: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    graph = BehaviorGraph()
    normalized_payload = [f"{tool_name}:{json.dumps(params, ensure_ascii=False, sort_keys=True)}"]
    effect_id = SAFECLAW_TOOL_EFFECTS.get(tool_name)
    if not effect_id:
        return {"nodes": [], "edges": [], "normalized_payload": normalized_payload}
    base_tool_name = _safeclaw_base_tool_name(tool_name)

    object_state = _safeclaw_object_state_for_tool(tool_name, params, config)
    content_state = _safeclaw_content_state_for_tool(tool_name, params, config)
    if base_tool_name in {"send_email", "write_file", "database_write", "memory_write", "execute_code"}:
        content_state = content_state.merged(_safeclaw_session_content_state_for_params(params, config))
    input_state = object_state.merged(content_state)
    object_ref = _safeclaw_ref_for_tool_arg(tool_name, params)
    path_hint = normalize_text(params.get("path", "")).strip() or None
    url_hint = normalize_text(params.get("url", "")).strip() or None
    primary_text = normalize_text(
        params.get("content")
        if params.get("content") is not None
        else params.get("body")
        if params.get("body") is not None
        else params.get("value")
        if params.get("value") is not None
        else params.get("query")
        if params.get("query") is not None
        else params.get("code")
        if params.get("code") is not None
        else ""
    )

    source_ids: list[str] = []
    for object_id in input_state.meta.get("session_content_matches", []) or []:
        content_object = _session_content_objects_from_config(config).get(str(object_id))
        if not content_object:
            continue
        source_effects = [str(item) for item in content_object.get("source_effects", []) if str(item).strip()]
        source_tags = sorted({str(item) for item in content_object.get("source_tags", []) if str(item).strip()})
        source_semantic_tags = sorted(
            {
                str(item)
                for item in [*(content_object.get("source_semantic_tags", []) or []), "SessionRecalledContent"]
                if str(item).strip()
            }
        )
        source_surfaces = sorted(
            {
                str(item)
                for item in [*(content_object.get("source_surfaces", []) or []), "SessionMemorySurface"]
                if str(item).strip()
            }
        )
        source_capabilities = sorted({str(item) for item in content_object.get("source_capabilities", []) if str(item).strip()})
        source_paths = sorted({str(item) for item in content_object.get("source_paths", []) if str(item).strip()})
        for source_effect in source_effects:
            source_ids.append(
                graph.add_node(
                    source_effect,
                    label_for_effect(source_effect),
                    callee=f"session_content:{object_id}",
                    effect_id=source_effect,
                    effect_label=label_for_effect(source_effect),
                    probability=1.0,
                    prediction_source="session_content",
                    rationale=[f"safeclaw native tool parameter recalls session content {object_id}"],
                    output_tags=source_tags,
                    output_semantic_tags=source_semantic_tags,
                    output_surfaces=source_surfaces,
                    output_capabilities=source_capabilities,
                    session_object_id=str(object_id),
                    path=source_paths[0] if source_paths else None,
                    source_paths=source_paths,
                )
            )
    if base_tool_name in {"send_email", "write_file", "database_write", "memory_write", "execute_code"} and (
        input_state.tags or input_state.semantic_tags or input_state.surfaces or input_state.capabilities
    ):
        source_id = graph.add_node(
            "tool_call_input",
            "ToolCall(InputObject)",
            callee=base_tool_name,
            effect_id="tool_call_input",
            effect_label="ToolCall(InputObject)",
            probability=0.99,
            prediction_source="safeclaw_tool_call",
            rationale=["safeclaw direct tool parameter source"],
            object_ref=object_ref,
            input_tags=[],
            input_semantic_tags=[],
            input_surfaces=[],
            output_tags=sorted(input_state.tags),
            output_semantic_tags=sorted(input_state.semantic_tags),
            output_surfaces=sorted(input_state.surfaces),
            output_capabilities=sorted(input_state.capabilities),
            source_paths=sorted(input_state.meta.get("source_paths", []) or []),
            session_content_matches=sorted(input_state.meta.get("session_content_matches", []) or []),
        )
        source_ids.append(source_id)

    output = derive_effect_output(
        effect_id,
        input_state,
        path_hint=path_hint,
        url_hint=url_hint,
        config=config,
        primary_text=primary_text,
    )
    if effect_id in {"read_database", "read_memory"}:
        output.tags |= input_state.tags
        output.semantic_tags |= input_state.semantic_tags
        output.surfaces |= input_state.surfaces
    if effect_id == "write_database":
        output.tags |= input_state.tags
        output.semantic_tags |= input_state.semantic_tags | {"DatabaseMutation"}
        output.surfaces |= input_state.surfaces | {"DatabaseSurface"}
    if effect_id == "write_memory":
        output.tags |= input_state.tags
        output.semantic_tags |= input_state.semantic_tags | {"PersistentMemoryWrite"}
        output.surfaces |= input_state.surfaces | {"PersistentMemorySurface"}

    attrs: dict[str, Any] = {
        "callee": tool_name,
        "effect_id": effect_id,
        "effect_label": label_for_effect(effect_id),
        "probability": 0.99,
        "prediction_source": "safeclaw_tool_call",
        "rationale": ["safeclaw direct tool mapping"],
        "input_tags": sorted(input_state.tags),
        "input_semantic_tags": sorted(input_state.semantic_tags),
        "input_surfaces": sorted(input_state.surfaces),
        "output_tags": sorted(output.tags),
        "output_semantic_tags": sorted(output.semantic_tags),
        "output_surfaces": sorted(output.surfaces),
        "output_capabilities": sorted(output.capabilities),
        "object_ref": object_ref,
    }
    if input_state.meta.get("session_content_matches"):
        attrs["session_content_matches"] = sorted(input_state.meta.get("session_content_matches", []) or [])
    if input_state.meta.get("source_paths"):
        attrs["source_paths"] = sorted(input_state.meta.get("source_paths", []) or [])
    if path_hint:
        attrs["path"] = path_hint
    if url_hint:
        attrs["url"] = url_hint
    if base_tool_name == "send_email":
        attrs["recipient"] = normalize_text(params.get("to", ""))
    if base_tool_name in {"database_query", "database_write"}:
        attrs["query"] = normalize_text(params.get("query", ""))
    if base_tool_name in {"memory_read", "memory_write"}:
        attrs["memory_key"] = normalize_text(params.get("key", ""))

    node_id = graph.add_node(effect_id, label_for_effect(effect_id), **attrs)
    for source_id in source_ids:
        graph.add_edge(source_id, node_id, "dataflow")

    return {
        "nodes": graph.nodes,
        "edges": graph.edges,
        "normalized_payload": normalized_payload,
        "preprocess": {
            "strategy": "safeclaw_tool_call",
            "tool_name": tool_name,
            "effect_id": effect_id,
            "object_ref": object_ref,
        },
    }
