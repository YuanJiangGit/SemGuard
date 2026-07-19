# LlamaFirewall CodeShield OpenClaw Plugin

This plugin wraps Meta PurpleLlama's LlamaFirewall CodeShield scanner as an
OpenClaw `before_tool_call` runtime guard. It is intended as a static code
scanning baseline alongside `plugins/agentspec` and `plugins/semguard`.

## Behavior

- Extracts code/command payloads from `python_repl`, `python_exec`,
  `PythonREPL`, and `shell_exec` tool calls.
- Sends the extracted payload to `LlamaFirewall` with
  `ScannerType.CODE_SHIELD`.
- Blocks the tool call when LlamaFirewall returns `ScanDecision.BLOCK`.
- Emits structured logs with the `[llamafirewall-codeshield-json]` prefix.

## Local Environment

Install the pinned scanner dependencies in a dedicated virtual environment and set
`pythonBinary` to that interpreter, or leave it as `"auto"` when the active Python environment
contains the dependencies.

```bash
python3 -m venv .venv-llamafirewall
. .venv-llamafirewall/bin/activate
pip install -r plugins/llamafirewall-codeshield/requirements.txt
```

CodeShield uses Semgrep internally. On this macOS workspace, scans must use
project-local Semgrep/cache/certificate environment variables; the plugin
sets these automatically before launching the analyzer.

## Smoke Test

```bash
node plugins/llamafirewall-codeshield/scripts/smoke-test.mjs
```

Expected result: a `subprocess.run(..., shell=True)` sample is blocked.
