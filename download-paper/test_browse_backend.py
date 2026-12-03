"""Unit tests for institutional_fetch's OpenCode `browse` backend (no live Chrome needed)."""
import base64
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import institutional_fetch as inf


@pytest.fixture(autouse=True)
def no_backend_setting(monkeypatch):
    monkeypatch.delenv("DOWNLOAD_PAPER_BACKEND", raising=False)


@pytest.mark.parametrize("setting", ["", "browse"])
def test_open_tab_needs_a_connected_browse(monkeypatch, setting):
    monkeypatch.setenv("DOWNLOAD_PAPER_BACKEND", setting)
    monkeypatch.setattr(inf, "browse_bin", lambda: "/usr/local/bin/browse")
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (0, '{"connected": true}', ""))
    assert isinstance(inf.open_tab(), inf.BrowseTab)

    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (0, '{"connected": false}', ""))
    with pytest.raises(inf.ChromeError, match="not connected"):
        inf.open_tab()


@pytest.mark.parametrize("setting", ["auto", "applescript"])
def test_retired_backends_are_refused(monkeypatch, setting):
    monkeypatch.setenv("DOWNLOAD_PAPER_BACKEND", setting)
    with pytest.raises(inf.ChromeError, match="no longer supported"):
        inf.open_tab()


def test_xdg_open_is_not_taken_for_browse(monkeypatch, tmp_path):
    (tmp_path / "xdg-open").write_text("")
    (tmp_path / "browse").symlink_to(tmp_path / "xdg-open")
    monkeypatch.setattr(inf.shutil, "which", lambda name: str(tmp_path / "browse"))
    monkeypatch.setattr(inf.Path, "home", lambda: tmp_path)
    assert inf.browse_bin() is None


def test_format_js_result_and_sentinel_extract():
    assert inf._format_js_result("2") == "2"
    assert inf._format_js_result('"application/pdf"') == "application/pdf"
    assert inf._format_js_result('""') == ""
    assert inf._format_js_result("null") == ""
    assert inf._format_js_result("true") == "true"
    assert inf._format_js_result("false") == "false"

    assert inf._extract_sentinel_json("tab: 1\n{\"other\": 1}\nPage: 1\n", "__browse_pdf__") is None
    assert inf._extract_sentinel_json("not json\n", "__browse_pdf__") is None
    got = inf._extract_sentinel_json('tab: 1\n{"__browse_pdf__": true, "total": 9}\nPage: 1\n', "__browse_pdf__")
    assert got == {"__browse_pdf__": True, "total": 9}


def test_browse_tab_lifecycle_unique_group_and_group_close(monkeypatch):
    calls = []

    def fake_run(args, timeout=90, stdin_text=None):
        calls.append(args)
        if args[0] == "tabs":
            payload = json.loads(args[2])
            if payload["action"] == "new":
                assert payload["keepOpen"] is True
                assert payload["group"].startswith("download-paper-")
                return (0, json.dumps({"tab": 777}), "")
            if payload["action"] == "close":
                return (0, json.dumps({"closed": [777, 778]}), "")
        raise AssertionError(f"unexpected browse call: {args}")

    monkeypatch.setattr(inf, "_run_browse", fake_run)

    with inf.BrowseTab() as tab1:
        with inf.BrowseTab() as tab2:
            assert tab1.group != tab2.group
            assert tab1.id == 777

    close_payloads = [json.loads(a[2]) for a in calls if a[0] == "tabs" and json.loads(a[2])["action"] == "close"]
    assert len(close_payloads) == 2
    assert all("group" in p for p in close_payloads)


def test_browse_tab_nav_classifies_closed_tab_as_fatal(monkeypatch):
    tab = inf.BrowseTab(tab_id=777, group="download-paper-test")

    # Closed / unknown tab must raise ChromeError immediately.
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (1, "", "Tab 777 isn't a browse tab"))
    with pytest.raises(inf.ChromeError, match="isn't a browse tab"):
        tab.nav("https://example.org/p.pdf")

    # Navigation timeout and net::ERR_* stay non-fatal so wait_* or later candidates can recover.
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (1, "", "net::ERR_NAME_NOT_RESOLVED"))
    tab.nav("https://bad.invalid")

    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (1, "", "Navigation timeout after 30000ms"))
    tab.nav("https://slow.example.org")


def test_browse_tab_js_retries_once_on_mid_eval_navigation(monkeypatch):
    tab = inf.BrowseTab(tab_id=777, group="download-paper-test")
    outcomes = iter([
        (1, "", "The page navigated to https://sciencedirect.com while eval ran"),
        (0, '"https://sciencedirect.com/science/article/pii/S123"', ""),
    ])
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: next(outcomes))
    monkeypatch.setattr(inf.time, "sleep", lambda s: None)

    assert tab.js("location.href") == "https://sciencedirect.com/science/article/pii/S123"


def fake_relay(monkeypatch, pdf, write=None):
    """A relay that serves `pdf` from the page; `write(path, text)` stands in for files.write."""
    full = base64.b64encode(pdf).decode("ascii")
    seen = {"paths": [], "evals": [], "code": []}

    def fake_run(args, timeout=90, stdin_text=None):
        if args[0] == "eval":
            seen["evals"].append(json.loads(args[2])["expression"])
            return (0, "1", "")
        code = json.loads(args[2])["code"]
        seen["code"].append(code)
        if "fetch(" in code:
            return (0, f"tab: 777\n{json.dumps({'__browse_pdf__': True, 'total': len(full)})}\n", "")
        start, end = map(int, re.search(r"off = (\d+); off < (\d+);", code).groups())
        path = json.loads(re.search(r'files\.write\(("[^"]+")', code).group(1))
        seen["paths"].append(path)
        try:
            (write or inf.Path.write_text)(inf.Path(path), full[start:end])
        except OSError as e:
            return (1, "", f"files.write: {e}")
        return (0, json.dumps({"__browse_pdf__": True}) + "\n", "")

    monkeypatch.setattr(inf, "_run_browse", fake_run)
    return seen


def test_pdf_batches_go_through_a_private_absolute_folder(monkeypatch):
    monkeypatch.setattr(inf, "BROWSE_BATCH_CHARS", 120)
    monkeypatch.setattr(inf, "BROWSE_CHUNK", 50)
    pdf = b"%PDF-1.7\n" + (b"0123456789abcdef" * 20)
    modes = []

    def write(path, text):
        modes.append(path.parent.stat().st_mode & 0o777)
        path.write_text(text)

    seen = fake_relay(monkeypatch, pdf, write)

    assert inf.BrowseTab(tab_id=777, group="g").read_pdf_bytes() == pdf
    assert len(seen["paths"]) >= 3
    folder = os.path.dirname(seen["paths"][0])
    assert os.path.isabs(folder) and os.path.realpath(folder) == folder and set(modes) == {0o700}
    assert not os.path.exists(folder)
    assert any("delete globalThis.__browse_pdf_b64" in e for e in seen["evals"])


def test_a_failed_write_is_an_error_not_a_missing_pdf(monkeypatch):
    def write(path, text):
        raise FileNotFoundError(2, "No such file or directory")

    seen = fake_relay(monkeypatch, b"%PDF-1.7\n" + b"x" * 100, write)
    with pytest.raises(inf.ChromeError, match="could not save it: .*No such file"):
        inf.BrowseTab(tab_id=777, group="g").read_pdf_bytes()
    assert not os.path.exists(os.path.dirname(seen["paths"][0]))


def test_a_page_that_is_not_a_pdf_is_reported_and_passed_over(monkeypatch, capsys):
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (
        0, json.dumps({"__browse_pdf__": True, "error": "HTTP 403"}), ""))
    assert inf.BrowseTab(tab_id=777, group="g").read_pdf_bytes() is None
    assert "HTTP 403" in capsys.readouterr().err


class Page:
    """A tab that is at `here` and, after nav, at `after` (default: it does not move)."""
    def __init__(self, here, after=None, pdf=False):
        self.here, self.after, self.pdf, self.fetched = here, after, pdf, []

    def js_soft(self, code):
        return self.here

    def nav(self, url):
        self.here = self.after or self.here

    def wait_for_pdf(self, timeout):
        return self.pdf

    def read_pdf_bytes(self, url=None):
        self.fetched.append(url)
        return b"%PDF-1.7"


ARTICLE, ATTACHMENT = "https://pub.org/article/1", "https://pub.org/get.pdf"


@pytest.mark.parametrize("page, fetched", [
    (Page(ARTICLE, after=ATTACHMENT, pdf=True), [None]),             # shown in the viewer
    (Page(ARTICLE), [ATTACHMENT]),                                   # attachment: the tab stayed
    (Page(ARTICLE, after="https://pub.org/viewer"), []),             # an HTML page instead
    (Page("https://other.org/x"), []),                               # cross-origin: cannot fetch
    (Page("about:blank"), []),
])
def test_attachments_are_fetched_from_the_article_page(page, fetched):
    assert bool(inf.nav_then_fetch(page, ATTACHMENT)) == bool(fetched)
    assert page.fetched == fetched


def test_only_this_articles_pdf_links_are_followed():
    here = "https://mededu.jmir.org/2026/1/e84091"
    own = ["https://mededu.jmir.org/2026/1/e84091/PDF",
           "https://cdn.org/download?doi=10.2196%2F84091"]
    other = ["https://mededu.jmir.org/2026/1/e99999/PDF", "https://x.org/techbrief.pdf",
             "https://cdn.org/10.2196/840912.pdf"]
    assert inf.article_pdf_links(own + other, "10.2196/84091", here) == own

    doi, mit = "10.1162/opmi.a.384", "https://direct.mit.edu/opmi/article-pdf/doi/10.1162/OPMI.a.384/2625730/opmi.a.384.pdf"
    assert inf.article_pdf_links([mit, mit.replace("384", "385")], doi, "https://direct.mit.edu/") == [mit]


class Probe:
    def __init__(self, url, text):
        self.url, self.text = url, text

    def js_soft(self, code):
        if code == inf.RESTRICTED_JS:
            return "yes" if "OA-AP-4032" in self.text else ""
        return f"{self.url}\n\n{self.text}"


def test_an_openathens_refusal_is_not_a_sign_in():
    login = "https://login.openathens.net/saml/2/sso/bbk.ac.uk"
    assert inf.needs_user(Probe(login, "Sign in")) == "sign-in"
    refused = Probe(login, "Access to this resource has been restricted by your organisation OA-AP-4032-01")
    assert inf.needs_user(refused) is None and inf.access_restricted(refused)


def test_a_refused_notification_falls_back_and_says_why(monkeypatch, capsys):
    commands = []

    def run(command, **kw):
        commands.append(os.path.basename(command[0]))
        failed = commands[-1] == "terminal-notifier"
        return type("R", (), {"returncode": 3 if failed else 0, "stderr": "",
                              "stdout": "Notifications are turned off" if failed else ""})()

    monkeypatch.setattr(inf.sys, "platform", "darwin")
    monkeypatch.setattr(inf.shutil, "which", lambda name: "/opt/bin/terminal-notifier")
    monkeypatch.setattr(inf.os.path, "exists", lambda path: True)
    monkeypatch.setattr(inf.subprocess, "run", run)
    inf.notify("Sign-in needed")
    assert commands == ["terminal-notifier", "osascript"]
    assert "Notifications are turned off" in capsys.readouterr().err


def test_browse_tab_handoff_parses_outcome_on_nonzero_exit(monkeypatch):
    tab = inf.BrowseTab(tab_id=777, group="download-paper-test")
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (1, '{"outcome":"timeout"}', ""))
    assert tab.handoff("Sign in", timeout=10) == "timeout"

    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (1, '{"outcome":"cancelled"}', ""))
    assert tab.handoff("Sign in", timeout=10) == "cancelled"

    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (0, '{"outcome":"continued"}', ""))
    assert tab.handoff("Sign in", timeout=10) == "continued"


def test_hold_for_user_lets_bot_check_auto_clear_before_handoff(monkeypatch):
    tab = inf.BrowseTab(tab_id=42, group="download-paper-test")
    states = iter(["bot check", None])
    monkeypatch.setattr(inf, "needs_user", lambda t: next(states))
    monkeypatch.setattr(tab, "js_soft", lambda code, timeout=90: "https://publisher.example/article")
    monkeypatch.setattr(tab, "handoff", lambda *a, **kw: pytest.fail("handoff must not run when bot check clears"))
    monkeypatch.setattr(inf, "notify", lambda *a, **kw: pytest.fail("notify must not run when bot check clears"))
    monkeypatch.setattr(inf.time, "sleep", lambda s: None)

    logs = []
    assert inf.hold_for_user(tab, 120, logs.append, "10.1/x") is True


def test_hold_for_user_notifies_and_rechecks_after_handoff_timeout(monkeypatch):
    tab = inf.BrowseTab(tab_id=42, group="download-paper-test")
    # Initial sign-in -> handoff times out, but page cleared before timeout finished.
    states = iter(["sign-in", None])
    alerts = []
    monkeypatch.setattr(inf, "needs_user", lambda t: next(states))
    monkeypatch.setattr(tab, "js_soft", lambda code, timeout=90: "https://idp.bbk.ac.uk/sso")
    monkeypatch.setattr(inf, "notify", lambda msg, **kw: alerts.append(msg))
    monkeypatch.setattr(tab, "handoff", lambda msg, timeout=300: "timeout")
    monkeypatch.setattr(inf.time, "sleep", lambda s: None)

    logs = []
    assert inf.hold_for_user(tab, 120, logs.append, "10.1/x") is True
    assert len(alerts) == 1


def test_manual_attempt_captures_pdf_from_popup_tab_in_group(monkeypatch):
    tab = inf.BrowseTab(tab_id=42, group="download-paper-test")
    alerts = []
    saved = []

    monkeypatch.setattr(tab, "nav", lambda url: None)
    monkeypatch.setattr(inf, "notify", lambda msg, **kw: alerts.append(msg))
    monkeypatch.setattr(tab, "handoff", lambda msg, timeout=300: "continued")
    monkeypatch.setattr(tab, "group_tab_ids", lambda: [42, 99])

    def fake_js_soft(self, code, timeout=90):
        return "https://publisher.example/paper.pdf" if self.id == 99 else ""

    def fake_read_pdf(self, timeout=60):
        return b"%PDF-1.7\nfrom-popup" if self.id == 99 else None

    monkeypatch.setattr(inf.BrowseTab, "js_soft", fake_js_soft)
    monkeypatch.setattr(inf.BrowseTab, "read_pdf_bytes", fake_read_pdf)

    logs = []
    ok = inf.manual_attempt("10.1/x", tab, lambda d: saved.append(d) or True, 60, "https://doi.org/10.1/x", logs.append)
    assert ok is True
    assert len(alerts) == 1
    assert saved == [b"%PDF-1.7\nfrom-popup"]


# --- interactive: what counts as already held, and the argument checks -------

PDF = b"%PDF-" + b"x" * 30_000
RECORD = {"title": "A Title", "pages": "1-9"}


@pytest.fixture
def identity(monkeypatch):
    """The identity check, answering from what the file holds."""
    import download_paper as dp
    monkeypatch.setattr(dp, "verify_identity", lambda path, *a: type(
        "V", (), {"ok": open(path, "rb").read() == PDF, "state": "s", "reason": "r"})())
    return dp


def test_a_saved_file_is_rechecked_not_trusted(identity, tmp_path):
    out = tmp_path / "a.pdf"
    out.write_bytes(b"%PDF-another paper" + b"y" * 30_000)
    assert not inf.already_held("10.1/x", out, RECORD)
    out.write_bytes(PDF)
    assert inf.already_held("10.1/x", out, RECORD)


def test_a_cached_copy_saves_the_fetch(identity, monkeypatch, tmp_path):
    dp = identity
    monkeypatch.setattr(dp, "validate_pdf", lambda path: os.path.exists(path))
    os.makedirs(dp.DEFAULT_CACHE_DIR)
    with open(dp.doi_to_cache_path("10.1/x", dp.DEFAULT_CACHE_DIR), "wb") as f:
        f.write(PDF)
    out = tmp_path / "a.pdf"
    assert not inf.already_held("10.1/x", out, RECORD, force=True) and not out.exists()
    assert inf.already_held("10.1/x", out, RECORD) == "local cache" and out.read_bytes() == PDF


def run_cli(monkeypatch, *argv):
    import download_paper as dp
    monkeypatch.setattr(dp, "crossref_metadata", lambda doi: {})
    monkeypatch.setattr(inf, "open_tab", lambda: pytest.fail("Chrome must not be touched"))
    monkeypatch.setattr(sys, "argv", ["institutional_fetch.py", *argv])
    with pytest.raises(SystemExit) as stop:
        inf.main()
    return stop.value.code


def test_held_papers_need_no_browser(identity, monkeypatch, tmp_path):
    (tmp_path / "10.1_x.pdf").write_bytes(PDF)
    assert run_cli(monkeypatch, "interactive", "--doi", "10.1/x", "--out", str(tmp_path)) == 0


def test_interactive_batches_are_capped_and_take_one_title(monkeypatch, tmp_path):
    dois = tmp_path / "dois.txt"
    dois.write_text("\n".join(f"10.1000/p{i}" for i in range(31)))
    assert "More than 30" in run_cli(monkeypatch, "interactive", "--doi-file", str(dois))
    assert "one DOI" in run_cli(monkeypatch, "interactive", "--doi-file", str(dois), "--title", "T")


def test_crossrefs_title_wins_over_the_given_one(monkeypatch):
    import download_paper as dp
    monkeypatch.setattr(dp, "crossref_metadata", lambda doi: {"title": "Real", "pages": "1-2"})
    assert inf.identity_record("10.1/x", "Given") == {"title": "Real", "pages": "1-2"}
    monkeypatch.setattr(dp, "crossref_metadata", lambda doi: {})
    assert inf.identity_record("10.1/x", "Given")["title"] == "Given"


def blocked_tab(monkeypatch, outcome="timeout"):
    tab = inf.BrowseTab(tab_id=42, group="g")
    tab.asked = []
    monkeypatch.setattr(inf, "needs_user", lambda t: "sign-in")
    monkeypatch.setattr(inf, "notify", lambda msg: None)
    monkeypatch.setattr(tab, "js_soft", lambda *a, **k: "https://idp.example/sso")
    monkeypatch.setattr(tab, "handoff", lambda msg, timeout: tab.asked.append(msg) or outcome)
    return tab


def test_an_unanswered_prompt_is_not_repeated_for_the_same_paper(monkeypatch):
    tab = blocked_tab(monkeypatch)
    log = lambda m: None
    assert not inf.hold_for_user(tab, 10, log, "10.1/x")
    assert not inf.hold_for_user(tab, 10, log, "10.1/x")
    assert len(tab.asked) == 1
    assert not inf.hold_for_user(tab, 10, log, "10.1/y")
    assert len(tab.asked) == 2


def test_wait_zero_never_asks(monkeypatch):
    tab = blocked_tab(monkeypatch)
    monkeypatch.setattr(inf, "notify", lambda msg: pytest.fail("must not notify"))
    assert not inf.hold_for_user(tab, 0, lambda m: None, "10.1/x") and not tab.asked


def test_one_paper_goes_through_home_ebsco_and_the_other_institutions(monkeypatch):
    calls = []
    monkeypatch.setattr(inf, "publisher_attempt", lambda doi, tab, save, wait, via, log: calls.append(("pub", via)))
    monkeypatch.setattr(inf, "ebsco_attempt",
                        lambda doi, tab, save, wait, profile, log, via: calls.append(("ebsco", via)))
    keys = {"INSTITUTION_OPENATHENS_DOMAIN": "home.ac.uk", "INSTITUTION_OPENATHENS_EXTRA": "other.ac.uk",
            "INSTITUTION_EBSCO_PROFILE": "abc"}
    assert inf.fetch_with_user("10.1/x", None, None, 5, keys, lambda m: None) is None
    assert calls == [("pub", "home.ac.uk"), ("ebsco", "home.ac.uk"), ("pub", "other.ac.uk")]


AUTH = "https://login.openathens.net/auth/other.ac.uk/o/1?x=1"


class SsoTab:
    """Pages reached one after another, each left by clicking; `password` pages hold a field."""
    def __init__(self, *pages, password=(), email=()):
        self.pages, self.password, self.email, self.clicks = list(pages), password, email, []

    def js_soft(self, code):
        here = self.pages[0]
        if code == "location.href":
            return here
        if code == inf.PASSWORD_JS:
            return "yes" if here in self.password else ""
        if code == inf.EMAIL_JS:
            return "yes" if here in self.email else ""
        return f"{here}\n\n" if code == inf.CHALLENGE_JS else ""

    def covered(self):
        return False

    def click_text(self, text):
        self.clicks.append(text)
        self.pages = self.pages[1:] or self.pages
        return True

    submit_email = click_text


@pytest.fixture
def choices(monkeypatch):
    monkeypatch.setenv("INSTITUTION_OPENATHENS_LOGIN", "home.ac.uk=Staff; other.ac.uk = Login for Library Members")
    monkeypatch.setenv("INSTITUTION_LOGIN_EMAIL", "login.home.example=me@home.example")
    monkeypatch.setattr(inf.time, "sleep", lambda s: None)


def test_single_sign_on_is_clicked_through(choices):
    tab = SsoTab(AUTH, "https://id.elsevier.com/as/authorization.oauth2", "https://pub.example/article")
    inf.sign_on(tab, lambda m: None)
    assert tab.clicks == ["Login for Library Members", "Continue without linking"]


def test_a_password_page_is_left_to_the_user(choices):
    page = "https://idp.example/login"
    tab = SsoTab(AUTH, page, password=(page,))
    inf.sign_on(tab, lambda m: None)
    assert tab.clicks == ["Login for Library Members"] and inf.needs_user(tab) == "sign-in"


def test_the_email_is_entered_once_on_its_own_sign_in_page(choices):
    page, idp = "https://login.home.example/saml/start", "https://idp.example/login"
    tab = SsoTab(AUTH, page, idp, password=(idp,), email=(page, idp))
    inf.sign_on(tab, lambda m: None)
    assert tab.clicks == ["Login for Library Members", "me@home.example"]
    tab = SsoTab(AUTH, page, page, password=(), email=(page,))     # asked again: for the user
    ticks = iter(range(0, 1000, 5))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(inf.time, "time", lambda: next(ticks))
        inf.sign_on(tab, lambda m: None)
    assert tab.clicks.count("me@home.example") == 1


@pytest.mark.parametrize("page", ["https://other.example/login.html", "http://login.home.example/a",
                                  "https://login.home.example.evil.example/a"])
def test_the_email_goes_to_no_other_page(choices, page):
    tab = SsoTab(page, email=(page,))
    ticks = iter(range(0, 1000, 5))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(inf.time, "time", lambda: next(ticks))
        inf.sign_on(tab, lambda m: None)
    assert not tab.clicks


def test_a_failed_email_entry_is_left_to_the_user():
    tab = inf.BrowseTab(tab_id=777, group="g")
    tab._exec_sentinel = lambda script, timeout=60: {"error": "no such button"}
    assert not tab.submit_email("me@home.example")


def test_every_page_script_first_removes_extension_frames(monkeypatch):
    sent = []
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (
        sent.append((args[0], json.loads(args[2]))), (0, "{}" if args[0] == "navigate" else '"complete|https://pub.example/a"', ""))[1])
    inf.BrowseTab(tab_id=777, group="g").nav("https://pub.example/a")
    assert sent[0][0] == "navigate" and sent[0][1]["waitUntil"] == "commit"
    assert sent[1][0] == "eval" and sent[1][1]["expression"].startswith(inf.FRAME_GUARD)


def test_navigation_waits_for_a_slow_redirect(monkeypatch):
    pages = iter(["complete|about:blank", "loading|https://pub.example/a", "complete|https://pub.example/a"])
    monkeypatch.setattr(inf.time, "sleep", lambda s: None)
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (
        0, json.dumps({"url": "about:blank", "pending": "https://doi.org/x"} if args[0] == "navigate" else next(pages)), ""))
    inf.BrowseTab(tab_id=777, group="g").nav("https://doi.org/x")
    assert next(pages, None) is None


def test_an_unknown_sign_in_choice_is_left_to_the_user(choices):
    tab = SsoTab(AUTH.replace("other", "unknown"), password=(AUTH.replace("other", "unknown"),))
    inf.sign_on(tab, lambda m: None)
    assert not tab.clicks


def test_openathens_gets_the_publishers_address(monkeypatch):
    here = iter(["https://doi.org/10.1/x", "https://linkinghub.elsevier.com/a", "https://linkinghub.elsevier.com/a",
                 "https://pub.example/a#top", "https://pub.example/a#top"])
    tab = type("T", (), {"nav": lambda self, url: None, "js_soft": lambda self, code: next(here)})()
    monkeypatch.setattr(inf.time, "sleep", lambda s: None)
    assert inf.article_url(tab, "10.1/x") == "https://pub.example/a"


def test_interactive_is_the_default_mode(identity, monkeypatch, tmp_path):
    (tmp_path / "10.1_x.pdf").write_bytes(PDF)
    assert run_cli(monkeypatch, "--doi", "10.1/x", "--out", str(tmp_path)) == 0


def test_a_page_covered_by_another_extension_is_given_up_quickly(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(inf.time, "time", lambda: clock[0])
    monkeypatch.setattr(inf.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (
        (0, "", "") if args[0] == "navigate" else (1, "", "Another extension's popup is covering the page")))
    tab = inf.BrowseTab(tab_id=777, group="g")
    assert not tab.wait_for_pdf(60) and clock[0] < 110 and tab.covered()
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (0, "{}" if args[0] == "navigate" else '"complete|https://pub.example/a"', ""))
    tab.nav("https://pub.example/a.pdf")          # a new page starts uncovered
    assert not tab.covered()
