# SPDX-License-Identifier: GPL-3.0-or-later
"""A server under test, one per sweep point (T-057, D-155; from ollama_vulkan_research's llama-server-sweep.py): started with
the point's arguments and environment, waited for until it answers, measured while it holds the point, and stopped.

    space = {"ngl": [27, 28], "kv": ["q8_0"]}
    for p in sweep.points(space):
        argv, env = sweep.fill(["llama-server", "-m", MODEL, "-ngl", "{ngl}", "--port", "18081"], {"KV": "{kv}"}, p)
        with service.Service(argv, "http://127.0.0.1:18081/health", env={**os.environ, **env},
                             log=out / f"{sweep.ident(p)}.log") as s:
            ...                                    # the bench's own client asks the server
            for metric, (value, unit) in s.memory().items():
                w.row(contender=sweep.ident(p), metric=metric, unit=unit, value=value, ...)
        # here it is gone, its whole process group

- **The answer is this server's.** A port that takes a connection before the start is another server's (a system service, a
  point that did not end): RuntimeError, nothing started. `url` counts as answered at HTTP 200, so a health page that says 503
  while a model loads is waited for, and so is one that redirects: give the address that answers itself. `url` may be a callable
  instead: true once the server is up.
- **A server that ends while it is waited for**, or does not answer within `timeout`, is an error with the last lines of its
  log, and is stopped.
- **Stopping (D-002):** SIGTERM to the process group it was started in, SIGKILL after `grace` seconds, the exit status taken
  only when the group is empty, so the group's number cannot be another program's meanwhile. `stopped` says how it ended.
- **`memory()`:** the tree's RSS, and its VRAM and GTT by the driver's count per process (`probes.gpumem`); a counter the driver
  does not have is left out, never 0. `ready_s` is the start until the first answer, at the look's step of 50 ms.
What a server says about itself (tokens per second, layers on the GPU) is the consumer's to read (D-001).
"""
import http.client
import io
import os
import signal
import socket
import subprocess
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import clean, ownership, procfs
from .probes import gpumem
from .probes.procstat import Tree

LOOK_S = 0.05
TAIL = 1 << 16  # bytes of a log's end that a message is made from


class _Clocked(io.RawIOBase):
    """The bytes of one answer, and no wait for more once `end` is past."""

    def __init__(self, sock, end):
        super().__init__()
        self.sock, self.raw, self.end = sock, sock.makefile("rb", buffering=0), end

    def readable(self):
        return True

    def readinto(self, buffer):
        left = self.end - time.monotonic()
        if left <= 0:
            raise TimeoutError("the answer took too long")
        self.sock.settimeout(left)
        return self.raw.readinto(buffer)

    def close(self):
        self.raw.close()
        super().close()


class _ClockedHTTP(urllib.request.HTTPSHandler, urllib.request.HTTPHandler):
    """urllib's `timeout` is for each read of the socket, so an answer in drops had no end. http.client reads the headers and the
    size of each part by itself, so the clock is put under it: every byte comes through `_Clocked` (as auditer does it)."""

    def __init__(self, seconds):
        super().__init__()
        self.end = time.monotonic() + seconds

    def _connection(self, kind):
        def connect(host, **options):
            connection = kind(host, **options)
            connection.response_class = self._response
            return connection
        return connect

    def _response(self, sock, *args, **options):
        reader = io.BufferedReader(_Clocked(sock, self.end))
        return http.client.HTTPResponse(types.SimpleNamespace(makefile=lambda mode: reader), *args, **options)

    def http_open(self, req):
        return self.do_open(self._connection(http.client.HTTPConnection), req)

    def https_open(self, req):
        return self.do_open(self._connection(http.client.HTTPSConnection), req, context=self._context)


def _status(url, seconds):
    """The HTTP status `url` answers with inside `seconds`, or None. Only the address asked is asked: a redirect is a status
    like any other (a health page that sends you elsewhere has not said that it is well, and its body can be endless), and no
    proxy stands between."""
    opener = urllib.request.OpenerDirector()
    for handler in (_ClockedHTTP(seconds), urllib.request.HTTPErrorProcessor(), urllib.request.HTTPDefaultErrorHandler(),
                    urllib.request.UnknownHandler()):
        opener.add_handler(handler)
    try:
        with opener.open(url, timeout=seconds) as r:
            return r.status
    except urllib.error.HTTPError as e:  # 503 while a model loads
        e.close()
        return e.code
    except (OSError, ValueError, http.client.HTTPException):  # nothing listens, a cut answer
        return None


def answers(url, timeout=5):
    """True when `url` itself answers with HTTP 200 within `timeout` seconds; a redirect is not followed."""
    return _status(url, timeout) == 200


def listens(url, timeout=5):
    """True when a program holds the port of `url`: it takes a connection, whatever it says then, and if it says nothing."""
    u = urllib.parse.urlsplit(url)
    port = u.port or {"http": 80, "https": 443}.get(u.scheme)
    if not u.hostname or not port:
        raise ValueError(f"service: {url!r} names no host and port")
    try:
        found = socket.getaddrinfo(u.hostname, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    for family, kind, proto, _, address in found:
        with socket.socket(family, kind, proto) as s:
            s.settimeout(timeout)
            try:
                s.connect(address)
                if s.getsockname() != s.getpeername():  # a port of the range new connections come from can meet itself
                    return True
            except TimeoutError:  # on this machine a full queue: it is there and takes nobody
                if address[0].startswith("127.") or address[0] == "::1":
                    return True
            except OSError:
                pass
    return False


def _group(pgid):
    """The live processes of a process group (a zombie is not one)."""
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                f = procfs.text(p / "stat").rsplit(")", 1)[1].split()
            except OSError:
                continue
            if int(f[2]) == pgid and f[0] not in "ZX":
                out.append(int(p.name))
    return out


class Service:
    def __init__(self, argv, url, env=None, cwd=None, log=None, timeout=300.0, grace=30.0, redact=None):
        self.argv, self.url, self.env, self.cwd = [str(a) for a in argv], url, env, cwd
        self.log, self.timeout, self.grace = Path(log) if log else None, timeout, grace
        self.redact = clean.pairs(redact)  # {private path: label}, as a rig's; HOME reads ~ in any case
        self.proc = self.pid = self.ready_s = self.stopped = self.said = None

    def _up(self):
        if callable(self.url):
            return self.url()
        self.said = _status(self.url, 5) or self.said
        return self.said == 200

    def _tail(self):
        if not self.log:
            return "no log asked for"
        with open(self.log, "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - TAIL))
            end = clean.text(fh.read(TAIL).decode(errors="replace"), self.redact)
        return "its log ends: " + " | ".join(end.splitlines()[-5:])[-600:]

    def start(self):
        if self.url() if callable(self.url) else listens(self.url):
            raise RuntimeError(f"service: {self.url} answers before {self.argv[0]} was started: another server is there")
        if self.log and self.log.is_file() and not self.log.is_symlink():
            self.log.unlink()  # a new file, so that its mode is the one below
        out = open(self.log, "wb", opener=ownership.closed) if self.log else subprocess.DEVNULL  # cleaned at the end
        t0 = time.monotonic()
        try:
            self.proc = subprocess.Popen(self.argv, env=self.env, cwd=self.cwd, stdin=subprocess.DEVNULL, stdout=out,
                                         stderr=subprocess.STDOUT, start_new_session=True)
        finally:
            if self.log:
                out.close()
        self.pid = self.proc.pid
        try:
            while True:
                up = self._up()
                if self._exited():  # asked after the answer too: another server on that port answers for one that could not start
                    raise RuntimeError(f"service: {self.argv[0]} ended " + (
                        "and another program answers in its place" if up else "before it answered") + f"; {self._tail()}")
                if up:
                    break
                if time.monotonic() - t0 > self.timeout:
                    raise RuntimeError(f"service: {self.argv[0]} did not answer within {self.timeout:g} s"
                                       + (f" with HTTP 200, last with {self.said}" if self.said else "") + f"; {self._tail()}")
                time.sleep(LOOK_S)
            self.ready_s = time.monotonic() - t0
        except BaseException:
            self.stop()
            raise
        return self

    def _exited(self):
        """The server's first process ended; its status stays with the kernel, and its number with it."""
        return os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None

    def memory(self):
        """{metric: (value, unit)} of the server's process tree now: RSS, and VRAM and GTT where the driver counts them."""
        if self.proc is None or self.stopped or self._exited():  # its /proc entry stays until `stop` takes the status
            raise RuntimeError(f"service: {self.argv[0]} is gone or was never started; {self._tail()}")
        s = Tree(self.pid).sample()
        out = {"server_rss_kib": (s.rss_kib, "kB")}
        gpu = [gpumem.process_kib(pid) for pid in s.mem]
        for i, name in enumerate(("server_vram_kib", "server_gtt_kib")):
            known = [g[i] for g in gpu if g[i] is not None]
            if known:
                out[name] = (round(sum(known)), "kB")
        return out

    def stop(self):
        """End the group and wait until it is empty; returns `stopped`: {"by": "SIGTERM", "SIGKILL" or "itself", "rc"}."""
        if self.proc is None or self.stopped:
            return self.stopped
        by = "itself" if self._exited() else None
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if by == "itself" and not _group(self.pid):
                break
            os.killpg(self.pid, sig)  # the first process is not reaped yet, so the number is still this group's
            by = by or sig.name
            if sig == signal.SIGKILL:
                by = sig.name
            end = time.monotonic() + self.grace
            while _group(self.pid) and time.monotonic() < end:
                time.sleep(LOOK_S)
            if not _group(self.pid):
                break
        self.stopped = {"by": by, "rc": self.proc.wait()}
        if self.log:
            clean.file(self.log, self.redact)  # nobody writes it any more (C-19)
        return self.stopped

    __enter__ = start

    def __exit__(self, *exc):
        self.stop()
