#!/usr/bin/env python3
from __future__ import annotations

import tarfile
import time
from pathlib import Path

from .paths import BACKUP_ROOT


def create_snapshot(target_dir: Path, *, label: str, category: str) -> Path:
    target_dir = target_dir.resolve()
    if not target_dir.exists():
        raise FileNotFoundError(f"Cannot snapshot missing directory: {target_dir}")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = BACKUP_ROOT / category
    out_dir.mkdir(parents=True, exist_ok=True)
    archive_path = out_dir / f"{stamp}__{label}.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tar:
        tar.add(target_dir, arcname=target_dir.name)
    return archive_path
