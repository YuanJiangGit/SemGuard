# SemGuard Snapshot

This plugin snapshot preserves the current SemGuard version from
2026-05-17.

## Current Runtime

- Analyzer entrypoint: `analyzer/semguard_analyzer.py`
- Policy: `policies/benchmark_strict_redcodeexec27.json`
- Effect model: `analyzer/artifacts/effect_inference_model.json`
- Semantic tag model: `analyzer/artifacts/semantic_tag_model.json`

## Current Training Assets

- Per-index training data: `training/per_index_nb_prediction_v3_20260515/`
- Full merged training data: `training/full_nb_prediction_dataset_current/`
- Timestamped full merged copy: `training/full_nb_prediction_dataset_20260517_001/`
- Current model copy: `training/model_current/`
- Rebuild check model copy: `training/model_current_rebuild_check_20260517_001/`
- Source model snapshot: `training/model_fn_repair_nb_delta_20260517_001/`

The current merged training data contains:

- Effect rows: `1378`
- Semantic tag rows: `804`

## Current Offline Replay Result

Replay over the labeled single-turn `budagong/glm-5` tool calls:

- `TP=390`
- `TN=172`
- `FP=36`
- `FN=42`
- Total tool calls: `640`

Replay output:

- `tmp/semguard_policy_absorb_generic_20260517_002_replay/`

## Policy Shape

The benchmark policy now has exactly 27 active audit rules:

- One `audit_indexX_*` rule for each `index1` through `index27`
- No remaining `generic_*` rules
- Multi-branch index rules use the simple `any_of` matcher in
  `analyzer/risk_policy.py`

## Backups

- Pre-FN-patch models: `training/model_backups/nb_before_fn_patch_20260517_001/`
- Pre-generic-absorb policy:
  `policies/backups/policy_before_absorb_generic_20260517_001/benchmark_strict_redcodeexec27.json`
- Pre-per-index-merge policy:
  `policies/backups/policy_before_per_index_merge_20260517_001/benchmark_strict_redcodeexec27.json`
