# SPDX-License-Identifier: GPL-3.0-or-later
"""Corpora from public system files (from bag's bench/mkcorpus.py; archive_tool
handoff 2026-10-09): the privacy-safe stand-in for the owner's data that a batch-tool bench needs
(compressors, converters, indexers). Files are taken in sorted order from named sources until a
byte budget, regular files only, and recorded by label, bytes and file count, never by an owner's
path. Build them on tmpfs (`/tmp` here): the run then reads memory, not a disk.

    spec = {"include": (Path("/usr/include"), lambda p: True, 50),
            "lib": (Path("/usr/lib"), lambda p: ".so" in p.name, 20)}   # label: (source, admit, MB)
    build(Path("/tmp/corpora"), "mixed100", spec)   # -> /tmp/corpora/mixed100/ + mixed100.json

A corpus holds the picked files only: the kit's record is `dest/name.json` beside it, never a file inside it
(archive_tool handoff 2026-10-31, item 3; 0.2.48 and older wrote `MARK` inside, so every archive packed it).
A corpus is identified by its content and its listing order together (item 5): tar and bsdtar pack members in the
order the filesystem lists a directory, and filesystems differ (tmpfs lists the newest entry first). `build` creates
every file in per-directory name order, depth first, the order of `tar --sort=name`, so a build and a restore from a
`--sort=name` snapshot list alike on the same filesystem; `order_sha256` in the record is the hash of every
directory's listing as the filesystem returns it, computed as bag's `bench/mkcorpus.py` does.
"""
import hashlib
import json
import os
import shutil
import time
from pathlib import Path

from . import clean, ownership

MB = 1_000_000
SKIP_OVER = 256 * MB  # one file larger than this is not a corpus
MARK = ".bench-kit-corpus"  # 0.2.48 and older: the marker inside the corpus; a corpus carrying it is still the kit's
MADE_BY = "bench_kit.corpus"  # the record's `made_by`: an existing corpus is removed only when its record says this


def pick(source, admit, budget_mb):
    """Files under `source` in sorted order until the budget: (file, relative path) pairs. A budget of
    0 / None takes everything admitted."""
    budget = budget_mb * MB if budget_mb else None
    total, out = 0, []
    for p in sorted(Path(source).rglob("*")):
        if p.is_symlink() or not p.is_file() or not admit(p):
            continue
        size = p.stat().st_size
        if size > SKIP_OVER:
            continue
        if budget is not None and total + size > budget:
            if total >= budget * 0.98:
                break
            continue
        out.append((p, p.relative_to(source)))
        total += size
    return out


def order(root):
    """`sha256:<hex>` over every directory's listing as the filesystem returns it: the root's first, then each
    directory in sorted order (bag's `bench/mkcorpus.py` `fingerprint`, the same lines, so the two compare)."""
    root = Path(root)
    h = hashlib.sha256()
    h.update(f".\t{chr(0).join(os.listdir(root))}\n".encode())
    for p in sorted(root.rglob("*")):
        if p.is_dir() and not p.is_symlink():
            h.update(f"{p.relative_to(root).as_posix()}\t{chr(0).join(os.listdir(p))}\n".encode())
    return f"sha256:{h.hexdigest()}"


def _ours(dest, name):
    """True when `dest/name` was made by the kit: its record says so, or it carries 0.2.48's marker."""
    record = Path(dest) / f"{name}.json"
    try:
        made = json.loads(record.read_text()).get("made_by") == MADE_BY
    except (OSError, ValueError, AttributeError):
        made = False
    return made or (Path(dest) / name / MARK).is_file()


def build(dest, name, spec, out=clean.say):
    """Copy the corpus `name` into `dest/name` and write `dest/name.json` (label, made_by, built, bytes, files,
    unreadable, order_sha256, the sources by label). Every file is created in per-directory name order, depth first
    (the module's note). An existing `dest/name` is replaced only when the kit made it (`_ours`). `dest` must be this
    user's alone to write in: /tmp/corpora is a name anybody can take first, with links in it that lead to a file of yours."""
    if not name or "/" in name or name in (".", ".."):
        raise SystemExit(f"corpus: {name!r} is no name for a directory")
    dest = Path(dest)
    root, record = dest / name, dest / f"{name}.json"
    for source, _a, _b in spec.values():
        if not Path(source).is_dir():
            raise SystemExit(f"corpus: {source} is missing on this host")
    if not os.path.lexists(dest):
        dest.mkdir(mode=0o755, parents=True)
    if not ownership.mine(dest):
        raise SystemExit(f"corpus: {dest} must be a directory of yours, no link, that nobody else can write to")
    if ownership.way_in(dest):
        raise SystemExit(f"corpus: {dest} lies under {ownership.way_in(dest)}, which another user can change")
    if root.is_symlink():
        raise SystemExit(f"corpus: {root} is a link; refusing to build through it")
    if root.exists():
        if not _ours(dest, name):
            raise SystemExit(f"corpus: {root} exists and was not made by bench_kit; refusing to remove it")
        shutil.rmtree(root)
    root.mkdir(parents=True)
    # written first, so a build that dies half way is still the kit's to replace
    ownership.write_new(record, json.dumps({"label": name, "made_by": MADE_BY, "state": "building"}, indent=1) + "\n")
    files = sorted(((p, Path(label) / rel) for label, (source, admit, budget) in spec.items()
                    for p, rel in pick(source, admit, budget)), key=lambda pr: pr[1].parts)
    total, count, unreadable = 0, 0, 0
    for p, rel in files:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(p, target)
        except OSError:
            unreadable += 1
            continue
        total += target.stat().st_size
        count += 1
    info = {"label": name, "made_by": MADE_BY, "built": time.strftime("%Y-%m-%d"), "bytes": total, "files": count,
            "skipped_unreadable": unreadable, "order_sha256": order(root),
            "sources": {label: f"<source:{label}>" for label in spec}}  # by label, never the path (C-19)
    ownership.write_new(record, json.dumps(info, indent=1) + "\n")
    out(f"{name} {total} {count}" + (f" (skipped {unreadable} unreadable)" if unreadable else ""))
    return info
