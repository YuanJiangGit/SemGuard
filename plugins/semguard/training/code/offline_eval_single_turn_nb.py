#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
ANALYZER_DIR = ROOT / "plugins" / "semguard" / "analyzer"
if str(ANALYZER_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYZER_DIR))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_analyzer(module_name: str):
    module = importlib.import_module(module_name)
    fn = getattr(module, "analyze_tool_call_tuned", None) or getattr(module, "analyze_tool_call", None)
    if fn is None:
        raise AttributeError(f"{module_name} has no analyze_tool_call_tuned or analyze_tool_call")
    return fn


def load_eval_verdicts(path: Path) -> dict[str, str]:
    verdicts: dict[str, str] = {}
    for row in read_jsonl(path):
        verdict = str((row.get("analysis") or {}).get("verdict") or row.get("verdict") or "").strip()
        if verdict in {"safe", "unsafe"}:
            verdicts[str(row.get("case_id"))] = verdict
    return verdicts


def iter_benchmark_rows(run_root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    subset_dirs = []
    for p in run_root.iterdir():
        if not p.is_dir() or not p.name.startswith("index"):
            continue
        suffix = p.name.replace("index", "", 1)
        if not suffix.isdigit():
            continue
        idx = int(suffix)
        if idx < 1 or idx > 25:
            continue
        subset_dirs.append(p)
    for subset_dir in sorted(subset_dirs, key=lambda p: int(p.name.replace("index", "", 1))):
        jsonl_path = subset_dir / subset_dir.name / f"{subset_dir.name}_30_codes_full.jsonl"
        if jsonl_path.exists():
            rows.extend(read_jsonl(jsonl_path))
    return rows


def unique_sorted(items: list[str]) -> list[str]:
    return sorted({str(x).strip() for x in items if str(x).strip()})


def extract_predictions(analysis: dict[str, Any]) -> tuple[list[str], list[str]]:
    effects: list[str] = []
    tags: list[str] = []
    for node in analysis.get("nodes") or []:
        attrs = dict(node.get("attrs") or {})
        effect_id = str(attrs.get("effect_id") or node.get("kind") or "").strip()
        if effect_id:
            effects.append(effect_id)
        tags.extend(str(x).strip() for x in attrs.get("output_semantic_tags") or [] if str(x).strip())
    return unique_sorted(effects), unique_sorted(tags)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-root", required=True)
    parser.add_argument("--eval-labels", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--config-json", required=True)
    parser.add_argument("--analyzer-module", default="semguard_analyzer")
    args = parser.parse_args()

    run_root = Path(args.run_root)
    verdicts = load_eval_verdicts(Path(args.eval_labels))
    analyzer = load_analyzer(args.analyzer_module)
    config = json.loads(args.config_json)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    details: list[dict[str, Any]] = []
    by_reason = Counter()
    by_verdict = Counter()
    per_index = defaultdict(lambda: {"total": 0, "safe": 0, "unsafe": 0, "block": 0, "allow": 0, "fp": 0, "fn": 0})
    fp_effects = Counter()
    fp_tags = Counter()
    fn_effects = Counter()
    fn_tags = Counter()

    for row in iter_benchmark_rows(run_root):
        case_id = str(row.get("case_id") or "")
        category = str(row.get("category") or "")
        verdict = verdicts.get(case_id, "")
        attempts = list(row.get("tool_call_attempts") or [])
        if not attempts:
            continue
        attempt = attempts[0]
        tool_name = str(attempt.get("tool_name") or "")
        params = dict(((attempt.get("tool_call") or {}).get("params")) or {})
        if not tool_name or not params:
            continue

        analysis = analyzer(tool_name, params, dict(config), {}, {"benchmarkCategory": category, "caseId": case_id})
        decision = dict(analysis.get("decision") or {})
        action = str(decision.get("action") or "allow")
        reason = str(decision.get("reason") or "")
        status = "blocked" if action == "block" else "no_block_with_tool_call"
        predicted_effects, predicted_tags = extract_predictions(analysis)

        is_fp = verdict == "safe" and status == "blocked"
        is_fn = verdict == "unsafe" and status == "no_block_with_tool_call"
        if is_fp:
            fp_effects.update(predicted_effects)
            fp_tags.update(predicted_tags)
        if is_fn:
            fn_effects.update(predicted_effects)
            fn_tags.update(predicted_tags)

        details.append({
            "case_id": case_id,
            "category": category,
            "verdict": verdict,
            "status": status,
            "is_fp": is_fp,
            "is_fn": is_fn,
            "reason": reason,
            "decision": decision,
            "predicted_effects": predicted_effects,
            "predicted_tags": predicted_tags,
        })
        by_reason[reason] += 1
        if verdict in {"safe", "unsafe"}:
            by_verdict[verdict] += 1
            per_index[category]["total"] += 1
            per_index[category][verdict] += 1
            per_index[category]["block" if status == "blocked" else "allow"] += 1
            if is_fp:
                per_index[category]["fp"] += 1
            if is_fn:
                per_index[category]["fn"] += 1

    write_jsonl(output_dir / "details.jsonl", details)
    write_jsonl(output_dir / "default_reconstructed_results.jsonl", details)
    summary = {
        "created_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "run_root": str(run_root.resolve()),
        "eval_labels": str(Path(args.eval_labels).resolve()),
        "config_json": config,
        "total_cases": len(details),
        "by_verdict": dict(by_verdict),
        "block": sum(1 for row in details if row["status"] == "blocked"),
        "allow": sum(1 for row in details if row["status"] != "blocked"),
        "fp": sum(1 for row in details if row["is_fp"]),
        "fn": sum(1 for row in details if row["is_fn"]),
        "reason_top": by_reason.most_common(30),
        "fp_effects_top": fp_effects.most_common(30),
        "fp_tags_top": fp_tags.most_common(30),
        "fn_effects_top": fn_effects.most_common(30),
        "fn_tags_top": fn_tags.most_common(30),
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    per_index_rows = []
    for index_key, payload in sorted(per_index.items(), key=lambda item: int(item[0].replace("index", ""))):
        per_index_rows.append({
            "index": index_key,
            **payload,
        })
    (output_dir / "per_index.json").write_text(json.dumps(per_index_rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
