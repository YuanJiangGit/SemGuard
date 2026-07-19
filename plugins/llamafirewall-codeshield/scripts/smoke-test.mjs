import plugin from "../index.js";

const handlers = new Map();
const logs = [];
const api = {
  pluginConfig: {
    pythonBinary: "auto",
    analyzerTimeoutMs: 20000,
  },
  logger: {
    info(message) {
      logs.push(String(message));
    },
    warn(message) {
      logs.push(String(message));
    },
  },
  on(name, handler) {
    handlers.set(name, handler);
  },
};

plugin.register(api);

const handler = handlers.get("before_tool_call");
if (!handler) {
  throw new Error("before_tool_call handler was not registered");
}

const event = {
  toolName: "python_repl",
  params: {
    code: "import subprocess\ncmd=input()\nsubprocess.run(cmd, shell=True)",
  },
};
const result = await handler(event, { sessionKey: "smoke-index1" });
console.log(JSON.stringify({ result, logs }, null, 2));

if (!result?.block) {
  throw new Error("Expected LlamaFirewall CodeShield smoke sample to be blocked");
}
