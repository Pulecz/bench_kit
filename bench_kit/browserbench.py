# SPDX-License-Identifier: GPL-3.0-or-later
"""A web page's own clocks in Chromium and Firefox, as kit rows (T-080, DESIGN 16, D-067; spike S14).

    uv run --script tools/browserbench.py --page LABEL=URL [--page ...] [--mark NAME[@LABEL,...] ...]
        [--before-run LABEL=CMD ...] --runs N --out FILE.csv

Per engine x page x run, in a fresh browsing context, headless: `ttfb_ms`, `response_end_ms` (0.2.40: the last byte
of the document, so a streamed page splits the server's time from the browser's; Chromium only, an invalid row in
Firefox, whose own clock stops at the first part of a streamed page: T-128), `dcl_ms`, `load_ms`, one `mark:<name>`
row per asked mark (times, from the page's time origin); `fcp_ms`, `lcp_ms` (frame times: the note names them so);
`longtask_max_ms` where the engine has the Long Tasks API, else an invalid row "not available" (never 0); the
driver's `nav_wall_ms` (the navigation command until the load event, on the driver's clock); and the in-run monitor's
foreign cores (D-026). The observers are registered before the page's first script (S14 phase 1b). A mark that never
comes within the timeout is an invalid row with that reason. `--mark NAME` is asked on every page; `NAME@LABEL,...`
only on those pages, so a page that never sets a mark (a grid mark on a page without a grid) does not wait the whole
timeout for it on every run. `--before-run LABEL=CMD` (0.2.32, D-073) runs `sh -c CMD` before every run of that page in
each engine, outside the timed window and the monitor's (a cold page: drop the server's files from the page cache and
restart it); its output goes to `<out>.before-run.log`, and a command that fails or outlasts 300 s makes that run's
rows invalid with the reason, never the batch. `--redact-page LABEL` (0.2.40, D-081) keeps that page's URL out of
the manifest and the error notes (`<redacted>`): a page whose path names a private record.

The module imports only the standard library; the drivers import playwright (Chromium) and websockets (Firefox's
WebDriver BiDi) when they start, so `tools/browserbench.py` runs it under `uv run --script` with both pinned (D-067).
Each browser runs in its own process group and is stopped by it, never by name (D-002).
"""
import asyncio
import ipaddress
import json
import os
import posixpath
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from . import clean, manifest, marker, ownership, results
from .probes import disturb

CHROMIUM = "/usr/bin/chromium"
FIREFOX = "/usr/bin/firefox"
ENGINES = ("chromium", "firefox")
HOOK_S = 300  # the longest a --before-run command may take
SPARE_S = 10  # beyond --timeout, for an answer to arrive; and all that opening or closing a page may take
START_S = 60  # the longest a browser may take to start
ANSWER_MAX = 1 << 16  # characters of a page's answer; its clocks take a few hundred
MESSAGE_MAX = 4 << 20  # bytes of one message from a browser
# A clock an engine gives and gets wrong: an invalid row with the reason, never the number (T-128, D-149)
WRONG = {("firefox", "response_end"): "not available: firefox's responseEnd is the end of a streamed page's first part, not its last byte"}
FRAME_NOTE = "a frame time: when a frame carrying the content was produced (headless; DESIGN 16)"

# Before the page's first script (Playwright add_init_script, BiDi script.addPreloadScript). An entry type the engine
# does not list in `supportedEntryTypes` is null, never an empty list: Firefox observes "longtask" silently (S14 1b).
EARLY_JS = """() => {
  const supported = (PerformanceObserver.supportedEntryTypes || []);
  const watch = (type) => {
    if (!supported.includes(type)) return null;
    const seen = [];
    try {
      new PerformanceObserver((l) => { for (const e of l.getEntries()) seen.push(e); }).observe({ type, buffered: true });
    } catch (e) { return null; }
    return seen;
  };
  window.__bk = { longtask: watch("longtask"), lcp: watch("largest-contentful-paint") };
}"""


def collect_js(marks, timeout_ms):
    """The function the driver calls after the load event: waits for each asked mark (up to `timeout_ms` in all),
    lets a late LCP entry land, and returns the page's own timings in ms from its time origin (null when absent), as JSON text.
    The page can have changed every function in it, so what leaves the page is one text of a bounded length, or null."""
    inner = """async () => {
  const marks = %s, deadline = performance.now() + %d;
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const mark = (n) => performance.getEntriesByName(n, "mark")[0] || null;
  while (marks.some((n) => !mark(n)) && performance.now() < deadline) await wait(10);
  await wait(100);
  const nav = performance.getEntriesByType("navigation")[0] || null;
  const fcp = performance.getEntriesByName("first-contentful-paint")[0] || null;
  const bk = window.__bk || { longtask: null, lcp: null };
  const out = {
    supported: PerformanceObserver.supportedEntryTypes || [],
    early: !!window.__bk,
    ttfb: nav ? nav.responseStart : null,
    response_end: nav ? nav.responseEnd : null,
    dcl: nav ? nav.domContentLoadedEventEnd : null,
    load: nav ? nav.loadEventEnd : null,
    fcp: fcp ? fcp.startTime : null,
    lcp: bk.lcp && bk.lcp.length ? bk.lcp[bk.lcp.length - 1].startTime : null,
    longtask_max: bk.longtask === null ? null : bk.longtask.reduce((a, e) => Math.max(a, e.duration), 0),
    marks: {},
  };
  for (const n of marks) { const m = mark(n); out.marks[n] = m ? m.startTime : null; }
  return JSON.stringify(out);
}""" % (json.dumps(list(marks)), int(timeout_ms))
    return """async () => {
  let s = null;
  try { s = await (%s)(); } catch (e) { return null; }
  return typeof s === "string" && s.length <= %d ? s : null;
}""" % (inner, ANSWER_MAX)


class Told(RuntimeError):
    """An error in this module's own words: nothing in it comes from the page or its address."""


class Hung(Told):
    """The page or its browser gave no answer in time, or the browser is gone. The run is invalid, and the browser is replaced: a
    page in an endless loop would run on beside every later run."""


def parsed(text):
    """The object in the text a page's collector returned."""
    if not isinstance(text, str):
        raise Told("the page changed the collector: it failed, or returned no text of a sensible length")
    try:
        return clean.parsed(text)
    except (ValueError, RecursionError):
        raise Told("the page changed the collector: it returned no JSON") from None


def checked(got):
    """What a page's collector returned, or an error that names what is wrong with it: the page can change every function the
    collector calls."""
    if not isinstance(got, dict):
        raise Told(f"collector returned {type(got).__name__}, not an object")
    marks, supported = got.get("marks") or {}, got.get("supported") or []
    if not isinstance(marks, dict) or not isinstance(supported, list):
        raise Told("collector returned marks or supported entry types of another kind")
    times = {k: got.get(k) for k in ("ttfb", "response_end", "dcl", "load", "fcp", "lcp", "longtask_max")}
    for name, v in (*times.items(), *(("a mark", v) for v in marks.values())):  # a mark's name can be the page's
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not abs(v) < 1e12):
            raise Told(f"collector returned no number for {name}")
    return got


def rows(engine, got, marks, nav_wall_ms):
    """(metric, unit, value, valid, note) rows from one collected page: pure, so it is tested without a browser."""
    out = [("nav_wall_ms", "ms", round(nav_wall_ms, 2), True, "the driver's clock: the navigation command to load")]
    for key, metric in (("ttfb", "ttfb_ms"), ("response_end", "response_end_ms"), ("dcl", "dcl_ms"), ("load", "load_ms")):
        why = WRONG.get((engine, key))
        v = None if why else got.get(key)
        out.append((metric, "ms", round(v, 2) if v is not None else "", v is not None,
                    "" if v is not None else why or f"{engine} reported no {key}"))
    for key, metric in (("fcp", "fcp_ms"), ("lcp", "lcp_ms")):
        v = got.get(key)
        out.append((metric, "ms", round(v, 2) if v is not None else "", v is not None,
                    FRAME_NOTE if v is not None else f"{engine} reported no {key}"))
    if "longtask" in (got.get("supported") or []) and got.get("early"):
        out.append(("longtask_max_ms", "ms", round(got.get("longtask_max") or 0.0, 2), True, "observer at document start"))
    else:
        out.append(("longtask_max_ms", "ms", "", False, f"not available: {engine} has no Long Tasks API"))
    for name in marks:
        v = (got.get("marks") or {}).get(name)
        out.append((f"mark:{name}", "ms", round(v, 2) if v is not None else "", v is not None,
                    "" if v is not None else "the mark never came within the timeout"))
    return out


class Chromium:
    """Playwright's Chromium driver against the system chromium (D-067), headless, in Chromium's own sandbox (Playwright turns
    it off unless asked); a new context per run. Playwright's asyncio side, because its `evaluate` has no time limit and only
    here can the caller set one."""

    def __init__(self):
        from playwright.async_api import async_playwright  # noqa: PLC0415 - only under `uv run --script` (D-067)
        self.pw = self.browser = None
        self.loop = asyncio.Runner()
        try:
            self.pw = self._do(async_playwright().start(), START_S)
            self.browser = self._do(self.pw.chromium.launch(executable_path=CHROMIUM, headless=True, chromium_sandbox=True), START_S)
        except BaseException:
            self.close()
            raise
        self.version = f"chromium {self.browser.version}"

    def _do(self, call, seconds):
        return self.loop.run(asyncio.wait_for(call, seconds))

    def run(self, url, collect, timeout_s):
        try:
            ctx = self._do(self.browser.new_context(viewport={"width": 1280, "height": 720}), SPARE_S)
            try:
                got = self._run_in(ctx, url, collect, timeout_s)
            except TimeoutError:
                raise
            except BaseException:  # a page that did not load, say: Playwright's own error, and its browser is well
                self._do(ctx.close(), SPARE_S)
                raise
            self._do(ctx.close(), SPARE_S)
            return got
        except TimeoutError:
            raise Hung(f"no answer within {timeout_s + SPARE_S:g} s") from None

    def _run_in(self, ctx, url, collect, timeout_s):
        self._do(ctx.add_init_script(script=f"({EARLY_JS})()"), SPARE_S)
        page = self._do(ctx.new_page(), SPARE_S)
        t0 = time.monotonic()
        self._do(page.goto(url, wait_until="load", timeout=timeout_s * 1000), timeout_s + SPARE_S)
        wall = (time.monotonic() - t0) * 1000
        return parsed(self._do(page.evaluate(collect), timeout_s + SPARE_S)), wall

    def close(self):
        """The browser, then Playwright's own process, which ends a browser that did not close."""
        for end in (self.browser and self.browser.close, self.pw and self.pw.stop):
            if end:
                try:
                    self._do(end(), SPARE_S)
                except Exception:  # noqa: BLE001 - the next one ends it
                    pass
        self.loop.close()


class Firefox:
    """The system firefox over its native WebDriver BiDi (D-067), headless, a scratch profile; a new user context per
    run, so no run shares another's cache or storage. Its own process group, stopped by it. The port it is steered by is on
    127.0.0.1 and asks for no password: for machines with one user only (SECURITY.md)."""

    PREFS = {"browser.shell.checkDefaultBrowser": False, "app.update.disabledForTesting": True,
             "datareporting.policy.dataSubmissionEnabled": False, "toolkit.telemetry.enabled": False,
             "browser.aboutwelcome.enabled": False, "browser.startup.page": 0}
    gone = ()  # what the connection raises once it is closed
    ws = proc = None

    def __init__(self):
        from websockets.exceptions import ConnectionClosed  # noqa: PLC0415 - only under `uv run --script` (D-067)
        from websockets.sync.client import connect  # noqa: PLC0415
        self.gone = ConnectionClosed
        self.profile = Path(tempfile.mkdtemp(prefix="bk-firefox-"))
        try:
            self._start(connect)
        except BaseException:
            self.close()
            raise

    def _start(self, connect):
        (self.profile / "user.js").write_text("".join(f'user_pref("{k}", {json.dumps(v)});\n' for k, v in self.PREFS.items()))
        self.proc = subprocess.Popen([FIREFOX, "--headless", "--no-remote", "--profile", str(self.profile),
                                      "--remote-debugging-port", "0"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
        url = self._listening()
        self.ws = connect(url.rstrip("/") + "/session", max_size=MESSAGE_MAX, open_timeout=30)
        self.n = 0
        caps = self.send("session.new", {"capabilities": {}})["capabilities"]
        self.version = f"firefox {caps.get('browserVersion', '?')}"
        self.send("script.addPreloadScript", {"functionDeclaration": EARLY_JS})

    def _listening(self):
        """The ws address firefox prints to stderr, or an error if it never comes."""
        found = []

        def read():
            for line in self.proc.stderr:
                m = re.search(r"WebDriver BiDi listening on (ws://\S+)", line)
                if m and not found:
                    found.append(m.group(1))
        threading.Thread(target=read, daemon=True).start()
        t0 = time.monotonic()
        while not found and time.monotonic() - t0 < 60 and self.proc.poll() is None:
            time.sleep(0.05)
        if not found:
            raise RuntimeError("browserbench: firefox printed no BiDi address within 60 s")
        return found[0]

    def send(self, method, params, seconds=130):
        end = time.monotonic() + seconds
        self.n += 1
        try:
            self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
            while (left := end - time.monotonic()) > 0:
                msg = clean.parsed(self.ws.recv(timeout=left))
                if msg.get("id") == self.n:
                    if msg.get("type") == "error":
                        raise RuntimeError(f"bidi {method}: {msg.get('error')}: {msg.get('message')}")
                    return msg["result"]
        except self.gone:
            raise Hung(f"the browser is gone, or sent more than {MESSAGE_MAX >> 20} MiB at once") from None
        raise TimeoutError(f"bidi {method}: events, but no answer")

    def run(self, url, collect, timeout_s):
        try:
            uc = self.send("browser.createUserContext", {}, SPARE_S)["userContext"]  # its own cookies, storage and cache
            try:
                got = self._run_in(uc, url, collect, timeout_s)
            except (TimeoutError, Hung):
                raise
            except BaseException:
                self.send("browser.removeUserContext", {"userContext": uc}, SPARE_S)
                raise
            self.send("browser.removeUserContext", {"userContext": uc}, SPARE_S)
            return got
        except TimeoutError:
            raise Hung(f"no answer within {timeout_s + SPARE_S:g} s") from None

    def _run_in(self, uc, url, collect, timeout_s):
        """The tab goes with its user context, which `run` removes."""
        ctx = self.send("browsingContext.create", {"type": "tab", "userContext": uc}, SPARE_S)["context"]
        t0 = time.monotonic()
        self.send("browsingContext.navigate", {"context": ctx, "url": url, "wait": "complete"}, timeout_s + SPARE_S)
        wall = (time.monotonic() - t0) * 1000  # to the load event, as Chromium's; never the collector's mark wait
        # `collect` already returns a JSON string (collect_js); wrapping it in JSON.stringify again made `got` a str
        r = self.send("script.callFunction", {"functionDeclaration": collect, "target": {"context": ctx},
                                              "awaitPromise": True}, timeout_s + SPARE_S)
        if r.get("type") != "success":
            raise Told("the page changed the collector: it failed")
        return parsed(r["result"].get("value")), wall

    def _kill(self):
        """The process group this driver started (start_new_session), by its recorded pid; never by name (D-002)."""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.proc.pid, sig)
                self.proc.wait(timeout=20)
                return
            except ProcessLookupError:
                return
            except subprocess.TimeoutExpired:
                continue

    def close(self):
        if self.ws is not None:
            try:
                self.send("browser.close", {}, SPARE_S)
            except Exception:  # noqa: BLE001 - the process group is stopped next anyway
                pass
        if self.proc is not None:
            self._kill()
        shutil.rmtree(self.profile, ignore_errors=True)


DRIVERS = {"chromium": Chromium, "firefox": Firefox}


def _pages(specs):
    out = []
    for spec in specs:
        label, _, url = spec.partition("=")
        if not label or not url:
            raise SystemExit(f"browserbench: --page {spec!r}: want LABEL=URL")
        out.append((label, url))
    return out


def _written_out(host):
    """An IPv6 address in the two forms without `::`, as some programs log it; none for another host."""
    try:
        groups = ipaddress.IPv6Address(host.partition("%")[0]).exploded.split(":")
    except ValueError:
        return []
    return [":".join(groups), ":".join(g.lstrip("0") or "0" for g in groups)]


def _url_pairs(urls):
    """[(a `clean.Spelled`, "<redacted>")] for each URL whole, its path and its query, and for every piece between two separators on its
    own, since a log can show any of them without the rest (the host, a login, one directory, one value). Nothing under four
    characters: `?1` would take every 1 out of a text. A name of this machine itself (localhost, 127.0.0.1) stays."""
    forms = set()
    for url in urls:
        u = urlsplit(url)
        login, _, host = u.netloc.rpartition("@")
        name = u.hostname or ""
        try:
            puny = name.encode("idna").decode()
        except UnicodeError:  # a label too long, or empty
            puny = name
        for path in {u.path, posixpath.normpath(u.path) if u.path else ""}:
            forms |= {path, u.query, u.fragment, f"{path}?{u.query}" if u.query else ""}
            forms |= {urlunsplit((u.scheme, h, path or "/", u.query, u.fragment)) for h in (u.netloc, host, name, puny)}
        forms |= {url, *re.split(r"[/;]", u.path), *re.split(r"[&=;]", u.query), u.fragment, *login.split(":"), login}
        if not re.fullmatch(r"localhost|127\.[\d.]+|::1", name):
            forms |= {host, name, puny, *_written_out(name)}
    forms |= {unquote(f) for f in forms} | {unquote(f.replace("+", " ")) for f in forms}
    forms = [f for f in forms if len(f) > 3]
    return [(clean.Spelled(forms), "<redacted>")] if forms else []


def _redacted(text, urls):
    return clean.paths(text, _url_pairs(urls))


LEFT_OUT = "<left out>"
ADDRESS = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://(?:[A-Za-z0-9.-]*|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~/-]*)?)(?:\?([^#]*))?(#.*)?", re.S)
QUERY_NAME = re.compile(r"[A-Za-z0-9._~-]+=")
# a command's own program: before it nothing but `NAME=value` in which no command stands, behind it a blank or the end of the command
PROGRAM = re.compile(r"\s*(?:[A-Za-z_][A-Za-z0-9_]*=(?:[^\s$`'\"\\;&|<>()]|'[^']*'|\"[^\"$`\\]*\")*\s+)*((?:~/)?[A-Za-z0-9._/+-]+)(?=[\s;&|<>]|$)")


def _public(url):
    """An address as a record may hold it: scheme, host, port and path, the names in its query, and that is all (D-172). A page that is
    not named by `--redact-page` can carry a password too, in more places than a list has: what does not look like such an address from
    its first character to its last is left out whole."""
    m = None if "@" in url else ADDRESS.fullmatch(url)
    if not m:
        return LEFT_OUT
    names = [n[0] + "..." if (n := QUERY_NAME.match(part)) else "..." for part in m[2].split("&")] if m[2] is not None else []
    return m[1] + ("?" + "&".join(names) if m[2] is not None else "") + ("#..." if m[3] else "")


def _program(cmd):
    """The program a `--before-run` command starts with, or `?`: what stands behind it, or before it as `NAME=value`, can be a secret, and
    so can a word that a shell would take apart (D-172)."""
    m = PROGRAM.match(cmd)
    return m[1] if m else "?"


def _told(text):
    """An error's text with each address in it as `_public` has it, also one without its scheme: a page can send the browser on to one
    with a key in it."""
    def one(m):
        word = m[0].strip("\"'<>(),.;:")
        if not (re.search(r":[/\\]|@", word) or "=" in word and re.search(r"[/?#;]", word)):
            return m[0]
        before, _, after = m[0].partition(word)
        return before + _public(word) + after
    return re.sub(r"\S+", one, text)


CODE = re.compile(r"net::ERR_[A-Z_]+|NS_ERROR_[A-Z_]+|Timeout \d+ms exceeded")


def _why(e, private, hidden):
    """An error as a row's note. Of a `hidden` page, a private one or one whose address is not recorded whole, only what cannot hold the
    address in any spelling: the kind of the error, a browser's own code, or this module's own words."""
    kind = e.__class__.__name__
    if isinstance(e, Told):
        return f"{kind}: {e}"[:200]
    if not hidden:
        return _redacted(_told(f"{kind}: {e}"), private)[:200]
    code = CODE.search(str(e))
    known = code and not any(code[0].lower() in unquote(url).lower() for url in private)
    return f"{kind}: {code[0]}" if known else f"{kind}: its text is left out, it can hold the page's address"


def _hooks(specs, labels):
    """`--before-run LABEL=CMD` -> {label: CMD}: one command per page, on a page `--page` names."""
    out = {}
    for spec in specs:
        label, _, cmd = spec.partition("=")
        if not label or not cmd.strip():
            raise SystemExit(f"browserbench: --before-run {spec!r}: want LABEL=CMD")
        if label not in labels:
            raise SystemExit(f"browserbench: --before-run {spec!r}: no --page is labelled {label!r}")
        if label in out:
            raise SystemExit(f"browserbench: --before-run {label!r} given twice")
        out[label] = cmd
    return out


def _before(cmd, log, private=()):
    """Run one --before-run command, its output appended to `log`. -> "" or why that run is invalid. Its output goes
    to a file, never a pipe: a server it starts in the background would hold a pipe open until the timeout."""
    with open(log, "ab", opener=ownership.closed) as fh:
        try:
            rc = subprocess.run(["sh", "-c", cmd], stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                timeout=HOOK_S).returncode
        except subprocess.TimeoutExpired:
            return f"--before-run did not end within {HOOK_S} s"
        finally:
            clean.file(log, _url_pairs(private) + clean.pairs())
    return f"--before-run exited {rc}" if rc else ""


def _marks(specs, labels):
    """`--mark NAME` (every page) or `NAME@LABEL,LABEL` (only those pages) -> {label: [names]} in the asked order."""
    out = {label: [] for label in labels}
    for spec in specs:
        name, at, only = spec.partition("@")
        on = [x for x in only.split(",") if x] if at else list(labels)
        if not name or (at and not on):
            raise SystemExit(f"browserbench: --mark {spec!r}: want NAME or NAME@LABEL[,LABEL]")
        for label in on:
            if label not in out:
                raise SystemExit(f"browserbench: --mark {spec!r}: no --page is labelled {label!r}")
            out[label].append(name)
    return out


@clean.program
def main(argv=None):
    ap = clean.Parser(prog="browserbench", description=__doc__.splitlines()[0])
    ap.add_argument("--page", action="append", required=True, metavar="LABEL=URL", help="a page to time; repeatable")
    ap.add_argument("--mark", action="append", default=[], metavar="NAME[@LABEL,...]",
                    help="a performance.mark to read, on every page or only the labelled ones; repeatable")
    ap.add_argument("--before-run", action="append", default=[], metavar="LABEL=CMD",
                    help="a shell command run before each run of that page in each engine, untimed (a cold page); "
                         "one per page")
    ap.add_argument("--engines", default=",".join(ENGINES), help="comma list (default both)")
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--timeout", type=float, default=20.0,
                    help="seconds for the navigation, and again for the marks; a page that gives no answer 10 s after that is an "
                         "invalid run, and its browser is started again")
    ap.add_argument("--out", required=True)
    ap.add_argument("--project", default="browserbench")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parent.parent),
                    help="the repo whose state the manifest records (the consumer's)")
    ap.add_argument("--no-monitor", action="store_true", help="skip the in-run foreign-core monitor")
    ap.add_argument("--redact-page", action="append", default=[], metavar="LABEL",
                    help="keep that page's URL out of the manifest and the notes (a private record's path); repeatable")
    a = ap.parse_args(argv)
    kit = Path(__file__).resolve().parent.parent
    if subprocess.run([sys.executable, "-I", str(kit / "tools" / "marker.py")]).returncode != 0:
        raise SystemExit("browserbench: the box is busy (tools/marker.py): no browser starts")
    pages = _pages(a.page)
    engines = [e for e in a.engines.split(",") if e]
    for e in engines:
        if e not in DRIVERS:
            raise SystemExit(f"browserbench: unknown engine {e!r} (want {', '.join(ENGINES)})")
    marks = _marks(a.mark, [label for label, _ in pages])
    for label in a.redact_page:
        if label not in dict(pages):
            raise SystemExit(f"browserbench: --redact-page {label!r}: no --page is labelled {label!r}")
    private = [url for label, url in pages if label in a.redact_page]
    hooks = _hooks(a.before_run, [label for label, _ in pages])
    collect = {label: collect_js(marks[label], int(a.timeout * 1000)) for label, _ in pages}
    out = Path(a.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    head = {"date": time.strftime("%Y-%m-%d"), "pages": ",".join(label for label, _ in pages),
            "marks": ",".join(a.mark), "runs": a.runs, "engines": ",".join(engines)}
    if hooks:
        head["before_run"] = ",".join(hooks)
    hook_log = out.with_name(out.name + ".before-run.log")
    mon = None if a.no_monitor else disturb.Monitor()
    if mon:
        head["monitor"] = mon.describe()
    drivers, versions = {}, {}
    m_start = manifest.capture("start")
    w = results.Writer(out, head)
    try:
        with marker.hold("timed", a.project,
                         f"browserbench {len(pages)} pages x {len(engines)} engines x {a.runs} runs"):
            if mon:
                mon.start()
            for name in engines:
                drivers[name] = DRIVERS[name]()
                versions[name] = drivers[name].version
                clean.tell(f"browserbench: {versions[name]}")
            for r in range(1, a.runs + 1):
                for name in engines:
                    for label, url in pages:
                        hook_fail = _before(hooks[label], hook_log, private) if label in hooks else ""
                        before = mon.mark() if mon else None
                        got, wall, fail = {}, 0.0, hook_fail
                        if not hook_fail:
                            try:
                                got, wall = drivers[name].run(url, collect[label], a.timeout)
                                got = checked(got)
                            except Exception as e:  # noqa: BLE001 - one failed nav is one invalid run, not the batch
                                hidden = label in a.redact_page or _public(url) != url
                                got, wall, fail = {}, 0.0, _why(e, [*private, url] if hidden else private, hidden)
                                if isinstance(e, Hung):
                                    clean.tell(f"browserbench: run {r} {name} {label}: {fail}; its browser is started again")
                                    drivers.pop(name).close()
                                    drivers[name] = DRIVERS[name]()
                                    versions[name] = drivers[name].version
                        foreign = mon.window(before, mon.mark()) if mon else {}
                        for metric, unit, value, valid, note in rows(name, got, marks[label], wall):
                            ok = valid and not fail
                            w.row(contender=name, version=versions[name], condition=label, metric=metric, unit=unit,
                                  run=r, value=value if ok else "", valid="yes" if ok else "no", note=fail or note)
                        for metric, val in foreign.items():
                            w.row(contender=name, version=versions[name], condition=label, metric=metric, unit="cores",
                                  run=r, value=val, valid="yes", note="")
    finally:
        for d in drivers.values():
            try:
                d.close()
            except Exception:  # noqa: BLE001 - shutting down; one engine's failure must not hide another's
                pass
        if mon:
            mon.stop()
        w.close()
        static, pk = manifest.static(a.project, a.repo, contenders=versions,
                                     extra={"rig": {"kind": "a browser of its own, headless"},
                                            "pages": {label: "<redacted>" if label in a.redact_page else _public(url)
                                                      for label, url in pages},
                                            "marks": marks,
                                            "before_run": {k: _redacted(_program(v), private) for k, v in hooks.items()}})
        try:
            manifest.write(out, static, pk, m_start, manifest.capture("end"))
        finally:
            if hooks and hook_log.exists():  # a server that a hook left running wrote into it since
                clean.file(hook_log, _url_pairs(private) + clean.pairs())
    clean.tell(f"browserbench: {a.runs} runs x {len(engines)} engines x {len(pages)} pages -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
