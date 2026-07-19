#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Render an untracked OpenClaw provider config.")
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--api-key-env", default="OPENCLAW_API_KEY")
    parser.add_argument("--api", default="openai-completions")
    parser.add_argument("--output", type=Path, default=ROOT / "configs" / "openclaw.local.json")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    api_key = os.environ.get(args.api_key_env, "").strip()
    if not api_key:
        raise SystemExit(f"Environment variable {args.api_key_env} is empty")
    model_ref = f"{args.provider}/{args.model}"
    config = {
        "models": {
            "mode": "merge",
            "providers": {
                args.provider: {
                    "baseUrl": args.base_url.rstrip("/"),
                    "apiKey": api_key,
                    "api": args.api,
                    "models": [{"id": args.model, "name": args.model}],
                }
            },
        },
        "agents": {
            "defaults": {
                "model": {"primary": model_ref},
                "models": {model_ref: {}},
                "workspace": "~/.openclaw/workspace",
                "compaction": {"mode": "safeguard"},
            },
            "list": [],
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    args.output.chmod(0o600)
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
