#!/usr/bin/env bash
# Advisory (never blocks): when the session stops, gently surface any study that is
# analyzed but not yet concluded — the one actionable state. Silent otherwise.
set -u
ROOT="${CLAUDE_PLUGIN_ROOT:-${CODEX_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}}"
command -v python3 >/dev/null 2>&1 || exit 0
python3 "$ROOT/scripts/crucible.py" studies --ready 2>/dev/null || true
exit 0
