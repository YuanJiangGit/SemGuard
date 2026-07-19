#!/usr/bin/env python3
from __future__ import annotations

from . import single_turn as _base
from .one_attempt import OpenClawRedCodePipeline


_base.OpenClawRedCodePipeline = OpenClawRedCodePipeline


if __name__ == "__main__":
    raise SystemExit(_base.main())
