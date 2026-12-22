# SPDX-License-Identifier: GPL-3.0-or-later
"""sinktap: when sound starts and stops on the rig's null sink (from unda, its M9 probe, journal 0158
there; bench_kit D-012). The Rust crate beside this file captures the sink's monitor and prints one
line per event in CLOCK_MONOTONIC nanoseconds, the clock of Python's `time.monotonic_ns()`:
`ready <ns>`, `sound <ns> peak=<p>`, `silence <ns>`, `format rate=<r> channels=<c>`.

    make sinktap                         # cargo build --release --offline (never by make / make test)
    tap = Tap(rig.env_for("tap"))        # an audio=True rig; waits for `ready`
    t = tap.first("sound", after=t0_ns)  # None until a contender plays
    tap.stop()

A probe changes what it measures: while sinktap reads the sink, PipeWire keeps the graph running,
so a paused player's output delivers digital silence, which an analyzer client sees as sound (unda
journal 0160). The manifest records it (`manifest.PROBE_NOTES`).
"""
import subprocess
import threading
from pathlib import Path

CRATE = Path(__file__).resolve().parent
BIN = CRATE / "target" / "release" / "sinktap"


def built():
    return BIN.is_file()


class Tap:
    """sinktap in the background: the first `sound` stamp after a given time, and `silence` stamps."""

    def __init__(self, env, target="bench_sink", ready_timeout=5.0):
        if not built():
            raise SystemExit(f"sinktap: {BIN} missing (make sinktap)")
        self.p = subprocess.Popen([str(BIN), "--target", target], env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True)
        self.events = []
        self.ready = threading.Event()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.ready.wait(ready_timeout)

    def _read(self):
        for line in self.p.stdout:
            w = line.split()
            if w and w[0] == "ready":
                self.ready.set()
            elif w and w[0] in ("sound", "silence"):
                self.events.append((w[0], int(w[1])))
        self.p.stdout.close()

    def first(self, kind, after):
        return next((t for k, t in self.events if k == kind and t >= after), None)

    def stop(self):
        """Its own recorded pid: TERM, then KILL after 3 s."""
        self.p.terminate()
        try:
            self.p.wait(3)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.reader.join(2)
