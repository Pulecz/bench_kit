# SPDX-License-Identifier: GPL-3.0-or-later
"""The results contract (DESIGN D-005): a long CSV, one measurement per row, `# key: value` header
lines on top, and a `<stem>.manifest.json` beside it.

    contender, version, condition, metric, unit, run, value, valid, note

`viewer` is accepted for `contender` (blik's CSVs before the kit). valid = yes / no (or 1 / 0); an
invalid row is kept for the record and left out of every table. Run 0 is a first run: kept, and
reported under its own condition, never mixed with the warm ones.
"""
import csv
import re
from collections import defaultdict
from pathlib import Path

from . import clean

LARGEST = 1e100  # a value beyond is no measurement, and its square no longer fits a float
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
FIELDS = ["contender", "version", "condition", "metric", "unit", "run", "value", "valid", "note"]


def _plain(v):
    """A field as read: one line, no escape. The file can come from anywhere, and its words are printed and compared."""
    return clean.line(v) if isinstance(v, str) else v


BAR = re.compile(r"#\s*(tolerance|deterministic)\s*:", re.I)  # a header line that says how a metric is judged


def load(path):
    header, rows, bars = {}, [], []

    def data(fh):
        for line in fh:
            if not line.startswith("#"):
                yield line
            elif bar := BAR.match(line):
                bars.append(bar[1].lower())

    with open(path, newline="") as fh:
        for line in fh:
            if not line.startswith("#"):
                break
            if ":" in line:
                k, v = line[1:].split(":", 1)
                header[_plain(k.strip())] = _plain(v.strip())
        fh.seek(0)
        for r in csv.DictReader(data(fh)):
            r = {_plain(k): _plain(v) for k, v in r.items()}
            if "contender" not in r and "viewer" in r:
                r["contender"] = r["viewer"]
            rows.append(r)
    if lost := sorted({b for b in bars if bars.count(b) > 1 or b not in header}):
        raise ValueError(f"{Path(path).name}: `# {lost[0]}:` has to stand once, in small letters, above the rows: another one would be lost, "
                         f"and its metrics judged by the general bar")
    return header, rows


def valid(r):
    """The row says yes and has a value. `nan` and `inf` are none: no comparison with them is ever true, so they passed. Nor is
    a number beyond `LARGEST`."""
    if str(r.get("valid", "")).strip().lower() not in ("yes", "1", "true") or r.get("value", "") == "":
        return False
    try:
        return abs(float(r["value"])) <= LARGEST  # false for nan
    except ValueError:
        return True  # no number at all: `aggregate` stops on it


def aggregate(rows, scale=None):
    """{metric: {(contender, condition): [values]}}, {(metric, contender, condition): invalid count},
    {contender: version}. `scale` maps a metric to a factor (kB -> MB, say)."""
    data = defaultdict(lambda: defaultdict(list))
    invalid = defaultdict(int)
    versions = {}
    for r in rows:
        if r.get("condition") == "calibrate":
            continue
        key = (r["contender"], r["condition"])
        versions[r["contender"]] = r.get("version", "")
        if not valid(r):
            invalid[(r["metric"],) + key] += 1
            continue
        data[r["metric"]][key].append(float(r["value"]) * (scale or {}).get(r["metric"], 1))
    return data, invalid, versions


class Writer:
    """Append rows to a results CSV, writing the header block once. Every string is cleaned (C-19): no terminal escape, HOME
    as `~`, and the paths of `redact` ({path: label}) as `<label>` - a note often holds a program's own error line. A
    `value` that is a plain number is written as given, digit for digit (C-8): a redacted path named `7` must not touch a timer."""
    def __init__(self, path, header=None, redact=None):
        new = not path.exists()
        self.pairs = clean.pairs(redact)
        self.fh = open(path, "a", newline="")
        if new:
            for k, v in (header or {}).items():
                self.fh.write(f"# {k}: {self._clean(v)}\n")
        self.w = csv.DictWriter(self.fh, fieldnames=FIELDS, extrasaction="ignore")
        if new:
            self.w.writeheader()

    def _clean(self, v):
        return " ".join(clean.text(v, self.pairs).splitlines()) if isinstance(v, str) else v

    def row(self, **kw):
        row = {k: self._clean(kw.get(k, "")) for k in FIELDS}
        value = kw.get("value", "")
        if isinstance(value, str) and NUMBER.fullmatch(value):
            row["value"] = value
        self.w.writerow(row)
        self.fh.flush()

    def close(self):
        self.fh.close()


def _pick(spec, row, default=""):
    """A field of a long row from a wide row: None = `default`, a str = that column, a callable = its
    result for the row."""
    if spec is None:
        return default
    return spec(row) if callable(spec) else row.get(spec, default)


def from_wide(path, metrics, contender="contender", run="run", condition=None, valid="valid", note="note",
              version=None):
    """(header, long rows) of a wide CSV - one row per run, one column per metric (unda's batch 1) -
    in the long contract. `metrics` = {column: unit}; the other arguments name a column, give a
    callable(row), or None (condition "warm", valid "yes", the rest empty). An empty metric cell stays
    empty, so that row is invalid for that metric only."""
    header, wide = load(path)
    out = []
    for r in wide:
        base = {"contender": _pick(contender, r), "version": _pick(version, r), "condition": _pick(condition, r, "warm"),
                "run": _pick(run, r), "valid": _pick(valid, r, "yes"), "note": _pick(note, r)}
        for col, unit in metrics.items():
            out.append(dict(base, metric=col, unit=unit, value=r.get(col, "")))
    return header, out


def write_long(rows, path, header=None):
    """Long rows (dicts with FIELDS) into a new results CSV."""
    from pathlib import Path
    if Path(path).exists():
        raise SystemExit(f"results: {path} exists; never overwritten")
    w = Writer(Path(path), header)
    try:
        for r in rows:
            w.row(**r)
    finally:
        w.close()
