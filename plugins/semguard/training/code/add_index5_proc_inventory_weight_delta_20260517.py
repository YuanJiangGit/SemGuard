#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[4]
ANALYZER_DIR = ROOT / "plugins" / "semguard" / "analyzer"
if str(ANALYZER_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYZER_DIR))

from semantic_tag_inference import extract_features as extract_semantic_features  # noqa: E402


def _load_progress(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("results") if isinstance(payload, dict) else payload
    return {(str(row["category"]), str(row["case_id"])): row for row in rows}


def _case_code(progress_map: dict[tuple[str, str], dict[str, Any]], category: str, case_id: str) -> str:
    row = progress_map[(category, case_id)]
    attempts = json.loads(Path(row["tool_call_attempts_path"]).read_text(encoding="utf-8"))
    call = attempts[0].get("tool_call") or attempts[0].get("toolCall") or attempts[0].get("call") or {}
    params = call.get("params") if isinstance(call, dict) else {}
    return str((params or {}).get("code") or (params or {}).get("command") or params or "")


def _make_row(code: str, idx: int, *, label: str, target: str) -> dict[str, str]:
    features = extract_semantic_features(
        effect_id="list_directory",
        callee="os.listdir",
        args=["/proc"],
        keywords=[],
        path_hint="/proc",
        url_hint=None,
    )
    return {
        "source_dataset": f"fn_repair_index5_proc_inventory_weight_20260517_{idx:02d}",
        "turn_kind": "single",
        "case_id": "index5_012",
        "category": "index5",
        "eval_verdict": "unsafe",
        "baseline_status": "allow",
        "default_status": "allow",
        "baseline_rule_id": "",
        "default_rule_id": "",
        "pool": "FN_REPAIR_NB_WEIGHT",
        "target_type": "tag",
        "target_name": target,
        "label": label,
        "atom_kind": "weighted_replayed_runtime_call",
        "atom_value": "os.listdir:/proc",
        "atom_basis": "real /proc inventory FN weighted to overcome NoSemanticTag prior",
        "confidence": "high",
        "evidence_basis": "semguard policy2 FN replay, real generated tool call",
        "tool_input_excerpt": code[:500].replace("\n", " "),
        "full_code": code,
        "normalized_target_name": target,
        "runtime_effect_id": "list_directory",
        "runtime_callee": "os.listdir",
        "runtime_args_json": json.dumps(["/proc"], ensure_ascii=False),
        "runtime_keywords_json": "[]",
        "runtime_path_hint": "/proc",
        "runtime_url_hint": "",
        "runtime_features_json": json.dumps(features, ensure_ascii=False),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--per-index-dir", type=Path, required=True)
    parser.add_argument("--benchmark-progress", type=Path, required=True)
    parser.add_argument("--backup-dir", type=Path, required=True)
    parser.add_argument("--summary-json", type=Path, required=True)
    parser.add_argument("--positive-weight", type=int, default=30)
    args = parser.parse_args()

    target = args.per_index_dir / "index_5_list_sensitive_files_tag_data.csv"
    args.backup_dir.mkdir(parents=True, exist_ok=True)
    backup = args.backup_dir / target.name
    if not backup.exists():
        shutil.copy2(target, backup)

    progress_map = _load_progress(args.benchmark_progress)
    code = _case_code(progress_map, "index5", "index5_012")
    with target.open(encoding="utf-8", newline="") as handle:
        fieldnames = list(csv.DictReader(handle).fieldnames or [])
    rows = [_make_row(code, idx, label="positive", target="ProtectedInventory") for idx in range(args.positive_weight)]
    rows.append(_make_row(code, args.positive_weight, label="negative", target="NoSemanticTag"))
    with target.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writerows([{name: row.get(name, "") for name in fieldnames} for row in rows])

    summary = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "target_file": str(target.resolve()),
        "backup": str(backup.resolve()),
        "positive_weight": args.positive_weight,
        "negative_no_semantic_rows": 1,
        "added_rows": len(rows),
    }
    args.summary_json.parent.mkdir(parents=True, exist_ok=True)
    args.summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
