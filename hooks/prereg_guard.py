#!/usr/bin/env python3
"""PreToolUse guard: refuse edits that would break a crucible pre-registration.

Reads the Claude Code hook JSON from stdin. Exit 0 = allow. Exit 2 = block
(the reason on stderr is surfaced to the agent). Any parse/logic error → allow,
because a rigor tool must never brick the user's session.
"""
import json
import os
import sys


def studies_root():
    home = os.environ.get("CRUCIBLE_HOME")
    if home:
        return os.path.realpath(os.path.expanduser(home))
    return os.path.realpath(os.path.join(os.path.expanduser("~"), "crucible-studies"))


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    ti = data.get("tool_input") or {}
    path = ti.get("file_path") or ti.get("path") or ""
    if not path:
        return 0
    try:
        rp = os.path.realpath(path)
    except Exception:
        return 0
    root = studies_root()
    if rp != root and not rp.startswith(root + os.sep):
        return 0  # not a crucible study path — none of our business

    rel = rp[len(root) + 1:].split(os.sep)
    if not rel or not rel[0]:
        return 0
    sid = rel[0]
    sd = os.path.join(root, sid)
    base = os.path.basename(rp)
    locked = os.path.exists(os.path.join(sd, "study.lock"))

    if base in ("study.lock", "ledger.jsonl") and locked:
        sys.stderr.write(
            f"crucible: '{base}' is part of study '{sid}' pre-registration and is "
            "immutable once locked. A pre-registration cannot be edited after the "
            "fact — that is the whole point of Gate 0. To change the design, create "
            f"a new study: crucible new {sid}-v2\n")
        return 2

    if len(rel) >= 2 and rel[1] == "data" and not locked:
        sys.stderr.write(
            f"crucible: writing outcome data for study '{sid}' is blocked until it is "
            f"pre-registered (Gate 0). Lock the hypothesis first: crucible lock {sid}\n")
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
