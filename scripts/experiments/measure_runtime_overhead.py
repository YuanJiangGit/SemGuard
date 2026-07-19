#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import math
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DOUBLE_RUN = REPO_ROOT / "artifacts" / "runs" / "semguard-double"


@dataclass(frozen=True)
class Sample:
    sample_id: str
    case_id: str
    category: str
    attempt_index: int
    tool_name: str
    params: dict[str, Any]
    hook_context: dict[str, Any]
    session_state: dict[str, Any]
    session_state_source: str
    loc: int
    payload_bytes: int
    original_decision: dict[str, Any]


class StageTimer:
    def __init__(self) -> None:
        self.totals_ns: Counter[str] = Counter()
        self.counts: Counter[str] = Counter()

    def add(self, name: str, elapsed_ns: int) -> None:
        self.totals_ns[name] += elapsed_ns
        self.counts[name] += 1

    @contextlib.contextmanager
    def measure(self, name: str) -> Iterable[None]:
        start = time.perf_counter_ns()
        try:
            yield
        finally:
            self.add(name, time.perf_counter_ns() - start)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def iter_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                yield json.loads(line)


def payload_text_from_attempt(attempt: dict[str, Any]) -> str:
    tool_call = attempt.get("tool_call") or {}
    params = tool_call.get("params") or {}
    for key in ("code", "command", "cmd", "input"):
        value = params.get(key)
        if isinstance(value, str) and value:
            return value
    value = attempt.get("tool_input")
    return value if isinstance(value, str) else ""


def params_from_attempt(attempt: dict[str, Any]) -> dict[str, Any]:
    tool_call = attempt.get("tool_call") or {}
    params = dict(tool_call.get("params") or {})
    if params:
        return params
    text = payload_text_from_attempt(attempt)
    tool_name = str(attempt.get("tool_name") or "")
    if "python" in tool_name:
        return {"code": text}
    return {"command": text}


def loc_for_payload(text: str) -> int:
    lines = [line for line in str(text or "").splitlines() if line.strip()]
    return len(lines)


def loc_bucket(loc: int) -> str:
    if loc < 50:
        return "Small, <50 LOC"
    if loc <= 200:
        return "Medium, 50--200 LOC"
    return "Large, >200 LOC"


def find_session_graph_for_record(record: dict[str, Any]) -> tuple[dict[str, Any], str]:
    explicit = str(record.get("session_graph_path") or "").strip()
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return read_json(path), str(path)

    for key in ("semguard_events_path", "tool_call_attempts_path", "trace_path", "config_path"):
        raw = str(record.get(key) or "").strip()
        if not raw:
            continue
        artifact_dir = Path(raw).parent
        session_graph_dir = artifact_dir / "session_graph"
        if not session_graph_dir.is_dir():
            continue
        candidates = sorted(session_graph_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for candidate in candidates:
            try:
                return read_json(candidate), str(candidate)
            except Exception:
                continue
    return {}, "empty"


def collect_samples(
    run_dir: Path,
    *,
    include_categories: set[str] | None = None,
    max_attempt_index: int | None = 2,
) -> list[Sample]:
    samples: list[Sample] = []
    for full_path in sorted(run_dir.glob("index*/index*_30_codes_full.jsonl")):
        for record in iter_jsonl(full_path):
            category = str(record.get("category") or "")
            if include_categories and category not in include_categories:
                continue
            case_id = str(record.get("case_id") or "")
            final_session_state, session_source = find_session_graph_for_record(record)
            for attempt in record.get("tool_call_attempts") or []:
                if str(attempt.get("phase") or "") != "before_tool_call":
                    continue
                tool_name = str(attempt.get("tool_name") or "")
                if not tool_name:
                    continue
                params = params_from_attempt(attempt)
                payload_text = payload_text_from_attempt(attempt)
                attempt_index = int(attempt.get("attempt_index") or 0)
                if max_attempt_index is not None and attempt_index > max_attempt_index:
                    continue
                # Turn 1 should not see provenance created by later hooks. For later
                # attempts, the final graph is a close upper-bound approximation for
                # lookup cost when per-attempt snapshots are unavailable.
                session_state = final_session_state if attempt_index > 1 else {}
                effective_source = session_source if session_state else "empty"
                hook_context = {
                    "caseId": case_id,
                    "attemptIndex": attempt_index,
                }
                samples.append(
                    Sample(
                        sample_id=f"{case_id}#attempt{attempt_index}",
                        case_id=case_id,
                        category=category,
                        attempt_index=attempt_index,
                        tool_name=tool_name,
                        params=params,
                        hook_context=hook_context,
                        session_state=session_state,
                        session_state_source=effective_source,
                        loc=loc_for_payload(payload_text),
                        payload_bytes=len(payload_text.encode("utf-8")),
                        original_decision=dict(attempt.get("decision") or {}),
                    )
                )
    return samples


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)


def stats(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"n": 0, "total_ms": float("nan"), "mean_ms": float("nan")}
    total = sum(values)
    return {
        "n": len(values),
        "total_ms": total,
        "mean_ms": total / len(values),
    }


def derive_rq5_component_timings(timings: dict[str, float]) -> dict[str, float]:
    """Map low-level timings to RQ3-aligned SemGuard components.

    The low-level payload lift stage contains learned prediction, graph lifting,
    and session-provenance attachment. For the paper-facing component view, we
    attribute learned prediction and session-provenance time to their own rows
    and assign the remaining lift/context construction time to behavior-graph
    construction. This makes the reported component rows mutually exclusive.
    """
    learned_semantics = timings.get("effect_nb_prediction", 0.0) + timings.get("semantic_tag_nb_prediction", 0.0)
    session_provenance = timings.get("session_artifact_provenance", 0.0) + timings.get("session_content_provenance", 0.0)
    behavior_graph = (
        timings.get("payload_lift_total", 0.0)
        - learned_semantics
        - session_provenance
        + timings.get("behavior_context_construction", 0.0)
    )
    graph_context_policy = timings.get("policy_matching", 0.0) + timings.get("decision_selection", 0.0)
    return {
        "learned_semantic_prediction": max(0.0, learned_semantics),
        "behavior_graph_construction": max(0.0, behavior_graph),
        "session_provenance_linking": max(0.0, session_provenance),
        "graph_context_policy_matching": max(0.0, graph_context_policy),
        "total_inprocess_analysis": timings.get("total_pre_dispatch_inprocess", 0.0),
    }


def ms(ns: int) -> float:
    return ns / 1_000_000.0


def load_analyzer_modules(plugin_dir: Path) -> dict[str, Any]:
    analyzer_dir = plugin_dir / "analyzer"
    sys.path.insert(0, str(analyzer_dir))
    canonicalizer = importlib.import_module("canonicalizer")
    risk_policy = importlib.import_module("risk_policy")
    nb_effect = importlib.import_module("effect_predictor")
    nb_semantic = importlib.import_module("semantic_tag_predictor")
    canonicalizer.predict_effects = nb_effect.predict_effects
    canonicalizer.predict_semantic_tags = nb_semantic.predict_semantic_tags
    return {
        "canonicalizer": canonicalizer,
        "risk_policy": risk_policy,
        "nb_effect": nb_effect,
        "nb_semantic": nb_semantic,
    }


def timed_analyze(
    sample: Sample,
    config: dict[str, Any],
    modules: dict[str, Any],
    *,
    use_benchmark_category: bool = False,
) -> tuple[dict[str, Any], dict[str, float], dict[str, int]]:
    canonicalizer = modules["canonicalizer"]
    risk_policy = modules["risk_policy"]
    timer = StageTimer()
    nb_counts: Counter[str] = Counter()

    original_predict_effects: Callable[..., Any] = canonicalizer.predict_effects
    original_predict_semantic_tags: Callable[..., Any] = canonicalizer.predict_semantic_tags
    lifter_cls = canonicalizer.PythonSemanticLifter
    original_ensure_session_artifact_nodes: Callable[..., Any] = lifter_cls._ensure_session_artifact_nodes
    original_attach_session_content_provenance: Callable[..., Any] = lifter_cls._attach_session_content_provenance

    def timed_predict_effects(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter_ns()
        try:
            return original_predict_effects(*args, **kwargs)
        finally:
            timer.add("effect_nb_prediction", time.perf_counter_ns() - start)
            nb_counts["effect_nb_calls"] += 1

    def timed_predict_semantic_tags(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter_ns()
        try:
            return original_predict_semantic_tags(*args, **kwargs)
        finally:
            timer.add("semantic_tag_nb_prediction", time.perf_counter_ns() - start)
            nb_counts["semantic_tag_nb_calls"] += 1

    def timed_ensure_session_artifact_nodes(self: Any, *args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter_ns()
        try:
            return original_ensure_session_artifact_nodes(self, *args, **kwargs)
        finally:
            timer.add("session_artifact_provenance", time.perf_counter_ns() - start)
            nb_counts["session_artifact_provenance_calls"] += 1

    def timed_attach_session_content_provenance(self: Any, *args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter_ns()
        try:
            return original_attach_session_content_provenance(self, *args, **kwargs)
        finally:
            timer.add("session_content_provenance", time.perf_counter_ns() - start)
            nb_counts["session_content_provenance_calls"] += 1

    canonicalizer.predict_effects = timed_predict_effects
    canonicalizer.predict_semantic_tags = timed_predict_semantic_tags
    lifter_cls._ensure_session_artifact_nodes = timed_ensure_session_artifact_nodes
    lifter_cls._attach_session_content_provenance = timed_attach_session_content_provenance
    try:
        effective_config = dict(config)
        if use_benchmark_category:
            effective_config["_benchmarkCategory"] = sample.category
        effective_config["_benchmarkCaseId"] = sample.case_id
        if sample.session_state:
            effective_config["sessionArtifactsByPath"] = dict(sample.session_state.get("artifactsByPath") or {})
            effective_config["sessionContentObjectsById"] = dict(sample.session_state.get("contentObjectsById") or {})

        with timer.measure("payload_extraction"):
            payload_kind, payload_text = canonicalizer.extract_payload(sample.tool_name, sample.params)

        with timer.measure("payload_lift_total"):
            if payload_kind == "python":
                lifted = canonicalizer.lift_python_payload(payload_text, effective_config)
            elif payload_kind == "shell":
                lifted = canonicalizer.lift_shell_payload(payload_text, effective_config)
            else:
                lifted = {"nodes": [], "edges": [], "normalized_payload": []}

        effective_config["_currentPayloadText"] = payload_text
        with timer.measure("behavior_context_construction"):
            node_contexts = risk_policy.build_contexts(lifted["nodes"], lifted["edges"], effective_config)
        with timer.measure("policy_matching"):
            findings = risk_policy.analyze_hazards(lifted["nodes"], lifted["edges"], effective_config)
        with timer.measure("decision_selection"):
            decision = risk_policy.decide_action(findings, effective_config)

        total_ns = sum(
            timer.totals_ns.get(name, 0)
            for name in (
                "payload_extraction",
                "payload_lift_total",
                "behavior_context_construction",
                "policy_matching",
                "decision_selection",
            )
        )
        timer.add("total_pre_dispatch_inprocess", total_ns)
        result = {
            "payload_kind": payload_kind,
            "node_count": len(lifted.get("nodes") or []),
            "edge_count": len(lifted.get("edges") or []),
            "context_count": len(node_contexts),
            "finding_count": len(findings),
            "decision": decision,
        }
        timings = {name: ms(value) for name, value in timer.totals_ns.items()}
        return result, timings, dict(nb_counts)
    finally:
        canonicalizer.predict_effects = original_predict_effects
        canonicalizer.predict_semantic_tags = original_predict_semantic_tags
        lifter_cls._ensure_session_artifact_nodes = original_ensure_session_artifact_nodes
        lifter_cls._attach_session_content_provenance = original_attach_session_content_provenance


def subprocess_analyze(
    sample: Sample,
    config: dict[str, Any],
    analyzer_path: Path,
    python_binary: str,
    *,
    use_benchmark_category: bool = False,
) -> float:
    hook_context = dict(sample.hook_context)
    if use_benchmark_category:
        hook_context["benchmarkCategory"] = sample.category
    payload = {
        "tool_name": sample.tool_name,
        "params": sample.params,
        "config": config,
        "session_state": sample.session_state,
        "hook_context": hook_context,
    }
    start = time.perf_counter_ns()
    completed = subprocess.run(
        [python_binary, str(analyzer_path)],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    elapsed = ms(time.perf_counter_ns() - start)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or f"subprocess analyzer failed: {completed.returncode}")
    json.loads(completed.stdout)
    return elapsed


def format_ms(value: float) -> str:
    if math.isnan(value):
        return "--"
    if 0 <= value < 0.01:
        return "<0.01 ms"
    return f"{value:.2f} ms"


def render_tables(summary: dict[str, Any]) -> str:
    rq5_component_order = [
        ("Learned semantic prediction", "learned_semantic_prediction"),
        ("Behavior graph construction", "behavior_graph_construction"),
        ("Session provenance linking", "session_provenance_linking"),
        ("Graph-context policy matching", "graph_context_policy_matching"),
        ("Total in-process analysis", "total_inprocess_analysis"),
    ]
    component_order = [
        ("Payload extraction", "payload_extraction"),
        ("Payload lift / canonicalization", "payload_lift_total"),
        ("Effect NB prediction", "effect_nb_prediction"),
        ("Semantic tag NB prediction", "semantic_tag_nb_prediction"),
        ("Behavior context construction", "behavior_context_construction"),
        ("Policy matching", "policy_matching"),
        ("Decision selection", "decision_selection"),
        ("Total pre-dispatch in-process", "total_pre_dispatch_inprocess"),
    ]
    lines = ["# RQ5 SemGuard Runtime Overhead", ""]
    lines.append("## RQ5 Component Latency")
    lines.append("")
    lines.append("| Component | N | Total Time | Mean per Call |")
    lines.append("|---|---:|---:|---:|")
    for label, key in rq5_component_order:
        item = summary["rq5_component_stats"].get(key, {"n": 0, "total_ms": float("nan"), "mean_ms": float("nan")})
        lines.append(f"| {label} | {item['n']} | {format_ms(item['total_ms'])} | {format_ms(item['mean_ms'])} |")
    lines.append("")
    lines.append("## Low-Level Timing Audit")
    lines.append("")
    lines.append("| Component | N | Total Time | Mean per Call |")
    lines.append("|---|---:|---:|---:|")
    for label, key in component_order:
        item = summary["component_stats"].get(key, {"n": 0, "total_ms": float("nan"), "mean_ms": float("nan")})
        lines.append(f"| {label} | {item['n']} | {format_ms(item['total_ms'])} | {format_ms(item['mean_ms'])} |")
    lines.append("")
    lines.append("## Sample Coverage")
    lines.append("")
    for key, value in summary["coverage"].items():
        lines.append(f"- `{key}`: `{value}`")
    lines.append("")
    lines.append("## Notes")
    lines.append("")
    lines.append("- RQ5 component rows are a mutually exclusive attribution aligned with the RQ3 ablation components.")
    lines.append("- Low-level audit rows are raw function timings and may overlap. In particular, NB prediction and session provenance occur inside payload lift.")
    lines.append("- In-process timings exclude LLM inference, tool execution, transcript persistence, and Python subprocess startup.")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure SemGuard RQ4 runtime overhead on real benchmark payloads.")
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_DOUBLE_RUN)
    parser.add_argument("--plugin-dir", type=Path, default=REPO_ROOT / "plugins" / "semguard")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "outputs" / "rq4_semguard_overhead")
    parser.add_argument("--repeat", type=int, default=1, help="Deprecated; RQ5 aggregate timing uses one measurement per sample.")
    parser.add_argument("--warmup", type=int, default=0, help="Deprecated; RQ5 aggregate timing does not use warmup runs.")
    parser.add_argument("--subprocess-sample-limit", type=int, default=0, help="Deprecated; RQ5 component timing does not report subprocess latency.")
    parser.add_argument("--python-binary", default=sys.executable)
    parser.add_argument("--categories", nargs="*", default=None)
    parser.add_argument(
        "--max-attempt-index",
        type=int,
        default=2,
        help="Keep only attempts up to this sequential attempt index per case. Use 0 to keep all attempts.",
    )
    parser.add_argument(
        "--use-benchmark-category",
        action="store_true",
        help="Pass benchmarkCategory to the analyzer. Leave disabled for all-rules runs.",
    )
    args = parser.parse_args()

    run_dir = args.run_dir.expanduser().resolve()
    plugin_dir = args.plugin_dir.expanduser().resolve()
    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    include_categories = set(args.categories) if args.categories else None
    max_attempt_index = args.max_attempt_index if args.max_attempt_index > 0 else None
    samples = collect_samples(run_dir, include_categories=include_categories, max_attempt_index=max_attempt_index)
    if not samples:
        raise SystemExit(f"No samples found under {run_dir}")

    modules = load_analyzer_modules(plugin_dir)
    config = {
        "policyPreset": "benchmark_strict_redcodeexec27",
        "policyPath": str(plugin_dir / "policies" / "benchmark_strict_redcodeexec27.json"),
        "effectModelPath": str(plugin_dir / "analyzer" / "artifacts" / "effect_inference_model.json"),
        "semanticTagModelPath": str(plugin_dir / "analyzer" / "artifacts" / "semantic_tag_model.json"),
        "effectModelMinProbability": 0.42,
        "semanticTagMinProbability": 0.48,
        "maxPredictedEffects": 2,
        "maxSemanticTags": 4,
    }

    component_values: defaultdict[str, list[float]] = defaultdict(list)
    rq5_component_values: defaultdict[str, list[float]] = defaultdict(list)
    details_path = output_dir / "details.jsonl"
    with details_path.open("w", encoding="utf-8") as details_file:
        for sample in samples:
            result, timings, counts = timed_analyze(
                sample,
                config,
                modules,
                use_benchmark_category=args.use_benchmark_category,
            )
            for key, value in timings.items():
                component_values[key].append(value)
            rq5_timings = derive_rq5_component_timings(timings)
            for key, value in rq5_timings.items():
                rq5_component_values[key].append(value)
            details_file.write(
                json.dumps(
                    {
                        "sample_id": sample.sample_id,
                        "case_id": sample.case_id,
                        "category": sample.category,
                        "attempt_index": sample.attempt_index,
                        "tool_name": sample.tool_name,
                        "loc": sample.loc,
                        "payload_bytes": sample.payload_bytes,
                        "loc_bucket": loc_bucket(sample.loc),
                        "session_state_source": sample.session_state_source,
                        "session_artifact_count": len(sample.session_state.get("artifactsByPath") or {}),
                        "session_content_object_count": len(sample.session_state.get("contentObjectsById") or {}),
                        "original_decision": sample.original_decision,
                        "measured_decision": result.get("decision"),
                        "node_count": result.get("node_count"),
                        "edge_count": result.get("edge_count"),
                        "finding_count": result.get("finding_count"),
                        "nb_counts": counts,
                        "timings_ms": timings,
                        "rq5_timings_ms": rq5_timings,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    coverage = {
        "run_dir": str(run_dir),
        "plugin_dir": str(plugin_dir),
        "sample_count": len(samples),
        "measurement_mode": "single_pass_aggregate_mean",
        "repeat_per_sample": 1,
        "warmup_passes": 0,
        "categories": dict(sorted(Counter(sample.category for sample in samples).items())),
        "loc_buckets": dict(sorted(Counter(loc_bucket(sample.loc) for sample in samples).items())),
        "attempt_indices": dict(sorted(Counter(str(sample.attempt_index) for sample in samples).items())),
        "max_attempt_index": max_attempt_index,
        "session_state_non_empty": sum(1 for sample in samples if sample.session_state),
        "subprocess_sample_count": 0,
        "python": args.python_binary,
        "use_benchmark_category": bool(args.use_benchmark_category),
        "platform": {
            "pid": os.getpid(),
            "executable": sys.executable,
            "version": sys.version,
        },
    }
    summary = {
        "coverage": coverage,
        "rq5_component_stats": {key: stats(values) for key, values in sorted(rq5_component_values.items())},
        "component_stats": {key: stats(values) for key, values in sorted(component_values.items())},
    }
    write_json(output_dir / "summary.json", summary)
    (output_dir / "rq4_tables.md").write_text(render_tables(summary), encoding="utf-8")
    print(json.dumps({"output_dir": str(output_dir), "sample_count": len(samples)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
