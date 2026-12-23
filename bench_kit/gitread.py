# SPDX-License-Identifier: GPL-3.0-or-later
"""What git says about a tree, with nothing run that the tree names.

The tree under test can come from anywhere, and its .git holds settings and hooks of its own. Reading a commit runs none of
them. Looking for changed files can: a filter for each file whose time looks new (git-lfs is one, and takes programs from the
tree's settings itself), a file watcher, a hook when the index is written, and all of these again in a submodule. So:
- names and history come from commits only (`describe` without --dirty, `rev-parse`, `log`);
- changed files come from one `status` with every filter off, this user's own too. A file kept by a filter whose time looks
  new reads as changed then. Uncommitted changes inside a submodule are not looked for;
- hooks, the watcher, the signature check and every way to fetch what is missing are off for both."""
import os
import subprocess

BASE = (("core.fsmonitor", "false"), ("core.hooksPath", os.devnull), ("log.showSignature", "false"))
TIMEOUT_S = 20
# What `git rev-parse --local-env-vars` names: set inside a hook or an alias of git's, they point at that repository, not at the
# one asked about.
ELSEWHERE = {"GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX",
             "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE", "GIT_REPLACE_REF_BASE", "GIT_NO_REPLACE_OBJECTS",
             "GIT_NAMESPACE", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS"}


def _env(settings):
    env = {k: v for k, v in os.environ.items() if k not in ELSEWHERE}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
    count = env.get("GIT_CONFIG_COUNT", "")
    n = int(count) if count.isascii() and count.isdigit() else 0
    for i, (key, value) in enumerate(settings, n):
        env.update({f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value})
    return {**env, "GIT_CONFIG_COUNT": str(n + len(settings))}


def _git(repo, args, settings=BASE):
    """(exit code, its output in bytes); (None, why) when it did not run to its end."""
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_S,
                           env=_env(settings))
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return None, e.__class__.__name__.encode()
    return r.returncode, r.stdout


def read(repo, *args):
    """The output of a git command that reads commits only, or "? (why)"."""
    rc, out = _git(repo, args)
    return out.decode("utf-8", "replace").strip() if rc == 0 else f"? ({out.decode() if rc is None else f'exit {rc}'})"


def changed(repo):
    """The lines of `git status --porcelain` for tracked files, or None when that cannot be told safely: every filter has to be
    named to be switched off, byte for byte, so without the whole list there is no look."""
    rc, out = _git(repo, ("config", "-z", "--includes", "--name-only", "--get-regexp", r"^filter\."))
    if rc not in (0, 1):  # 1: there is none
        return None
    off = []
    for name in sorted({os.fsdecode(key).rsplit(".", 1)[0] for key in out.split(b"\0") if key}):
        off += [(f"{name}.process", ""), (f"{name}.clean", ""), (f"{name}.smudge", ""), (f"{name}.required", "false")]
    rc, out = _git(repo, ("status", "--porcelain=v1", "--untracked-files=no", "--ignore-submodules=dirty"), (*BASE, *off))
    return [line for line in out.decode("utf-8", "replace").split("\n") if line] if rc == 0 else None


def describe(repo, lines=False):
    """`git describe --tags --always`, with "-dirty" when a tracked file is changed, "-dirty?" when that is not known; "? (why)"
    outside a repository. `lines`: what `changed` gave, when the caller has it."""
    name = read(repo, "describe", "--tags", "--always")
    if name.startswith("? ("):
        return name
    lines = changed(repo) if lines is False else lines
    return name + ("-dirty?" if lines is None else "-dirty" if lines else "")
