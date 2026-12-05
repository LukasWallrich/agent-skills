"""Documents that print the requested DOI or title but are not the paper. Text from real cases."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import download_paper as dp
import identity_rules as ir
from test_download_paper import fetchpdf_stub  # noqa: F401  (fixture)

#: Body text that makes a front page legible without adding names or years.
BODY = " The participants completed the questionnaire in the laboratory session." * 12

BASTIAN = {"authors": ["Bastian", "Loughnan", "Haslam"], "years": [2011, 2012]}
CHABRIS = {"authors": ["Chabris", "Heck", "Mandart", "Benjamin", "Simons"], "years": [2018, 2019]}
NAUTS = {"authors": ["Nauts", "Langner", "Huijsmans", "Vonk", "Wigboldus"], "years": [2014]}
ASCH = {"authors": ["Asch"], "years": [1946]}
CAMERER = {"authors": ["Camerer", "Dreber"], "years": [2018]}
GOULD = {"authors": ["Gould"], "years": [2013]}

WILLIAMS_BARGH = ("Experiencing Physical Warmth Promotes Interpersonal Warmth Lawrence E. Williams, et al. "
                  "Science 322, 606 (2008); DOI: 10.1126/science.1162548" + BODY)
ASCH_1946 = ("FORMING IMPRESSIONS OF PERSONALITY * BY S. E. ASCH Graduate Faculty of Political and "
             "Social Science New School for Social Research. Journal of Abnormal Psychology 1946" + BODY)
JACOBS_2024 = ("Revisiting the motivated denial of mind to animals used for food: Replication Registered "
               "Report of Bastian et al. (2012) Tyler P. Jacobs Department of Psychology, Swarthmore "
               "College 2024" + BODY + " Bastian, B., Loughnan, S., Haslam, N. (2012). Don't mind meat?")
NAUTS_2014 = ("Forming Impressions of Personality: A Replication and Review of Asch's (1946) Evidence for "
              "a Primacy-of-Warmth Effect in Impression Formation. Sanne Nauts, Oliver Langner. "
              "Social Psychology 2014" + BODY)


@pytest.mark.parametrize("head", [
    "Letters SUPPLEMENTARY INFORMATION https://doi.org/10.1038/s41562-018-0399-z In the format provided",
    "Supplemental Materials New evidence on self-affirmation effects and theorized sources",
    "Genome-wide association defines more than thirty distinct susceptibility loci for Crohn's "
    "disease [Supplementary Information] Jeffrey C. Barrett1, Sarah Hansoul2",
    "Supplementary information for People systematically overlook subtractive changes",
    "Supplementary Table 2: Correlation of five selected public SNPs from the CEPH Utah HapMap",
])
def test_a_supplement_is_not_the_article(head):
    assert ir.problem(head + BODY, CAMERER).startswith("a supplement")


@pytest.mark.parametrize("front", [
    "Journal of Risk Research ISSN: 1366-9877 To cite this article: Camerer (2018) "
    "View supplementary material Published online: 2018" + BODY,
    "Evaluating the replicability of social science experiments Colin F. Camerer 2018" + BODY
    + " Supplementary information is available for this paper.",
])
def test_an_article_that_mentions_its_supplement_is_kept(front):
    assert ir.problem(front, CAMERER) is None


@pytest.mark.parametrize("front, record, route", [
    (WILLIAMS_BARGH, CHABRIS, "web-search"),    # asked for the replication, got the original
    (ASCH_1946, NAUTS, "web-search"),
    (JACOBS_2024, BASTIAN, "r2"),               # asked for the original, got the replication
    (NAUTS_2014, ASCH, None),
    ("Failures to Replicate Williams and Bargh (2008). Chabris 2019" + BODY,
     {"authors": ["Williams", "Bargh"], "years": [2008]}, None),
])
def test_an_original_and_its_replication_are_different_papers(front, record, route):
    assert ir.problem(front, record, route)


def test_the_replication_is_kept_when_it_is_the_one_asked_for():
    assert ir.problem(JACOBS_2024, {"authors": ["Jacobs", "Wang"], "years": [2024]}, "web-search") is None
    assert ir.problem(NAUTS_2014, NAUTS, "web-search") is None


def test_the_original_is_kept_when_it_is_the_one_asked_for():
    front = ("Don't Mind Meat? The Denial of Mind to Animals Used for Human Consumption Brock Bastian, "
             "Steve Loughnan, Nick Haslam. Personality and Social Psychology Bulletin 38(2) 2012" + BODY)
    assert ir.problem(front, BASTIAN, "web-search") is None
    assert ir.problem(ASCH_1946, ASCH, "web-search") is None


@pytest.mark.parametrize("front, record", [
    # running heads and citation lines of the requested paper itself (from the cache)
    ("Replication Studies 2 of 32 Errington et al. eLife 2021;10:e67995" + BODY,
     {"authors": ["Errington"], "years": [2021]}),
    ("Registered report Cite this article: Chan M, Feldman G. 2025 Factors impacting" + BODY,
     {"authors": ["Chan", "Feldman"], "years": [2025]}),
    ("Replications in Economics (JCRE). Suggested citation: Röseler, Lukas et al. (2024)" + BODY,
     {"authors": ["Röseler"], "years": [2024]}),
    ("Registered Report: A coding-independent function of gene and pseudogene. Calin. eLife 2020" + BODY,
     {"authors": ["Calin"], "years": [2020]}),
])
def test_a_paper_naming_itself_near_replication_is_kept(front, record):
    assert ir.problem(front, record) is None


def test_a_title_search_hit_must_print_the_first_author():
    assert "Chabris" in ir.problem(WILLIAMS_BARGH, CHABRIS, "google-scholar")
    assert ir.problem(WILLIAMS_BARGH, CHABRIS, "fetchpdf") is None    # anonymised manuscripts exist
    assert ir.problem("Chabris" + BODY, CHABRIS, "web-search") is None


VAN_DER_LINDEN = ("CHAPTER ONE Countering misinformation through psychological inoculation Sander van der "
                  "Linden Department of Psychology, University of Cambridge" + BODY
                  + " compliance with public health guidance (Roozenbeek et al., 2020, 2021)."
                  + " Fake news games (Roozenbeek & van der Linden, 2019).")
ROOZENBEEK = {"authors": ["Roozenbeek", "Culloty", "Suiter"], "years": [2023],
              "subtitle": "Evidence, Knowledge Gaps, and Implications of Current \t\t\tInterventions"}


def test_a_same_title_document_without_the_subtitle_is_another_document():
    assert "subtitle" in ir.problem(VAN_DER_LINDEN, ROOZENBEEK, "fetchpdf")
    right = ("Countering Misinformation: Evidence, Knowledge Gaps, and Implications of Current "
             "Interventions Jon Roozenbeek, Eileen Culloty, & Jane Suiter" + BODY)
    assert ir.problem(right, ROOZENBEEK, "web-search") is None


def test_an_author_named_only_in_citations_is_not_the_author():
    record = {k: v for k, v in ROOZENBEEK.items() if k != "subtitle"}
    assert "citations" in ir.problem(VAN_DER_LINDEN, record, "web-search")
    assert ir.problem("Jon Roozenbeek1, Eileen Culloty2 (2023)" + BODY, record, "web-search") is None


def test_accents_and_line_breaks_in_names_do_not_matter():
    record = {"authors": ["Müller-Lyer"], "years": [1889]}
    assert ir.problem("F. C. Muller-\nLyer, Optische Urteilstäuschungen 1889" + BODY, record, "web-search") is None


def test_an_illegible_scan_is_not_judged_on_names():
    assert ir.problem("Downloaded by guest on 5 June 2016", CHABRIS, "web-search") is None


def test_a_book_summary_is_not_the_book():
    front = ("The Mismeasure of Man PDF Stephen Jay Gould The Mismeasure of Man Challenging Inequality "
             "Written by Bookey Check more about The Mismeasure of Man Summary" + BODY)
    assert ir.problem(front, GOULD, "web-search").startswith("a book summary")
    assert ir.summary_host("cdn.bookey.app") and not ir.summary_host("bookeyapp.example.org")


AMODIO = {"authors": ["Amodio", "Jost", "Master", "Yee"], "years": [2007]}
#: "FLoRA Export - selected (93 rows)", as pdftotext reads it: DOIs and truncated titles.
EXPORT = ("FLoRA Export - selected (93 rows) doi_r study_r resolved_doi_o resolved_title_o user_val_status "
          + " ".join(f"10.{1000 + i}/x.{i} A replication of study {i}" for i in range(20))
          + " 10.1038/nn1979 Neurocognitive correlates of l" + BODY + "\f" + "10.1111/y.2 More rows")


def test_a_list_of_works_is_not_one_of_them():
    assert ir.problem(EXPORT, AMODIO, "r2").startswith("a list of works")
    assert ir.problem(EXPORT, {}, None).startswith("a list of works")


def test_a_paper_with_references_on_page_1_is_kept():
    refs = " ".join(f"Smith (2019). doi:10.{1000 + i}/ref.{i}" for i in range(12))
    assert ir.problem("Neurocognitive correlates David M. Amodio 2007" + BODY + refs, AMODIO, "r2") is None
    later = "Neurocognitive correlates David M. Amodio 2007" + BODY + "\f" + refs
    assert ir.problem(later, {}, None) is None      # DOIs on page 2 and later do not count


# ---- wired into download_paper -------------------------------------------------

def test_verify_identity_refuses_what_the_rules_refuse(fetchpdf_stub, monkeypatch):
    monkeypatch.setitem(dp._records, "10.1/x", BASTIAN)
    fetchpdf_stub.update(front=JACOBS_2024, signals=["title-on-page"])
    verdict = dp.verify_identity("x.pdf", "10.1/X", "Don't Mind Meat?", "247-256")
    assert verdict.state == "wrong_article" and "Bastian" in verdict.reason


def test_verify_identity_checks_authors_on_title_search_routes(fetchpdf_stub, monkeypatch):
    monkeypatch.setitem(dp._records, "10.1/x", CHABRIS)
    fetchpdf_stub.update(front=WILLIAMS_BARGH, signals=["title-near-match"])
    assert not dp.verify_identity("x.pdf", "10.1/x", "T", None, "web-search").ok
    assert dp.verify_identity("x.pdf", "10.1/x", "T", None, "fetchpdf").ok


def test_without_a_record_only_supplements_and_summaries_are_refused(fetchpdf_stub):
    fetchpdf_stub.update(front=WILLIAMS_BARGH, signals=["title-on-page"])
    assert dp.verify_identity("x.pdf", "10.1/none", "T", None, "web-search").ok
    fetchpdf_stub.update(front="Supplementary Information " + WILLIAMS_BARGH)
    assert not dp.verify_identity("x.pdf", "10.1/none", "T", None).ok


def test_a_summary_site_is_not_downloaded(monkeypatch, tmp_path):
    monkeypatch.setattr(dp, "fetch_url", lambda url, **k: pytest.fail("fetched"))
    url = "https://cdn.bookey.app/files/pdf/book/en/the-mismeasure-of-man.pdf"
    accepted, blocked, wrong = dp.walk_pdf_links([url], str(tmp_path / "p.pdf"), "10.1/x", "T", None)
    assert (accepted, blocked, wrong) == (None, [], [url])


def test_crossref_years_and_memo(monkeypatch):
    body = (b'{"message": {"title": ["T"], "author": [{"family": "Asch"}], '
            b'"issued": {"date-parts": [[1946]]}, "published-online": {"date-parts": [[2005, 3]]}}}')
    calls = []
    monkeypatch.setattr(dp, "fetch_url", lambda url, **k: calls.append(url) or body)
    assert dp.crossref_metadata("10.1/Y")["years"] == [1946, 2005]
    assert dp.crossref_metadata("10.1/y")["authors"] == ["Asch"] and len(calls) == 1
