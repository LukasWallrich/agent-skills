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
    ("In press, corrected proof", "in_press"),
    ("UNCORRECTED PROOF", "in_press"),
    ("Please cite this article in press as: Doe, J.", "in_press"),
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


def test_in_press_file_is_not_upgraded_by_later_crossref_volume():
    first = "ARTICLE IN PRESS\nJournal of Testing xxx (xxxx) xxx\n" + TYPESET.replace("12, 101-116", "")
    assert version(first) == "in_press"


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
    assert version("ARTICLE IN PRESS\n" + TYPESET.replace("(2020) 12, 101-116", "xxx (xxxx) xxx"), meta=meta) == "in_press"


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
def test_placeholder_volume_is_in_press(header):
    assert version(header + "\n" + TYPESET.replace("(2020) 12, 101-116", "")) == "in_press"
    assert version(header + "\n" + TYPESET) == "published"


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
