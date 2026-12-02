"""Unit tests for institutional_fetch's OpenCode `browse` backend (no live Chrome needed)."""
import base64
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import institutional_fetch as inf


def test_browse_connected_respects_env_and_status(monkeypatch):
    monkeypatch.setattr(inf, "browse_bin", lambda: "/usr/local/bin/browse")
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (0, '{"connected": true}', ""))
    monkeypatch.delenv("DOWNLOAD_PAPER_BACKEND", raising=False)
    assert inf.browse_connected() is True

    monkeypatch.setenv("DOWNLOAD_PAPER_BACKEND", "applescript")
    assert inf.browse_connected() is False

    monkeypatch.setenv("DOWNLOAD_PAPER_BACKEND", "auto")
    monkeypatch.setattr(inf, "_run_browse", lambda args, **kw: (0, '{"connected": false}', ""))
    assert inf.browse_connected() is False


def test_open_tab_selection_and_forced_browse_error(monkeypatch):
    monkeypatch.delenv("DOWNLOAD_PAPER_BACKEND", raising=False)
    monkeypatch.setattr(inf, "browse_connected", lambda: True)
    assert isinstance(inf.open_tab(), inf.BrowseTab)

    monkeypatch.setattr(inf, "browse_connected", lambda: False)
    assert isinstance(inf.open_tab(), inf.ChromeTab)

    monkeypatch.setenv("DOWNLOAD_PAPER_BACKEND", "browse")
    with pytest.raises(inf.ChromeError, match="not connected"):
        inf.open_tab()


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


def test_browse_tab_read_pdf_bytes_multi_batch_and_cleanup(monkeypatch, tmp_path):
    pdf_bytes = b"%PDF-1.7\n" + (b"0123456789abcdef" * 20)
    full_b64 = base64.b64encode(pdf_bytes).decode("ascii")
    created_files = []
    cleanup_called = []

    monkeypatch.setattr(inf, "BROWSE_BATCH_CHARS", 120)
    monkeypatch.setattr(inf, "BROWSE_CHUNK", 50)

    tab = inf.BrowseTab(tab_id=777, group="download-paper-test")

    def fake_run(args, timeout=90, stdin_text=None):
        if args[0] == "eval":
            cleanup_called.append(json.loads(args[2])["expression"])
            return (0, "1", "")
        if args[0] == "execute":
            code = json.loads(args[2])["code"]
            if "fetch(location.href" in code:
                stdout = f"tab: 777\n{json.dumps({'__browse_pdf__': True, 'total': len(full_b64)})}\n\nPage: 1\n"
                return (0, stdout, "")
            m = re.search(r"off = (\d+); off < (\d+);", code)
            assert m, f"unexpected batch script: {code}"
            start, end = int(m.group(1)), int(m.group(2))
            part_file = tmp_path / f"batch-{start}-{end}.b64"
            part_file.write_text(full_b64[start:end], encoding="ascii")
            created_files.append(part_file)
            stdout = json.dumps({"__browse_pdf__": True, "path": str(part_file)}) + "\n\nPage: 0\n"
            return (0, stdout, "")
        raise AssertionError(f"unexpected browse call: {args}")

    monkeypatch.setattr(inf, "_run_browse", fake_run)

    got = tab.read_pdf_bytes()
    assert got == pdf_bytes
    assert len(created_files) >= 3  # exercised multi-batch loop
    assert all(not f.exists() for f in created_files)  # every temp file removed
    assert any("delete globalThis.__browse_pdf_b64" in expr for expr in cleanup_called)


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
    monkeypatch.setattr(inf, "notify", lambda msg, **kw: alerts.append((msg, kw)))
    monkeypatch.setattr(tab, "handoff", lambda msg, timeout=300: "timeout")
    monkeypatch.setattr(inf.time, "sleep", lambda s: None)

    logs = []
    assert inf.hold_for_user(tab, 120, logs.append, "10.1/x") is True
    assert len(alerts) == 1 and alerts[0][1].get("activate_chrome") is True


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
