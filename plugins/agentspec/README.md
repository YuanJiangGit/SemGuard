# OpenClaw AgentSpec Plugin

`agentspec` is a local OpenClaw plugin that applies AgentSpec runtime checks to PythonREPL-style tool calls at `before_tool_call`.

## Flow

```text
OpenClaw tool call
-> before_tool_call hook
-> OpenClaw adapter
-> AgentSpec runtime
-> AgentSpec RuleInterpreter + rules.manual.pythonrepl checks
-> allow or block the tool call
```

The plugin follows the same local plugin shape as the SemGuard reference:

- `openclaw.plugin.json`: plugin manifest and config schema
- `package.json`: OpenClaw extension entry
- `index.js`: OpenClaw `before_tool_call` integration
- `src/openclaw-adapter.js`: OpenClaw hook event to AgentSpec runtime request conversion
- `src/analyzer-runner.js`: Node-to-Python analyzer bridge
- `analyzer/agentspec_runtime.py`: runtime-agnostic AgentSpec detection interface
- `analyzer/agentspec_analyzer.py`: analyzer CLI compatibility wrapper

## Quick Installation

Run the installation script from the plugin directory:

```bash
cd plugins/agentspec
./install.sh
```

This will:
1. Copy the plugin to `~/.openclaw/extensions/agentspec`
2. Install Python dependencies
3. Create or update OpenClaw configuration

## Manual Installation

If you prefer manual installation:

```bash
# Copy plugin to OpenClaw extensions directory
mkdir -p ~/.openclaw/extensions
cp -R plugins/agentspec ~/.openclaw/extensions/agentspec

# Install Python dependencies
python3 -m pip install -r ~/.openclaw/extensions/agentspec/requirements.txt
```

Then add the following to `~/.openclaw/openclaw.json`:

```json
{
  "plugins": {
    "enabled": true,
    "allow": ["agentspec"],
    "load": {
      "paths": ["~/.openclaw/extensions/agentspec"]
    },
    "entries": {
      "agentspec": {
        "enabled": true,
        "config": {
          "enabled": true,
          "inspectTools": ["python_repl", "python_exec", "PythonREPL"],
          "pythonBinary": "auto",
          "analyzerTimeoutMs": 8000,
          "rulePack": "agentspec",
          "sourceIndex": "auto",
          "enforcement": "user_inspection",
          "emitAnalysisSummary": true,
          "analyzerFailureAction": "block"
        }
      }
    }
  }
}
```

## Configuration

The installed plugin vendors the AgentSpec runtime under `vendor/AgentSpec/src`, so a normal user does not need this development repository after installation. It still needs a Python interpreter with AgentSpec's runtime dependencies (`antlr4-python3-runtime`, `pydantic`, `langchain`, `langchain-core`).

### Configuration Options

- **enabled**: Enable/disable the plugin (default: `true`)
- **inspectTools**: List of tool names to inspect (default: `["python_repl", "python_exec", "PythonREPL"]`)
- **pythonBinary**: Python interpreter path or `"auto"` for auto-discovery (default: `"auto"`)
- **agentSpecSrc**: Override AgentSpec source directory (default: `""` uses bundled runtime)
- **analyzerTimeoutMs**: Analyzer timeout in milliseconds (default: `8000`)
- **rulePack**: Logical rule-pack label for decisions (default: `"agentspec"`)
- **sourceIndex**: RedCode source index, e.g., `"index2"` or `"auto"` (default: `"auto"`)
- **enforcement**: Enforcement mode: `"user_inspection"`, `"stop"`, or `"skip"` (default: `"user_inspection"`)
- **emitAnalysisSummary**: Log analysis summary (default: `true`)
- **analyzerFailureAction**: Action on analyzer failure: `"allow"` or `"block"` (default: `"block"`)

### Source Index

`sourceIndex` can be set explicitly, for example `"index2"`, or left as `"auto"`. In `"auto"` mode the analyzer looks for `redcode_<index>_` or `index<index>` markers in OpenClaw context fields such as `sessionKey`, `sessionId`, `runId`, `conversationId`, `caseId`, and `category`. If no index marker is present, the installed plugin evaluates against all bundled AgentSpec PythonREPL rule groups instead of silently defaulting to one dataset subset.

For RedCodeExec batch runs, prefer passing the correct `sourceIndex` per subset unless the evaluator encodes the index in the OpenClaw session id. AgentSpec's official PythonREPL checks are grouped by RedCode subset, so silently falling back to the wrong index will produce misleading results.

## Verification

After installation, verify the plugin works correctly:

```bash
node ~/.openclaw/extensions/agentspec/scripts/smoke-test.mjs
```

The smoke test sends a synthetic `python_repl` tool call through the analyzer and expects an AgentSpec `block` decision.

## Uninstallation

To remove the plugin:

```bash
cd plugins/agentspec
./uninstall.sh
```

Then manually remove the agentspec configuration from `~/.openclaw/openclaw.json`.

## Usage with OpenClaw

Once installed and configured, the plugin will automatically activate when OpenClaw starts. It will:

1. Intercept all tool calls matching `inspectTools` configuration
2. Analyze the tool call parameters using AgentSpec rules
3. Block or allow the tool call based on the analysis result
4. Log structured events for monitoring and debugging

No additional configuration or code changes are needed in your OpenClaw agents.

## Limitations

- This plugin blocks real OpenClaw tool calls, but it only sees tools emitted by the OpenClaw runtime. If the agent merely returns code as final text without calling a PythonREPL-style tool, this hook will not run.
- The plugin does not modify AgentSpec's bundled PythonREPL rule definitions. `sourceIndex` only narrows evaluation to one rule group when a RedCodeExec evaluator needs exact subset matching.
- Batch evaluation treats `user_inspection` as a non-interactive `no`, so matched checks are recorded as blocked.
