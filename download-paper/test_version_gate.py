"""The version gate: what is returned, where copies go, and what is reported."""

import json
import os
import sys
from pathlib import Path

import pytest

import download_paper as dp
import institutional_fetch as inf
import pdf_version as pv
import version_store as vs
from r2_cache import R2Cache
from test_shared_stores import DOI, FakeS3, Missing, Ok, Wrong

RECORD = {"type": "journal-article", "title": ["T"]}
COPIES = {v: b"%PDF-1.7 " + v.encode() + b" " * 2000
          for v in ("published", "early", "in_press", "unknown", "accepted_manuscript", "manuscript",
                    "preprint", "supplement", "not_judged", "not_applicable")}


class S3(FakeS3):
    def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": [{"Key": k} for k in self.objects if k.startswith(Prefix)]}

    def copy_object(self, Bucket, Key, CopySource):
        self.objects[Key] = self.objects[CopySource["Key"]]

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Missing()


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Files say what version they are; every route is off until a test switches it on."""
    class World:
        pass
    w = World()
    w.cache = str(tmp_path / "cache")
    os.makedirs(w.cache)
    w.s3 = S3()
    w.r2 = R2Cache(w.s3, "bucket")
    monkeypatch.setattr(dp, "DEFAULT_CACHE_DIR", w.cache)
    monkeypatch.setitem(dp._shared, "r2", w.r2)
    monkeypatch.setattr(dp, "crossref_metadata",
                        lambda doi: {"title": "T", "search_title": "T", "pages": None, "record": RECORD})
    monkeypatch.setattr(dp, "version_record", lambda doi: RECORD)
    monkeypatch.setattr(dp, "verify_identity", lambda *a: Ok)
    monkeypatch.setattr(dp, "load_key_file", lambda: {})
    monkeypatch.setattr(dp, "fetchpdf_download", lambda *a: False)
    monkeypatch.setattr(dp, "fetchpdf_host", lambda path: None)
    monkeypatch.setattr(dp, "web_search", lambda *a: [])
    monkeypatch.setattr(pv, "read_pdf", lambda path: (Path(path).read_bytes().split()[1].decode(), 1, "", ""))

    def judge(text, count, record, doi, host=None, creator=""):
        early = text == "early"
        version = "preprint" if host == "osf.io" else "published" if early else text
        return {"version": version, "stage": "online_first" if early else "issue" if version == "published" else None,
                "evidence": [f"it is {text}"], "rules": pv.RULES}
    monkeypatch.setattr(pv, "judge", judge)

    w.plain = dp.doi_to_cache_path(DOI, w.cache)
    w.key = lambda suffix="": "paper-cache/" + os.path.basename(w.plain)[:-4] + suffix + ".pdf"
    w.put = lambda version, suffix="": w.s3.objects.__setitem__(w.key(suffix), (COPIES[version], {"route": "old"}))
    w.local = lambda version, suffix="": Path(w.plain[:-4] + suffix + ".pdf").write_bytes(COPIES[version])

    def fetchpdf(version):
        def fetched(doi, path, *a):
            Path(path).write_bytes(COPIES[version])
            return True
        monkeypatch.setattr(dp, "fetchpdf_download", fetched)
    w.fetchpdf = fetchpdf

    def links(**by_url):
        monkeypatch.setattr(dp, "fetch_url", lambda url, **k: COPIES[by_url[url.split("/")[-1]]]
                            if url.split("/")[-1] in by_url else None)
    w.links = links

    def run(level="any", force=False, **kwargs):
        w.gate = dp.make_gate(DOI, w.cache, level, force)
        path, _ = dp.download_paper(DOI, cache_dir=w.cache, use_browser=False, force=force, gate=w.gate, **kwargs)
        w.report = w.gate.report()
        return path and os.path.basename(path)[32:-4], path and Path(path).read_bytes()
    w.run = run
    return w


def no_search(monkeypatch):
    monkeypatch.setattr(dp, "fetchpdf_download", lambda *a: pytest.fail("a new search ran"))


# ---------------- ordinary calls ----------------
def test_published_copy_gets_the_plain_name_everywhere(world):
    world.fetchpdf("published")
    assert world.run() == ("", COPIES["published"])
    assert world.s3.objects[world.key()][0] == COPIES["published"]
    label = world.r2.fetch_json(os.path.basename(world.gate.store.sidecar))["files"]
    assert label[os.path.basename(world.plain)]["version"] == "published"


@pytest.mark.parametrize("version, flag", [("preprint", "--preprint"), ("accepted_manuscript", "--accepted"),
                                           ("in_press", "--in-press"), ("manuscript", "--manuscript"),
                                           ("unknown", "--unknown")])
def test_lesser_copy_is_returned_flagged_with_a_warning(world, version, flag, capsys):
    world.fetchpdf(version)
    assert world.run() == (flag, COPIES[version])
    assert world.key(flag) in world.s3.objects and world.key() not in world.s3.objects
    world.gate.print_report()
    assert "WARNING: not shown to be the published version" in capsys.readouterr().err


def test_search_goes_on_after_a_preprint(world, monkeypatch):
    world.fetchpdf("preprint")
    monkeypatch.setattr(dp, "web_pdf_links", lambda *a: ["https://u.example/pub"])
    world.links(pub="published")
    assert world.run() == ("", COPIES["published"])
    assert [r["version"] for r in world.report["rejected"]] == ["preprint"]


def test_unknown_copy_does_not_start_the_paid_and_browser_steps(world, monkeypatch):
    world.fetchpdf("unknown")
    monkeypatch.setattr(dp, "web_download", lambda *a: pytest.fail("searched the web"))
    assert world.run()[0] == "--unknown"


def test_second_link_is_taken_after_a_preprint(world, monkeypatch):
    monkeypatch.setattr(dp, "published_links", lambda *a: ["https://a.example/pre", "https://b.example/pub"])
    world.links(pre="preprint", pub="published")
    assert world.run() == ("", COPIES["published"])


def test_preprint_host_rejects_what_the_text_calls_published(world, monkeypatch):
    monkeypatch.setattr(dp, "published_links", lambda *a: ["https://osf.io/pub"])
    world.links(pub="published")
    assert world.run()[0] == "--preprint"


def test_supplement_is_never_returned(world):
    world.fetchpdf("supplement")
    assert world.run() == (None, None)
    assert not list(Path(world.cache).glob("*.pdf"))


def test_a_copy_that_cannot_be_judged_is_returned_as_before(world):
    world.fetchpdf("not_judged")
    assert world.run() == ("", COPIES["not_judged"])


def test_a_preprints_own_doi_returns_the_preprint(world, monkeypatch):
    record = {"type": "posted-content", "title": ["T"]}
    monkeypatch.setattr(dp, "crossref_metadata", lambda doi: {"title": "T", "record": record})
    monkeypatch.setattr(dp, "version_record", lambda doi: record)
    world.fetchpdf("preprint")
    assert world.run() == ("", COPIES["preprint"])


# ---------------- cache entries ----------------
def test_cached_preprint_moves_to_its_flag_and_is_returned_without_a_search(world, monkeypatch):
    no_search(monkeypatch)
    world.local("preprint")
    assert world.run() == ("--preprint", COPIES["preprint"])
    assert not os.path.exists(world.plain)


def test_cached_unknown_keeps_the_plain_name(world, monkeypatch):
    no_search(monkeypatch)
    world.local("unknown")
    assert world.run() == ("", COPIES["unknown"])
    assert not world.report["met"]


def test_upgrade_from_another_device_is_found(world, monkeypatch):
    no_search(monkeypatch)
    world.local("preprint", "--preprint")
    world.put("published")
    sha = __import__("hashlib").sha256(COPIES["published"]).hexdigest()
    world.r2.store_json(os.path.basename(world.plain)[:-4] + ".version.json",
                        {"files": {os.path.basename(world.plain): {"version": "published", "sha256": sha, "rules": 1}}})
    assert world.run() == ("", COPIES["published"])


def test_label_counts_only_for_the_bytes_it_names(world):
    world.fetchpdf("published")
    world.run()
    world.local("preprint")                                  # a script overwrites the plain name
    world.s3.objects.clear()
    assert world.run()[0] == "--preprint"


def test_stored_label_saves_the_second_judgement(world, monkeypatch):
    world.fetchpdf("published")
    world.run()
    monkeypatch.setattr(pv, "read_pdf", lambda path: pytest.fail("judged again"))
    assert world.run() == ("", COPIES["published"])


def test_labels_by_older_rules_are_judged_again(world, monkeypatch):
    world.fetchpdf("published")
    world.run()
    monkeypatch.setattr(pv, "RULES", pv.RULES + 1)
    monkeypatch.setattr(pv, "judge", lambda *a, **k: {"version": "preprint", "stage": None, "evidence": ["new rule"],
                                                      "rules": pv.RULES})
    assert world.run()[0] == "--preprint"


def test_a_persons_verdict_stands_for_that_file_only(world):
    world.local("unknown")
    name, sha = os.path.basename(world.plain), __import__("hashlib").sha256(COPIES["unknown"]).hexdigest()
    world.r2.store_json(name[:-4] + ".version.json", {"files": {name: {
        "version": "published", "stage": "issue", "sha256": sha, "by": "manual", "evidence": ["read by a person"]}}})
    assert world.run("published") == ("", COPIES["unknown"])
    world.local("preprint")
    assert world.run("published")[0] is None


def test_published_replaces_a_shared_preprint_which_is_set_aside(world):
    world.put("preprint")
    world.fetchpdf("published")
    assert world.run("published") == ("", COPIES["published"])
    assert world.s3.objects[world.key()][0] == COPIES["published"]
    assert world.s3.objects[world.key("--preprint")][0] == COPIES["preprint"]


@pytest.mark.parametrize("force", [False, True])
def test_a_lesser_copy_never_replaces_a_published_one(world, force):
    world.fetchpdf("published")
    world.run()
    world.fetchpdf("preprint")
    assert world.run(force=force) == ("", COPIES["published"])
    assert Path(world.plain).read_bytes() == COPIES["published"]
    assert world.s3.objects[world.key()][0] == COPIES["published"]


def test_shared_copy_without_label_is_set_aside_not_lost_under_force(world):
    world.put("preprint")
    world.fetchpdf("published")
    assert world.run(force=True) == ("", COPIES["published"])
    kept = [k for k, (data, _) in world.s3.objects.items() if data == COPIES["preprint"]]
    assert kept == [world.key("--unknown")]


# ---------------- requirements ----------------
def test_strict_call_passes_over_preprints_held_everywhere(world, monkeypatch):
    world.local("preprint")
    world.put("preprint")
    class Zot:
        def library_pdfs(self, doi):
            path = Path(world.cache) / "zotero.bin"
            path.write_bytes(COPIES["accepted_manuscript"])
            yield "users/0", str(path)
    monkeypatch.setitem(dp._shared, "zotero", Zot())
    world.fetchpdf("published")
    assert world.run("published") == ("", COPIES["published"])
    assert {r["version"] for r in world.report["rejected"]} == {"preprint", "accepted_manuscript"}


@pytest.mark.parametrize("level, accepted", [
    ("issue", {"published"}), ("published", {"published", "early"}),
    ("in_press", {"published", "early", "in_press"}),
    ("accepted", {"published", "early", "in_press", "accepted_manuscript"})])
def test_levels(world, level, accepted):
    for version in ("published", "early", "in_press", "accepted_manuscript", "manuscript", "preprint",
                    "unknown", "not_judged", "not_applicable"):
        for f in Path(world.cache).iterdir():
            f.unlink()
        world.s3.objects.clear()
        world.fetchpdf(version)
        assert (world.run(level)[0] is not None) == (version in accepted), version
        assert world.gate.wrong_version_only == (version not in accepted | {"not_judged", "not_applicable"}), version


def test_issue_copy_replaces_an_online_first_one(world):
    world.fetchpdf("early")
    world.run()
    world.fetchpdf("published")
    assert world.run("issue") == ("", COPIES["published"])
    aside = next(p for p in Path(world.cache).glob("*--*.pdf") if p.read_bytes() == COPIES["early"])
    assert world.gate.store._local_labels()[aside.name]["version"] == "published"


def test_browser_step_still_waits_for_the_user_after_a_preprint(world, monkeypatch):
    world.fetchpdf("preprint")
    waits = []
    monkeypatch.setattr(dp, "browser_download", lambda *a: waits.append(a[6]))
    dp.download_paper(DOI, cache_dir=world.cache, wait=300)
    assert waits == [300]


def test_strict_call_also_checks_identity_of_a_cached_copy(world, monkeypatch):
    world.local("published")
    monkeypatch.setattr(dp, "verify_identity", lambda *a: Wrong)
    assert world.run("published") == (None, None)
    assert not world.gate.wrong_version_only


def test_a_cached_copy_is_checked_once_under_new_identity_rules(world, monkeypatch):
    no_search(monkeypatch)
    world.local("published")
    checks = []
    monkeypatch.setattr(dp, "verify_identity", lambda *a: checks.append(a) or Ok)
    assert world.run() == ("", COPIES["published"])
    assert world.run() == ("", COPIES["published"]) and len(checks) == 1


def test_a_cached_copy_of_another_document_is_set_aside(world, monkeypatch):
    world.local("published")
    monkeypatch.setattr(dp, "verify_identity", lambda *a: type("V", (Wrong,), {"state": "wrong_article"}))
    assert world.run() == (None, None)
    rejected = Path(world.cache, "rejected")
    assert not os.path.exists(world.plain)
    assert (rejected / os.path.basename(world.plain)).read_bytes() == COPIES["published"]
    assert json.loads((rejected / "rejected.jsonl").read_text())["reason"] == "a different paper"


def test_report_has_no_url_query(world, monkeypatch):
    monkeypatch.setattr(dp, "published_links", lambda *a: ["https://x.example/pre?token=SECRET"])
    monkeypatch.setattr(dp, "fetch_url", lambda url, **k: COPIES["preprint"])
    world.run("published")
    text = json.dumps(world.report)
    assert "SECRET" not in text and world.report["rejected"][0]["source"] == "x.example"
    assert world.report["rejected"][0]["kept"].endswith("--preprint.pdf")


def test_published_links_prefer_the_publisher_and_skip_keyed_hosts(monkeypatch):
    monkeypatch.undo()
    body = {"oa_locations": [
        {"version": "publishedVersion", "host_type": "repository", "url_for_pdf": "https://repo.example/a.pdf"},
        {"version": "submittedVersion", "host_type": "publisher", "url_for_pdf": "https://osf.io/x"},
        {"version": "publishedVersion", "host_type": "publisher", "url_for_pdf": "https://pub.example/a.pdf"}]}
    monkeypatch.setattr(dp, "fetch_url", lambda *a, **k: json.dumps(body).encode())
    record = {"link": [{"URL": "https://api.elsevier.com/a", "content-version": "vor", "content-type": "application/pdf"},
                       {"URL": "https://pub.example/b.pdf", "content-version": "vor", "content-type": "application/pdf"},
                       {"URL": "https://pub.example/am.pdf", "content-version": "am", "content-type": "application/pdf"}]}
    assert dp.published_links(record, "10.1/x", "a@b.c") == [
        "https://pub.example/a.pdf", "https://repo.example/a.pdf", "https://pub.example/b.pdf"]


def run_main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["download_paper.py", "--doi", DOI, "--no-browser", *argv])
    monkeypatch.setattr(dp, "report_library_status", lambda doi: None)
    with pytest.raises(SystemExit) as stop:
        dp.main()
    return stop.value.code


def test_exit_codes_and_report_line(world, monkeypatch, capsys, tmp_path):
    log = tmp_path / "report.jsonl"
    argv = ["--cache-dir", world.cache, "--version-report", str(log)]
    monkeypatch.setattr(dp, "STDOUT", None)
    world.fetchpdf("preprint")
    assert run_main(monkeypatch, *argv, "--require-version", "published") == 4
    out, err = capsys.readouterr()
    assert out == "" and '"met": false' in err.split("PDF_VERSION=")[1]
    assert run_main(monkeypatch, *argv) == 0
    assert capsys.readouterr().out.strip().endswith("--preprint.pdf")
    assert [json.loads(l)["required"] for l in log.read_text().splitlines()] == ["published", "any"]
    assert run_main(monkeypatch, "--accept-xml", "--require-version", "published") == 2


# ---------------- institutional_fetch ----------------
def test_institutional_output_carries_the_flag(world, tmp_path):
    out, gate = tmp_path / "a.pdf", dp.make_gate(DOI, world.cache)
    assert inf.save_verified(COPIES["accepted_manuscript"], DOI, out, {"title": "T", "pages": None}, gate)
    assert gate.saved == tmp_path / "a--accepted.pdf" and gate.saved.exists() and not out.exists()
    inf.keep_shared(DOI, gate.saved, "chrome-interactive", gate)
    assert world.key("--accepted") in world.s3.objects
    again = dp.make_gate(DOI, world.cache)
    assert inf.already_held(DOI, out, {"title": "T", "pages": None}, gate=again) == "output folder"


def test_institutional_strict_run_refuses_and_keeps_for_review(world, tmp_path):
    out, gate = tmp_path / "a.pdf", dp.make_gate(DOI, world.cache, "published")
    record = {"title": "T", "pages": None}
    world.local("preprint")
    assert inf.already_held(DOI, out, record, gate=gate) is None
    assert not inf.save_verified(COPIES["accepted_manuscript"], DOI, out, record, gate)
    assert not out.exists() and gate.wrong_version_only
    assert (Path(world.cache) / (os.path.basename(world.plain)[:-4] + "--accepted.pdf")).exists()
    assert inf.save_verified(COPIES["published"], DOI, out, record, gate) and gate.saved == out
    assert not list(tmp_path.glob("part-*"))


def test_an_output_of_the_wrong_version_is_not_already_held(world, tmp_path):
    out = tmp_path / "a.pdf"
    out.write_bytes(COPIES["preprint"])
    gate = dp.make_gate(DOI, world.cache, "published")
    assert inf.already_held(DOI, out, {"title": "T", "pages": None}, gate=gate) is None


# ---------------- Zotero ----------------
def test_strict_add_does_not_use_the_preprints_item():
    from test_shared_stores import CSL, FakeLibrary
    lib = FakeLibrary([{"key": "P", "data": {"DOI": "10.31234/x", "title": "A paper"}}])
    assert lib.add_paper(DOI, "/tmp/p.pdf", lambda doi: CSL, same_doi_only=True) == ("added", "NEW")
    lib = FakeLibrary([{"key": "N", "data": {"title": "A paper"}}])
    assert lib.add_paper(DOI, "/tmp/p.pdf", lambda doi: CSL, same_doi_only=True) == ("attached", "N")


def test_zotero_file_name_says_the_version():
    import zotero_local as zl
    assert zl.pdf_filename({"title": "T"}, "preprint") == "T [preprint].pdf"
