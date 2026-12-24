# SPDX-License-Identifier: GPL-3.0-or-later
"""`probes.photon`'s trust run (T-114, D-095; DESIGN 13): keys into the test client on the kit's headless rig, the
probe outside, judged against the bar fixed before the run.

    python -I tools/photon_check.py OUTDIR [--n 100] [--mode WxH@RHz] [--host LABEL] [--force]

For n keys per X in {0, 1, 2, 5, 10} ms, shuffled, 30-80 ms random gaps: t0 = CLOCK_MONOTONIC just before the press
is written; the client's `t_recv`, `t_commit` and own presented time `t_pres` (`tools/photon_client.py`); the probe's
first sample after t0 that shows the client's new level (`t1`, its receive time, and `t1_stamp`). The bar (D-095):
- |t1 - t_pres| <= 0.2 ms in >= 95 % of keys;
- X = 0 against X = 1 on t1 - t0: Mann-Whitney p < 0.01 (judged at n >= 9 per side; a smaller run says "not judged");
- the presentation clock is CLOCK_MONOTONIC in the client and the probe; per key t0 < t_recv <= t_commit <= t_pres
  <= t1; the probe's receive times never go back; every key complete.
Writes OUTDIR/keys.csv, OUTDIR/client.log, OUTDIR/meta.json (the box by the --host label only); prints each check and the verdict; exit 0 PASS, 1 FAIL,
2 when the run itself broke (no window, no probe).
"""
import csv
import json
import queue
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))
from bench_kit import clean, labels, ownership, rig, vkbd  # noqa: E402
from bench_kit.compare import mwu_p  # noqa: E402
from bench_kit.probes import photon  # noqa: E402

KEYS = {0: "0", 1: "1", 2: "2", 5: "5", 10: "a"}  # X ms by key, as photon_client.DELAY_MS
DARK, LIGHT = 32, 224
BAR_MS, BAR_SHARE, BAR_P, P_MIN_N = 0.2, 0.95, 0.01, 9
KEY_TIMEOUT_S = 2.0


def kv(line):
    return dict(p.split("=", 1) for p in line.split()[1:] if "=" in p)


def pump(proc, q, log, seen):
    for line in proc.stdout:
        log.write(line)
        log.flush()
        if line.startswith("clock_id="):  # arrives before "ready", which wait_line waits through
            seen["clock_id"] = int(line.strip().split("=")[1])
        q.put(line.strip())


def wait_line(q, prefix, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            line = q.get(timeout=max(end - time.monotonic(), 0.01))
        except queue.Empty:
            break
        if line.startswith(prefix):
            return line
    return None


def window_rect(sock, env):
    tree = json.loads(subprocess.run(["swaymsg", "-s", sock, "-t", "get_tree", "-r"], env=env, capture_output=True,
                                     text=True, timeout=5).stdout)
    todo = [tree]
    while todo:
        n = todo.pop()
        if n.get("app_id") == "photon-check":
            return n["rect"]
        todo += n.get("nodes", []) + n.get("floating_nodes", [])
    return None


def judge(rows, clock_client, clock_probe, backs):
    """The checks of the bar as [(ok or None, text)] and the verdict (True / False)."""
    full = [r for r in rows if all(k in r for k in ("t_recv", "t_commit", "t_pres", "t1"))]
    out = []
    agree = [abs(r["t1"] - r["t_pres"]) / 1e6 for r in full]
    share = sum(1 for a in agree if a <= BAR_MS) / len(agree) if agree else 0.0
    out.append((share >= BAR_SHARE, f"t1 within {BAR_MS} ms of the client's t_pres in {share:.1%} of {len(agree)} keys "
                f"(bar {BAR_SHARE:.0%}); median |t1 - t_pres| "
                f"{statistics.median(agree) if agree else float('nan'):.3f} ms, max {max(agree, default=float('nan')):.3f}"))
    l0 = [(r["t1"] - r["t0"]) / 1e6 for r in full if r["x_ms"] == 0]
    l1 = [(r["t1"] - r["t0"]) / 1e6 for r in full if r["x_ms"] == 1]
    if min(len(l0), len(l1)) >= P_MIN_N:
        p = mwu_p(l0, l1)[0]
        out.append((p < BAR_P, f"X = 0 against X = 1 on t1 - t0: Mann-Whitney p {p:.3g} (bar < {BAR_P}); medians "
                    f"{statistics.median(l0):.3f} and {statistics.median(l1):.3f} ms"))
    else:
        out.append((None, f"X = 0 against X = 1: not judged, n {len(l0)} and {len(l1)} (judged at >= {P_MIN_N})"))
    order = [r for r in full if not (r["t0"] < r["t_recv"] <= r["t_commit"] <= r["t_pres"] <= r["t1"])]
    ok3 = clock_client == clock_probe == photon.CLOCK_MONOTONIC and not order and backs == 0 and len(full) == len(rows)
    out.append((ok3, f"clock ids client {clock_client}, probe {clock_probe} (1 = CLOCK_MONOTONIC); {len(order)} keys out "
                f"of order t0 < t_recv <= t_commit <= t_pres <= t1; {backs} probe reads going back; "
                f"{len(rows) - len(full)} of {len(rows)} keys incomplete"))
    return out, all(ok is not False for ok, _ in out)


def main(argv):
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    out = Path(argv[0])
    n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 100
    mode = argv[argv.index("--mode") + 1] if "--mode" in argv else None
    host = argv[argv.index("--host") + 1] if "--host" in argv else "not recorded"
    out.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="bench-kit-photon-"))
    r = rig.Rig("photon", scratch / "scratch", force="--force" in argv)
    client, probe, kb = None, None, None
    log = open(out / "client.log", "w", opener=ownership.closed)
    try:
        st = r.up(gui=True, dbus=False, mode=mode)
        env, sock = r.env_for("photon", fresh=True), st["gui"]["swaysock"]
        kb = vkbd.VirtualKeyboard(r.driver_env())  # before the client, as the kit's benches do
        q = queue.Queue()
        client = r.spawn_contender([sys.executable, "-I", str(KIT / "tools" / "photon_client.py")], env, no_net=False,
                                   stdout=subprocess.PIPE, text=True, bufsize=1)  # stdin: DEVNULL by the rig
        seen = {}
        threading.Thread(target=pump, args=(client, q, log, seen), daemon=True).start()
        ready = wait_line(q, "ready", 10)
        if not ready:
            print("photon-check: the client showed no window in 10 s (client.log)")
            return 2
        time.sleep(0.3)
        rect = window_rect(sock, r.driver_env())
        if not rect:
            print("photon-check: the client's window is not in sway's tree")
            return 2
        cx, cy = rect["x"] + rect["width"] // 2, rect["y"] + rect["height"] // 2
        region = (cx - 32, cy - 32, 64, 64)
        probe = photon.PhotonProbe(region, r.driver_env())
        probe.start()
        if not probe.armed.wait(5):
            print(f"photon-check: the probe read no frame in 5 s ({probe.error})")
            return 2
        order = [x for x in KEYS for _ in range(n)]
        random.shuffle(order)
        rows, light = [], False
        for i, x in enumerate(order):
            time.sleep(random.uniform(0.03, 0.08))
            while not q.empty():
                q.get_nowait()
            want = LIGHT if not light else DARK
            code = vkbd.CODES[KEYS[x]]
            t0 = time.monotonic_ns()
            kb._key(code, True)
            row = {"i": i, "x_ms": x, "t0": t0}
            end = time.monotonic() + KEY_TIMEOUT_S
            while not ("t_pres" in row or "discarded" in row) and time.monotonic() < end:
                try:
                    line = q.get(timeout=0.05)
                except queue.Empty:
                    continue
                d = kv(line)
                if line.startswith("key "):
                    row.update(seq=int(d["seq"]), t_recv=int(d["t_recv"]), t_commit=int(d["t_commit"]))
                elif line.startswith("presented") and int(d["seq"]) == row.get("seq"):
                    row.update(t_pres=int(d["t_pres"]), refresh_ns=int(d["refresh_ns"]), flags=int(d["flags"]),
                               t_pres_seen=int(d["t_seen"]))
                elif line.startswith("discarded") and int(d["seq"]) == row.get("seq"):
                    row["discarded"] = 1
            s = probe.wait_first(t0, (lambda lv: lv > 128) if want == LIGHT else (lambda lv: lv < 128),
                                 timeout=max(end - time.monotonic(), 0.05))
            if s:
                row.update(t1=s[0], t1_stamp=s[1], level=round(s[2], 1))
            kb._key(code, False)
            kb.roundtrip()
            light = not light
            rows.append(row)
        clock_client = seen.get("clock_id")
        reads = [s[0] for s in probe.snapshot()]
        backs = sum(1 for a, b in zip(reads, reads[1:]) if b < a)
        checks, ok = judge(rows, clock_client, probe.clock_id, backs)
        meta = {"host": host, "mode": st["gui"]["mode"], "render_node": st["gui"]["render_node"],
                "window": rect, "region": region, "n_per_x": n, "keys": len(rows), "probe_frames": probe.frames,
                "clock_client": clock_client, "clock_probe": probe.clock_id, "load": r.load,
                "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "checks": [[c, t] for c, t in checks],
                "verdict": "PASS" if ok else "FAIL"}
        ownership.write_own(out / "meta.json", json.dumps(labels.record(clean.doc(meta), labels.pick(None)[0]), indent=1) + "\n")
        fields = ["i", "x_ms", "t0", "seq", "t_recv", "t_commit", "t_pres", "refresh_ns", "flags", "t_pres_seen",
                  "discarded", "t1", "t1_stamp", "level"]
        with open(out / "keys.csv", "w", newline="", opener=ownership.own) as fh:
            w = csv.DictWriter(fh, fields)
            w.writeheader()
            w.writerows(rows)
        print(f"photon-check {host}: mode {meta['mode']}, {len(rows)} keys, {probe.frames} probe frames, "
              f"load before {(r.load or {}).get('before', {}).get('foreign_own_l3')} foreign cores")
        for c, t in checks:
            print(f"  [{'PASS' if c else 'FAIL' if c is False else 'info'}] {t}")
        print(f"photon-check verdict: {meta['verdict']}")
        return 0 if ok else 1
    finally:
        if probe:
            probe.stop.set()
            probe.join(2)
        if client:
            r.stop_contender(client)
        if kb:
            kb.close()
        r.down(check=False)
        log.close()
        shutil.rmtree(scratch)  # the rig's scratch: the results are in OUT (rule 35)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
