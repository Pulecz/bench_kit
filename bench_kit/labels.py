# SPDX-License-Identifier: GPL-3.0-or-later
"""The names of unpublished projects stay out of a record (D-163, blik's handoff 2026-12-22): a machine's package list, its
busiest processes, its windows and a repository's last commits name whatever its owner works on.

The names and what stands in their place come from the label map of llm_slop_rules' release check: `$PUBLIC_RELEASE_LABELS`,
or `public_release_standard/labels.tsv` in the user's config directory; lines of name<TAB>label<TAB>flag. A name whose label
is itself is public and stays. Without the map nothing is replaced.

A name counts as the release check counts it: where it starts a word, one under six letters only where it ends one too, a
row flagged `stamp` only before a version. Three things on top: `-` and `_` are one letter (a package `my-tool` of a project
my_tool), the kernel cuts a process name at 15 bytes, and a public name of the map that begins with a private one stays.
"""
import os
import re
import sys
from pathlib import Path

COMM = 15  # the kernel's limit on a process name
# What the kit reads from the machine and the repository, by its key in the record; every other string is the caller's word
MACHINE = ("top_cpu_processes", "top_foreign", "by_app_id", "log", "status_short")


def _letters(name):
    return ["[-_]" if c in "-_" else re.escape(c) for c in name]


def _pattern(name, flag, public):
    """The name in a text, as a regex read without case."""
    letters = _letters(name)
    rx = "".join(letters[:COMM])
    if len(name) > COMM:  # whole, or cut where a process name ends
        rx += f"(?:{''.join(letters[COMM:])}|(?![a-z0-9_-]))"
    if len(name) < 6:
        rx += "(?![a-z0-9_])"
    rx += "".join(f"(?!{''.join(_letters(p[len(name):]))})" for p in public if p.lower().startswith(name.lower()))
    return rf"(?<![a-z0-9_]){rx}" + (r"(?= v?[0-9])" if flag == "stamp" else "")


def load(path=None):
    """(regex, labels, labels as package names) of the map's names to replace, one group of the regex per name, the longest
    name first; None when there is no map, or no name in it to replace."""
    given = path or os.environ.get("PUBLIC_RELEASE_LABELS")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))
    path = Path(given or config / "public_release_standard" / "labels.tsv")
    try:
        lines = path.read_text(errors="replace").splitlines()
    except FileNotFoundError:
        if given:
            print(f"labels: no label map at {path}; no name is replaced", file=sys.stderr)
        return None
    rows = [[c.strip() for c in (line + "\t\t").split("\t")[:3]] for line in lines if line.strip() and line[0] != "#"]
    public = [name for name, label, _ in rows if name == label]
    out, seen = [], {}
    for name, label, flag in rows:
        if name and name != label:
            word = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "unnamed"
            seen[word] = seen.get(word, 0) + 1  # two names under one label stay two packages
            out.append((name, _pattern(name, flag, public), label, word if seen[word] == 1 else f"{word}-{seen[word]}"))
    if not out:
        return None
    _, rx, label, word = zip(*sorted(out, key=lambda r: -len(r[0])))
    return re.compile("|".join(f"({r})" for r in rx), re.I), label, word


def text(s, names):
    """`s` with each name's label in its place."""
    return names[0].sub(lambda m: names[1][m.lastindex - 1], s) if names else s


def packages(listing, names):
    """`pacman -Q` lines, a name in one replaced by its label as one word; the version and a suffix (`-git`) stay."""
    return names[0].sub(lambda m: names[2][m.lastindex - 1], listing) if names else listing


def record(obj, names, every=False):
    """A record with the labels in what the kit read from the machine (`MACHINE`), or with `every` in all its strings and
    keys. Two keys that get one label are added up when they count something, else numbered."""
    if not names:
        return obj
    if isinstance(obj, str):
        return text(obj, names) if every else obj
    if isinstance(obj, (list, tuple)):
        return [record(v, names, every) for v in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for k, v in obj.items():
        new = key = text(k, names) if every and isinstance(k, str) else k
        v, n = record(v, names, every or k in MACHINE), 1
        if key in out and type(v) is type(out[key]) is int:
            out[key] += v
            continue
        while new in out:
            n += 1
            new = f"{key} ({n})"
        out[new] = v
    return out


def pick(labels):
    """(names, every) for a caller's `labels`: None = the map's labels in what the kit read from the machine, "all" = in the
    caller's own words too, False = no labels."""
    if labels not in (None, "all", False):
        raise ValueError(f"labels: {labels!r} is not None, \"all\" or False")
    return (None if labels is False else load()), labels == "all"
