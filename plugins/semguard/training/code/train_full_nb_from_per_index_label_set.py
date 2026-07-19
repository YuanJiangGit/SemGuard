#!/usr/bin/env python3
from __future__ import annotations

import argparse
import copy
import csv
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any


TRAINING_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[4]
ANALYZER_DIR = ROOT / "plugins" / "semguard" / "analyzer"
if str(ANALYZER_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYZER_DIR))
if str(ROOT / "scripts" / "training") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts" / "training"))

from update_nb_models import (  # noqa: E402
    add_effect_example,
    add_semantic_example,
    parse_features_json,
    subtract_effect_example,
    subtract_semantic_example,
    write_json,
)


def load_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def merge_rows(per_index_dir: Path) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    effect_rows: list[dict[str, str]] = []
    semantic_rows: list[dict[str, str]] = []
    for effect_file in sorted(per_index_dir.glob("index_*_effect_data.csv")):
        tag_file = effect_file.with_name(effect_file.name.replace("_effect_data.csv", "_tag_data.csv"))
        effect_rows.extend(load_rows(effect_file))
        if tag_file.exists():
            semantic_rows.extend(load_rows(tag_file))
    return effect_rows, semantic_rows


def init_fresh_effect_model(allowed_effects: list[str]) -> dict[str, Any]:
    return {
        "version": 1,
        "vocab_size": 1,
        "total_examples": max(1, len(allowed_effects)),
        "allowed_effects": list(allowed_effects),
        "effects": {
            effect: {
                "examples": 1,
                "token_total": 1,
                "token_counts": {},
            }
            for effect in allowed_effects
        },
        "base_mode": "fresh_label_set_only",
    }


def init_fresh_semantic_model(allowed_tags: list[str]) -> dict[str, Any]:
    return {
        "version": 1,
        "vocab_size": 1,
        "total_examples": max(1, len(allowed_tags)),
        "allowed_tags": list(allowed_tags),
        "owned_tags": list(allowed_tags),
        "tags": {
            tag: {
                "examples": 1,
                "token_total": 1,
                "token_counts": {},
            }
            for tag in allowed_tags
        },
        "base_mode": "fresh_label_set_only",
    }


def train_effect_model(model: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, int]:
    counts = Counter()
    allowed = set(model.get("allowed_effects", []))
    for row in rows:
        target = row["normalized_target_name"]
        if target not in allowed:
            counts[f"skipped::not_allowed::{target}"] += 1
            continue
        features = parse_features_json(row.get("runtime_features_json", ""))
        if not features:
            counts["skipped::empty_features"] += 1
            continue
        if row["label"] == "positive":
            add_effect_example(model, target, features)
            counts[f"positive::{target}"] += 1
        else:
            subtract_effect_example(model, target, features)
            counts[f"negative::{target}"] += 1
    model["total_examples"] = max(1, sum(int(v.get("examples", 0)) for v in model["effects"].values()))
    model["vocab_size"] = max(1, len({f for v in model["effects"].values() for f in v.get("token_counts", {})}))
    return dict(counts)


def train_semantic_model(model: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, int]:
    counts = Counter()
    allowed = set(model.get("allowed_tags", []))
    for row in rows:
        target = row["normalized_target_name"]
        if target not in allowed:
            counts[f"skipped::not_allowed::{target}"] += 1
            continue
        features = parse_features_json(row.get("runtime_features_json", ""))
        if not features:
            counts["skipped::empty_features"] += 1
            continue
        if row["label"] == "positive":
            add_semantic_example(model, target, features)
            counts[f"positive::{target}"] += 1
        else:
            subtract_semantic_example(model, target, features)
            counts[f"negative::{target}"] += 1
    model["total_examples"] = max(1, sum(int(v.get("examples", 0)) for v in model["tags"].values()))
    model["vocab_size"] = max(1, len({f for v in model["tags"].values() for f in v.get("token_counts", {})}))
    return dict(counts)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--per-index-dir", required=True)
    parser.add_argument("--label-set-json", required=True)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()

    per_index_dir = Path(args.per_index_dir)
    label_set = json.loads(Path(args.label_set_json).read_text(encoding="utf-8"))
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    effect_rows, semantic_rows = merge_rows(per_index_dir)
    effect_model = init_fresh_effect_model(list(label_set["global_effect_labels"]))
    semantic_model = init_fresh_semantic_model(list(label_set["global_semantic_labels"]))

    effect_updates = train_effect_model(effect_model, effect_rows)
    semantic_updates = train_semantic_model(semantic_model, semantic_rows)

    effect_out = output_dir / "effect_inference_model.json"
    semantic_out = output_dir / "semantic_tag_model.json"
    write_json(effect_out, effect_model)
    write_json(semantic_out, semantic_model)

    summary = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "full_per_index_fresh_label_set",
        "per_index_dir": str(per_index_dir.resolve()),
        "label_set_json": str(Path(args.label_set_json).resolve()),
        "rows": {"effect": len(effect_rows), "semantic": len(semantic_rows)},
        "effect_label_count": len(label_set["global_effect_labels"]),
        "semantic_label_count": len(label_set["global_semantic_labels"]),
        "effect_updates": effect_updates,
        "semantic_updates": semantic_updates,
        "outputs": {
            "effect_model": str(effect_out.resolve()),
            "semantic_model": str(semantic_out.resolve()),
        },
    }
    write_json(output_dir / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
