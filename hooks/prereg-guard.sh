#!/usr/bin/env bash
# Gate 0 (secondary, CC-only): block edits to a locked pre-registration and block
# data-collection writes before a study is locked. The PRIMARY, portable gate is
# `crucible run` refusing out of order — this hook is defence-in-depth.
# Any internal failure exits 0 (never break the session); a real block exits 2.
set -u
ROOT="${CLAUDE_PLUGIN_ROOT:-${CODEX_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}}"
command -v python3 >/dev/null 2>&1 || exit 0
python3 "$ROOT/hooks/prereg_guard.py"
exit $?
