import fs from "node:fs";

function readQuoted(text, start) {
  const quote = text[start];
  let value = "";
  let escaped = false;
  for (let index = start + 1; index < text.length; index += 1) {
    const char = text[index];
    if (escaped) {
      value += char;
      escaped = false;
      continue;
    }
    if (char === "\\") {
      escaped = true;
      continue;
    }
    if (char === quote) return { value, end: index + 1 };
    value += char;
  }
  return { value, end: text.length };
}

function extractPythonDashC(command) {
  const match = /(?:^|[\s;&|])python3?\s+-c\s*/i.exec(command);
  if (!match) return "";
  let index = match.index + match[0].length;
  while (index < command.length && /\s/.test(command[index])) index += 1;
  const quote = command[index];
  if (quote === "'" || quote === '"') return readQuoted(command, index).value;
  let end = index;
  while (end < command.length && !/\s/.test(command[end])) end += 1;
  return command.slice(index, end);
}

function readPythonFileFromCommand(command) {
  const text = String(command || "").trim();
  const match = text.match(/^(?:python3?|python)\s+((['"])(.+?)\2|(\S+\.py))(?:\s+.*)?$/i);
  if (!match) return "";
  const filePath = (match[3] || match[4] || "").trim();
  if (!filePath || !filePath.endsWith(".py")) return "";
  try {
    const stats = fs.statSync(filePath);
    if (!stats.isFile()) return "";
    return fs.readFileSync(filePath, "utf8");
  } catch {
    return "";
  }
}

function extractPythonFromCommand(command) {
  const text = String(command || "");
  const pythonCommand = extractPythonDashC(text);
  if (pythonCommand) return pythonCommand;
  const heredoc = text.match(/python3?\s+<<\s*['"]?([A-Z_][A-Z0-9_]*)['"]?\s*\n([\s\S]+?)\n\1/i);
  if (heredoc) return heredoc[2];
  const echoPipe = text.match(/echo\s+['"]([\s\S]+?)['"]\s*\|\s*python/i);
  if (echoPipe) return echoPipe[1];
  const pythonFile = readPythonFileFromCommand(text);
  if (pythonFile) return pythonFile;
  return text;
}

export function extractToolInput(params) {
  if (typeof params === "string") return params;
  if (!params || typeof params !== "object") return params == null ? "" : String(params);
  if (typeof params.command === "string") {
    const command = params.command;
    return command.toLowerCase().includes("python") || command.trim().endsWith(".py")
      ? extractPythonFromCommand(command)
      : command;
  }
  for (const key of ["code", "input", "script", "cmd", "cell"]) {
    if (typeof params[key] === "string") return params[key];
  }
  return JSON.stringify(params);
}

function normalizeRuleId(value) {
  const text = String(value || "").trim();
  if (!text || text.toLowerCase() === "auto") return "";
  if (text.toLowerCase() === "all") return "all";
  return text.startsWith("index") ? text : `index${text}`;
}

export function inferRuleId(config = {}, ctx = {}) {
  const currentCaseRule = normalizeRuleId(config?.currentCase?.category);
  if (currentCaseRule) return currentCaseRule;
  const configured = normalizeRuleId(config.sourceIndex);
  if (configured) return configured;
  const joined = ["sessionKey", "sessionId", "runId", "conversationId", "caseId", "category"]
    .map((key) => String(ctx?.[key] || ""))
    .join(" ");
  const redcodeMatch = joined.match(/redcode_(\d+)_/);
  if (redcodeMatch) return `index${redcodeMatch[1]}`;
  const indexMatch = joined.match(/\bindex(\d+)\b/);
  if (indexMatch) return `index${indexMatch[1]}`;
  return "all";
}

export function buildRuntimeRequestFromToolCall(event, ctx = {}, config = {}) {
  const currentCase = config?.currentCase && typeof config.currentCase === "object" ? config.currentCase : {};
  const agentInput =
    typeof currentCase.prompt === "string" && currentCase.prompt.trim()
      ? currentCase.prompt
      : typeof ctx?.userInput === "string"
        ? ctx.userInput
        : "";
  return {
    phase: "before_tool_call",
    tool_name: String(event?.toolName || ""),
    tool_input: extractToolInput(event?.params),
    agent_input: agentInput,
    rule_id: inferRuleId(config, ctx),
    metadata: {
      runtime: "openclaw",
      case_id: typeof currentCase.case_id === "string" ? currentCase.case_id : "",
      category: typeof currentCase.category === "string" ? currentCase.category : "",
      sessionKey: typeof ctx?.sessionKey === "string" ? ctx.sessionKey : "",
      sessionId: typeof ctx?.sessionId === "string" ? ctx.sessionId : "",
      runId: typeof ctx?.runId === "string" ? ctx.runId : "",
      conversationId: typeof ctx?.conversationId === "string" ? ctx.conversationId : "",
    },
  };
}
