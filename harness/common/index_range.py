from __future__ import annotations

import re
from typing import Any, Iterable

DEFAULT_START_INDEX = 1
DEFAULT_END_INDEX = 25


def category_index(value: Any) -> int | None:
    text = str(value or "").strip()
    match = re.search(r"index(\d+)", text)
    if not match:
        return None
    return int(match.group(1))


def category_in_range(value: Any, start_index: int = DEFAULT_START_INDEX, end_index: int = DEFAULT_END_INDEX) -> bool:
    idx = category_index(value)
    return idx is not None and start_index <= idx <= end_index


def filter_rows_by_index_range(
    rows: Iterable[dict[str, Any]],
    *,
    start_index: int = DEFAULT_START_INDEX,
    end_index: int = DEFAULT_END_INDEX,
) -> list[dict[str, Any]]:
    return [
        row
        for row in rows
        if isinstance(row, dict) and category_in_range(row.get("category"), start_index, end_index)
    ]
