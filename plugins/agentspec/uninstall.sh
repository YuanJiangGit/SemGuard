#!/usr/bin/env bash
set -euo pipefail

# AgentSpec OpenClaw Plugin Uninstaller

OPENCLAW_EXTENSIONS_DIR="${HOME}/.openclaw/extensions"
PLUGIN_INSTALL_DIR="${OPENCLAW_EXTENSIONS_DIR}/agentspec"

echo "==> Uninstalling AgentSpec plugin from OpenClaw"

if [ -d "${PLUGIN_INSTALL_DIR}" ]; then
    echo "Removing plugin directory: ${PLUGIN_INSTALL_DIR}"
    rm -rf "${PLUGIN_INSTALL_DIR}"
    echo "Plugin removed successfully"
else
    echo "Plugin not found at ${PLUGIN_INSTALL_DIR}"
fi

echo ""
echo "==> Uninstallation complete!"
echo ""
echo "Note: Please manually remove the agentspec configuration from ~/.openclaw/openclaw.json"
echo "Remove the following sections:"
echo "  - plugins.allow: remove 'agentspec'"
echo "  - plugins.load.paths: remove '~/.openclaw/extensions/agentspec'"
echo "  - plugins.entries.agentspec: remove entire section"
