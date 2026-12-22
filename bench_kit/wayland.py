# SPDX-License-Identifier: GPL-3.0-or-later
"""The Wayland wire protocol from the standard library (D-096): enough of a client for `probes.photon` and its test
client (`tools/photon_client.py`), with no binding and no build step.

    c = Connection(env)                       # $XDG_RUNTIME_DIR/$WAYLAND_DISPLAY from env
    shm = c.bind("wl_shm", 1, on_shm)        # on_shm(opcode, args_bytes, t_seen_ns)
    c.roundtrip()
    c.send(obj, opcode, u32(a), i32(b), string("x"), fds=[fd])

Each event goes to the handler registered for its object with the CLOCK_MONOTONIC time (ns) at which the read that
brought it returned: `probes.photon` reports that time (D-095). `decode(body, "uis")` reads an event's arguments
(`u` uint, `i` int, `s` string, `a` array, `o` object, `n` new id); an fd an event carries is taken with `take_fd()` in
its order. `bench_kit.vkbd` keeps its own smaller client (requests only).

Opcodes are each interface's request or event index in its protocol XML (wayland.xml, xdg-shell, presentation-time,
wlr-screencopy-unstable-v1), named where they are sent.
"""
import mmap
import os
import select
import socket
import struct
import time

SUN_PATH_MAX = 107  # sun_path is 108 bytes on Linux, the NUL one of them
MAX_FDS = 28        # libwayland's per-message limit


class Error(RuntimeError):
    """A protocol error from the compositor, a closed connection, or a global it does not offer."""


def u32(*v):
    return struct.pack(f"={len(v)}I", *v)


def i32(*v):
    return struct.pack(f"={len(v)}i", *v)


def string(s):
    b = s.encode() + b"\0"
    return u32(len(b)) + b + b"\0" * (-len(b) % 4)


def array(b):
    return u32(len(b)) + b + b"\0" * (-len(b) % 4)


def decode(body, sig):
    """The arguments of an event body by signature: u, o, n -> int; i -> int (signed); s -> str or None; a -> bytes."""
    out, at = [], 0
    for ch in sig:
        if ch in "uon":
            out.append(struct.unpack_from("=I", body, at)[0])
            at += 4
        elif ch == "i":
            out.append(struct.unpack_from("=i", body, at)[0])
            at += 4
        elif ch in "sa":
            n = struct.unpack_from("=I", body, at)[0]
            raw = body[at + 4:at + 4 + n]
            at += 4 + n + (-n % 4)
            out.append(raw if ch == "a" else (raw[:-1].decode(errors="replace") if n else None))
        else:
            raise ValueError(f"unknown signature letter {ch!r}")
    return out


def socket_path(env):
    disp = env.get("WAYLAND_DISPLAY") or "wayland-0"
    path = disp if disp.startswith("/") else os.path.join(env.get("XDG_RUNTIME_DIR") or "", disp)
    if len(os.fsencode(path)) > SUN_PATH_MAX:
        raise Error(f"the Wayland socket path is {len(os.fsencode(path))} bytes, over {SUN_PATH_MAX}: {path}")
    return path


class Connection:
    def __init__(self, env=None):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        self.sock.connect(socket_path(env if env is not None else os.environ))
        self.next_id = 2  # 1 is wl_display
        self.handlers = {1: self._display}
        self.rbuf, self.fds = b"", []
        self.globals = []  # (name, interface, version), in the order announced
        self.registry = self.new_id(self._registry)
        self.send(1, 1, u32(self.registry))  # wl_display.get_registry
        self.roundtrip()

    # ---------- objects ----------
    def new_id(self, handler=None):
        oid, self.next_id = self.next_id, self.next_id + 1
        self.handlers[oid] = handler
        return oid

    def offered(self, interface):
        return [(n, v) for n, i, v in self.globals if i == interface]

    def bind(self, interface, version, handler=None, name=None):
        """Bind a global at min(version, the offered one); `name` picks one of several (outputs). Returns (id, version)."""
        offers = [(n, v) for n, v in self.offered(interface) if name is None or n == name]
        if not offers:
            raise Error(f"the compositor offers no {interface}")
        n, v = offers[0]
        v = min(v, version)
        oid = self.new_id(handler)
        self.send(self.registry, 0, u32(n), string(interface), u32(v, oid))  # wl_registry.bind
        return oid, v

    # ---------- the wire ----------
    def send(self, obj, opcode, *args, fds=()):
        payload = b"".join(args)
        msg = u32(obj, ((8 + len(payload)) << 16) | opcode) + payload
        if fds:
            socket.send_fds(self.sock, [msg], list(fds))
        else:
            self.sock.sendall(msg)

    def take_fd(self):
        if not self.fds:
            raise Error("an event carries an fd the socket did not deliver")
        return self.fds.pop(0)

    def read(self, timeout=None):
        """Wait up to `timeout` s (None: forever) for data, read it, and dispatch every complete event with the
        CLOCK_MONOTONIC ns at which the read returned. Returns that time, or None on a timeout."""
        if timeout is not None and not select.select([self.sock], [], [], timeout)[0]:
            return None
        data, fds, _flags, _addr = socket.recv_fds(self.sock, 65536, MAX_FDS)
        t = time.monotonic_ns()
        if not data:
            raise Error("the compositor closed the connection")
        self.rbuf += data
        self.fds.extend(fds)
        while len(self.rbuf) >= 8:
            obj, word = struct.unpack_from("=II", self.rbuf)
            size = word >> 16
            if size < 8:
                raise Error(f"a malformed event header (size {size})")
            if len(self.rbuf) < size:
                break
            body, self.rbuf = self.rbuf[8:size], self.rbuf[size:]
            h = self.handlers.get(obj)
            if h:
                h(word & 0xFFFF, body, t)
        return t

    def roundtrip(self, timeout=5.0):
        """wl_display.sync and dispatch until its callback; raises after `timeout` s."""
        done = []
        cb = self.new_id(lambda op, body, t: done.append(t))
        self.send(1, 0, u32(cb))  # wl_display.sync
        end = time.monotonic() + timeout
        while not done:
            left = end - time.monotonic()
            if left <= 0:
                raise Error(f"no answer to wl_display.sync in {timeout} s")
            self.read(left)
        return done[0]

    def close(self):
        for fd in self.fds:
            os.close(fd)
        self.fds = []
        self.sock.close()

    # ---------- wl_display, wl_registry ----------
    def _display(self, op, body, t):
        if op == 0:  # error(object, code, message)
            oid, code, msg = decode(body, "uus")
            raise Error(f"protocol error on object {oid}, code {code}: {msg}")
        if op == 1:  # delete_id(id)
            self.handlers.pop(decode(body, "u")[0], None)

    def _registry(self, op, body, t):
        if op == 0:  # global(name, interface, version)
            self.globals.append(tuple(decode(body, "usu")))
        elif op == 1:  # global_remove(name)
            name = decode(body, "u")[0]
            self.globals = [g for g in self.globals if g[0] != name]


class ShmBuffer:
    """One wl_buffer over a memfd (format, width, height, stride as the compositor named them); `data` maps it. `keep_fd`: the
    memfd stays open as `fd`, for another process to map."""

    def __init__(self, conn, shm, width, height, stride, fmt, handler=None, keep_fd=False):
        size = stride * height
        fd = os.memfd_create("bench-kit-shm", os.MFD_CLOEXEC)
        try:
            os.ftruncate(fd, size)
            self.data = mmap.mmap(fd, size)
            pool = conn.new_id()
            conn.send(shm, 0, u32(pool), i32(size), fds=[fd])  # wl_shm.create_pool(id, fd, size)
        finally:
            self.fd = fd if keep_fd else None
            if not keep_fd:
                os.close(fd)
        self.id = conn.new_id(handler)
        conn.send(pool, 0, u32(self.id), i32(0, width, height, stride), u32(fmt))  # wl_shm_pool.create_buffer
        conn.send(pool, 1)  # wl_shm_pool.destroy: the buffer keeps the memory
        self.width, self.height, self.stride, self.format = width, height, stride, fmt

    def fill(self, gray):
        """Every pixel the same gray, as XRGB8888 / ARGB8888 bytes (B, G, R, 255)."""
        self.data[:] = bytes((gray, gray, gray, 255)) * (len(self.data) // 4)

    def level(self):
        """The mean of B, G and R over the buffer, 0-255 (XRGB8888 / ARGB8888, little endian)."""
        b = self.data[:]
        row = self.width * 4
        if self.stride != row:  # padding at each row's end is not picture
            b = b"".join(b[y * self.stride:y * self.stride + row] for y in range(self.height))
        n = len(b) // 4
        return (sum(b[0::4]) + sum(b[1::4]) + sum(b[2::4])) / (3 * n) if n else 0.0


def stamp_ns(sec_hi, sec_lo, nsec):
    """A wire timestamp (wp_presentation, screencopy `ready`) as ns."""
    return ((sec_hi << 32) | sec_lo) * 1_000_000_000 + nsec
