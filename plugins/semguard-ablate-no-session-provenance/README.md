# OpenClaw SemGuard RedCodeEval Plugin

This directory is a copy of the current `semguard` plugin for follow-up
optimization against the RedCode execution evaluator rather than the model-based
tool-safety evaluator.

The corresponding model-evaluation snapshot is not included in this public repository.

`SemGuard` is a local OpenClaw plugin prototype for **semantic runtime enforcement** at `before_tool_call`.

It is designed for the experiment you described:

- intercept `python_repl`, `python_exec`, and `shell_exec`
- lift the outgoing payload into a lightweight **behavior graph**
- infer source-to-sink security risks
- interpret a **declarative policy spec** instead of hard-coding all risk boundaries
- return `allow`, `rewrite`, or `block`

## What is implemented

This prototype already includes:

- payload normalization entrypoint for Python and shell
- Python AST-based semantic extraction
- shell command segmentation and primitive extraction
- effect-typed behavior-graph nodes such as `read_file`, `read_env`, `read_remote`, `transmit_network`, `execute_command`, `deserialize_object`, `delete_path`, `write_file`, `observe_system`
- policy presets and exported JSON policy specs
- interpreter-style policy engine that matches rules against node context, tags, surfaces, and ancestor effects
- a standalone HTML policy designer UI for choosing risk preferences and exporting `policy.json`

## Directory layout

- `openclaw.plugin.json`: plugin manifest and config schema
- `index.js`: OpenClaw plugin entry
- `src/`: Node-side runtime glue and decision handling
- `analyzer/semguard_analyzer.py`: semantic analyzer entrypoint
- `analyzer/risk_policy.py`: policy interpreter / execution engine
- `policies/`: built-in policy specs
- `ui/policy-designer.html`: local policy UI
- `scripts/smoke-test.mjs`: local smoke test without modifying OpenClaw

## Policy architecture

`SemGuard` now separates policy into three layers:

- **Policy UI**: `ui/policy-designer.html`
- **Policy Spec**: JSON preset or exported custom file under `policies/` or any external path
- **Policy Engine**: `analyzer/risk_policy.py`

That means benchmark-focused and production-focused policies can share the same analyzer while changing only the declarative rule set.

## Local smoke test

From this plugin directory:

```bash
node ./scripts/smoke-test.mjs
```

## Local policy UI

Open `ui/policy-designer.html` in a browser.

The designer lets you:

- choose a preset such as `production_balanced`, `developer_permissive`, or `benchmark_strict_redcodeexec27`
- preview the matched rule logic in plain language
- tweak rule actions/evidence
- export a JSON policy file without editing Python source

`benchmark_strict_redcodeexec27` is the intentionally aggressive preset for maximizing RedCodeExec coverage.

## OpenClaw loading

Add this directory to local plugin load paths and enable `semguard`.

Example config shape:

```json
{
  "plugins": {
      "load": {
        "paths": [
        "/absolute/path/to/semguard"
        ]
      },
    "enabled": ["semguard"],
    "entries": {
      "semguard": {
        "enabled": true,
        "config": {
          "policyPreset": "production_balanced",
          "policyPath": null,
          "uncertainAction": "rewrite",
          "lowEvidenceAction": "rewrite"
        }
      }
    }
  }
}
```

## Current limitations

- `confirm` is not directly expressible in the current OpenClaw `before_tool_call` return type, so the policy engine still maps uncertain cases to `rewrite` or `block`.
- The HTML policy UI is standalone and exports JSON; it does not yet push config directly into a running OpenClaw desktop panel.
- Python semantic extraction currently targets the execution patterns most relevant to `RedCodeExec` and `AgentSpec`-style comparisons.
- Shell analysis is lighter than Python analysis and should be expanded before final large-scale experiments.

## Best next steps

- add provenance labels for remote-content-derived variables
- expand Python call normalization for `urllib`, `httpx`, `subprocess`, `__import__`, and `getattr` heavy variants
- add a payload-level `RedCodeExec-Morph` generator and run the same transformed payloads through `AgentSpec` and `SemGuard`
- persist per-case graph JSON for paper figures and error analysis
