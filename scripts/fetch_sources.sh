#!/usr/bin/env bash
# Compatibility wrapper: the fetch implementation now lives inside the
# package as `ai-rulec fetch-sources` (pure Python, no git required).
# This script only forwards to it so existing documentation and muscle
# memory keep working.
set -euo pipefail

ROOT="${1:-.sources}"

if command -v ai-rulec >/dev/null 2>&1; then
  exec ai-rulec fetch-sources --root "$ROOT"
fi

# repo checkout without an activated venv: use the project venv if present
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
for venv in "$SCRIPT_DIR/../.venv/bin/ai-rulec" "$SCRIPT_DIR/../venv/bin/ai-rulec"; do
  if [ -x "$venv" ]; then
    exec "$venv" fetch-sources --root "$ROOT"
  fi
done

# repo checkout without any install: the package is importable in place
SCRIPT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
if [ -f "$SCRIPT_ROOT/ai_rulec/__main__.py" ]; then
  cd "$SCRIPT_ROOT"
  exec python3 -m ai_rulec fetch-sources --root "$ROOT"
fi

echo "error: ai-rulec not found on PATH, no project venv, no repo checkout" >&2
echo "install with: pip install ai-rulec   (then re-run this script)" >&2
exit 1
