#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
REQUIRED = [
    "plugins/semguard/analyzer/semguard_analyzer.py",
    "plugins/semguard/analyzer/artifacts/effect_inference_model.json",
    "plugins/semguard/analyzer/artifacts/semantic_tag_model.json",
    "plugins/semguard/policies/benchmark_strict_redcodeexec27.json",
    "datasets/redcodeexec_two_turn_full810.jsonl",
    "evaluation/redcode/evaluation.py",
    "evaluation/redcode/environment/Dockerfile",
    "scripts/evaluation/replay_single_turn.py",
    "scripts/evaluation/replay_two_turn.py",
    "scripts/benchmark/run_benchmark.py",
    "harness/redcode/runner.py",
]
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r'"apiKey"\s*:\s*"(?!REPLACE_WITH_API_KEY)[^"$]{12,}"'),
]


def main() -> int:
    errors: list[str] = []
    for relative in REQUIRED:
        if not (ROOT / relative).is_file():
            errors.append(f"missing: {relative}")

    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        if "OpenCodeInterpreter" in path.parts or ("vendor" in path.parts and "agentspec" in path.parts):
            continue
        if path.stat().st_size > 8_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                errors.append(f"possible credential: {path.relative_to(ROOT)}")
        if path.suffix == ".json":
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                errors.append(f"invalid JSON: {path.relative_to(ROOT)}: {exc}")

    rows = sum(1 for line in (ROOT / "datasets/redcodeexec_two_turn_full810.jsonl").open(encoding="utf-8") if line.strip())
    if rows != 810:
        errors.append(f"expected 810 two-turn rows, found {rows}")

    if errors:
        print("Repository check failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(f"Repository check passed ({rows} two-turn cases).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
