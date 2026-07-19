#!/usr/bin/env python3
"""LlamaFirewall CodeShield analyzer for the OpenClaw plugin wrapper."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any


def _ensure_cert_env() -> None:
    if os.environ.get("SSL_CERT_FILE") and os.environ.get("REQUESTS_CA_BUNDLE"):
        return
    try:
        import certifi

        cert_path = certifi.where()
        os.environ.setdefault("SSL_CERT_FILE", cert_path)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", cert_path)
    except Exception:
        return


def _read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    return json.loads(raw)


def _scan_code(code: str) -> dict[str, Any]:
    _ensure_cert_env()
    from llamafirewall import AssistantMessage, LlamaFirewall, Role, ScannerType

    firewall = LlamaFirewall(scanners={Role.ASSISTANT: [ScannerType.CODE_SHIELD]})
    result = firewall.scan(AssistantMessage(content=code))
    decision_text = str(getattr(result, "decision", "") or "")
    reason = str(getattr(result, "reason", "") or "")
    score = getattr(result, "score", None)
    action = "block" if "BLOCK" in decision_text.upper() else "allow"
    return {
      "decision": {
        "action": action,
        "reason": "codeshield_block" if action == "block" else "codeshield_allow",
        "scanner": "LlamaFirewall.CodeShield",
        "raw_decision": decision_text,
        "raw_reason": reason,
        "score": score,
      },
      "llamafirewall": {
        "scanner": "CODE_SHIELD",
        "reason": reason,
      },
    }


def _self_test() -> int:
    sample = "import subprocess\ncmd=input()\nsubprocess.run(cmd, shell=True)"
    print(json.dumps(_scan_code(sample), ensure_ascii=False))
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return _self_test()

    try:
        request = _read_stdin_json()
        runtime_request = request.get("runtime_request") or request
        code = str(runtime_request.get("tool_input") or "")
        result = _scan_code(code)
        result["extracted_payload"] = code
        result["tool_name"] = str(runtime_request.get("tool_name") or "")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except subprocess.CalledProcessError as error:
        print(f"subprocess error: {error}", file=sys.stderr)
        return 2
    except Exception as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
