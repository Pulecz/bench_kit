#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""A Claude Code PreToolUse hook that tells a session a timed run is live before it starts a heavy command (D-145).

    ~/.claude/settings.json, "hooks" -> "PreToolUse":
    {"matcher": "Bash", "hooks": [{"type": "command", "command": "python -I <this file>", "timeout": 5}]}

`tools/busy.py` keeps a build off a measurement, but only a session that uses it (D-022). This covers the others: when the
command about to run is heavy (a build, a test suite, a rig start) and another project's timed or plan mark is live, the
session gets one paragraph of context: what runs, since when, and how to wait. It warns and never blocks: no decision is
given, so the usual permission flow goes on, and every error of its own ends in silence and exit 0.
- Which commands are heavy is a list (HEAVY); one not on it passes unseen, and the in-run monitor still records it.
- A command that goes through busy.py is left alone: busy.py refuses or waits by itself.
- A mark of the caller's own project (the name of its repository) says nothing here: a session building inside its own rig
  run would be warned about itself. busy.py still refuses there.
"""
import json
import re
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
# Where a command may start: the line's start, after a separator or in $( ), behind assignments and wrappers.
START = (r"(?:^|[;&|(\n])[ \t]*(?:\w+=\S*\s+)*"
         r"(?:(?:nice|ionice|nohup|command|env|time|timeout|taskset|setsid|stdbuf|exec)\s+(?:-\S+\s+|\d[\d.,:-]*[smh]?\s+|\w+=\S*\s+)*)*"
         r"(?:\S*/)?")
EDGE = 4000  # characters read from each end: a command can be any length, and the hook has 5 s
HEAVY = re.compile(START + r"(?:"
                   r"cargo\s+(?:\+\S+\s+)?(?:build|b|test|t|bench|check|c|clippy|run|r|install|nextest|doc)\b"
                   r"|(?:make|gmake|just)\s+(?!(?:help|docs-check|cites|-n|--version|--help)\b)[^\s;&|]"
                   r"|ninja\b|cmake\s+--build\b|meson\s+(?:compile|test|install)\b|makepkg\b|pkgctl\s+build\b"
                   r"|(?:podman|docker)\s+(?:build|buildx)\b"
                   r"|pytest\b|python[\d.]*\s+(?:-\w+\s+)*-m\s+(?:pytest|unittest|build)\b"
                   r"|go\s+(?:build|test|vet|install|generate)\b"
                   r"|(?:npm|pnpm|yarn|bun)\s+(?:test|t|run|build|ci|install|i)\b"
                   r"|python[\d.]*\s+(?:-\w+\s+)*\S*tools/rig\.py\s+(?:\S+\s+)*up\b"
                   r")")


def heavy(command):
    """The first heavy part of a shell command, as written up to its end or 80 characters, or "". What follows
    `busy.py --` is an argument there, not the start of a command, so it never matches. Of a long command only its first and its
    last `EDGE` characters are looked at."""
    m = HEAVY.search(command, 0, EDGE) or HEAVY.search(command, max(0, len(command) - EDGE))
    return re.split(r"[;&|)\n]", command[m.start():m.end() + 80].lstrip(" \t;&|(\n"), maxsplit=1)[0].strip()[:80] if m else ""


def project_of(cwd):
    """The name of the repository `cwd` lies in, else of `cwd` itself."""
    cwd = Path(cwd or ".").resolve()
    return next((p.name for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd.name)


def answer(payload):
    """The hook's output for one call, or None to say nothing."""
    what = heavy(payload["tool_input"]["command"]) if payload.get("tool_name") == "Bash" else ""
    if not what:
        return None
    sys.path.insert(0, str(KIT))
    from bench_kit import marker
    held = [m for m in marker.live(project_of(payload.get("cwd"))) if m["kind"] in ("timed", "plan")]
    if not held:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": (
        f"bench_kit: another project is measuring on this machine now, and `{what}` would disturb it. "
        + "; ".join(marker.describe(m) for m in held)
        + f". Unless the user asked for this command to run right now, wait for the run to end: `python -I {KIT}/tools/busy.py "
        "--wait-min 30 -- CMD` waits and then runs CMD, or ask the user. This is a warning; nothing was blocked.")}}


def main():
    try:
        out = answer(json.load(sys.stdin))
        if out:
            print(json.dumps(out))
    except (Exception, SystemExit) as e:  # a hook that fails must not stand in a session's way
        print(f"heavy_hook: {e.__class__.__name__}: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
