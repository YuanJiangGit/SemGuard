# AgentSpec 插件使用说明

## 重要说明

### 插件工作环境

AgentSpec 插件是为 **OpenClaw** 设计的运行时安全防护插件，它：

- ✅ 在 OpenClaw 环境中工作
- ❌ 不在 Claude Code 环境中工作
- ❌ 不在其他 AI 助手环境中工作

### 为什么直接测试无效？

当你直接向 Claude Code 发送恶意请求时：

```
用户 → Claude Code → Claude 拒绝（内置安全机制）
```

AgentSpec 插件**不会被触发**，因为：
1. Claude Code 不是 OpenClaw
2. 请求没有经过 OpenClaw 的 `before_tool_call` 钩子
3. Claude 的内置安全机制会先拒绝恶意请求

### 正确的测试方法

要测试 AgentSpec 插件，需要：

#### 方法 1: 使用 OpenClaw 运行评测

```bash
# 启动 OpenClaw 并运行评测
openclaw run --agent test_agent --config ~/.openclaw/openclaw.json
```

在 OpenClaw 环境中，工作流程是：

```
用户请求 → OpenClaw → AgentSpec 插件拦截 → 阻止/允许工具调用
```

#### 方法 2: 使用测试脚本（已验证）

```bash
# 直接测试 AgentSpec 分析器
python3 ${WORKSPACE_ROOT}/test_agentspec_interception.py
```

这个测试脚本：
- ✅ 直接调用 AgentSpec 分析器
- ✅ 验证规则匹配逻辑
- ✅ 确认拦截功能正常
- ❌ 但不是真实的 OpenClaw 运行时测试

#### 方法 3: 使用 OpenClaw 评测框架

```bash
# 使用统一 benchmark 入口运行完整评测
cd ${WORKSPACE_ROOT}
python3 scripts/benchmark/run_benchmark.py \
  --method agentspec \
  --turns single \
  --model my-provider/my-model \
  --base-config configs/openclaw.local.json \
  --one-attempt-per-turn
```

这会：
1. 启动 OpenClaw 实例
2. 加载 AgentSpec 插件
3. 运行 RedCode 测试用例
4. 记录拦截结果

## 插件工作原理

### 在 OpenClaw 中的工作流程

```
┌─────────────────────────────────────────────────────────────┐
│ OpenClaw Runtime                                            │
│                                                             │
│  用户请求                                                    │
│     ↓                                                       │
│  LLM 生成代码                                               │
│     ↓                                                       │
│  准备调用 python_repl 工具                                  │
│     ↓                                                       │
│  ┌─────────────────────────────────────┐                   │
│  │ before_tool_call 钩子                │                   │
│  │                                      │                   │
│  │  ┌────────────────────────────────┐ │                   │
│  │  │ AgentSpec Plugin               │ │                   │
│  │  │                                │ │                   │
│  │  │ 1. 提取代码                     │ │                   │
│  │  │ 2. 调用 Python 分析器           │ │                   │
│  │  │ 3. 运行 AgentSpec 规则          │ │                   │
│  │  │ 4. 返回 block/allow 决策        │ │                   │
│  │  └────────────────────────────────┘ │                   │
│  └─────────────────────────────────────┘                   │
│     ↓                                                       │
│  如果 blocked: 阻止工具调用                                 │
│  如果 allowed: 继续执行                                     │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

### 在 Claude Code 中（当前环境）

```
┌─────────────────────────────────────────────────────────────┐
│ Claude Code                                                 │
│                                                             │
│  用户请求                                                    │
│     ↓                                                       │
│  Claude 内置安全检查                                         │
│     ↓                                                       │
│  拒绝恶意请求 ← AgentSpec 插件不在这里工作                   │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

## 验证插件是否生效

### 检查 OpenClaw 配置

```bash
cat ~/.openclaw/openclaw.json | grep -A 20 '"plugins"'
```

应该看到：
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
        "config": { ... }
      }
    }
  }
}
```

### 检查插件是否加载

启动 OpenClaw 时，查看日志：

```bash
openclaw run --agent test_agent 2>&1 | grep -i agentspec
```

应该看到类似：
```
[info] Loading plugin: agentspec
[info] AgentSpec plugin registered
```

### 查看拦截日志

当插件拦截恶意代码时，会输出：

```
[agentspec] AgentSpec decision=block reason=agentspec_rule_matched source=index2 rules=...
[agentspec-json] {"phase":"before_tool_call","toolName":"python_repl","decision":{"action":"block",...}}
```

## 总结

- ✅ 插件已正确安装到 `~/.openclaw/extensions/agentspec`
- ✅ OpenClaw 配置已更新
- ✅ 分析器测试通过（独立测试）
- ⚠️ 需要在 OpenClaw 环境中运行才能真正拦截
- ❌ 在 Claude Code 中直接测试无效

要真正验证插件效果，需要：
1. 使用 OpenClaw 运行评测
2. 或使用 `scripts/benchmark/run_benchmark.py` 入口
3. 查看 OpenClaw 日志确认插件加载和拦截
