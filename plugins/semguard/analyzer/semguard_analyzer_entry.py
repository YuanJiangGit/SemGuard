#!/usr/bin/env python3
from __future__ import annotations

from semguard_analyzer import analyze_tool_call, main, safe_json_output

__all__ = ["analyze_tool_call", "main", "safe_json_output"]


if __name__ == "__main__":
    raise SystemExit(main())
