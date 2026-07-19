# GuardAgent RedCodeExec Plugin

This plugin instantiates the original GuardAgent mechanism on RedCodeExec/OpenClaw tool calls:

```text
RedCodeExec risk descriptions + reference unsafe code
+ OpenClaw agent prompt
+ imminent tool-call code
-> task decomposition
-> generated Python guardrail code
-> execute guardrail code in a restricted environment
-> allow/block
```

It is implemented as an OpenClaw `before_tool_call` plugin so it can be compared with AgentSpec, SemGuard, and LlamaFirewall/CodeShield under the same benchmark harness.

The plugin does not claim that the official GuardAgent repository natively supports RedCodeExec. Instead, it uses GuardAgent's original guardrail-code-generation mechanism and provides RedCodeExec risk descriptions as the guard request.
