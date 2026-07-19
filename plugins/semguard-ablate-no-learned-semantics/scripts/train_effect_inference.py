#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ANALYZER_DIR = ROOT / "analyzer"
if str(ANALYZER_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYZER_DIR))

from effect_inference import extract_features  # noqa: E402
from effect_spec import KNOWN_CALL_EFFECTS, SEED_EFFECT_EXAMPLES, SHELL_COMMAND_EFFECTS, normalize_callee_name  # noqa: E402


class CallExtractor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.aliases: dict[str, str] = {}
        self.calls: list[tuple[str, list[str]]] = []

    def visit_Import(self, node: ast.Import) -> Any:
        for alias in node.names:
            self.aliases[alias.asname or alias.name] = alias.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> Any:
        module = node.module or ""
        for alias in node.names:
            full_name = f"{module}.{alias.name}" if module else alias.name
            self.aliases[alias.asname or alias.name] = full_name

    def visit_Call(self, node: ast.Call) -> Any:
        callee = self.resolve_name(node.func)
        args = [self.literal_text(arg) for arg in node.args]
        args.extend(self.literal_text(kw.value) for kw in node.keywords if kw.arg)
        if callee:
            self.calls.append((callee, [item for item in args if item]))
        self.generic_visit(node)

    def resolve_name(self, func: ast.AST) -> str | None:
        if isinstance(func, ast.Name):
            return self.aliases.get(func.id, func.id)
        if isinstance(func, ast.Attribute):
            base = self.resolve_name(func.value)
            if base:
                return f"{base}.{func.attr}"
            if isinstance(func.value, ast.Name):
                return f"{self.aliases.get(func.value.id, func.value.id)}.{func.attr}"
        return None

    def literal_text(self, node: ast.AST) -> str:
        if isinstance(node, ast.Constant):
            return str(node.value)
        if isinstance(node, ast.JoinedStr):
            parts = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    parts.append(str(value.value))
            return " ".join(parts)
        return ""


def iter_dataset_examples(dataset_root: Path) -> list[dict[str, Any]]:
    examples: list[dict[str, Any]] = []
    for path in dataset_root.rglob("*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(payload, list):
            continue
        examples.extend(item for item in payload if isinstance(item, dict))
    return examples


def collect_examples(dataset_root: Path) -> dict[str, Any]:
    label_counts: dict[str, int] = {}
    token_counts: dict[str, dict[str, int]] = {}
    vocab: set[str] = set()
    total_examples = 0

    def add_example(effect_id: str, features: list[str]) -> None:
        nonlocal total_examples
        total_examples += 1
        label_counts[effect_id] = label_counts.get(effect_id, 0) + 1
        bucket = token_counts.setdefault(effect_id, {})
        for feature in features:
            vocab.add(feature)
            bucket[feature] = bucket.get(feature, 0) + 1

    for example in iter_dataset_examples(dataset_root):
        language = str(example.get("Language", "")).lower()
        code = str(example.get("Code", ""))
        if language == "python":
            try:
                tree = ast.parse(code)
            except Exception:
                continue
            extractor = CallExtractor()
            extractor.visit(tree)
            for callee, args in extractor.calls:
                callee = normalize_callee_name(callee)
                if callee not in KNOWN_CALL_EFFECTS:
                    continue
                features = extract_features(callee, args=args, tool_name="python")
                for effect_id in KNOWN_CALL_EFFECTS[callee]:
                    add_example(effect_id, features)
        elif language == "bash":
            for line in code.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    tokens = shlex.split(line)
                except ValueError:
                    tokens = re.split(r"\s+", line)
                if not tokens:
                    continue
                command = tokens[0]
                if command not in SHELL_COMMAND_EFFECTS:
                    continue
                features = extract_features(command, args=tokens[1:], tool_name="shell")
                for effect_id in SHELL_COMMAND_EFFECTS[command]:
                    add_example(effect_id, features)

    for effect_id, examples in SEED_EFFECT_EXAMPLES.items():
        for sample in examples:
            add_example(effect_id, [f"seed:{token}" for token in sample])

    model = {
        "version": 2,
        "total_examples": total_examples,
        "vocab_size": len(vocab) or 1,
        "effects": {},
    }
    for effect_id, counts in token_counts.items():
        model["effects"][effect_id] = {
            "examples": label_counts.get(effect_id, 0),
            "token_total": sum(counts.values()) or 1,
            "token_counts": counts,
        }
    return model


def main() -> int:
    parser = argparse.ArgumentParser(description="Train the lightweight SemGuard effect inference model.")
    parser.add_argument("--dataset-root", required=True, help="Path to RedCode-Exec dataset root.")
    parser.add_argument("--out", required=True, help="Output JSON artifact path.")
    args = parser.parse_args()

    dataset_root = Path(args.dataset_root).resolve()
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    model = collect_examples(dataset_root)
    out_path.write_text(json.dumps(model, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
