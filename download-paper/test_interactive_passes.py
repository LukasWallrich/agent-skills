"""Order of sources in institutional_fetch's interactive mode (no Chrome needed).

Run with:
    cd download-paper && uv run --no-project --with pytest --with requests --with boto3 \
      pytest test_interactive_passes.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import institutional_fetch as inf


def test_passes_run_home_institution_then_ebsco_then_others(monkeypatch):
    calls = []
    monkeypatch.setattr(inf, "publisher_attempt",
                        lambda doi, tab, save, wait, via, log: calls.append(("pub", via)))
    monkeypatch.setattr(inf, "ebsco_attempt",
                        lambda doi, tab, save, wait, profile, log, via: calls.append(("ebsco", via)))
    passes = inf.source_passes(["bbk.ac.uk", "londonexternal.ac.uk"], "abc")
    assert [label for label, _ in passes] == [
        "publisher via bbk.ac.uk", "EBSCOhost abc", "publisher via londonexternal.ac.uk"]
    for _, step in passes:
        step("10.1016/x", None, None, 1, None)
    assert calls == [("pub", "bbk.ac.uk"), ("ebsco", "bbk.ac.uk"), ("pub", "londonexternal.ac.uk")]


def test_apa_skips_the_publisher(monkeypatch):
    calls = []
    monkeypatch.setattr(inf, "publisher_attempt", lambda *a: calls.append("pub"))
    monkeypatch.setattr(inf, "ebsco_attempt", lambda *a: calls.append("ebsco"))
    for _, step in inf.source_passes(["bbk.ac.uk", "londonexternal.ac.uk"], "abc"):
        step("10.1037/apl0000994", None, None, 1, None)
    assert calls == ["ebsco"]
