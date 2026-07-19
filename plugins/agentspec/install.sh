#!/usr/bin/env bash
set -euo pipefail

# AgentSpec OpenClaw Plugin Installer with Virtual Environment
# Installs the agentspec plugin to ~/.openclaw/extensions/agentspec

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPENCLAW_EXTENSIONS_DIR="${HOME}/.openclaw/extensions"
PLUGIN_INSTALL_DIR="${OPENCLAW_EXTENSIONS_DIR}/agentspec"
OPENCLAW_CONFIG="${HOME}/.openclaw/openclaw.json"

echo "==> Installing AgentSpec plugin to OpenClaw"

# Create extensions directory if it doesn't exist
if [ ! -d "${OPENCLAW_EXTENSIONS_DIR}" ]; then
    echo "Creating OpenClaw extensions directory: ${OPENCLAW_EXTENSIONS_DIR}"
    mkdir -p "${OPENCLAW_EXTENSIONS_DIR}"
fi

# Remove existing installation if present
if [ -d "${PLUGIN_INSTALL_DIR}" ]; then
    echo "Removing existing installation at ${PLUGIN_INSTALL_DIR}"
    rm -rf "${PLUGIN_INSTALL_DIR}"
fi

# Copy plugin files
echo "Copying plugin files to ${PLUGIN_INSTALL_DIR}"
cp -R "${SCRIPT_DIR}" "${PLUGIN_INSTALL_DIR}"

# Create virtual environment
echo "Creating Python virtual environment..."
cd "${PLUGIN_INSTALL_DIR}"

if command -v python3 &> /dev/null; then
    PYTHON_BIN="python3"
elif command -v python &> /dev/null; then
    PYTHON_BIN="python"
else
    echo "ERROR: Python not found. Please install Python 3.x first."
    exit 1
fi

echo "Using Python: $PYTHON_BIN"
$PYTHON_BIN -m venv venv

# Activate virtual environment and install dependencies
echo "Installing Python dependencies in virtual environment..."
source venv/bin/activate
pip install --upgrade pip --quiet
pip install -r requirements.txt --quiet
deactivate

echo ""
echo "==> Installation complete!"
echo ""
echo "Plugin installed to: ${PLUGIN_INSTALL_DIR}"
echo "Python dependencies bundled in: ${PLUGIN_INSTALL_DIR}/venv"
echo ""
echo "✅ The plugin is now self-contained and does not depend on system Python packages."
echo ""

# Check if openclaw.json exists
if [ ! -f "${OPENCLAW_CONFIG}" ]; then
    echo "==> OpenClaw config not found at ${OPENCLAW_CONFIG}"
    echo "Creating default config with agentspec plugin enabled..."

    cat > "${OPENCLAW_CONFIG}" <<'EOF'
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
          "inspectTools": ["python_repl", "python_exec", "PythonREPL", "exec", "process"],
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
EOF
    echo "Created ${OPENCLAW_CONFIG}"
else
    echo "==> OpenClaw config exists at ${OPENCLAW_CONFIG}"
    echo "Please manually add the following to your openclaw.json:"
    echo ""
    cat <<'EOF'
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
          "inspectTools": ["python_repl", "python_exec", "PythonREPL", "exec", "process"],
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
EOF
fi

echo ""
echo "The plugin will automatically activate when OpenClaw starts."
echo ""
