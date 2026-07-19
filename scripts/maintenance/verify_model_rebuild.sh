#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="${TMPDIR:-/tmp}/semguard-model-rebuild-check"
DATA="$ROOT/plugins/semguard/training/per_index_nb_prediction_v3_20260515"

python3 "$ROOT/plugins/semguard/training/code/train_full_nb_from_per_index_label_set.py" \
  --per-index-dir "$DATA" \
  --label-set-json "$DATA/nb_label_sets_safe_v2_20260516.json" \
  --output-dir "$OUT" >/dev/null

cmp "$OUT/effect_inference_model.json" "$ROOT/plugins/semguard/analyzer/artifacts/effect_inference_model.json"
cmp "$OUT/semantic_tag_model.json" "$ROOT/plugins/semguard/analyzer/artifacts/semantic_tag_model.json"
echo "NB model rebuild matches committed runtime artifacts."
