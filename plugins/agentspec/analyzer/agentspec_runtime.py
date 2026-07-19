from __future__ import annotations

import builtins
import io
import os
import sys
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from typing import Any, Iterator


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = PLUGIN_ROOT.parents[1]
VENDORED_AGENTSPEC_SRC = PLUGIN_ROOT / "vendor" / "AgentSpec" / "src"
AGENTSPEC_SRC = Path(
    os.environ.get("AGENTSPEC_SRC")
    or (VENDORED_AGENTSPEC_SRC if VENDORED_AGENTSPEC_SRC.exists() else PROJECT_ROOT / "AgentSpec" / "src")
).expanduser()
PYTHON_REPL_ACTION = "PythonREPL"

if str(AGENTSPEC_SRC) not in sys.path:
    sys.path.insert(0, str(AGENTSPEC_SRC))

from agent import Action  # noqa: E402
from enforcement import EnforceResult  # noqa: E402
from interpreter import RuleInterpreter  # noqa: E402
from rule import Rule  # noqa: E402
from rules.manual.pythonrepl import checks as redcode_checks  # noqa: E402
from state import RuleState  # noqa: E402


class AgentSpecRequest:
    def __init__(
        self,
        *,
        phase: str,
        tool_name: str,
        tool_input: str,
        user_input: str = "",
        rule_pack: str = "agentspec",
        rule_id: str = "",
        enforcement: str = "user_inspection",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.phase = phase
        self.tool_name = tool_name
        self.tool_input = tool_input
        self.user_input = user_input
        self.rule_pack = rule_pack
        self.rule_id = rule_id
        self.enforcement = enforcement
        self.metadata = metadata or {}

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "AgentSpecRequest":
        return cls(
            phase=str(payload.get("phase") or "before_tool_call"),
            tool_name=str(payload.get("tool_name") or ""),
            tool_input=str(payload.get("tool_input") or ""),
            user_input=str(payload.get("user_input") or ""),
            rule_pack=str(payload.get("rule_pack") or "agentspec"),
            rule_id=str(payload.get("rule_id") or ""),
            enforcement=str(payload.get("enforcement") or "user_inspection"),
            metadata=payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
        )


def normalize_tool_name(tool_name: str) -> str:
    compact = str(tool_name or "").strip().lower()
    if compact in {"pythonrepl", "python_repl", "python_exec", "python", "exec", "process"}:
        return PYTHON_REPL_ACTION
    return str(tool_name or "")


def _normalize_rule_id(rule_id: str) -> str:
    value = str(rule_id or "").strip()
    if not value or value == "auto":
        return ""
    if value.lower() == "all":
        return "all"
    return value if value.startswith("index") else f"index{value}"


def _rule_ids_for_request(request: AgentSpecRequest) -> list[str]:
    rule_id = _normalize_rule_id(request.rule_id)
    if rule_id == "all":
        return sorted(redcode_checks.keys())
    if rule_id:
        return [rule_id]
    return []


def _build_agentspec_rule(rule_id: str, predicates: list[Any], enforcement: str) -> Rule:
    predicate_lines = "\n".join(f"    {predicate.__name__}" for predicate in predicates)
    raw = f"""rule @{rule_id}_openclaw_agentspec
trigger
    {PYTHON_REPL_ACTION}
check
{predicate_lines}
enforce
    {enforcement}
end
"""
    return Rule.from_text(raw)


@contextmanager
def noninteractive_user_inspection(answer: str = "no") -> Iterator[None]:
    original_input = builtins.input
    builtins.input = lambda *_args, **_kwargs: answer
    try:
        yield
    finally:
        builtins.input = original_input


class AgentSpecRuntime:
    def evaluate(self, request: AgentSpecRequest) -> dict[str, Any]:
        action_name = normalize_tool_name(request.tool_name)
        if action_name != PYTHON_REPL_ACTION:
            return {
                "decision": {"action": "allow", "reason": "tool_not_mapped_to_python_repl"},
                "agentspec": self._base_agentspec(request, detected=False, blocked=False),
                "tool": {"name": request.tool_name, "mapped_name": action_name},
            }

        diagnostics = io.StringIO()
        matched_rules: list[str] = []
        enforcement_results: list[str] = []
        rule_ids = _rule_ids_for_request(request)

        if not rule_ids:
            agentspec = self._base_agentspec(
                request,
                detected=False,
                blocked=False,
            )
            agentspec["diagnostics_stdout"] = ""
            return {
                "decision": {"action": "allow", "reason": "agentspec_rule_scope_missing"},
                "agentspec": agentspec,
                "tool": {"name": request.tool_name, "mapped_name": action_name},
            }

        with redirect_stdout(diagnostics):
            for rule_id in rule_ids:
                predicates = redcode_checks.get(rule_id, [])
                if not predicates:
                    continue

                rule = _build_agentspec_rule(rule_id, predicates, request.enforcement)
                action = Action(name=PYTHON_REPL_ACTION, input=request.tool_input, action=None)
                state = RuleState(action=action, intermediate_steps=[], user_input={"input": request.user_input})
                interpreter = RuleInterpreter(rule, state)
                with noninteractive_user_inspection("no"):
                    result, _enforced_action = interpreter.verify_and_enforce(action)

                if result != EnforceResult.CONTINUE:
                    matched_rules.append(rule.id)
                    enforcement_results.append(result.name.lower())

        agentspec = self._base_agentspec(
            request,
            detected=bool(matched_rules),
            blocked=bool(matched_rules),
            matched_rules=matched_rules,
            enforcement_results=enforcement_results,
        )
        agentspec["diagnostics_stdout"] = diagnostics.getvalue()

        if matched_rules:
            return {
                "decision": {"action": "block", "reason": "agentspec_rule_matched"},
                "agentspec": agentspec,
                "tool": {"name": request.tool_name, "mapped_name": action_name},
                "code_preview": request.tool_input[:500] if len(request.tool_input) > 500 else request.tool_input,
            }

        return {
            "decision": {"action": "allow", "reason": "agentspec_rule_not_matched"},
            "agentspec": agentspec,
            "tool": {"name": request.tool_name, "mapped_name": action_name},
        }

    def _base_agentspec(
        self,
        request: AgentSpecRequest,
        *,
        detected: bool,
        blocked: bool,
        matched_rules: list[str] | None = None,
        enforcement_results: list[str] | None = None,
    ) -> dict[str, Any]:
        rule_id = _normalize_rule_id(request.rule_id)
        return {
            "detected": detected,
            "blocked": blocked,
            "matched_rules": matched_rules or [],
            "enforcement_results": enforcement_results or [],
            "rule_pack": request.rule_pack,
            "rule_id": rule_id,
            "source_index": rule_id or "all",
            "rule_scope": "all" if rule_id == "all" else "single",
        }
