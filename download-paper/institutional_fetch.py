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

OpenCode `browse` is the only backend. It opens its own background tab in the user's
running Chrome, with zero focus steal, and shows an in-page `handoff` card when a sign-in
or bot check needs a person. Nothing here copies a profile or exports cookies.

Routes:
  1. Navigate-then-fetch — point the tab at a PDF URL, wait until Chrome renders
     it as `application/pdf`, then read the bytes with an in-page credentialed
     `fetch`. The asset host is same-origin once the tab is on it, so CORS
     allows the read, and bot-check interstitials (Cloudflare, Anubis, Imperva)
     clear themselves while the poll runs.
  2. EBSCOhost — best for psychology (APA PsycInfo, and Springer /
     Cloudflare-blocked papers EBSCO indexes). Search BY DOI, read the record id,
     open the PDF viewer, take the signed content.ebscohost.com URL out of the
     viewer's resource timings, and curl it. That signed URL is
     SELF-AUTHENTICATING — no cookies, no CORS dance.

Prereqs: OpenCode `browse` paired to Chrome, and Chrome signed in at the publisher /
EBSCO (via your institution / OpenAthens).

Usage:
  ./institutional_fetch.py --doi-file dois.txt --out ./pdfs
  ./institutional_fetch.py --doi 10.1037/edu0000827 --ebsco [--all-db] [--out out.pdf]   # EBSCO only

Set INSTITUTION_EBSCO_PROFILE to your library's cluster id — the <cluster> in the
research.ebsco.com/c/<cluster>/... URL you land on after logging in.

Gotchas learned the hard way:
  - A URL served with `Content-Disposition: attachment` never reaches the
    viewer — Chrome drops the file in ~/Downloads and the tab does not move.
    Prefer inline PDF URLs.
  - Headless browsers are flagged by Cloudflare at most publishers, which is why
    everything here goes through the real, visible browser.
"""
from __future__ import annotations
import argparse, base64, itertools, json, os, re, shlex, shutil, subprocess, sys, time
from pathlib import Path
import tempfile
from urllib.parse import quote, unquote, urlparse

from version_store import CHOICES, VERSION_HELP

CACHE = Path.home() / ".claude" / "cache" / "pdfs"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
#: Base64 characters read back per page.evaluate call in OpenCode `browse`.
#: MUST stay below 100,000: browse silently truncates page.evaluate strings at ~100k.
BROWSE_CHUNK = 80_000
#: Base64 characters accumulated per `browse execute` batch (~3.75 MB PDF bytes).
#: Keeps QuickJS well below its ~15-18 MB OOM ceiling on large scanned PDFs/chapters.
BROWSE_BATCH_CHARS = 5_000_000
_GROUP_SEQ = itertools.count(1)


class ChromeError(RuntimeError):
    """Chrome or `browse` refused a command — not connected, tab gone, file not written."""


def pdf_urls(doi):
    """Constructable publisher PDF URLs by DOI prefix, inline versions first."""
    p = (doi or "").split("/")[0]
    t = {
        "10.1007": [f"https://link.springer.com/content/pdf/{doi}.pdf"],
        "10.1057": [f"https://link.springer.com/content/pdf/{doi}.pdf"],
        "10.1111": [f"https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}",
                    f"https://onlinelibrary.wiley.com/doi/pdf/{doi}"],
        "10.1002": [f"https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}",
                    f"https://onlinelibrary.wiley.com/doi/pdf/{doi}"],
        "10.1080": [f"https://www.tandfonline.com/doi/pdf/{doi}"],
        "10.1177": [f"https://journals.sagepub.com/doi/pdf/{doi}"],
        "10.1098": [f"https://royalsocietypublishing.org/doi/pdf/{doi}"],
        "10.1027": [f"https://econtent.hogrefe.com/doi/pdf/{doi}"],
        "10.1108": [f"https://www.emerald.com/insight/content/doi/{doi}/full/pdf"],
        "10.1152": [f"https://journals.physiology.org/doi/pdf/{doi}"],
        "10.3389": [f"https://www.frontiersin.org/articles/{doi}/pdf"],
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
# OpenCode `browse` driver: a background tab in the user's own Chrome.
# ---------------------------------------------------------------------------
def browse_bin():
    """Path to the `browse` binary, or None if not installed."""
    found = shutil.which("browse")
    # On Debian and Ubuntu, /usr/bin/browse is xdg-open.
    if found and os.path.basename(os.path.realpath(found)) != "xdg-open":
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
    backend = os.environ.get("DOWNLOAD_PAPER_BACKEND", "").strip().lower()
    if backend not in ("", "browse"):
        raise ChromeError(f"DOWNLOAD_PAPER_BACKEND={backend} is no longer supported: "
                          "Chrome is driven through OpenCode browse only")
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


def _format_js_result(raw):
    """Normalise `browse eval` JSON stdout to a string."""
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


#: Removes the frames other extensions put on the page (Unpaywall's tab, on any page with a
#: DOI), now and as they come. Chrome locks browse out of a tab that holds one. It runs in
#: browse's isolated world, and once per document.
FRAME_GUARD = (
    "if(!globalThis.__frameGuard){globalThis.__frameGuard=true;(function(){"
    "var drop=function(n){if(n.tagName==='IFRAME'&&String(n.src).startsWith('chrome-extension:'))n.remove()};"
    "document.querySelectorAll('iframe').forEach(drop);"
    "new MutationObserver(function(ms){ms.forEach(function(m){m.addedNodes.forEach(drop)})})"
    ".observe(document,{childList:true,subtree:true})})()}\n")


class BrowseTab:
    """A dedicated background tab driven via a local OpenCode `browse` CLI relay.

    `read_pdf_bytes` reads files written by `files.write`, so the `browse` relay
    must run on this machine.
    """

    def __init__(self, tab_id=None, group=None):
        self.id = tab_id
        #: What the user last left unanswered, so that they are not asked again for it.
        self.unanswered = None
        #: When another extension's popup began to cover the page, which blocks browse from it.
        self.covered_since = None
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

    def js(self, code, timeout=90):
        """Evaluate JavaScript in this tab and return its result as a string.

        Retries once when a delayed redirect navigates the page mid-eval.
        """
        if self.id is None:
            raise ChromeError("browse tab is closed")
        payload = json.dumps({
            "tab": self.id,
            "expression": FRAME_GUARD + code,
            "timeout": int(timeout * 1000),
        })
        for attempt in range(2):
            rc, out, err = _run_browse(["eval", "--json", payload], timeout=timeout + 10)
            if rc == 0:
                self.covered_since = None
                return _format_js_result(out)
            msg = (err or out or "browse eval failed")
            low = msg.lower()
            if "another extension's popup" in low and self.covered_since is None:
                self.covered_since = time.time()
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
        self.covered_since = None
        if self.id is None:
            raise ChromeError("browse tab is closed")
        # Not waiting for the load lets FRAME_GUARD in before other extensions act on the page.
        payload = json.dumps({"tab": self.id, "url": url, "waitUntil": "commit"})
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
        try:
            result = json.loads(out)
        except ValueError:
            result = {}
        # "pending": a slow redirect, with the tab still on the page it came from.
        left = result.get("url") if result.get("pending") else None
        deadline = time.time() + 20
        while time.time() < deadline and not self.covered():
            state, _, here = self.js_soft("document.readyState+'|'+location.href").partition("|")
            if state == "complete" and here != left:
                return
            time.sleep(0.2)

    def covered(self):
        """Whether an extension's popup has covered the page for long enough to give up on it."""
        return self.covered_since is not None and time.time() - self.covered_since > 4

    def wait_for_pdf(self, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline and not self.covered():
            if self.js_soft("document.contentType") == "application/pdf":
                return True
            time.sleep(1)
        return False

    def wait_for_load(self, timeout=20, off_host=None):
        deadline = time.time() + timeout
        while time.time() < deadline and not self.covered():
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
            if time.time() >= deadline or self.covered():
                return None
            time.sleep(1)

    def _exec_sentinel(self, script, timeout=60):
        """The JSON result of `script`; {"error": ...} when browse did not return one."""
        payload = json.dumps({
            "tab": self.id,
            "timeoutMs": int(timeout * 1000),
            "code": script,
        })
        try:
            rc, out, err = _run_browse(["execute", "--json", payload], timeout=timeout + 15)
        except ChromeError as e:
            return {"error": str(e)}
        result = _extract_sentinel_json(out, "__browse_pdf__") if rc == 0 else None
        return result or {"error": (err or out or "browse execute returned nothing")[:300]}

    def read_pdf_bytes(self, timeout=60, url=None):
        """Bytes of the PDF at `url` (default: the one this tab shows), or None.

        The PDF is fetched in the tab's isolated world, so `url` must be same-origin.
        Its base64 stays in the page, and is read in <=BROWSE_BATCH_CHARS batches of
        <=BROWSE_CHUNK slices (see those constants) through files in a private folder.
        The folder is named absolutely: a relative name goes to the relay's own
        temp folder, which can be a deleted one when an agent run started the relay.
        A batch that cannot be read back raises ChromeError, because the next PDF
        would fail the same way.
        """
        if self.id is None:
            return None
        target = json.dumps(url) if url else "location.href"
        fetch_script = f"""
const meta = await page.evaluate(async () => {{
  const r = await fetch({target}, {{ credentials: "include" }});
  if (!r.ok) return {{ error: "HTTP " + r.status }};
  const buf = new Uint8Array(await r.arrayBuffer());
  if (buf.length < 4 || buf[0] !== 0x25 || buf[1] !== 0x50 || buf[2] !== 0x44 || buf[3] !== 0x46) {{
    return {{ error: "not a PDF" }};
  }}
  let s = "";
  for (let i = 0; i < buf.length; i += 0x8000) {{
    s += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  }}
  globalThis.__browse_pdf_b64 = btoa(s);
  return {{ total: globalThis.__browse_pdf_b64.length }};
}});
return {{ __browse_pdf__: true, ...(meta || {{ error: "empty" }}) }};
"""
        meta = self._exec_sentinel(fetch_script, timeout=timeout)
        if meta.get("error") or not meta.get("total"):
            print(f"    in-page fetch: {meta.get('error') or 'empty'}", file=sys.stderr)
            return None
        total = int(meta["total"])
        b64_parts = []
        # browse refuses symlinked and shared paths; mkdtemp makes the folder 0700.
        folder = tempfile.mkdtemp(prefix="download-paper-", dir=os.path.realpath("/tmp"))
        try:
            for batch_idx, start in enumerate(range(0, total, BROWSE_BATCH_CHARS)):
                end = min(start + BROWSE_BATCH_CHARS, total)
                path = Path(folder) / f"{batch_idx}.b64"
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
await files.write({json.dumps(str(path))}, parts.join(""));
return {{ __browse_pdf__: true }};
"""
                info = self._exec_sentinel(batch_script, timeout=timeout)
                if info.get("error"):
                    raise ChromeError(f"browse fetched the PDF but could not save it: {info['error']}")
                try:
                    b64_parts.append(path.read_text(encoding="ascii"))
                except (OSError, ValueError) as e:
                    raise ChromeError(f"could not read the PDF browse saved: {e}") from e
            joined = "".join(b64_parts)
            if len(joined) != total:
                raise ChromeError(f"browse saved {len(joined)} of {total} characters of the PDF")
            return base64.b64decode(joined)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            self.js_soft("delete globalThis.__browse_pdf_b64; 1", timeout=10)

    def click_text(self, text):
        """A trusted click on the element showing exactly `text`. False if it could not be clicked."""
        return not self._exec_sentinel(
            f"await page.getByText({json.dumps(text)}, {{exact: true}}).first().click({{timeout: 5000}}); "
            "return {__browse_pdf__: true}", timeout=15).get("error")

    def submit_email(self, email):
        """Enter `email` in the page's email field and press Continue. False if that failed."""
        return not self._exec_sentinel(
            f"await page.locator('input[type=email]').first().fill({json.dumps(email)}, {{timeout: 5000}}); "
            "await page.getByRole('button', {name: 'Continue', exact: true}).first().click({timeout: 5000}); "
            "return {__browse_pdf__: true}", timeout=20).get("error")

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


def open_tab():
    """A new background tab in the user's Chrome, as a context manager."""
    if not browse_connected():
        raise ChromeError("OpenCode browse is not connected to Chrome (see `browse status`)")
    return BrowseTab()


def nav_then_fetch(tab, url, timeout=20):
    """PDF bytes for `url` read through the browser, or None.

    A URL served as an attachment leaves the tab where it was. When that is a page
    on the same host, the bytes are fetched from there instead.
    """
    before = tab.js_soft("location.href")
    tab.nav(url)
    if tab.wait_for_pdf(timeout):
        data = tab.read_pdf_bytes()
    elif (before and tab.js_soft("location.href") == before != url
          and urlparse(before).netloc == urlparse(url).netloc):
        data = tab.read_pdf_bytes(url=url)
    else:
        return None
    return data if data and data[:4] == b"%PDF" else None


def landing_pdf_urls(tab, doi, timeout=25):
    """PDF URLs advertised by the publisher's landing page for a DOI."""
    tab.nav(f"https://doi.org/{doi}")
    if not tab.wait_for_load(timeout, off_host="doi.org"):
        return []
    urls = []
    meta = tab.js(META_PDF_JS)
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


# ---- interactive: the user's own Chrome, waiting for them where needed -------
#: Hosts and paths of sign-in hops.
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
#: OpenAthens' refusals: the institution restricts the resource, or OpenAthens does not cover the
#: publisher. Signing in would change neither, so there is nothing to wait for.
RESTRICTED_JS = ("(/openathens[.]net$/i.test(location.hostname)&&"
                 "/OA-AP-4032|restricted by your organi[sz]ation|redirector is not aware of the resource/i"
                 ".test((document.body&&document.body.innerText)||'')?'yes':'')")
META_PDF_JS = "(document.querySelector('meta[name=citation_pdf_url]')||{}).content||''"
PDF_LINKS_JS = ("Array.from(document.querySelectorAll('a[href]')).map(function(a){return a.href})"
                ".filter(function(h){return /^http/.test(h)&&/pdf|[/]download/i.test(h)})"
                ".slice(0,300).join('\\n')")


def article_pdf_links(links, doi, here):
    """The `links` that belong to this article rather than to one the page recommends or cites.

    They carry the DOI (or the last part of it), or continue the article page's own path.
    """
    doi = doi.lower()
    last = re.split(r"[/]", doi)[-1]
    page = urlparse(here)
    path = page.path.rstrip("/").lower()
    kept = []
    for link in links:
        parts = urlparse(link)
        text = unquote(parts.path + "?" + parts.query).lower()
        # Not part of a longer identifier: 10.1/abc.1 must not match 10.1/abc.12.
        own = any(re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", text)
                  for key in (doi, last) if len(key) >= 5)
        under = len(path) > 5 and parts.netloc == page.netloc and unquote(parts.path).lower().startswith(path + "/")
        if own or under:
            kept.append(link)
    return list(dict.fromkeys(kept))[:15]


def access_restricted(tab):
    """Whether OpenAthens has refused this resource."""
    return tab.js_soft(RESTRICTED_JS) == "yes"


def needs_user(tab):
    """'sign-in' or 'bot check' when the work tab needs a person, else None."""
    probe = tab.js_soft(CHALLENGE_JS)
    if probe == "widget":
        return "bot check"
    url, _, rest = probe.partition("\n")
    parts = urlparse(url)
    if any(k in parts.netloc + parts.path for k in LOGIN_MARKERS):
        return None if access_restricted(tab) else "sign-in"
    return "bot check" if CHALLENGE_RX.search(rest) else None


def notify(message):
    """A macOS notification; with terminal-notifier (Homebrew), clicking it opens Chrome."""
    if sys.platform != "darwin":
        return
    notifier = shutil.which("terminal-notifier") or "/opt/homebrew/bin/terminal-notifier"
    commands = []
    if os.path.exists(notifier):
        click = "osascript -e " + shlex.quote('tell application "Google Chrome" to activate')
        commands.append([notifier, "-title", "download-paper", "-message", message, "-sound", "Glass",
                         "-group", "download-paper", "-execute", click])
    commands.append(["osascript", "-e", f"display notification {json.dumps(message)} "
                     'with title "download-paper" sound name "Glass"'])
    for command in commands:
        r = subprocess.run(command, capture_output=True, text=True)
        if r.returncode == 0:
            return
        reason = ((r.stdout or "") + (r.stderr or "")).strip().partition("\n")[0]
        print(f"  notification failed ({os.path.basename(command[0])}): {reason}", file=sys.stderr)


#: Pages between a sign-in and the article that need one click and no credentials.
CONTINUE_PAGES = {"id.elsevier.com": "Continue without linking"}
PASSWORD_JS = ("(Array.from(document.querySelectorAll('input[type=password]')).some(function(e){"
               "var r=e.getBoundingClientRect();return r.width>20&&r.height>5})?'yes':'')")

EMAIL_JS = PASSWORD_JS.replace("type=password", "type=email")


def key_file_pairs(name):
    """{key: value} from the key file's `key=value` setting `name`, with `;` between pairs."""
    import download_paper as dp
    pairs = [p.partition("=") for p in dp.load_key_file().get(name, "").split(";")]
    return {key.strip().lower(): value.strip() for key, _, value in pairs if value.strip()}


def login_choices():
    """{institution: option to choose on its OpenAthens page}."""
    return key_file_pairs("INSTITUTION_OPENATHENS_LOGIN")


def login_emails():
    """{host of a sign-in page: email address to enter there, and nowhere else}."""
    return key_file_pairs("INSTITUTION_LOGIN_EMAIL")


def sso_click(url, choices):
    """The text to click on the sign-in page `url` to go on with single sign-on, or None."""
    parts = urlparse(url)
    m = re.match(r"/auth/([^/]+)", parts.path)
    if parts.netloc == "login.openathens.net" and m:
        return choices.get(m.group(1).lower())
    return CONTINUE_PAGES.get(parts.netloc)


def sign_on(tab, log, timeout=20):
    """Let single sign-on finish, clicking through the pages that need no credentials.

    An email address is entered only on the host it is configured for. Stops at once at
    a password field or a refusal, which are for the user to see.
    """
    choices, emails, clicked = login_choices(), login_emails(), set()
    deadline = time.time() + timeout
    quiet = 0
    while time.time() < deadline and not tab.covered():
        url = tab.js_soft("location.href")
        text = sso_click(url, choices)
        if text and urlparse(url).netloc not in clicked and tab.click_text(text):
            log(f"  signing in: {text}")
            clicked.add(urlparse(url).netloc)
        elif url and needs_user(tab) != "sign-in" and not text:
            quiet += 1
            if quiet == 2:      # the redirects have settled
                return
        else:
            quiet = 0
            if tab.js_soft(PASSWORD_JS) == "yes":
                return
            host = urlparse(url).netloc.lower()
            email = emails.get(host) if url.startswith("https://") else None
            if email and host not in clicked and tab.js_soft(EMAIL_JS) == "yes" and tab.submit_email(email):
                log("  signing in: entered the email address")
                clicked.add(host)
                deadline = time.time() + timeout
        time.sleep(1.5)


def article_url(tab, doi):
    """Where the DOI leads, or the doi.org link when that could not be found out.

    OpenAthens signs in for a publisher's own address. A doi.org address reaches some
    publishers without any sign-in.
    """
    landing = f"https://doi.org/{doi}"
    tab.nav(landing)
    deadline = time.time() + 20
    last = ""
    while time.time() < deadline:
        time.sleep(1.5)
        here = tab.js_soft("location.href")
        if here == last and here.startswith("http") and urlparse(here).netloc not in ("doi.org", "linkinghub.elsevier.com"):
            return landing if any(k in urlparse(here).netloc for k in LOGIN_MARKERS) else here.partition("#")[0]
        last = here
    return landing


def redirector(via, url):
    """`url` through OpenAthens institution `via`."""
    return f"https://go.openathens.net/redirector/{via}?url={quote(url, safe='')}"


def hold_for_user(tab, wait, log, what=""):
    """If the tab needs a sign-in or bot check, hand off to the user and wait until it clears.

    Returns False only when the page is still blocked. A person who did not answer
    is not asked again for the same paper (`what`), and `wait` 0 never asks.
    """
    why = needs_user(tab)
    if not why:
        return True
    if wait <= 0 or (what and tab.unanswered == what):
        log(f"  {why} needed, not waiting for it")
        return False
    here = tab.js_soft("location.href")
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
    notify(f"{why.capitalize()} needed in Chrome{(' for ' + what) if what else ''}")
    msg = f"{why.capitalize()} needed{(' for ' + what) if what else ''}. Complete it here, then click Continue."
    outcome = tab.handoff(msg, timeout=wait)
    if outcome == "continued":
        time.sleep(2)
    if not needs_user(tab):
        log("  cleared, continuing")
        return True
    if outcome != "continued":
        tab.unanswered = what
        log(f"  {why} handoff ended ({outcome})")
    else:
        log(f"  {why} still present after Continue")
    return False


def publisher_attempt(doi, tab, save, wait, via, log):
    """The DOI's publisher, through OpenAthens institution `via` (or directly)."""
    landing = article_url(tab, doi) if via else f"https://doi.org/{doi}"
    tab.nav(redirector(via, landing) if via else landing)
    time.sleep(3)
    tab.wait_for_load(30, off_host="doi.org")
    sign_on(tab, log)
    if not hold_for_user(tab, wait, log, doi):
        return False
    tab.wait_for_load(30)
    here = tab.js_soft("location.href")
    if tab.covered():
        log(f"  [{via or 'direct'}] another extension's popup covers the article page; trying its PDF address")
        here = landing
    log(f"  [{via or 'direct'}] at {here[:90]}")
    if access_restricted(tab):
        log(f"  [{via or 'direct'}] not available through this institution")
        return False
    meta = [u for u in [tab.js_soft(META_PDF_JS)] if u.startswith("http")]
    links = article_pdf_links(tab.js_soft(PDF_LINKS_JS).split("\n"), doi, here)
    for url in dict.fromkeys(meta + elsevier_pdf_urls(here) + pdf_urls(doi) + links):
        data = nav_then_fetch(tab, url, 15)
        if not data and needs_user(tab):
            if hold_for_user(tab, wait, log, doi) and tab.wait_for_pdf(20):
                data = tab.read_pdf_bytes()
        if data and data[:4] == b"%PDF" and save(data):
            log(f"  saved from {url[:80]}")
            return True
    log(f"  [{via or 'direct'}] no PDF")
    return False


def ebsco_attempt(doi, tab, save, wait, profile, log, via=""):
    """EBSCOhost by DOI (PsycInfo, then all databases), through `via`'s OpenAthens."""
    search = f"https://research.ebsco.com/c/{profile}/search"
    tab.nav(redirector(via, search) if via else search)
    time.sleep(3)
    tab.wait_for_load(30)
    sign_on(tab, log)
    if not hold_for_user(tab, wait, log, doi):
        return False
    if access_restricted(tab):
        log(f"  [EBSCOhost] not available through {via or 'this institution'}")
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
    log(f"  no PDF found; open the PDF for {doi} in Chrome (this tab or a popup from it) and click Continue (up to {wait}s)")
    notify(f"Open the PDF for {doi} in Chrome")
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


#: Publishers whose own site fails under automation; EBSCOhost carries their journals
#: (APA: PsycArticles), so it goes first and their site is not tried.
EBSCO_ONLY = ("10.1037/",)


def source_passes(institutions, ebsco_profile):
    """Sources in the order a batch walks them, each as (label, step).

    `step(doi, tab, save, wait, log)` returns True when it saved the PDF. Each
    source runs over the whole batch before the next starts: OpenAthens holds one
    institution's session at a time, so alternating per DOI would sign in again
    at every switch. APA (EBSCO_ONLY) skips the publisher passes.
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


def keep_shared(doi, out, route, gate=None):
    """Put a verified PDF in the local cache and, unless it came from there, in R2.

    `out` is already saved, so a failed cache copy is only reported. With `gate`, the copy
    gets the cache name its version has.
    """
    import download_paper as dp
    if gate:
        from version_store import copy_to_temp
        try:
            os.makedirs(dp.DEFAULT_CACHE_DIR, exist_ok=True)
            part = copy_to_temp(out, dp.DEFAULT_CACHE_DIR)
            gate.store.place(part, gate.store.judge(part), route, share=route != "r2")
        except OSError as error:
            print(f"  PDF saved, but local cache copy failed: {error}", file=sys.stderr)
        return
    cached = dp.doi_to_cache_path(doi, dp.DEFAULT_CACHE_DIR)
    try:
        os.makedirs(dp.DEFAULT_CACHE_DIR, exist_ok=True)
        if os.path.realpath(out) != os.path.realpath(cached):
            _copy_whole(out, Path(cached))
    except OSError as error:
        print(f"  PDF saved, but local cache copy failed: {error}", file=sys.stderr)
    if route != "r2":
        dp.share_pdf(cached if os.path.exists(cached) else str(out), doi, route)


def _copy_whole(source, dest):
    """Copy so that `dest` never holds part of a file, even for another process."""
    with tempfile.NamedTemporaryFile(dir=dest.parent, prefix="part-", delete=False) as f:
        part = Path(f.name)
    try:
        shutil.copyfile(source, part)
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


def already_held(doi, out, record, force=False, gate=None):
    """Where this paper is held, after filling `out` from the cache, Zotero or R2 if needed, or None.

    `force` looks only at `out`. `gate` counts only a copy in the version it wants; a lesser
    one that it accepts goes to the flagged name, which `gate.saved` then holds.
    """
    import download_paper as dp
    import version_store as vs
    gate = gate or dp.make_gate(doi)
    title, pages = record["title"], record["pages"]
    gate.saved = out
    if out.exists() or any(Path(vs.flagged(out, v)).exists() for v in vs.FLAGS):
        for path in [out] + [Path(vs.flagged(out, v)) for v in vs.FLAGS]:
            if not path.exists():
                continue
            if not dp.verify_identity(str(path), doi, title, pages).ok:
                print(f"  {path} is not this paper (or cannot be checked); trying to replace it", file=sys.stderr)
            elif hold(gate, path, path, "output folder"):
                return "output folder"
    if force:
        return None
    for path, verdict in gate.store.local(dp.validate_pdf):
        if vs.meets(verdict, gate.level) and dp.verify_identity(path, doi, title, pages, verdict.get("route")).ok \
                and hold(gate, path, out, "local cache"):
            return "local cache"
    os.makedirs(dp.DEFAULT_CACHE_DIR, exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=dp.DEFAULT_CACHE_DIR, prefix="part-", suffix=".pdf")
    os.close(handle)
    os.unlink(tmp)
    try:
        found = dp.find_existing(doi, title, pages, tmp, gate)
        if gate.result:
            hold(gate, gate.result[0], out, gate.result[2])
            return found or gate.result[2]
        return None
    finally:
        Path(tmp).unlink(missing_ok=True)


def hold(gate, path, out, route):
    """Accept a copy we have at `path` as the output, under the name its version has."""
    from version_store import FLAGS, flagged, meets
    verdict = gate.store.judge(path)
    if not meets(verdict, gate.level):
        gate.offer(str(path), verdict, route)
        return False
    lesser = verdict["version"] in FLAGS and not gate.store.is_preprint_doi
    dest = Path(flagged(out, verdict["version"])) if lesser else out
    if path == out and dest != out:
        Path(path).replace(dest)
    elif os.path.realpath(path) != os.path.realpath(dest) and path != dest:
        _copy_whole(path, dest)
    gate.offer(str(dest), verdict, route)
    gate.saved = dest
    return True


def institutions_from(keys):
    """OpenAthens institutions in the order to try them, the home institution first."""
    return [d.strip() for d in ",".join(
        [keys.get("INSTITUTION_OPENATHENS_DOMAIN", ""), keys.get("INSTITUTION_OPENATHENS_EXTRA", "")]
    ).split(",") if d.strip()]


def fetch_with_user(doi, tab, save, wait, keys, log):
    """One paper through every source in order, asking the user where needed.

    Returns the label of the source that gave the PDF, or None.
    """
    for label, step in source_passes(institutions_from(keys), keys.get("INSTITUTION_EBSCO_PROFILE", "")):
        log(f"  Chrome candidate ({label})")
        if step(doi, tab, save, wait, log):
            return label
    return None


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
    if args.title and len(dois) > 1:
        raise SystemExit("--title applies to one DOI; with several, titles come from Crossref.")
    if len(dois) > 30:
        raise SystemExit("More than 30 DOIs: licences often prohibit systematic downloading; "
                         "split the batch only with the user's agreement.")
    keys = dp.load_key_file()
    institutions = institutions_from(keys)
    ebsco_profile = keys.get("INSTITUTION_EBSCO_PROFILE", "")
    catalogue = keys.get("INSTITUTION_OPENURL", "")
    out_dir = Path(args.out or ".")
    out_dir.mkdir(parents=True, exist_ok=True)
    log = lambda m: print(m, file=sys.stderr, flush=True)
    out_of = lambda doi: out_dir / (doi.replace("/", args.sep) + ".pdf")

    records, gates, done = {}, {}, set()
    for doi in dois:
        records[doi] = identity_record(doi, args.title)
        gates[doi] = dp.make_gate(doi, level=args.require_version, force=args.force)
        held = already_held(doi, out_of(doi), records[doi], args.force, gates[doi])
        if held:
            log(f"== {doi}\n  already held ({held})")
            print(gates[doi].saved, flush=True)
            done.add(doi)
        elif not records[doi]["title"]:
            log(f"== {doi}\n  no title from Crossref, so a PDF may be refused; pass --title")

    def run(step, doi):
        try:
            ok = step(doi, lambda d: save_verified(d, doi, out_of(doi), records[doi], gates[doi]))
        except ChromeError as e:
            log(f"  Chrome error: {e}")
            return False
        if ok:
            done.add(doi)
            keep_shared(doi, gates[doi].saved, "chrome-interactive", gates[doi])
            print(gates[doi].saved, flush=True)
        return ok

    def finish():
        for doi in dois:
            gates[doi].print_report(args.version_report)
        missing = [gates[d] for d in dois if d not in done]
        raise SystemExit(0 if not missing else 4 if all(g.wrong_version_only for g in missing) else 1)

    if len(done) == len(dois):
        finish()
    passes = source_passes(institutions, ebsco_profile)
    log("Passes: " + "; ".join(label for label, _ in passes)
        + ("; then you, from the catalogue" if catalogue else "; then you"))
    try:
        with open_tab() as tab:
            for label, step in passes:
                todo = [d for d in dois if d not in done]
                if not todo:
                    break
                log(f"-- pass: {label} ({len(todo)} DOIs)")
                for doi in todo:
                    log(f"== {doi}")
                    tab.unanswered = None        # a later pass can need a different sign-in
                    run(lambda d, save: step(d, tab, save, args.wait, log), doi)
            todo = [d for d in dois if d not in done]
            if todo:
                log(f"-- pass: you ({len(todo)} DOIs)")
            for doi in todo:
                log(f"== {doi}")
                start = catalogue.format(doi=quote(doi, safe="")) if catalogue else f"https://doi.org/{doi}"
                if not run(lambda d, save: manual_attempt(d, tab, save, args.wait, start, log), doi):
                    log("  no verified PDF")
    except ChromeError as e:
        raise SystemExit(str(e))
    finish()


# ---- CLI --------------------------------------------------------------------
def identity_record(doi, title=""):
    """What a PDF is checked against. Crossref's title wins; `title` fills in a missing one."""
    import download_paper as dp
    meta = dp.crossref_metadata(doi)
    return {"title": meta.get("title") or title or None, "pages": meta.get("pages")}


def save_verified(data, doi, out, record, gate=None):
    """Check a temporary copy before replacing an existing output or cache entry.

    With `gate`, a version it does not accept goes to the cache under its flagged name only.
    `gate.saved` is where the PDF went.
    """
    import download_paper as dp
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out.parent, prefix="part-", suffix=".pdf", delete=False) as f:
        part = Path(f.name)
    try:
        part.write_bytes(data)
        verdict = dp.verify_identity(str(part), doi, record["title"], record["pages"])
        if not verdict.ok:
            print(f"{verdict.state}: {verdict.reason}", file=sys.stderr)
            return False
        if gate:
            if not _version_ok(gate, part, out):
                return False
            part.replace(gate.saved)
            return True
        part.replace(out)
        return True
    finally:
        part.unlink(missing_ok=True)


def _version_ok(gate, part, out):
    """Judge a fetched PDF. One that is not accepted is kept in the cache for review."""
    import download_paper as dp
    from version_store import FLAGS, copy_to_temp, flagged, meets
    verdict = gate.store.judge(part)
    if not meets(verdict, gate.level):
        os.makedirs(dp.DEFAULT_CACHE_DIR, exist_ok=True)
        gate.consider(copy_to_temp(part, dp.DEFAULT_CACHE_DIR), "chrome")
        return False
    lesser = verdict["version"] in FLAGS and not gate.store.is_preprint_doi
    gate.saved = Path(flagged(out, verdict["version"])) if lesser else out
    gate.offer(str(gate.saved), verdict, "chrome")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mode", nargs="?", default="interactive", choices=["interactive"])
    ap.add_argument("--doi", default="")
    ap.add_argument("--doi-file", default="", help="interactive: one DOI per line")
    ap.add_argument("--title", default="", help="title for the identity check when Crossref has none (one DOI)")
    ap.add_argument("--wait", type=int, default=300,
                    help="interactive: seconds to wait for the user each time")
    ap.add_argument("--sep", default="_", help="interactive: '/' in the DOI becomes this in file names")
    ap.add_argument("--ebsco", action="store_true",
                    help="EBSCO only, without waiting for the user (one --doi)")
    ap.add_argument("--all-db", action="store_true",
                    help="with --ebsco: search all databases, not just PsycInfo")
    ap.add_argument("--force", action="store_true",
                    help="interactive: fetch even if the cache, Zotero or R2 holds a copy")
    ap.add_argument("--out", default="")
    ap.add_argument("--require-version", choices=CHOICES, default="any", help=VERSION_HELP)
    ap.add_argument("--version-report", metavar="FILE", default="",
                    help="Append each paper's PDF_VERSION report to FILE, one JSON line per DOI")
    args = ap.parse_args()
    if args.all_db and not args.ebsco:
        raise SystemExit("--all-db goes with --ebsco; otherwise all databases are searched anyway.")
    if not args.ebsco:
        args.doi_list = [args.doi] if args.doi else []
        return run_interactive(args)
    if not args.doi:
        raise SystemExit("--doi is required (EBSCO is searched by DOI, not title).")
    import download_paper as dp
    args.doi = dp.clean_doi(args.doi)

    profile = dp.load_key_file().get("INSTITUTION_EBSCO_PROFILE", "")
    if not profile:
        raise SystemExit("Set INSTITUTION_EBSCO_PROFILE to your library's EBSCO cluster id "
                         "(the <cluster> in research.ebsco.com/c/<cluster>/...).")
    try:
        with open_tab() as tab:
            data = fetch_ebsco(tab, args.doi, profile, all_db=args.all_db)
    except ChromeError as e:
        raise SystemExit(str(e))
    if not data:
        raise SystemExit(1)

    CACHE.mkdir(parents=True, exist_ok=True)
    out = Path(args.out) if args.out else Path(dp.doi_to_cache_path(args.doi, str(CACHE)))
    gate = dp.make_gate(args.doi, str(CACHE), args.require_version)
    record = identity_record(args.doi, args.title)
    if args.out:
        saved = save_verified(data, args.doi, out, record, gate)
        if saved:
            keep_shared(args.doi, gate.saved, "chrome-ebsco", gate)
            out = gate.saved
    else:
        tmp = str(out) + ".part"
        dp.accept_bytes(data, tmp, args.doi, record["title"], record["pages"], "EBSCOhost",
                        gate, "chrome-ebsco", "ebsco.com")
        saved = bool(gate.result)
        out = gate.result[0] if saved else out
    gate.print_report(args.version_report)
    if not saved:
        raise SystemExit(4 if gate.wrong_version_only else 1)
    print(out)            # success: path on stdout (matches download_paper.py)


if __name__ == "__main__":
    main()
