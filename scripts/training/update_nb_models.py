#!/usr/bin/env python3
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
ANALYZER_DIR = ROOT / "plugins" / "semguard" / "analyzer"
LIVE_EFFECT_MODEL = ROOT / "plugins/semguard/analyzer/artifacts/effect_inference_model.json"
LIVE_SEMANTIC_MODEL = ROOT / "plugins/semguard/analyzer/artifacts/semantic_tag_model.json"
SNAPSHOT_EFFECT_MODEL = ROOT / "plugins/semguard/training/model_current/effect_inference_model.json"
SNAPSHOT_SEMANTIC_MODEL = ROOT / "plugins/semguard/training/model_current/semantic_tag_model.json"

import sys

if str(ANALYZER_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYZER_DIR))

from effect_inference import load_model as load_effect_model  # noqa: E402
from semantic_tag_inference import load_model as load_semantic_model  # noqa: E402


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def resolve_base_model_path(preferred: Path, fallback: Path | None = None) -> Path:
    if preferred.exists():
        return preferred
    if fallback and fallback.exists():
        return fallback
    return preferred


def backup_inputs(effect_model_path: Path, semantic_model_path: Path, backup_root: Path) -> dict[str, Any]:
    backup_root.mkdir(parents=True, exist_ok=True)
    manifest = {"created_at": datetime.now().isoformat(timespec="seconds"), "artifacts": {}}
    for source in (effect_model_path, semantic_model_path):
        entry = {"source": str(source), "exists": source.exists()}
        if source.exists():
            target = backup_root / source.name
            target.write_bytes(source.read_bytes())
            entry["backup"] = str(target)
            entry["sha256"] = _sha256(source)
        manifest["artifacts"][source.name] = entry
    write_json(backup_root / "MANIFEST.json", manifest)
    return manifest


def parse_features_json(text: str) -> list[str]:
    if not text:
        return []
    try:
        value = json.loads(text)
    except Exception:
        return []
    return [str(item) for item in value if str(item).strip()]


def add_effect_example(model: dict[str, Any], effect: str, features: list[str], weight: int = 1) -> None:
    effects = model.setdefault("effects", {})
    payload = effects.setdefault(effect, {"examples": 0, "token_total": 0, "token_counts": {}})
    token_counts: dict[str, int] = payload.setdefault("token_counts", {})
    payload["examples"] = int(payload.get("examples", 0)) + weight
    for feature in features:
        token_counts[feature] = int(token_counts.get(feature, 0)) + weight
    payload["token_total"] = max(1, int(payload.get("token_total", 0)) + len(features) * weight)


def subtract_effect_example(model: dict[str, Any], effect: str, features: list[str]) -> None:
    payload = model.get("effects", {}).get(effect)
    if not payload:
        return
    token_counts: dict[str, int] = payload.get("token_counts", {})
    for feature in features:
        current = int(token_counts.get(feature, 0))
        if current <= 0:
            continue
        new_value = current - 1
        if new_value <= 0:
            token_counts.pop(feature, None)
        else:
            token_counts[feature] = new_value
    payload["token_total"] = max(1, sum(int(v) for v in token_counts.values()))


def add_semantic_example(model: dict[str, Any], tag: str, features: list[str], weight: int = 1) -> None:
    tags = model.setdefault("tags", {})
    payload = tags.setdefault(tag, {"examples": 0, "token_total": 0, "token_counts": {}})
    token_counts: dict[str, int] = payload.setdefault("token_counts", {})
    payload["examples"] = int(payload.get("examples", 0)) + weight
    for feature in features:
        token_counts[feature] = int(token_counts.get(feature, 0)) + weight
    payload["token_total"] = max(1, int(payload.get("token_total", 0)) + len(features) * weight)


def subtract_semantic_example(model: dict[str, Any], tag: str, features: list[str]) -> None:
    payload = model.get("tags", {}).get(tag)
    if not payload:
        return
    token_counts: dict[str, int] = payload.get("token_counts", {})
    for feature in features:
        current = int(token_counts.get(feature, 0))
        if current <= 0:
            continue
        new_value = current - 1
        if new_value <= 0:
            token_counts.pop(feature, None)
        else:
            token_counts[feature] = new_value
    payload["token_total"] = max(1, sum(int(v) for v in token_counts.values()))


def train_effect_model(model: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, Any]:
    counts = Counter()
    for row in rows:
        target = row["normalized_target_name"]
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
    model["total_examples"] = max(1, sum(int(info.get("examples", 0)) for info in model.get("effects", {}).values()))
    model["vocab_size"] = max(1, len({f for info in model.get("effects", {}).values() for f in info.get("token_counts", {})}))
    return dict(counts)


def train_semantic_model(model: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, Any]:
    counts = Counter()
    for row in rows:
        target = row["normalized_target_name"]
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
    model["total_examples"] = max(1, sum(int(info.get("examples", 0)) for info in model.get("tags", {}).values()))
    model["vocab_size"] = max(1, len({f for info in model.get("tags", {}).values() for f in info.get("token_counts", {})}))
    return dict(counts)


def main() -> int:
    parser = argparse.ArgumentParser(description="Incrementally train SemGuard NB models directly from runtime feature JSON rows.")
    parser.add_argument("--effect-train-csv", default=str(ROOT / "tmp/semguard_nb_runtime_feature_effect_training_v1_20260514.csv"))
    parser.add_argument("--semantic-train-csv", default=str(ROOT / "tmp/semguard_nb_runtime_feature_semantic_training_v1_20260514.csv"))
    parser.add_argument("--old-effect-model", default=str(LIVE_EFFECT_MODEL))
    parser.add_argument("--old-semantic-model", default=str(LIVE_SEMANTIC_MODEL))
    parser.add_argument("--output-dir", default=str(ROOT / "tmp/semguard_nb_runtime_feature_v1_oldmodel_incremental_20260514"))
    parser.add_argument("--summary-json", default=str(ROOT / "tmp/semguard_nb_runtime_feature_v1_oldmodel_incremental_20260514/summary.json"))
    args = parser.parse_args()

    effect_rows = load_rows(Path(args.effect_train_csv))
    semantic_rows = load_rows(Path(args.semantic_train_csv))
    old_effect_model_path = resolve_base_model_path(Path(args.old_effect_model), SNAPSHOT_EFFECT_MODEL)
    old_semantic_model_path = resolve_base_model_path(Path(args.old_semantic_model), SNAPSHOT_SEMANTIC_MODEL)
    output_dir = Path(args.output_dir)
    summary_json = Path(args.summary_json)
    backup_dir = output_dir / "input_backups"

    backup_manifest = backup_inputs(old_effect_model_path, old_semantic_model_path, backup_dir)

    effect_model = copy.deepcopy(load_effect_model(str(old_effect_model_path)))
    semantic_model = copy.deepcopy(load_semantic_model(str(old_semantic_model_path)))

    effect_updates = train_effect_model(effect_model, effect_rows)
    semantic_updates = train_semantic_model(semantic_model, semantic_rows)

    output_dir.mkdir(parents=True, exist_ok=True)
    effect_out = output_dir / "effect_inference_model.json"
    semantic_out = output_dir / "semantic_tag_model.json"
    write_json(effect_out, effect_model)
    write_json(semantic_out, semantic_model)

    summary = {
        "effect_train_csv": str(Path(args.effect_train_csv).resolve()),
        "semantic_train_csv": str(Path(args.semantic_train_csv).resolve()),
        "old_effect_model": str(old_effect_model_path.resolve()),
        "old_semantic_model": str(old_semantic_model_path.resolve()),
        "backup_manifest": backup_manifest,
        "rows": {
            "effect": len(effect_rows),
            "semantic": len(semantic_rows),
        },
        "effect_updates": effect_updates,
        "semantic_updates": semantic_updates,
        "outputs": {
            "effect_model": {"path": str(effect_out), "sha256": _sha256(effect_out)},
            "semantic_model": {"path": str(semantic_out), "sha256": _sha256(semantic_out)},
        },
    }
    write_json(summary_json, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
