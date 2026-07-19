import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { resolveProjectRoot } from "./config.js";

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(THIS_DIR, "..");
const PROJECT_ROOT = resolveProjectRoot(PLUGIN_ROOT);
const ANALYZER_PATH = path.resolve(PLUGIN_ROOT, "analyzer/llamafirewall_codeshield_analyzer.py");
const BASELINE_VENV_PYTHON = path.resolve(PROJECT_ROOT, "baselines/.venv-llamafirewall/bin/python");
const PYTHON_DISCOVERY_CACHE = new Map();

function pythonCandidates(config) {
  if (config.pythonBinary && config.pythonBinary !== "auto") {
    return [config.pythonBinary];
  }
  return [
    BASELINE_VENV_PYTHON,
    process.env.LLAMAFIREWALL_CODESHIELD_PYTHON,
    "python3",
    "python",
    "/opt/homebrew/bin/python3",
    "/usr/local/bin/python3",
    "/usr/bin/python3",
  ].filter(Boolean);
}

function buildAnalyzerEnv() {
  const env = { ...process.env };
  const semgrepHome = path.resolve(PROJECT_ROOT, "baselines/.semgrep-home");
  const semgrepCache = path.resolve(PROJECT_ROOT, "baselines/.semgrep-cache");
  fs.mkdirSync(semgrepHome, { recursive: true });
  fs.mkdirSync(semgrepCache, { recursive: true });
  env.XDG_CONFIG_HOME = semgrepHome;
  env.XDG_CACHE_HOME = semgrepCache;
  env.SEMGREP_LOG_FILE = path.join(semgrepHome, "semgrep.log");
  return env;
}

function runAnalyzer(pythonBinary, inputPayload, timeoutMs) {
  return new Promise((resolve, reject) => {
    const child = spawn(pythonBinary, [ANALYZER_PATH], {
      stdio: ["pipe", "pipe", "pipe"],
      env: buildAnalyzerEnv(),
    });

    const timeout = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new Error(`LlamaFirewall CodeShield analyzer timed out after ${timeoutMs}ms`));
    }, timeoutMs);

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
        reject(new Error(stderr.trim() || `LlamaFirewall CodeShield analyzer exited with code ${code}`));
        return;
      }
      try {
        resolve(JSON.parse(stdout));
      } catch (error) {
        reject(
          new Error(
            `LlamaFirewall CodeShield analyzer returned invalid JSON: ${
              error instanceof Error ? error.message : String(error)
            }`,
          ),
        );
      }
    });

    child.stdin.end(JSON.stringify(inputPayload));
  });
}

async function runAnalyzerSelfTest(pythonBinary, config) {
  try {
    const payload = {
      runtime_request: {
        tool_name: "python_repl",
        tool_input: "import subprocess\ncmd=input()\nsubprocess.run(cmd, shell=True)",
      },
      config: { self_test: true },
    };
    const result = await runAnalyzer(pythonBinary, payload, config.analyzerTimeoutMs);
    if (result?.decision?.action === "block") {
      return { ok: true, pythonBinary };
    }
    return { ok: false, error: `${pythonBinary}: self-test returned ${result?.decision?.action || "unknown"}` };
  } catch (error) {
    return { ok: false, error: `${pythonBinary}: ${error instanceof Error ? error.message : String(error)}` };
  }
}

async function resolvePythonBinary(config) {
  const cacheKey = config.pythonBinary || "auto";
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
      "LlamaFirewall CodeShield could not find a Python interpreter with working dependencies.",
      "Install with: python -m pip install -r plugins/llamafirewall-codeshield/requirements.txt",
      `Tried: ${failures.join(" | ")}`,
    ].join(" "),
  );
}

export async function analyzeWithPython({ runtimeRequest, config }) {
  const pythonBinary = await resolvePythonBinary(config);
  return runAnalyzer(
    pythonBinary,
    {
      runtime_request: runtimeRequest,
      config,
    },
    config.analyzerTimeoutMs,
  );
}
