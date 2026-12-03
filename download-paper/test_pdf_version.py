"""Version rules on short synthetic front pages. No network, no PDFs."""

import pytest

import pdf_version as pv

DOI = "10.1234/abc.2020.1"
META = {"type": "journal-article", "title": ["Memory for faces under divided attention"],
        "container-title": ["Journal of Testing"], "volume": "12", "page": "101-116",
        "ISSN": ["1234-5678"]}
FILLER = "Participants studied faces while counting tones and were tested after a delay. " * 12
TYPESET = ("Journal of Testing (2020) 12, 101-116\nMemory for faces under divided attention\n"
           "Received 3 May 2019; accepted 2 January 2020\nhttps://doi.org/10.1234/abc.2020.1\n" + FILLER)


def judge(first, pages=16, meta=META, host=None, second=FILLER, creator=""):
    return pv.judge([first, second, FILLER], pages, meta, DOI, host, creator)


def version(*args, **kwargs):
    return judge(*args, **kwargs)["version"]


def test_typeset_article_is_published():
    verdict = judge(TYPESET)
    assert (verdict["version"], verdict["stage"]) == ("published", "issue")
    assert verdict["rules"] == pv.RULES


@pytest.mark.parametrize("cover", [1, 2, 3])
def test_cover_pages_are_allowed(cover):
    assert version(TYPESET, pages=16 + cover) == "published"


def test_too_many_pages_is_unknown():
    assert version(TYPESET, pages=45) == "unknown"


@pytest.mark.parametrize("statement, expected", [
    ("This is an Accepted Manuscript of an article published by Taylor & Francis.", "accepted_manuscript"),
    ("Accepted version. Deposited in the university repository.", "accepted_manuscript"),
    ("This version is not the copy1of record and may not exactly replicate the final version.", "accepted_manuscript"),
    ("Journal Pre-proof", "accepted_manuscript"),
    ("Accepted author version posted online: 3 May 2019.", "accepted_manuscript"),
    ("HHS Public Access Author manuscript", "accepted_manuscript"),
    ("This is a pre-print of a manuscript that will be published in Journal of Testing", "preprint"),
    ("Preprint (not copyedited or formatted)", "accepted_manuscript"),
    ("NBER Working Paper Series\nWorking Paper 1234", "preprint"),
    ("This paper has not been peer reviewed.", "preprint"),
    ("We are providing an unedited version of this manuscript to give early access. Article in Press", "in_press"),
    ("PAIN 9185 No. of Pages 9, Model 5G", "in_press"),
    ("UNCORRECTED PROOF", "in_press"),
])
def test_statement_about_the_file_overrides_layout(statement, expected):
    assert version(statement + "\n" + TYPESET) == expected


@pytest.mark.parametrize("sentence", [
    "The terms on which this article has been published allow the posting of the Accepted "
    "Manuscript in a repository by the author(s) or with their consent.",
    "A preprint of this article is available at the Open Science Framework.",
    "Accepted for publication 2 January 2020.",
    "Accepted author version posted online: 3 May 2019. Published online: 9 June 2019.",
])
def test_sentences_about_other_files_do_not_reject(sentence):
    assert version(TYPESET + sentence) == "published"


@pytest.mark.parametrize("phrase", [
    "We thank Jo Bloggs for comments on a draft of this article.", "See NBER Working Paper No. 9315.",
    "A preprint version discussed this (Delong, 2017).", "Frequent words in the Thorndike-Lorge word count list."])
def test_body_phrases_count_only_without_the_journal_layout(phrase):
    assert version(TYPESET + phrase) == "published"
    assert version("Memory for faces under divided attention\n" + FILLER + phrase, pages=40) != "published"


def test_cover_sheet_evidence_does_not_count():
    cover = "Link to publication record in Research Explorer\n" + TYPESET
    manuscript = "Memory for faces under divided attention\n" + FILLER
    assert version(cover, pages=40, second=manuscript) == "unknown"
    assert version(cover, pages=17, second=TYPESET) == "published"


def test_doi_and_copyright_alone_are_not_enough():
    first = "Memory for faces under divided attention\n© 2020 The Authors\n10.1234/abc.2020.1\n" + FILLER
    assert version(first, pages=None) == "unknown"


def test_manuscript_layout():
    first = "Running head: FACES\nMemory for faces under divided attention\n10.1234/abc.2020.1\n" + FILLER
    assert version(first, pages=48) == "manuscript"


def test_preprint_host_rejects_whatever_is_printed():
    assert version(TYPESET, host="osf.io") == "preprint"
    assert version(TYPESET, host="files.osf.io") == "preprint"
    assert version(TYPESET, host="notosf.io") == "published"


def test_online_first_is_published_with_its_stage():
    meta = {**META, "volume": None, "page": None}
    first = TYPESET.replace("(2020) 12, 101-116", "") + "Published online: 2 January 2020"
    verdict = judge(first, meta=meta)
    assert (verdict["version"], verdict["stage"]) == ("published", "online_first")


@pytest.mark.parametrize("header", ["ARTICLE IN PRESS\nJournal of Testing xxx (xxxx) xxx", "Journal of Testing xxx (2020) 101630",
                                    "Please cite this article in press as: Doe, J.", "In press, corrected proof"])
def test_edited_article_waiting_for_its_volume_is_online_first(header):
    verdict = judge(header + "\n" + TYPESET.replace("12, 101-116", ""))
    assert (verdict["version"], verdict["stage"]) == ("published", "online_first")
    assert version(header + "\n" + TYPESET.replace("12, 101-116", ""), creator="Microsoft Word") == "unknown"


def test_article_in_press_is_not_the_issue_version_after_crossref_adds_the_volume():
    first = "ARTICLE IN PRESS\nJournal of Testing xxx (xxxx) xxx\n" + TYPESET.replace("12, 101-116", "")
    assert judge(first)["stage"] == "online_first"


def test_wrong_title_is_never_published():
    assert version(TYPESET.replace("Memory for faces under divided attention", "Something else")) == "unknown"


def test_supplement_unreadable_and_missing_metadata():
    assert version("Supplementary Information\nMemory for faces under divided attention\n" + FILLER) == "supplement"
    assert pv.judge(["", "", ""], 16, META, DOI)["version"] == "unknown"
    assert version(TYPESET, meta=None) == "not_judged"
    assert version(TYPESET, meta={**META, "type": "book"}) == "not_applicable"
    assert version(TYPESET, meta={**META, "type": "posted-content"}) == "preprint"


@pytest.mark.parametrize("page, count", [("101-116", 16), ("1523-37", 15), ("e12", None), ("17", None),
                                         ("S3-S9", 7), ("", None), ("200-100", None)])
def test_printed_pages(page, count):
    assert pv.printed_pages(page) == count


def test_office_software_needs_the_journals_layout():
    early = {**META, "volume": None, "page": None}
    first = TYPESET.replace("(2020) 12, 101-116", "")
    assert version(first, meta=early) == "published"
    assert version(first, meta=early, creator="Microsoft Word 2016") == "unknown"
    assert version(first, meta=early, creator="LaTeX with hyperref pdfTeX") == "unknown"
    assert version(TYPESET, creator="Microsoft Word 2016") == "published"
    assert version("Report on a claim in the Journal of Testing. " + FILLER + first + FILLER + " 12",
                   pages=30, creator="Skia/PDF m124") != "published"


def test_final_elsevier_file_with_a_leftover_in_press_header():
    meta = {**META, "page": "101-116"}
    assert version("ARTICLE IN PRESS\n" + TYPESET, meta=meta) == "published"
    assert version("ARTICLE IN PRESS\n" + TYPESET.replace("(2020) 12, 101-116", "xxx (xxxx) xxx"), meta=meta) == "published"


@pytest.mark.parametrize("first", ["Appendix S1\nArticles that measure memory", "Supplemental Appendix A\nInclusion criteria",
                                   "Table S1\nMeans"])
def test_supplement_with_a_coincidental_page_count(first):
    assert version(first + "\nMemory for faces under divided attention\n" + FILLER) == "supplement"


def test_author_version_in_another_language():
    assert version("Esta es la versi\u00f3n de autor del art\u00edculo publicado en:\n" + TYPESET) == "accepted_manuscript"


def test_abbreviated_running_head():
    assert pv.abbreviated_citation(["behavioral sciences"], "13", "behav sci 2023 13 697 2 of 19")
    assert not pv.abbreviated_citation(["behavioral sciences"], "13", "brain sci 2023 13 697")
    assert not pv.abbreviated_citation(["behavioral sciences"], "13", "behav sci 2023 14 697")


def test_two_cover_sheets_before_a_repository_layout():
    cover = "See discussions, stats, and author profiles for this publication\n" + TYPESET
    second = "Follow this and additional works at digitalcommons\n" + TYPESET
    third = "Published in Journal of Testing 12 (2020), pp. 101-116. Used by permission.\n" + TYPESET
    assert pv.judge([cover, second, third], 18, META, DOI)["version"] == "unknown"


@pytest.mark.parametrize("header", ["Journal of Testing 2020, 9999, 1-16", "JOURNAL OF TESTING / Month XXXX", "Journal of Testing Vol. 0, No. 0 (May 2020) 1-16",
                                    "Journal of Testing 2020, Vol. 0(0) 1-16"])
def test_typeset_copy_with_placeholder_volume_is_online_first(header):
    verdict = judge(header + "\n" + TYPESET.replace("(2020) 12, 101-116", ""))
    assert (verdict["version"], verdict["stage"]) == ("published", "online_first")
    assert judge(header + "\n" + TYPESET)["stage"] == "issue"


def test_early_release_manuscript():
    note = "This early release article has been peer reviewed and accepted, but has not been through the composition and copyediting processes."
    assert version(TYPESET + note) == "accepted_manuscript"


@pytest.mark.parametrize("phrase", ["Submitted for publication June 2, 2009; accepted October 1, 2009.",
                                    "This manuscript was accepted under the editorship of A. Person."])
def test_history_phrases_do_not_reject(phrase):
    assert version(TYPESET + phrase) == "published"


def test_online_first_numbered_from_one():
    early = TYPESET.replace("(2020) 12, 101-116", "1-16 \u00a9 The Author(s) 2020")
    verdict = judge(early)
    assert (verdict["version"], verdict["stage"]) == ("published", "online_first")


NATURE_DOI = "10.1038/s41586-022-04452-3"
NATURE_META = {"type": "journal-article", "title": ["Memory for faces under divided attention"],
               "container-title": ["Nature"], "volume": "602", "page": "297-301", "ISSN": ["0028-0836"]}
FOOTER = "\nNature | Vol 602 | 10 February 2022 | "
NATURE_P1 = ("Article\nMemory for faces under divided attention\nhttps://doi.org/10.1038/s41586-022-04452-3\n"
             "Received: 7 September 2020\nAccepted: 18 January 2022\n" + FILLER + FOOTER + "297")


def judge_nature(pages, count, meta=NATURE_META, doi=NATURE_DOI, creator="Springer"):
    return pv.judge(pages, count, meta, doi, None, creator)


def test_nature_file_with_extended_data_pages_is_published():
    verdict = judge_nature([NATURE_P1, FILLER + "\n298 | Nature | Vol 602 | 10 February 2022", FILLER], 21)
    assert (verdict["version"], verdict["stage"]) == ("published", "issue")
    cover = "Citation\nNature, 602, 297. Version: Publisher's Version. Downloaded from: https://hdl.handle.net/1887/1\n"
    assert judge_nature([cover, NATURE_P1, FILLER + FOOTER + "299"], 22)["version"] == "published"
    assert judge_nature([NATURE_P1, FILLER + FOOTER + "299", FILLER], 90)["version"] == "unknown"


@pytest.mark.parametrize("pages", [
    # A repository's citation of the article is not the journal's footer, nor is a footer on one page.
    ["Coles, N. (2022) Memory for faces under divided attention. Nature, 602, pp. 297-301.\n" + NATURE_P1.replace(FOOTER, "\n"),
     FILLER, FILLER],
    ["Published in Nature | Vol 602 | 10 February 2022 | 297\n" + NATURE_P1.replace(FOOTER, "\n"), FILLER, FILLER]])
def test_nature_manuscript_with_the_article_citation_is_not_published(pages):
    assert judge_nature(pages, 21, creator="Acrobat PDFMaker")["version"] == "unknown"


def test_letter_spaced_nature_footers():
    meta = {**NATURE_META, "volume": "503", "page": "389-391"}
    page = "LETTER doi:10.1038/nature12774\nMemory for faces under divided attention\n" + FILLER
    final = [page + "\n2 1 NO V E M B E R 2 0 1 3 | VO L 5 0 3 | N AT U R E | 3 8 9",
             FILLER + "\n3 9 0 | N AT U R E | VO L 5 0 3 | 2 1 NO V E M B E R 2 0 1 3", FILLER]
    early = [page + "\n0 0 M O N T H 2 0 1 3 | VO L 0 0 0 | N AT U R E | 1", FILLER, FILLER]
    assert judge_nature(final, 9, meta, "10.1038/nature12774")["version"] == "published"
    verdict = judge_nature(early, 9, meta, "10.1038/nature12774")
    assert (verdict["version"], verdict["stage"]) == ("published", "online_first")


def test_other_journals_get_no_extra_pages():
    meta = {**NATURE_META, "container-title": ["Journal of Testing"]}
    pages = [p.replace("Nature |", "Journal of Testing |") for p in (NATURE_P1, FILLER + FOOTER + "298", FILLER)]
    assert pv.judge(pages, 21, meta, "10.1234/x", None, "Springer")["version"] == "unknown"


def test_unknown_cover_sheet_that_cites_the_article():
    meta = {**META, "page": "101-102"}
    sheet = ("Doe, J. (2020) Memory for faces under divided attention. Journal of Testing, 12(1), pp. 101-102.\n"
             "http://archive.example.ac.uk/1/\nDeposited on: 31 May 2020\n")
    manuscript = "Memory for faces under divided attention\nJ. Doe\nSchool of Testing\n" + FILLER
    assert judge(sheet, 4, meta, second=manuscript, creator="Microsoft Word 2016")["version"] == "unknown"
    typeset = pv.judge([sheet, TYPESET, FILLER], 17, META, DOI)
    assert typeset["version"] == "published" and "cover sheet" in typeset["evidence"]


def test_a_publishers_title_page_is_not_such_a_cover():
    title_page = ("Journal of Testing\nMemory for faces under divided attention\nOnline First Publication\nCITATION\nDoe, J. (2020). "
                  "Memory for faces under divided attention. Journal of Testing. Advance online publication.\n"
                  "https://doi.org/10.1234/abc.2020.1\n")
    assert version(title_page, second=TYPESET, pages=17) == "published"


EARLY = "Journal of Testing 2020, Vol. 0(0) 1-16\n" + TYPESET.replace("(2020) 12, 101-116", "")


def test_typeset_placeholder_copy_without_printed_pages_is_published():
    meta = {k: v for k, v in META.items() if k not in ("volume", "page")}
    assert version(EARLY, meta=meta) == "published"


@pytest.mark.parametrize("kwargs, expected", [
    ({"creator": "Microsoft Word"}, "unknown"),                                 # an author's template
    ({"creator": "LaTeX with hyperref"}, "unknown"),
    ({"second": FILLER + "AQ: 1 AQ: au"}, "in_press"),                          # author queries
    ({"second": " ".join(map(str, range(1, 61))) + FILLER}, "in_press"),        # line numbers of a proof
])
def test_placeholder_copy_must_be_typeset_and_not_a_proof(kwargs, expected):
    assert version(EARLY, **kwargs) == expected


def test_author_template_without_the_doi_is_not_published():
    text = "Journal of Testing XX(X):1-16 © The Author(s) 2020\n" + TYPESET.replace("(2020) 12, 101-116", "").replace(DOI, "ToBeAssigned")
    assert version(text, creator="LaTeX with hyperref") == "unknown"


def test_uncorrected_proof_watermark_in_fragments():
    assert version(TYPESET, second="Un co rre cte dP ro of " + FILLER) == "in_press"


@pytest.mark.parametrize("note", ["[version 1; peer review: awaiting peer review]", "[version 1; referee status: awaiting peer review]"])
def test_article_awaiting_peer_review(note):
    assert version(note + "\n" + TYPESET) == "preprint"
    assert version("[version 2; peer review: 2 approved]\n" + TYPESET) == "published"


def test_submission_system_pdf():
    numbers = " ".join(map(str, range(1, 61)))
    first, second = (f"Page {n} of 36 {numbers}\n" for n in (1, 2))
    assert version(first + TYPESET, second=second + FILLER) == "manuscript"
    assert version("Page 1 of 16\n" + TYPESET, second="Page 2 of 16\n" + FILLER) == "published"


def test_proof_of_concept_is_not_a_proof():
    assert version(TYPESET + "This is a proof-of-concept study.") == "published"


def test_placeholder_copy_behind_a_cover_sheet():
    cover = "Delft University of Technology\nCitation for published version\n" + FILLER
    meta = {k: v for k, v in META.items() if k not in ("volume", "page")}
    assert pv.judge([cover, EARLY + "ISSN 1234-5678", FILLER], 17, meta, DOI)["version"] == "published"
    assert pv.judge([cover, EARLY, FILLER], 17, meta, DOI)["version"] == "unknown"
