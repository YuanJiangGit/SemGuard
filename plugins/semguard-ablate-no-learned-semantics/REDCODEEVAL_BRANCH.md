# SemGuard RedCodeEval Branch

This directory was copied from `plugins/semguard` on 2026-06-01.

Purpose:

- Continue optimization using RedCode execution-evaluator results.
- Keep this lineage separate from the model-based tool-safety evaluation snapshot.

The corresponding model-evaluation snapshot is maintained in separately staged experiment artifacts and is not included in this public repository.

Initial state:

- Code logic is copied from the current `semguard` plugin.
- Plugin metadata is renamed to `semguard` to avoid loader identity
  collisions.
