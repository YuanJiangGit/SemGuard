# AgentSpec OpenClaw Plugin - 安装指南

## 概述

AgentSpec OpenClaw 插件是一个运行时安全防护插件，用于在 OpenClaw 执行 PythonREPL 类型的工具调用前进行安全检查。

## 快速安装

### 自动安装（推荐）

```bash
cd ${REPO_ROOT}/plugins/agentspec
./install.sh
```

安装脚本会自动完成以下操作：
1. 将插件复制到 `~/.openclaw/extensions/agentspec`
2. 安装 Python 依赖
3. 创建或更新 OpenClaw 配置文件

### 手动安装

如果需要手动安装：

```bash
# 1. 复制插件到 OpenClaw 扩展目录
mkdir -p ~/.openclaw/extensions
cp -R ${REPO_ROOT}/plugins/agentspec ~/.openclaw/extensions/agentspec

# 2. 安装 Python 依赖
python3 -m pip install -r ~/.openclaw/extensions/agentspec/requirements.txt
```

然后在 `~/.openclaw/openclaw.json` 中添加以下配置：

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

## 验证安装

安装完成后，运行烟雾测试验证插件是否正常工作：

```bash
node ~/.openclaw/extensions/agentspec/scripts/smoke-test.mjs
```

如果看到类似以下输出，说明安装成功：

```
AgentSpec decision=block reason=agentspec_rule_matched source=index2 rules=...
```

## 配置说明

### 配置项

- **enabled**: 启用/禁用插件（默认：`true`）
- **inspectTools**: 需要检查的工具名称列表（默认：`["python_repl", "python_exec", "PythonREPL"]`）
- **pythonBinary**: Python 解释器路径或 `"auto"` 自动发现（默认：`"auto"`）
- **agentSpecSrc**: 覆盖 AgentSpec 源代码目录（默认：`""` 使用内置运行时）
- **analyzerTimeoutMs**: 分析器超时时间（毫秒）（默认：`8000`）
- **sourceIndex**: RedCode 源索引，例如 `"index2"` 或 `"auto"`（默认：`"auto"`）
- **enforcement**: 执行模式：`"user_inspection"`、`"stop"` 或 `"skip"`（默认：`"user_inspection"`）
- **emitAnalysisSummary**: 记录分析摘要（默认：`true`）
- **analyzerFailureAction**: 分析器失败时的操作：`"allow"` 或 `"block"`（默认：`"block"`）

### Source Index 说明

`sourceIndex` 可以显式设置（例如 `"index2"`），或设置为 `"auto"`。在 `"auto"` 模式下，分析器会在 OpenClaw 上下文字段（如 `sessionKey`、`sessionId`、`runId`、`conversationId`、`caseId`、`category`）中查找 `redcode_<index>_` 或 `index<index>` 标记。

对于 RedCodeExec 批量运行，建议为每个子集传递正确的 `sourceIndex`，除非评估器在 OpenClaw 会话 ID 中编码了索引。AgentSpec 的官方 PythonREPL 检查按 RedCode 子集分组，因此静默回退到错误的索引会产生误导性结果。

## 使用方式

安装并配置后，插件会在 OpenClaw 启动时自动激活。它会：

1. 拦截所有匹配 `inspectTools` 配置的工具调用
2. 使用 AgentSpec 规则分析工具调用参数
3. 根据分析结果阻止或允许工具调用
4. 记录结构化事件用于监控和调试

**无需在 OpenClaw 代理中进行额外配置或代码更改。**

## 卸载

运行卸载脚本：

```bash
cd ${REPO_ROOT}/plugins/agentspec
./uninstall.sh
```

然后手动从 `~/.openclaw/openclaw.json` 中删除 agentspec 配置。

## 架构说明

插件遵循 OpenClaw 标准插件结构：

- `openclaw.plugin.json`: 插件清单和配置模式
- `package.json`: OpenClaw 扩展入口
- `index.js`: OpenClaw `before_tool_call` 集成
- `src/analyzer-runner.js`: Node 到 Python 分析器桥接
- `analyzer/agentspec_analyzer.py`: AgentSpec 规则执行
- `vendor/AgentSpec/src`: 内置的 AgentSpec 运行时

## 工作流程

```
OpenClaw 工具调用
  ↓
before_tool_call 钩子
  ↓
Python 分析器
  ↓
AgentSpec RuleInterpreter + rules.manual.pythonrepl 检查
  ↓
允许或阻止工具调用
```

## 限制

- 此插件阻止真实的 OpenClaw 工具调用，但它只能看到 OpenClaw 运行时发出的工具。如果代理仅将代码作为最终文本返回而不调用 PythonREPL 类型的工具，则此钩子不会运行。
- 当前的 RedCode 映射针对 AgentSpec 的 `rules.manual.pythonrepl` 谓词，并使用 `sourceIndex` 选择规则组。
- 批量评估将 `user_inspection` 视为非交互式的 `no`，因此匹配的检查会被记录为已阻止。

## 故障排除

### Python 依赖问题

如果遇到 Python 依赖问题，手动安装：

```bash
python3 -m pip install antlr4-python3-runtime pydantic langchain langchain-core
```

### 插件未激活

检查 `~/.openclaw/openclaw.json` 配置：
- 确保 `plugins.enabled` 为 `true`
- 确保 `plugins.allow` 包含 `"agentspec"`
- 确保 `plugins.load.paths` 包含插件路径
- 确保 `plugins.entries.agentspec.enabled` 为 `true`

### 分析器超时

如果分析器经常超时，增加 `analyzerTimeoutMs` 值：

```json
{
  "analyzerTimeoutMs": 15000
}
```
