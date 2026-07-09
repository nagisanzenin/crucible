#!/usr/bin/env bash
# Surface open crucible studies + their gate state. Degrades to silence on any failure.
set -u
ROOT="${CLAUDE_PLUGIN_ROOT:-${CODEX_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}}"
command -v python3 >/dev/null 2>&1 || exit 0
python3 "$ROOT/scripts/crucible.py" studies --open-only 2>/dev/null || true
exit 0
