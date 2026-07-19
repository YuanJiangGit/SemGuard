#!/usr/bin/env python3
from __future__ import annotations

import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROJECT_NAME = PROJECT_ROOT.name


def _default_data_root() -> Path:
    configured = os.environ.get("OC_EXPERIMENT_DATA_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / "experiment_archive" / PROJECT_NAME


EXPERIMENT_DATA_ROOT = _default_data_root()
RUNS_ROOT = EXPERIMENT_DATA_ROOT / "runs"
ANALYSIS_OUTPUTS_ROOT = EXPERIMENT_DATA_ROOT / "analysis_outputs"
BENCHMARK_WORKSPACES_ROOT = EXPERIMENT_DATA_ROOT / "benchmark_workspaces"
BACKUP_ROOT = EXPERIMENT_DATA_ROOT / "_snapshots"
RSYNC_MIRROR_ROOT = Path.home() / "experiment_archive_rsync" / PROJECT_NAME


def ensure_experiment_layout() -> None:
    for path in (RUNS_ROOT, ANALYSIS_OUTPUTS_ROOT, BENCHMARK_WORKSPACES_ROOT, BACKUP_ROOT):
        path.mkdir(parents=True, exist_ok=True)
