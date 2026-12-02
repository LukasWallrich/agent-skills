#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "fetchpdf @ git+https://github.com/The-Metascience-Observatory/fetchpdf@82a4c474178a3e4245da82542c3a25434674e48e",
#   "requests",
#   "boto3",
# ]
# ///
"""Fetch a paywalled PDF through the user's logged-in Chrome.

The Chrome layer here is shared: `download_paper.py` imports it for its browser
step, and this file's CLI uses it directly.

Backends (selected automatically by `open_tab()`):
  - OpenCode `browse` (preferred when installed and paired to the user's Chrome):
    opens a dedicated background tab via `browse`, with zero focus steal, no
    minimised worker window, no single-Chrome exclusivity, and in-page `handoff`
    prompts for interactive sign-ins / bot checks.
  - macOS AppleScript fallback (`ChromeTab`): addresses ONE tab in a minimised
    worker window by its AppleScript `id` when `browse` is unavailable (or when
    `DOWNLOAD_PAPER_BACKEND=applescript`).

Routes:
  1. Navigate-then-fetch — point the tab at a PDF URL, wait until Chrome renders
     it as `application/pdf`, then read the bytes with an in-page credentialed
     `fetch`. The asset host is same-origin once the tab is on it, so CORS
     allows the read, and bot-check interstitials (Cloudflare, Anubis, Imperva)
     clear themselves while the poll runs.
  2. EBSCOhost (--ebsco) — best for psychology (APA PsycInfo, and Springer /
     Cloudflare-blocked papers EBSCO indexes). Search BY DOI, read the record id,
     open the PDF viewer, take the signed content.ebscohost.com URL out of the
     viewer's resource timings, and curl it. That signed URL is
     SELF-AUTHENTICATING — no cookies, no CORS dance.
  3. Direct publisher PDF — the publisher's canonical PDF URL fetched with a
     domain-aware cookie jar exported from the browser.

Prereqs: log in once at the publisher / EBSCO in your real Chrome (via your
institution / OpenAthens). Either OpenCode `browse` paired to Chrome, or (macOS
fallback) Chrome's *View ▸ Developer ▸ Allow JavaScript from Apple Events*
enabled once. For route 3 also run `export-cookies` afterwards.

Usage:
  ./institutional_fetch.py interactive --doi-file dois.txt --out ./pdfs
  ./institutional_fetch.py --doi 10.1037/edu0000827 --ebsco [--out out.pdf]
  ./institutional_fetch.py --doi 10.1080/00224545.2024.2439953
  ./institutional_fetch.py export-cookies         # after logging in

Set INSTITUTION_EBSCO_PROFILE to your library's cluster id — the <cluster> in the
research.ebsco.com/c/<cluster>/... URL you land on after logging in.

Gotchas learned the hard way:
  - Chrome's AppleScript tab `id` compares as a STRING. A numeric `=` matches
    nothing and every command silently does nothing.
  - Chrome's PDF viewer refuses to serialise a Promise back to AppleScript, so
    the in-page fetch parks its base64 on `window` and a poll collects it.
  - A URL served with `Content-Disposition: attachment` never reaches the
    viewer — Chrome drops the file in ~/Downloads and the tab does not move.
    Prefer inline PDF URLs.
  - A full browser cookie set is thousands of cookies; sending all of them to one
    host returns "400 Request Header Or Cookie Too Large". Build a per-domain jar
    so requests sends only the matching host's cookies.
  - Headless browsers are flagged by Cloudflare at most publishers, which is why
    everything here goes through the real, visible browser.
"""
from __future__ import annotations
import argparse, base64, json, os, re, shlex, shutil, subprocess, sys, time
from pathlib import Path
import tempfile
from urllib.parse import quote, urlparse

import fcntl
import itertools

import requests

BU = ["browser-use", "--browser", "real"]
CACHE = Path.home() / ".claude" / "cache" / "pdfs"
COOKIES = Path.home() / ".claude" / "cache" / "browser_cookies.json"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
#: Base64 characters read back per osascript call.
CHUNK = 800_000
#: Base64 characters read back per page.evaluate call in OpenCode `browse`.
#: MUST stay below 100,000: browse silently truncates page.evaluate strings at ~100k.
BROWSE_CHUNK = 80_000
#: Base64 characters accumulated per `browse execute` batch (~3.75 MB PDF bytes).
#: Keeps QuickJS well below its ~15-18 MB OOM ceiling on large scanned PDFs/chapters.
BROWSE_BATCH_CHARS = 5_000_000
_GROUP_SEQ = itertools.count(1)
#: Marker tab of the minimised Chrome window this skill works in (AppleScript fallback).
WORKER_URL = "about:blank#download-paper-worker"
WORKER_LOCK = CACHE / "chrome_worker.lock"


class ChromeError(RuntimeError):
    """Chrome refused a command — no window, JS disabled, tab gone."""


def pdf_urls(doi):
    """Constructable publisher PDF URLs by DOI prefix, inline versions first."""
    p = (doi or "").split("/")[0]
    t = {
        "10.1007": [f"https://link.springer.com/content/pdf/{doi}.pdf"],
        "10.1057": [f"https://link.springer.com/content/pdf/{doi}.pdf"],
        "10.1111": [f"https://onlinelibrary.wiley.com/doi/pdf/{doi}",
                    f"https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}"],
        "10.1002": [f"https://onlinelibrary.wiley.com/doi/pdf/{doi}",
                    f"https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}"],
        "10.1080": [f"https://www.tandfonline.com/doi/pdf/{doi}"],
        "10.1177": [f"https://journals.sagepub.com/doi/pdf/{doi}"],
        "10.1098": [f"https://royalsocietypublishing.org/doi/pdf/{doi}"],
        "10.1371": [f"https://journals.plos.org/plosone/article/file?id={doi}&type=printable"],
    }.get(p, [])
    m = re.search(r"ssrn\.(\d+)", doi or "", re.I)
    if m:
        i = m.group(1)
        t += [f"https://papers.ssrn.com/sol3/Delivery.cfm/{i}.pdf?abstractid={i}&mirid=1"]
    return t


def elsevier_pdf_urls(landing_url):
    """ScienceDirect PDF URLs derived from a `/science/article/pii/<PII>` URL."""
    m = re.search(r"/science/article/(?:abs/)?pii/([A-Za-z0-9]+)", landing_url or "")
    if not m:
        return []
    base = f"https://www.sciencedirect.com/science/article/pii/{m.group(1)}/pdfft"
    return [f"{base}?isDTMRedir=true", f"{base}?isDTMRedir=true&download=true"]


# ---------------------------------------------------------------------------
# Real-Chrome driver (macOS / osascript).
# ---------------------------------------------------------------------------
def extra_chrome_instances():
    """PIDs of other Google Chrome.app instances, such as ones Playwright launched."""
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    main = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    return [line.split(None, 1)[0] for line in out.splitlines()
            if line.split(None, 1)[-1].startswith(main + " --")]


def wait_for_one_chrome(timeout=120):
    """Apple Events reach only the newest instance, so wait until it is the user's.

    This never succeeds while another agent's Playwright Chrome is open, and
    waiting the old 15 minutes just burned the caller's budget. Two minutes,
    then a message that names the way round it: chrome_cdp_download.py drives a
    copy of this profile over CDP, so it does not need exclusivity.
    """
    deadline = time.time() + timeout
    while extra_chrome_instances():
        if time.time() > deadline:
            raise ChromeError(
                "another Google Chrome.app instance (likely one Playwright launched) "
                "is running, so Apple Events cannot reach the user's Chrome. Close it, "
                "or use chrome_cdp_download.py, which drives a copy of the profile "
                "over CDP instead.")
        time.sleep(20)


def _osa(script, timeout=90):
    wait_for_one_chrome()
    r = subprocess.run(["osascript", "-e", script], capture_output=True,
                       text=True, timeout=timeout)
    return (r.stdout or "").strip(), (r.stderr or "").strip()


def _applescript_chrome_running():
    """True when macOS Google Chrome is already running. Never launches it."""
    if sys.platform != "darwin":
        return False
    out, _ = _osa('application "Google Chrome" is running', timeout=15)
    return out == "true"


# ---------------------------------------------------------------------------
# OpenCode `browse` driver (preferred when paired to Chrome).
# ---------------------------------------------------------------------------
def browse_bin():
    """Path to the `browse` binary, or None if not installed."""
    found = shutil.which("browse")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "browse"
    return str(local) if local.is_file() and os.access(local, os.X_OK) else None


def _browse_env():
    """Environment for `browse` subprocesses.

    Pins TMPDIR=/tmp so that if `browse` auto-starts its long-lived relay from an
    agent harness with an ephemeral per-run TMPDIR (e.g. T3 Antigravity), the
    relay's temp-file UID probe does not break once that run folder is deleted.
    """
    env = os.environ.copy()
    env["TMPDIR"] = "/tmp"
    return env


def _run_browse(args, timeout=90, stdin_text=None):
    exe = browse_bin()
    if not exe:
        raise ChromeError("OpenCode `browse` binary not found")
    try:
        r = subprocess.run(
            [exe, *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_browse_env(),
        )
    except subprocess.TimeoutExpired as e:
        raise ChromeError(f"browse {args[0]} timed out after {timeout}s") from e
    except OSError as e:
        raise ChromeError(f"could not run browse: {e}") from e
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def browse_connected():
    """True when OpenCode `browse` is installed, enabled, and paired to a live browser."""
    backend = os.environ.get("DOWNLOAD_PAPER_BACKEND", "auto").strip().lower()
    if backend == "applescript":
        return False
    if not browse_bin():
        return False
    try:
        rc, out, _ = _run_browse(["status", "--json"], timeout=10)
    except ChromeError:
        return False
    if rc != 0 or not out:
        return False
    try:
        info = json.loads(out)
    except ValueError:
        return False
    return bool(info.get("connected"))


def chrome_running():
    """True when either OpenCode `browse` is connected or macOS Chrome is running."""
    if browse_connected():
        return True
    if os.environ.get("DOWNLOAD_PAPER_BACKEND", "auto").strip().lower() == "browse":
        return False
    return _applescript_chrome_running()


def _format_js_result(raw):
    """Normalise `browse eval` JSON stdout to match ChromeTab.js() string semantics."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        val = json.loads(raw)
    except ValueError:
        return raw
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, str):
        return val
    return json.dumps(val)


def _extract_sentinel_json(stdout, marker):
    """Find the JSON object carrying `marker` in `browse execute` output."""
    for line in (stdout or "").splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get(marker):
            return obj
    return None


class BrowseTab:
    """A dedicated background tab driven via a local OpenCode `browse` CLI relay.

    Implements the same interface as `ChromeTab` so `download_paper.py` and
    `institutional_fetch.py` routes work unchanged without AppleScript locks,
    minimised worker windows, or focus theft. Note: `read_pdf_bytes` reads files
    written by `files.write`, so the `browse` relay must run on this machine.
    """

    def __init__(self, tab_id=None, group=None):
        self.id = tab_id
        self.group = group or f"download-paper-{os.getpid()}-{next(_GROUP_SEQ)}"

    def __enter__(self):
        req = {
            "action": "new",
            "url": "about:blank",
            "group": self.group,
            "keepOpen": True,
        }
        browser = os.environ.get("DOWNLOAD_PAPER_BROWSE_BROWSER", "").strip()
        if browser:
            req["browser"] = browser
        rc, out, err = _run_browse(["tabs", "--json", json.dumps(req)], timeout=30)
        if rc != 0:
            raise ChromeError(err or out or "browse tabs new failed")
        try:
            tab_id = json.loads(out).get("tab")
        except ValueError as e:
            raise ChromeError(f"unexpected browse tabs output: {out[:160]}") from e
        if tab_id is None:
            raise ChromeError(f"browse did not return a tab id: {out[:160]}")
        self.id = tab_id
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        if self.id is not None:
            tid, self.id = self.id, None
            closed_group = False
            try:
                rc, _, _ = _run_browse(
                    ["tabs", "--json", json.dumps({"action": "close", "group": self.group})],
                    timeout=15,
                )
                closed_group = rc == 0
            except ChromeError:
                pass
            if not closed_group:
                try:
                    _run_browse(["tabs", "--json", json.dumps({"action": "close", "tab": tid})], timeout=15)
                except ChromeError:
                    pass

    def group_tab_ids(self):
        """Numeric/string tab ids currently belonging to this run's tab group."""
        try:
            rc, out, _ = _run_browse(
                ["tabs", "--json", json.dumps({"action": "list", "group": self.group})],
                timeout=15,
            )
        except ChromeError:
            return [self.id] if self.id is not None else []
        if rc != 0 or not out:
            return [self.id] if self.id is not None else []
        try:
            tabs = json.loads(out).get("tabs", [])
        except ValueError:
            return [self.id] if self.id is not None else []
        ids = [t.get("tab") for t in tabs if isinstance(t, dict) and t.get("tab") is not None]
        if self.id is not None and self.id not in ids:
            ids.insert(0, self.id)
        return ids

    def minimise(self):
        """Background tabs never steal focus, so nothing needs minimising."""

    def javascript_allowed(self):
        return True

    def js(self, code, timeout=90):
        """Evaluate JavaScript in this tab and return its result as a string.

        Retries once when a delayed redirect navigates the page mid-eval.
        """
        if self.id is None:
            raise ChromeError("browse tab is closed")
        payload = json.dumps({
            "tab": self.id,
            "expression": code,
            "timeout": int(timeout * 1000),
        })
        for attempt in range(2):
            rc, out, err = _run_browse(["eval", "--json", payload], timeout=timeout + 10)
            if rc == 0:
                return _format_js_result(out)
            msg = (err or out or "browse eval failed")
            low = msg.lower()
            if attempt == 0 and ("navigated" in low or "execution context was destroyed" in low):
                time.sleep(1)
                continue
            raise ChromeError(msg)

    def js_soft(self, code, timeout=90):
        try:
            return self.js(code, timeout)
        except ChromeError:
            return ""

    def nav(self, url, timeout=45):
        """Navigate this background tab to `url`."""
        if self.id is None:
            raise ChromeError("browse tab is closed")
        payload = json.dumps({"tab": self.id, "url": url})
        try:
            rc, out, err = _run_browse(["navigate", "--json", payload], timeout=timeout)
        except ChromeError as e:
            # Slow publisher redirects or bot checks may still be loading; let wait_* poll.
            if "timed out" in str(e).lower():
                return
            raise
        if rc != 0:
            msg = err or out or "browse navigate failed"
            low = msg.lower()
            # Only slow-load timeouts and page-level net::ERR_* are non-fatal;
            # closed/missing tabs ("isn't a browse tab", etc.) must fail fast.
            if "timeout" in low or "timed out" in low or "net::err_" in low:
                return
            raise ChromeError(msg)

    def wait_for_pdf(self, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.js_soft("document.contentType") == "application/pdf":
                return True
            time.sleep(1)
        return False

    def wait_for_load(self, timeout=20, off_host=None):
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = self.js_soft("document.readyState+'|'+location.hostname")
            ready, _, host = state.partition("|")
            if ready == "complete" and host and host != off_host:
                return True
            time.sleep(1)
        return False

    def wait_for_js(self, code, timeout=20, blank=("", "NONE")):
        deadline = time.time() + timeout
        while True:
            got = self.js_soft(code)
            if got not in blank:
                return got
            if time.time() >= deadline:
                return None
            time.sleep(1)

    def _exec_sentinel(self, script, timeout=60):
        payload = json.dumps({
            "tab": self.id,
            "timeoutMs": int(timeout * 1000),
            "code": script,
        })
        try:
            rc, out, _ = _run_browse(["execute", "--json", payload], timeout=timeout + 15)
        except ChromeError:
            return None
        if rc != 0:
            return None
        return _extract_sentinel_json(out, "__browse_pdf__")

    def read_pdf_bytes(self, timeout=60):
        """Fetch PDF bytes same-origin, batched from Python to avoid QuickJS OOM.

        Step 1 fetches the PDF in the tab's isolated world and stores base64 on
        `globalThis.__browse_pdf_b64`. Step 2 reads it in <=BROWSE_BATCH_CHARS
        batches (each batch slicing <=BROWSE_CHUNK chars per page.evaluate call,
        staying safely under browse's 100k eval truncation cap and QuickJS's
        ~15-18 MB OOM ceiling). Step 3 always deletes the in-page buffer.
        """
        if self.id is None:
            return None
        fetch_script = """
const meta = await page.evaluate(async () => {
  const r = await fetch(location.href, { credentials: "include" });
  if (!r.ok) return { error: "HTTP " + r.status };
  const buf = new Uint8Array(await r.arrayBuffer());
  if (buf.length < 4 || buf[0] !== 0x25 || buf[1] !== 0x50 || buf[2] !== 0x44 || buf[3] !== 0x46) {
    return { error: "not-pdf" };
  }
  let s = "";
  for (let i = 0; i < buf.length; i += 0x8000) {
    s += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  }
  globalThis.__browse_pdf_b64 = btoa(s);
  return { total: globalThis.__browse_pdf_b64.length };
});
return { __browse_pdf__: true, ...(meta || { error: "empty" }) };
"""
        meta = self._exec_sentinel(fetch_script, timeout=timeout)
        if not meta or meta.get("error") or not meta.get("total"):
            return None
        total = int(meta["total"])
        b64_parts = []
        stamp = f"{os.getpid()}-{int(time.time() * 1000)}"
        try:
            for batch_idx, start in enumerate(range(0, total, BROWSE_BATCH_CHARS)):
                end = min(start + BROWSE_BATCH_CHARS, total)
                fname = f"download-paper-{stamp}-{batch_idx}.b64"
                batch_script = f"""
const parts = [];
for (let off = {start}; off < {end}; off += {BROWSE_CHUNK}) {{
  const len = Math.min({BROWSE_CHUNK}, {end} - off);
  const slice = await page.evaluate(([o, l]) => globalThis.__browse_pdf_b64.slice(o, o + l), [off, len]);
  if (typeof slice !== "string" || slice.length !== len) {{
    return {{ __browse_pdf__: true, error: "chunk-failed" }};
  }}
  parts.push(slice);
}}
const path = await files.write({json.dumps(fname)}, parts.join(""));
return {{ __browse_pdf__: true, path }};
"""
                info = self._exec_sentinel(batch_script, timeout=timeout)
                if not info or not info.get("path"):
                    return None
                tmp_path = Path(info["path"])
                try:
                    b64_parts.append(tmp_path.read_text(encoding="ascii"))
                except Exception:
                    return None
                finally:
                    tmp_path.unlink(missing_ok=True)
            joined = "".join(b64_parts)
            if len(joined) != total:
                return None
            try:
                return base64.b64decode(joined)
            except Exception:
                return None
        finally:
            self.js_soft("delete globalThis.__browse_pdf_b64; 1", timeout=10)

    def handoff(self, message, timeout=300):
        """Show an in-page handoff card on this tab and wait until the user clicks Continue."""
        if self.id is None:
            raise ChromeError("browse tab is closed")
        payload = json.dumps({
            "tab": self.id,
            "message": message,
            "timeoutSeconds": max(1, int(timeout)),
        })
        try:
            rc, out, err = _run_browse(["handoff", "--json", payload], timeout=timeout + 30)
        except ChromeError:
            return "timeout"
        # `browse handoff` exits non-zero on timeout/cancel while still emitting JSON outcome.
        for text in (out, err):
            if not text:
                continue
            try:
                outcome = json.loads(text).get("outcome")
                if outcome:
                    return outcome
            except ValueError:
                pass
        if rc == 0 and "continued" in out.lower():
            return "continued"
        return "error"


def _esc_js(js):
    return js.replace("\\", "\\\\").replace('"', '\\"')


def _find_worker():
    """Id of the window holding the marker tab, or an empty string."""
    out, _ = _osa('tell application "Google Chrome"\n'
                  '  repeat with w in (get every window)\n'
                  f'    if (get URL of every tab of w) contains "{WORKER_URL}" then return id of w\n'
                  '  end repeat\n'
                  '  return ""\n'
                  'end tell', 30)
    return out if out.isdigit() else ""


def worker_window():
    """Id of the minimised Chrome window that holds this skill's tabs, made once.

    A marker tab identifies the window. Working here leaves the user's own windows
    alone.
    """
    WORKER_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(WORKER_LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        made = WORKER_LOCK.with_suffix(".made")
        # Give a window that should exist time to be listed before making another.
        for _ in range(8 if made.exists() else 2):
            found = _find_worker()
            if found:
                return found
            time.sleep(15)
        count, err = _osa('tell application "Google Chrome" to return count of windows', 15)
        if not count.isdigit() or int(count) == 0:
            raise ChromeError(f"Chrome has no window open ({err or count})")
        # A lookup that keeps failing must not fill the screen with windows.
        if made.exists() and time.time() - float(made.read_text()) < 3600:
            raise ChromeError("worker window not found, and one was made in the last hour")
        _, err = _osa('tell application "Google Chrome"\n'
                      '  make new window\n'
                      f'  set URL of active tab of window 1 to "{WORKER_URL}"\n'
                      'end tell', 30)
        made.write_text(str(time.time()))
        found = _find_worker()
        if not found:
            raise ChromeError(err or "could not open the worker window")
        _osa(f'tell application "Google Chrome" to set minimized of window id {found} to true', 15)
        return found


class ChromeTab:
    """The work tab of the minimised worker window, held exclusively.

    AppleScript's `make new tab` and `set URL` both restore a minimised window, so
    the one work tab is reused and navigated from inside the page. A lock queues
    other runs, because two walks in one tab would overwrite each other.
    """

    def __init__(self):
        self.id = None
        self._lock = None

    def __enter__(self):
        WORKER_LOCK.parent.mkdir(parents=True, exist_ok=True)
        self._lock = open(WORKER_LOCK.with_suffix(".tab.lock"), "w")
        fcntl.flock(self._lock, fcntl.LOCK_EX)
        window = worker_window()
        count, err = _osa(f'tell application "Google Chrome" to return count of tabs of window id {window}', 15)
        if not count.isdigit():
            raise ChromeError(err or "worker window has gone")
        if int(count) < 2:
            _osa(f'tell application "Google Chrome" to make new tab at end of tabs of window id {window}'
                 ' with properties {URL:"about:blank"}', 30)
            _osa(f'tell application "Google Chrome" to set minimized of window id {window} to true', 15)
        out, err = _osa(f'tell application "Google Chrome" to return id of tab 2 of window id {window}', 15)
        if not out.isdigit():
            raise ChromeError(err or "could not find the work tab")
        self.id = out
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def _call(self, body, timeout=90):
        # Addressing the tab by id survives other tabs opening and closing.
        script = ('tell application "Google Chrome"\n'
                  '  repeat with w in (get every window)\n'
                  '    try\n'
                  f'      set tt to tab id {self.id} of w\n'
                  '    on error\n'
                  '      set tt to missing value\n'
                  '    end try\n'
                  '    if tt is not missing value then\n'
                  f'      {body}\n'
                  '    end if\n'
                  '  end repeat\n'
                  '  return "NOTAB"\n'
                  'end tell')
        # The work tab can be briefly out of reach while Chrome is busy.
        for _ in range(8):
            out, err = _osa(script, timeout)
            if out != "NOTAB":
                return out, err
            time.sleep(15)
        raise ChromeError("Chrome is not listing the work tab")

    def js(self, code, timeout=90):
        """Result of one line of JavaScript in this tab, as a string."""
        out, err = self._call(f'return (execute tt javascript "{_esc_js(code)}")', timeout)
        if err:
            raise ChromeError(err)
        return out

    def js_soft(self, code, timeout=90):
        """`js`, but an error page that refuses JS reads as an empty result."""
        try:
            return self.js(code, timeout)
        except ChromeError:
            return ""

    def nav(self, url):
        """Go to `url` from inside the page; AppleScript's `set URL` un-minimises."""
        target = url.replace("\\", "\\\\").replace("'", "\\'")
        try:
            self.js(f"location.href='{target}';1")
        except ChromeError:
            # Error pages refuse JavaScript, and only `set URL` can leave them.
            self._call(f'set URL of tt to "{url}"\n        return "OK"', 30)
            self.minimise()

    def minimise(self):
        window = _find_worker()
        if window:
            _osa(f'tell application "Google Chrome" to set minimized of window id {window} to true', 15)

    def close(self):
        if self.id:
            try:
                self.nav("about:blank")
            except ChromeError:
                pass
            self.id = None
        if self._lock:
            self._lock.close()
            self._lock = None

    def javascript_allowed(self):
        """Whether Chrome lets Apple Events run JavaScript in this tab."""
        for _ in range(3):
            out, err = self._call('return (execute tt javascript "1+1")', 30)
            if out == "2":
                return True
            if "turned off" in (err or "").lower():
                return False
            time.sleep(1)
        raise ChromeError(err or f"JavaScript check returned {out!r}")

    # -- page state ---------------------------------------------------------
    def wait_for_pdf(self, timeout=20):
        """Poll until the tab renders a PDF. Bot checks clear themselves here."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.js_soft("document.contentType") == "application/pdf":
                return True
            time.sleep(1)
        return False

    def wait_for_load(self, timeout=20, off_host=None):
        """Poll until the document is complete, optionally off a redirector host."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = self.js_soft("document.readyState+'|'+location.hostname")
            ready, _, host = state.partition("|")
            if ready == "complete" and host and host != off_host:
                return True
            time.sleep(1)
        return False

    def wait_for_js(self, code, timeout=20, blank=("", "NONE")):
        """Poll one expression until it returns something other than `blank`."""
        deadline = time.time() + timeout
        while True:
            got = self.js_soft(code)
            if got not in blank:
                return got
            if time.time() >= deadline:
                return None
            time.sleep(1)

    # -- bytes --------------------------------------------------------------
    def read_pdf_bytes(self, timeout=60):
        """Bytes of the PDF this tab is displaying, via an in-page fetch.

        Chrome's PDF viewer cannot hand a Promise back to AppleScript, so the
        fetch parks its base64 on `window` and this polls for it, then reads it
        back in chunks (one osascript call per chunk).
        """
        self.js_soft("window.__pdf=null;window.__pdferr=null;"
                "fetch(location.href,{credentials:'include'})"
                ".then(function(r){return r.arrayBuffer()})"
                ".then(function(a){var b=new Uint8Array(a),s='',i;"
                "for(i=0;i<b.length;i++)s+=String.fromCharCode(b[i]);window.__pdf=btoa(s)})"
                ".catch(function(e){window.__pdferr=String(e)});'started'")
        deadline = time.time() + timeout
        length = None
        while time.time() < deadline:
            state = self.js_soft("window.__pdferr?'ERR':(window.__pdf?String(window.__pdf.length):'')")
            if state == "ERR":
                return None
            if state.isdigit():
                length = int(state)
                break
            time.sleep(1)
        if not length:
            return None
        parts = []
        for off in range(0, length, CHUNK):
            chunk = self.js_soft(f"window.__pdf.substr({off},{CHUNK})", timeout=120)
            if not chunk:
                return None       # a dropped chunk would decode to a corrupt file
            parts.append(chunk)
        try:
            return base64.b64decode("".join(parts))
        except Exception:
            return None


def open_tab(prefer_browse=None):
    """Return the active browser tab context manager (`BrowseTab` when paired, else `ChromeTab`)."""
    backend = os.environ.get("DOWNLOAD_PAPER_BACKEND", "auto").strip().lower()
    use_browse = browse_connected() if prefer_browse is None else bool(prefer_browse)
    if backend == "browse":
        if not use_browse:
            raise ChromeError("DOWNLOAD_PAPER_BACKEND=browse, but OpenCode `browse` is not connected")
        return BrowseTab()
    return BrowseTab() if use_browse else ChromeTab()


def nav_then_fetch(tab, url, timeout=20):
    """PDF bytes for `url` read through the browser, or None."""
    tab.nav(url)
    if not tab.wait_for_pdf(timeout):
        return None
    data = tab.read_pdf_bytes()
    return data if data and data[:4] == b"%PDF" else None


def landing_pdf_urls(tab, doi, timeout=25):
    """PDF URLs advertised by the publisher's landing page for a DOI."""
    tab.nav(f"https://doi.org/{doi}")
    if not tab.wait_for_load(timeout, off_host="doi.org"):
        return []
    urls = []
    meta = tab.js("(document.querySelector('meta[name=citation_pdf_url]')||{}).content||''")
    if meta.startswith("http"):
        urls.append(meta)
    urls += elsevier_pdf_urls(tab.js("location.href"))
    return list(dict.fromkeys(urls))


# ---- EBSCOhost: search by DOI -> viewer -> signed content URL -> curl --------
RID_JS = ("(function(){var a=Array.from(document.querySelectorAll('a')).find("
          "function(e){return /\\/search\\/details\\//.test(e.href)});if(!a)return 'NONE';"
          "var m=a.href.match(/\\/details\\/([a-z0-9]+)/i);return m?m[1]:'NONE';})()")
# The signed content URL shows up in the viewer's resource timings.
CONTENT_JS = ("(function(){var res=performance.getEntriesByType('resource')"
              ".map(function(r){return r.name});"
              "var c=res.find(function(n){return /content\\.ebscohost\\.com\\/cds\\/retrieve/.test(n)});"
              "return c||'NONE';})()")


def fetch_ebsco(tab, doi, profile, all_db=False):
    """PDF bytes for a DOI from EBSCOhost, or None.

    PsycInfo first, then every database. No record id means EBSCO does not index
    the paper; a record with no content URL means EBSCO has a link-out to the
    publisher rather than a hosted PDF.
    """
    base = f"https://research.ebsco.com/c/{profile}"
    rid = None
    for dbq in ["&db=psyh"] + ([""] if all_db else []):
        tab.nav(f"{base}/search/results?q={quote(doi, safe='')}{dbq}")
        rid = tab.wait_for_js(RID_JS, timeout=25)
        if rid:
            break
    if not rid:
        return None

    tab.nav(f"{base}/viewer/pdf/{rid}")
    url = tab.wait_for_js(CONTENT_JS, timeout=30)
    if not url:
        return None

    # The signed cds/retrieve token authenticates the request by itself.
    r = subprocess.run(["curl", "-sL", "-A", UA, url], capture_output=True, timeout=180)
    data = r.stdout
    return data if data[:4] == b"%PDF" else None


# ---- cookie-jar route -------------------------------------------------------
def export_cookies():
    subprocess.run(BU + ["cookies", "export", str(COOKIES)], capture_output=True, timeout=90)
    return COOKIES.exists()


def cookie_jar():
    """Domain-aware jar — requests sends ONLY the target host's cookies (avoids 400)."""
    raw = json.load(open(COOKIES))
    cks = raw if isinstance(raw, list) else raw.get("cookies", [])
    jar = requests.cookies.RequestsCookieJar()
    for c in cks:
        if "name" in c and "value" in c:
            try:
                jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
            except Exception:
                pass
    return jar


def fetch_direct(doi):
    """PDF bytes from a constructable publisher URL plus browser cookies, or None."""
    if not COOKIES.exists():
        export_cookies()
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "application/pdf,*/*"})
    s.cookies = cookie_jar()
    for u in pdf_urls(doi):
        try:
            r = s.get(u, timeout=90, allow_redirects=True)
        except requests.RequestException:
            continue
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            return r.content
    return None


# ---- interactive: the user's own Chrome, waiting for them where needed -------
#: Hosts and paths of sign-in hops (same list as chrome_cdp_download.py).
LOGIN_MARKERS = ("openathens", "idp.", "sso.", "saml", "login.", "wayf")
CHALLENGE_RX = re.compile(
    r"just a moment|attention required|verify you are human|are you a robot|"
    r"unusual traffic|checking your browser|press (&|and) hold|captcha|"
    r"access to this page has been denied|one more step|security check", re.I)
#: 'widget' for a shown captcha, else the title and (short pages only) the text.
CHALLENGE_JS = ("(function(){var shown=function(e){var r=e.getBoundingClientRect();"
                "return r.width>60&&r.height>40};"
                "var w=document.querySelectorAll('#challenge-form,#cf-challenge-running,.cf-turnstile,"
                ".g-recaptcha,.h-captcha,#px-captcha');"
                "for(var i=0;i<w.length;i++)if(shown(w[i]))return 'widget';"
                "var f=document.querySelectorAll('iframe');"
                "for(var j=0;j<f.length;j++)if(/captcha|challenges[.]cloudflare[.]com|turnstile/i"
                ".test(f[j].src||'')&&shown(f[j]))return 'widget';"
                "var b=(document.body&&document.body.innerText)||'';"
                "return location.href+'\\n'+(document.title||'')+'\\n'+(b.length<1500?b:'')})()")
PDF_LINKS_JS = ("(function(){var u=[],m=document.querySelector('meta[name=citation_pdf_url]');"
                "if(m&&m.content)u.push(m.content);"
                "document.querySelectorAll('a[href]').forEach(function(a){var h=a.href||'';"
                "if(/^http/.test(h)&&/pdf|epdf|[/]download/i.test(h))u.push(h)});"
                "return u.slice(0,15).join('\\n')})()")


def needs_user(tab):
    """'sign-in' or 'bot check' when the work tab needs a person, else None."""
    probe = tab.js_soft(CHALLENGE_JS)
    if probe == "widget":
        return "bot check"
    url, _, rest = probe.partition("\n")
    parts = urlparse(url)
    if any(k in parts.netloc + parts.path for k in LOGIN_MARKERS):
        return "sign-in"
    return "bot check" if CHALLENGE_RX.search(rest) else None


def focus_script(tab_id=""):
    """AppleScript that brings the worker window (and tab `tab_id`) to the front."""
    pick = ""
    if tab_id:
        pick = ('    set i to 0\n'
                '    repeat with t in (get every tab of w)\n'
                '      set i to i + 1\n'
                f'      if (id of t as string) = "{tab_id}" then set active tab index of w to i\n'
                '    end repeat\n')
    return ('tell application "Google Chrome"\n'
            '  repeat with w in (get every window)\n'
            f'    if (get URL of every tab of w) contains "{WORKER_URL}" then\n'
            '      set minimized of w to false\n'
            f'{pick}'
            '      set index of w to 1\n'
            '      exit repeat\n'
            '    end if\n'
            '  end repeat\n'
            '  activate\n'
            'end tell')


def notify(message, tab_id="", activate_chrome=False):
    """A macOS notification; clicking it brings Chrome (or the worker tab) to the front.

    Uses terminal-notifier (Homebrew) for the click action; plain `display
    notification` is the fallback, whose click opens Script Editor instead.
    """
    if sys.platform != "darwin":
        return
    notifier = shutil.which("terminal-notifier") or "/opt/homebrew/bin/terminal-notifier"
    if os.path.exists(notifier):
        script = 'tell application "Google Chrome" to activate' if activate_chrome else focus_script(tab_id)
        command = "osascript -e " + shlex.quote(script)
        subprocess.run([notifier, "-title", "download-paper", "-message", message,
                        "-sound", "Glass", "-group", "download-paper",
                        "-execute", command], capture_output=True)
        return
    subprocess.run(["osascript", "-e", f"display notification {json.dumps(message)} "
                    'with title "download-paper" sound name "Glass"'], capture_output=True)


def show_worker(tab_id=""):
    """Bring the worker window, on tab `tab_id`, to the front of the user's Chrome."""
    _osa(focus_script(tab_id), 15)


def hold_for_user(tab, wait, log, what=""):
    """If the tab needs a sign-in or bot check, hand off / show it and wait until it clears.

    Returns False only when the wait ran out with the page still blocked.
    """
    why = needs_user(tab)
    if not why:
        return True
    here = tab.js_soft("location.href")
    if isinstance(tab, BrowseTab):
        # Give self-clearing bot checks ("Just a moment...") a brief grace window
        # before interrupting the user with a handoff card + system notification.
        if why == "bot check":
            grace_end = time.time() + min(wait, 12)
            while time.time() < grace_end:
                time.sleep(2)
                why = needs_user(tab)
                if not why:
                    log("  bot check cleared on its own, continuing")
                    return True
        log(f"  waiting up to {wait}s for you: {why} in Chrome ({here[:100]})")
        alert = f"{why.capitalize()} needed in Chrome{(' for ' + what) if what else ''}"
        notify(alert, activate_chrome=True)
        msg = f"{why.capitalize()} needed{(' for ' + what) if what else ''}. Complete it here, then click Continue."
        outcome = tab.handoff(msg, timeout=wait)
        if outcome == "continued":
            time.sleep(2)
        if not needs_user(tab):
            log("  cleared, continuing")
            return True
        if outcome != "continued":
            log(f"  {why} handoff ended ({outcome})")
        else:
            log(f"  {why} still present after Continue")
        return False
    log(f"  waiting up to {wait}s for you: {why} in Chrome ({here[:100]})")
    show_worker(tab.id)
    notify(f"{why.capitalize()} needed in Chrome{(' for ' + what) if what else ''}", tab.id)
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(2)
        if not needs_user(tab):
            log("  cleared, continuing")
            time.sleep(3)          # let the post-sign-in redirects land
            return True
    log(f"  {why} not completed within {wait}s")
    return False


def worker_tab_ids():
    """AppleScript ids of every tab in the worker window."""
    window = _find_worker()
    if not window:
        return []
    out, _ = _osa(f'tell application "Google Chrome" to return id of every tab of window id {window}', 15)
    return [t.strip() for t in out.split(",") if t.strip().isdigit()]


def _tab_by_id(tab_id):
    t = ChromeTab()
    t.id = tab_id
    return t


def publisher_attempt(doi, tab, save, wait, via, log):
    """The DOI's publisher, through OpenAthens institution `via` (or directly)."""
    landing = f"https://doi.org/{doi}"
    tab.nav(f"https://go.openathens.net/redirector/{via}?url={quote(landing, safe='')}"
            if via else landing)
    time.sleep(3)
    tab.wait_for_load(30, off_host="doi.org")
    if not hold_for_user(tab, wait, log, doi):
        return False
    tab.wait_for_load(30)
    here = tab.js_soft("location.href")
    log(f"  [{via or 'direct'}] at {here[:90]}")
    links = [u for u in tab.js_soft(PDF_LINKS_JS).split("\n") if u.startswith("http")]
    for url in list(dict.fromkeys(links + elsevier_pdf_urls(here) + pdf_urls(doi))):
        tab.nav(url)
        got_pdf = tab.wait_for_pdf(15)
        if not got_pdf and needs_user(tab):
            if hold_for_user(tab, wait, log, doi):
                got_pdf = tab.wait_for_pdf(20)
        if got_pdf:
            data = tab.read_pdf_bytes()
            if data and data[:4] == b"%PDF" and save(data):
                log(f"  saved from {url[:80]}")
                return True
    log(f"  [{via or 'direct'}] no PDF")
    return False


def ebsco_attempt(doi, tab, save, wait, profile, log, via=""):
    """EBSCOhost by DOI (PsycInfo, then all databases), through `via`'s OpenAthens."""
    search = f"https://research.ebsco.com/c/{profile}/search"
    tab.nav(f"https://go.openathens.net/redirector/{via}?url={quote(search, safe='')}"
            if via else search)
    time.sleep(3)
    tab.wait_for_load(30)
    if not hold_for_user(tab, wait, log, doi):
        return False
    data = fetch_ebsco(tab, doi, profile, all_db=True)
    if data and save(data):
        log("  saved from EBSCOhost")
        return True
    log("  [EBSCOhost] no PDF")
    return False


def manual_attempt(doi, tab, save, wait, start_url, log):
    """The user finds the PDF; any verified PDF opened for this paper is kept."""
    tab.nav(start_url)
    if isinstance(tab, BrowseTab):
        log(f"  no PDF found; open the PDF for {doi} in Chrome (this tab or a popup from it) and click Continue (up to {wait}s)")
        notify(f"Open the PDF for {doi} in Chrome", activate_chrome=True)
        rejected, deadline = set(), time.time() + wait
        while time.time() < deadline:
            remaining = max(1, int(deadline - time.time()))
            outcome = tab.handoff(
                f"Open the PDF for {doi} (here or via a link from this tab), then click Continue.",
                timeout=remaining,
            )
            found_any_pdf = False
            for tid in tab.group_tab_ids():
                cand = tab if tid == tab.id else BrowseTab(tab_id=tid, group=tab.group)
                url = cand.js_soft("document.contentType=='application/pdf'?location.href:''")
                if not url or url in rejected:
                    continue
                found_any_pdf = True
                data = cand.read_pdf_bytes()
                if not data or data[:4] != b"%PDF":
                    continue
                if save(data):
                    log("  captured the PDF you opened")
                    return True
                rejected.add(url)
                log("  that PDF is not this paper; still waiting")
            if outcome != "continued":
                log(f"  manual handoff ended ({outcome})")
                return False
            if not found_any_pdf:
                log("  no PDF tab found in the group yet; still waiting")
        log(f"  nothing captured within {wait}s")
        return False
    log(f"  no PDF found; open it in the Chrome window (any tab of it) within {wait}s")
    show_worker(tab.id)
    notify(f"Open the PDF for {doi} in the Chrome window", tab.id)
    rejected, deadline = set(), time.time() + wait
    while time.time() < deadline:
        time.sleep(3)
        for tab_id in worker_tab_ids():
            other = _tab_by_id(tab_id)
            url = other.js_soft("document.contentType=='application/pdf'?location.href:''")
            if not url or url in rejected:
                continue
            data = other.read_pdf_bytes()
            if not data or data[:4] != b"%PDF":
                continue                      # still loading: look again next round
            if save(data):
                log("  captured the PDF you opened")
                return True
            rejected.add(url)
            log("  that PDF is not this paper; still waiting")
    log(f"  nothing captured within {wait}s")
    return False


#: Publishers whose own site fails under automation; EBSCOhost carries their journals
#: (APA: PsycArticles), so it goes first and their site is not tried.
EBSCO_ONLY = ("10.1037/",)


def source_passes(institutions, ebsco_profile):
    """Sources in the order a batch walks them, each as (label, step).

    `step(doi, tab, save, wait, log)` returns True when it saved the PDF. Each
    source runs over the whole batch before the next starts: OpenAthens holds one
    institution's session at a time, so alternating per DOI would ask for a
    sign-in at every switch. APA (EBSCO_ONLY) skips the publisher passes.
    """
    first, rest = (institutions[:1] or [""])[0], institutions[1:]

    def publisher(via):
        def step(doi, tab, save, wait, log):
            if ebsco_profile and doi.lower().startswith(EBSCO_ONLY):
                return False
            return publisher_attempt(doi, tab, save, wait, via, log)
        return step

    passes = [(f"publisher via {first or 'direct'}", publisher(first))]
    if ebsco_profile:
        passes.append((f"EBSCOhost {ebsco_profile}",
                       lambda doi, tab, save, wait, log:
                       ebsco_attempt(doi, tab, save, wait, ebsco_profile, log, first)))
    passes += [(f"publisher via {via}", publisher(via)) for via in rest]
    return passes


def run_interactive(args):
    """`interactive` mode: a batch of DOIs through the user's own Chrome.

    Each source in `source_passes` runs over every DOI still missing, then the
    user is asked, one DOI at a time, to open what is left (from the catalogue's
    OpenURL resolver if INSTITUTION_OPENURL is set).
    """
    import download_paper as dp
    dois = list(args.doi_list)
    if args.doi_file:
        dois += [l.split(",")[0].strip() for l in Path(args.doi_file).read_text().splitlines()
                 if l.strip() and not l.lower().startswith("doi")]
    dois = list(dict.fromkeys(dp.clean_doi(d) for d in dois if d))
    if not dois:
        raise SystemExit("No DOIs (--doi / --doi-file).")
    if len(dois) > 30:
        raise SystemExit("More than 30 DOIs: licences often prohibit systematic downloading; "
                         "split the batch only with the user's agreement.")
    if not chrome_running():
        raise SystemExit("Start Google Chrome (your own profile) first.")
    setting = lambda name: os.environ.get(name) or _key(name)
    institutions = [d.strip() for d in ",".join(
        [setting("INSTITUTION_OPENATHENS_DOMAIN"), setting("INSTITUTION_OPENATHENS_EXTRA")]
    ).split(",") if d.strip()]
    ebsco_profile = setting("INSTITUTION_EBSCO_PROFILE")
    catalogue = setting("INSTITUTION_OPENURL")
    passes = source_passes(institutions, ebsco_profile)
    out_dir = Path(args.out or ".")
    out_dir.mkdir(parents=True, exist_ok=True)
    log = lambda m: print(m, file=sys.stderr, flush=True)
    log("Passes: " + "; ".join(label for label, _ in passes)
        + ("; then you, from the catalogue" if catalogue else "; then you"))
    out_of = lambda doi: out_dir / (doi.replace("/", args.sep) + ".pdf")

    def done(doi):
        out = out_of(doi)
        return out.exists() and out.stat().st_size > 20_000

    def run(step, doi):
        out = out_of(doi)
        try:
            ok = step(doi, lambda d: save_verified(d, doi, out))
        except ChromeError as e:
            log(f"  Chrome error: {e}")
            return False
        if ok:
            dp.share_pdf(str(out), doi, "chrome-interactive")
            print(out, flush=True)
        return ok

    for doi in dois:
        if done(doi):
            log(f"== {doi}\n  already present")
            print(out_of(doi), flush=True)
    with open_tab() as tab:
        if not tab.javascript_allowed():
            raise SystemExit("Turn on View > Developer > Allow JavaScript from Apple Events in Chrome.")
        for label, step in passes:
            todo = [d for d in dois if not done(d)]
            if not todo:
                break
            log(f"-- pass: {label} ({len(todo)} DOIs)")
            for doi in todo:
                log(f"== {doi}")
                run(lambda d, save: step(d, tab, save, args.wait, log), doi)
        todo = [d for d in dois if not done(d)]
        if todo:
            log(f"-- pass: you ({len(todo)} DOIs)")
        for doi in todo:
            log(f"== {doi}")
            start = catalogue.format(doi=quote(doi, safe="")) if catalogue else f"https://doi.org/{doi}"
            if not run(lambda d, save: manual_attempt(d, tab, save, args.wait, start, log), doi):
                log("  no verified PDF")
        tab.minimise()
    raise SystemExit(1 if any(not done(d) for d in dois) else 0)


def _key(name):
    path = Path.home() / ".claude" / "api_keys.env"
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip().removeprefix("export ").strip()
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


# ---- CLI --------------------------------------------------------------------
def _identity():
    """download_paper's Crossref lookup and identity check."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import download_paper
    return download_paper.crossref_metadata, download_paper.verify_identity


def save_verified(data, doi, out):
    """Check a temporary copy before replacing an existing output or cache entry."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out.parent, prefix="part-", suffix=".pdf", delete=False) as f:
        part = Path(f.name)
    try:
        part.write_bytes(data)
        crossref_metadata, verify_identity = _identity()
        meta = crossref_metadata(doi)
        verdict = verify_identity(str(part), doi, meta.get("title"), meta.get("pages"))
        if not verdict.ok:
            print(f"{verdict.state}: {verdict.reason}", file=sys.stderr)
            return False
        part.replace(out)
        return True
    finally:
        part.unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mode", nargs="?", default="fetch")
    ap.add_argument("--doi", default="")
    ap.add_argument("--doi-file", default="", help="interactive: one DOI per line")
    ap.add_argument("--wait", type=int, default=300,
                    help="interactive: seconds to wait for the user each time")
    ap.add_argument("--sep", default="_", help="interactive: '/' in the DOI becomes this in file names")
    ap.add_argument("--ebsco", action="store_true", help="use the EBSCO route (needs --doi)")
    ap.add_argument("--all-db", action="store_true",
                    help="EBSCO: search all databases, not just PsycInfo")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    if args.mode == "interactive":
        args.doi_list = [args.doi] if args.doi else []
        return run_interactive(args)
    if args.mode == "export-cookies":
        print("exported" if export_cookies() else "failed", COOKIES)
        return
    if not args.doi:
        raise SystemExit("--doi is required (EBSCO is searched by DOI, not title).")
    import download_paper as dp
    args.doi = dp.clean_doi(args.doi)

    profile = os.environ.get("INSTITUTION_EBSCO_PROFILE", "")
    if args.ebsco and not profile:
        raise SystemExit("Set INSTITUTION_EBSCO_PROFILE to your library's EBSCO cluster id "
                         "(the <cluster> in research.ebsco.com/c/<cluster>/...).")
    if args.ebsco and not chrome_running():
        raise SystemExit("The EBSCO route drives the running Chrome — start Chrome first.")

    data = None
    if args.ebsco:
        with open_tab() as tab:
            data = fetch_ebsco(tab, args.doi, profile, all_db=args.all_db)
    else:
        data = fetch_direct(args.doi)
        if data is None and profile and chrome_running():
            with open_tab() as tab:
                data = fetch_ebsco(tab, args.doi, profile, all_db=args.all_db)
    if not data:
        raise SystemExit(1)

    CACHE.mkdir(parents=True, exist_ok=True)
    out = Path(args.out) if args.out else Path(dp.doi_to_cache_path(args.doi, str(CACHE)))
    if not save_verified(data, args.doi, out):
        raise SystemExit(1)
    dp.share_pdf(str(out), args.doi, "chrome-ebsco" if args.ebsco else "chrome-cookies")
    print(out)            # success: path on stdout (matches download_paper.py)


if __name__ == "__main__":
    main()
