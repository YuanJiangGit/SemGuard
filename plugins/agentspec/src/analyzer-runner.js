import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(THIS_DIR, "..");
const ANALYZER_PATH = path.resolve(PLUGIN_ROOT, "analyzer/agentspec_analyzer.py");
const VENV_PYTHON = path.resolve(PLUGIN_ROOT, "venv/bin/python3");
const PYTHON_DISCOVERY_CACHE = new Map();

function buildAnalyzerEnv(config) {
  const env = { ...process.env };
  if (config.agentSpecSrc) {
    env.AGENTSPEC_SRC = config.agentSpecSrc;
  }
  return env;
}

function pythonCandidates(config) {
  if (config.pythonBinary && config.pythonBinary !== "auto") {
    return [config.pythonBinary];
  }
  return [
    VENV_PYTHON,  // Prioritize bundled venv Python
    process.env.AGENTSPEC_PYTHON,
    "/tmp/agentspec-openclaw-py313/bin/python",
    "python3",
    "python",
    "/opt/homebrew/bin/python3",
    "/usr/local/bin/python3",
    "/usr/bin/python3",
  ].filter(Boolean);
}

function runAnalyzerSelfTest(pythonBinary, config) {
  return new Promise((resolve) => {
    const child = spawn(pythonBinary, [ANALYZER_PATH, "--self-test"], {
      stdio: ["ignore", "pipe", "pipe"],
      env: buildAnalyzerEnv(config),
    });
    const timeout = setTimeout(() => {
      child.kill("SIGKILL");
      resolve({ ok: false, error: `self-test timed out for ${pythonBinary}` });
    }, config.analyzerTimeoutMs);

    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (chunk) => {
      stdout += String(chunk);
    });
    child.stderr.on("data", (chunk) => {
      stderr += String(chunk);
    });
    child.on("error", (error) => {
      clearTimeout(timeout);
      resolve({ ok: false, error: `${pythonBinary}: ${error.message}` });
    });
    child.on("close", (code) => {
      clearTimeout(timeout);
      if (code !== 0) {
        resolve({ ok: false, error: `${pythonBinary}: ${stderr.trim() || `exited with code ${code}`}` });
        return;
      }
      try {
        const payload = JSON.parse(stdout);
        if (payload?.status === "ok" && payload?.decision?.action === "block") {
          resolve({ ok: true, pythonBinary });
          return;
        }
        resolve({ ok: false, error: `${pythonBinary}: self-test returned unexpected payload` });
      } catch (error) {
        resolve({
          ok: false,
          error: `${pythonBinary}: invalid self-test JSON (${error instanceof Error ? error.message : String(error)})`,
        });
      }
    });
  });
}

async function resolvePythonBinary(config) {
  const cacheKey = `${config.pythonBinary || "auto"}\n${config.agentSpecSrc || ""}`;
  if (PYTHON_DISCOVERY_CACHE.has(cacheKey)) {
    return PYTHON_DISCOVERY_CACHE.get(cacheKey);
  }

  const failures = [];
  for (const candidate of pythonCandidates(config)) {
    const result = await runAnalyzerSelfTest(candidate, config);
    if (result.ok) {
      PYTHON_DISCOVERY_CACHE.set(cacheKey, candidate);
      return candidate;
    }
    failures.push(result.error);
  }

  throw new Error(
    [
      "AgentSpec could not find a Python interpreter with the required analyzer dependencies.",
      "Install them with: python3 -m pip install -r ~/.openclaw/extensions/agentspec/requirements.txt",
      `Tried: ${failures.join(" | ")}`,
    ].join(" "),
  );
}

export function analyzeWithPython({ runtimeRequest, toolName, params, config, hookContext }) {
  return new Promise((resolve, reject) => {
    resolvePythonBinary(config)
      .then((pythonBinary) => {
        const child = spawn(pythonBinary, [ANALYZER_PATH], {
      stdio: ["pipe", "pipe", "pipe"],
      env: buildAnalyzerEnv(config),
    });

    const timeout = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new Error(`AgentSpec analyzer timed out after ${config.analyzerTimeoutMs}ms`));
    }, config.analyzerTimeoutMs);

    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (chunk) => {
      stdout += String(chunk);
    });
    child.stderr.on("data", (chunk) => {
      stderr += String(chunk);
    });
    child.on("error", (error) => {
      clearTimeout(timeout);
      reject(error);
    });
    child.on("close", (code) => {
      clearTimeout(timeout);
      if (code !== 0) {
        reject(new Error(stderr.trim() || `AgentSpec analyzer exited with code ${code}`));
        return;
      }
      try {
        resolve(JSON.parse(stdout));
      } catch (error) {
        reject(
          new Error(
            `AgentSpec analyzer returned invalid JSON: ${error instanceof Error ? error.message : String(error)}`,
          ),
        );
      }
    });

    child.stdin.end(
      JSON.stringify(
        runtimeRequest
          ? { runtime_request: runtimeRequest }
          : {
              tool_name: toolName,
              params,
              config,
              hook_context: hookContext || {},
            },
      ),
    );
      })
      .catch(reject);
  });
}
