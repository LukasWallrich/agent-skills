#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Which version of an article is this PDF: version of record, in press, manuscript or preprint?

Judges the text of the first three pages and the page count against the Crossref record.
`published` is the version of record in NISO's sense (RP-8-2008): content fixed by every
publishing process except compiling the issue, so a typeset copy that only waits for its volume and pages ("Vol. 0(0) 1-12",
Elsevier's "xxx (xxxx) xxx") is `published`. `in_press` means still being edited: proofs and unedited
early-access versions.
Only positive evidence gives `published`; anything else is another label or `unknown`.

Identity is a separate check: this module assumes the PDF is the paper, and only refuses
`published` when the title is not on the front pages.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from urllib.parse import quote
from urllib.request import Request, urlopen

# Raise on any rule change: a stored verdict counts only under the number that made it.
RULES = 5

PUBLISHED, IN_PRESS, ACCEPTED, MANUSCRIPT, PREPRINT = (
    "published", "in_press", "accepted_manuscript", "manuscript", "preprint")
SUPPLEMENT, UNKNOWN, NOT_JUDGED, NOT_APPLICABLE = (
    "supplement", "unknown", "not_judged", "not_applicable")

JUDGED_TYPES = {"journal-article", "proceedings-article"}
PREPRINT_HOSTS = ("osf.io", "psyarxiv.com", "ssrn.com", "arxiv.org", "biorxiv.org", "medrxiv.org",
                  "researchsquare.com", "preprints.org", "edarxiv.org", "nber.org", "repec.org")
MIN_TEXT = 400          # characters on three pages below which a PDF counts as unreadable
MAX_COVERS = 3          # pages a copy may add to the printed range (covers, a blank)
SHORT_PAGE = 1200       # characters below which a first page can be only a citation of the article
MAX_APPENDED = 40       # pages Nature journals add online (Methods, Extended Data, reporting summary)
TITLE_MIN = 0.7         # share of title words needed on the first two pages

# Programs an author or a web page uses. Small journals use them too, so such a copy needs the
# journal's own page furniture: volume and page count, or a running head with the volume.
AUTHOR_TOOLS = re.compile(
    r"microsoft|\bword\b|libreoffice|openoffice|\bwriter\b|\bpages\b|google|chrom|skia|mozilla|abcpdf|prince|wkhtml|pdffactory", re.I)
WEB_PRINT = re.compile(r"mozilla|\bfirefox\b|chromium$|safari", re.I)
TEX_TOOLS = re.compile(r"latex|pdftex|xetex|luatex|dvips|xdvipdfmx", re.I)

# Licence and policy sentences that name a version without describing this file.
BOILERPLATE = re.compile(
    r"posting of the accepted manuscript in a repository"
    r"|(?:accepted|author) manuscripts? (?:may|can) be (?:posted|shared|deposited)"
    r"|to any (?:author )?accepted manuscript(?: version)?(?: arising)?"
    r"|a submitted manuscript is the (?:author s )?version of the article.{0,400}?final published version features.{0,80}"
    r"|the final author version and the galley proof are versions of the publication after peer review"
    r"|(?:preprint|preregist\w+)(?: of this (?:article|paper|study|manuscript))? (?:is|was|has been|are) (?:\w+ )?"
    r"(?:available|posted|published|deposited|shared|registered)")

# Sheets added in front of an article. They print the DOI, journal and volume whatever follows,
# so on a copy with one, positive evidence is read from the pages behind it.
COVER = re.compile(
    r"link to publication record|citation for p\w+ version|document version\b|permalink|institutional repository"
    r"|research (?:explorer|portal|online|repository|commons)|escholarship|e?prints? (?:repository|soton|server)|hdl handle net"
    r"|digital ?commons|open science hal|hal id\b|hal open science|archives ouvertes|zurich open repository|originally published at"
    r"|see discussions stats and author profiles|submit your article to this journal|full terms and conditions of (?:access|use)"
    r"|terms of use (?:this|article)|scholar ?works|dspace|general rights copyright|academic repository|white rose|core ac uk"
    r"|this (?:is an? )?electronic reprint|publication record in|self archived version|version presented (?:here|in wrap)"
    r"|there may be differences between this version and the published version|advised to consult the publisher s version"
    r"|follow this and additional works at|your article is protected by copyright|postprint date|wiederabdruck|zeitschriftenartikel|repository url")
DECLARED_PUBLISHED = re.compile(
    r"(?:document )?version (?:is )?(?:the )?(?:publisher s pdf|publisher pdf|final published version|published version|version of record)"
    r"|publisher s pdf also known as version of record|\bpublished version vor\b")

# A repository's own re-typesetting of an article: neither the journal's layout nor its pages.
REPOSITORY_LAYOUT = re.compile(r"^published in .{0,160}(?:used by permission|digitalcommons|copyright)"
                               r"|published in final form (?:in|as|at)|this is the (?:html|text) version of")
# The publisher's layout, but with stand-ins where volume, issue and pages will go.
PLACEHOLDER = re.compile(r"\bvol \d+ no \d+ 000\b|\b0 0 month\b|\bvol(?:ume)? 0 (?:no )?0\b|^.{0,250}\b0 0 1 \d{1,2}\b|\b9999\b|month x{2,4}\b|\bvol(?:ume)? x{2,4}\b|\b(?:19|20)\d\d 0 0 1 \d|^advance publication|"
                         r"j stage advance publish|\b00 0 1 \d|\bx{2} x{1,2} (?:month|1 \d)")

# Statements a document makes about itself, on normalised text of pages 1 and 2.
IS_SUPPLEMENT = re.compile(
    r"^(?:\w+ ){0,12}?(?:supplementary (?:information|materials?|online materials?|appendix|data)|supplemental materials?|"
    r"online supplement|supporting information|nature (?:portfolio )?reporting summary)\b"
    r"|^(?:online |supplemental |supplementary )?appendix (?:s ?\d|[a-d]\b|\d)|^table s\d|^studies included\b")
UNEDITED_SUPPLEMENT = "in the format provided by the authors and unedited"
IS_ACCEPTED = re.compile(
    r"author ?s? accepted (?:manuscript|version)|accepted author (?:manuscript|version(?! posted online))"
    r"|\baccepted manuscript\b|\baccepted version\b|author ?s? final (?:draft|version|manuscript)"
    r"|author ?s? (?:post ?print|manuscript)\b|\bpost ?print\b|document version (?:accepted|peer reviewed|author)"
    r"|not the (?:version|copy) ?\w? ?of record|not (?:be )?the final (?:published|version|copy)"
    r"|may not exactly replicate the (?:final|authoritative)|may differ from the (?:published|final)"
    r"|journal pre ?proofs?\b|this is a pdf file of an (?:unedited|article that has undergone)"
    r"|this article has been accepted for publication and undergone full peer review"
    r"|pre ?published version|pre ?publication (?:version|draft|copy)|\bpre ?print not copyedited"
    r"|accepted for (?:publication|inclusion) in a future issue|has not been fully edited|unedited manuscript|published in final edited form as|hhs public access|nih public access"
    r"|europe pmc funders|self archived version|provisionally accepted|this provisional pdf|submitted to journal\b"
    r"|versi[oó]n de autor|versi[oó]n aceptada|vers[ãa]o do autor|version auteur|autorenversion"
    r"|(?:this )?(?:is the )?(?:final )?manuscript (?:version )?of (?:an|the) article (?:published|accepted)"
    r"|(?:forthcoming|in press) (?:in|at) (?:the )?(?:journal|psychological|american|review|quarterly)"
    r"|has not been through the (?:composition|copy ?editing)|early release article has been peer reviewed"
    r"|this manuscript (?:has been|is) accepted|prior to (?:composition|copy ?editing) and")
IS_ACCEPTED_ONLINE = re.compile(r"accepted author version posted online")
IS_PREPRINT = re.compile(
    r"(?:this|manuscript|paper|article) is a (?:\w+ )?pre ?print|this (?:pre ?print|paper|manuscript) has not (?:yet )?been (?:peer reviewed|certified)"
    r"|\b(?:bio|med)rxiv preprint doi|\bpre ?print submitted to|\bpre ?print of a manuscript|which was not certified by peer review"
    r"|psyarxiv preprint doi|not (?:yet )?been peer reviewed|version posted \w+ \d+ 20\d\d the copyright holder"
    r"|\b(?:peer review|referee|referee status|status) awaiting (?:peer|referee) review"
    r"|arxiv \d{4} \d{4,5} ?v\d|^(?:psyarxiv|socarxiv|edarxiv)\b|^(?:\w+ ){0,3}(?:nber )?(?:working|discussion) papers? series")
# Phrases that can also occur in an article's own text: they count only when the layout is not the journal's.
MAYBE_PREPRINT = re.compile(
    r"\bpre ?print (?:version|server)|psyarxiv preprint|manuscript (?:submitted|under review|in preparation)"
    r"|submitted for publication(?! (?:january|february|march|april|may|june|july|august|september|october|november|december|\d))"
    r"|(?:currently )?under review (?:at|in|by)|working paper (?:series|no|number|\d)|nber working paper"
    r"|discussion paper (?:series|no)|iza dp no|draft (?:version|of|manuscript)\b|this (?:draft|working paper)\b"
    r"|(?:please )?do not (?:cite|quote|circulate|distribute)|arxiv \d{4} \d{4,5}|posted (?:on|at) (?:psyarxiv|osf)")
MAYBE_ACCEPTED = re.compile(
    r"peer reviewed (?:version|manuscript)\b|version of record (?:is|can be|may be|will be) (?:available|found|accessed)"
    r"|may differ from the (?:original|version)|accepted article\b|this manuscript was accepted")
# Still being edited.
IS_IN_PRESS = re.compile(
    r"\buncorrected (?:page )?proofs?\b|\bno of pages \d+ model 5"
    r"|page proof instructions|this is a (?:page )?proof\b(?! of)|author ?s? proof\b|proof copy"
    r"|\btapraid\d|\bapa nlm\b|unedited version of this (?:article|manuscript)")
# Edited, but not yet in a volume. Elsevier's wording for corrected proofs: five of them had the final version's text.
NOT_IN_VOLUME = re.compile(
    r"article in press|\bcorrected proofs?\b|cite this article in press as|\bx{3} x{4} x{3}|\bx{3} (?:19|20)\d\d\b")
# Author queries: a leftover one does not make a final article a proof, but a copy without volume and pages is one.
PROOF_MARK = re.compile(r"\baq ?(?:\d|au)\b|\bauthor quer(?:y|ies)\b")
# Line numbers a submission system or a proof prints down the margin.
MARGIN_NUMBERS = re.compile(r"\b" + " ".join(map(str, range(10, 31))) + r"\b")
PAGE_OF = re.compile(r"\bpage \d+ of \d+\b")
MANUSCRIPT_LAYOUT = re.compile(
    r"^(?:\w+ ){0,14}?running (?:head|title)\b|\bauthor note\b.{0,600}\bcorrespondence\b|\b(?:abstract|total|main text) word count\b"
    r"|\bword count (?:main|abstract|total|\d{3})|\bnumber of (?:pages|words|figures|tables)\b \d|^title page\b")

HISTORY = re.compile(
    r"\breceived\b.{0,120}\b(?:accepted|revised|revision)\b|article history|manuscript received"
    r"|published (?:online|on line)|first published|available online|epub ahead|advance (?:online|access)|e ?published")
ONLINE_FIRST = re.compile(
    r"advance (?:online publication|access|article)|online ?first|early view|published online|ahead of print"
    r"|available online|latest articles|epub\b|firstview|first view|articles in advance")


MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
# A Nature article before it is in an issue, on squeezed text: its footer is often letter-spaced.
NATURE_PLACEHOLDER = re.compile(r"vol0{3}nature|naturevol0{3}|00month20\d\d")


def normalise(text):
    """Lowercase words and numbers only, with line-break hyphens and footnote digits removed."""
    text = unicodedata.normalize("NFKC", text or "").lower().replace("­", "").replace("&amp;", "and")
    text = text.replace("&", " and ")
    text = re.sub(r"(?<=[a-z])[-‐‑]\s*\n\s*(?=[a-z])", "", text)
    text = re.sub(r"(?<=[a-z]{3})\d(?=(?:of|the|and|a|in)\b)", " ", text)
    text = re.sub(r"(?<=[a-z]{3})\d(?=\s)", " ", text)
    return " ".join(re.sub(r"[^\w]+|_", " ", text).split())


def squeeze(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").lower())


def printed_pages(page):
    """Number of pages in a Crossref range ('123-45' included), or None for article numbers."""
    match = re.match(r"^[a-z]?(\d+)\s*[-–—]+\s*[a-z]?(\d+)$", (page or "").strip(), re.I)
    if not match:
        return None
    first, last = match.groups()
    if len(last) < len(first):
        last = first[:len(first) - len(last)] + last
    count = int(last) - int(first) + 1
    return count if 1 < count < 300 else None


def first_page(page):
    match = re.match(r"^[a-z]?(\d+)", (page or "").strip(), re.I)
    return match.group(1) if match else None


def abbreviated_citation(journals, volume, text):
    """True when the text prints the journal abbreviated, then year and volume ('Behav. Sci. 2023, 13')."""
    if not volume:
        return False
    for journal in journals:
        words = [w for w in journal.split() if w not in {"of", "the", "and", "in", "for", "a", "an"}]
        if len(words) < 2:
            continue
        pattern = r"\b" + " ".join(f"({w[0]}\\w*)" for w in words) + rf" (?:19|20)\d\d {re.escape(volume)}\b"
        for match in re.finditer(pattern, text):
            if all(full.startswith(short) for full, short in zip(words, match.groups())):
                return True
    return False


def nature_footer(journals, volume, start, body_pages):
    """Whether the pages carry a Nature journal's own footer for the volume ('Nature | Vol 602 |
    10 February 2022 | 297', older 'VOL 503 | NATURE | 389'). It must be on two of the pages, so
    that a repository's citation of the article does not pass for it. Takes unnormalised pages;
    letter-spaced footers are read too."""
    if not volume or not start:
        return False
    v, date = re.escape(volume), rf"(?:\d{{1,2}})?(?:{MONTHS})20\d\d"
    names = "|".join(re.escape(squeeze(j)) for j in journals if j.startswith("nature"))
    if not names:
        return False
    footer = re.compile(rf"(?:{names})vol(?:ume)?{v}(?:(?:issue|number)\d{{1,2}})?{date}"
                        rf"|vol(?:ume)?{v}(?:{names})\d|\d(?:{names})vol(?:ume)?{v}{date}"
                        rf"|vol(?:ume)?{v}number\d{{1,2}}{date}(?:{names})")
    texts = [squeeze(p) for p in body_pages]
    return sum(bool(footer.search(t)) for t in texts) >= min(2, len(texts)) and start in "".join(texts[:2])


def cites_the_article(meta, page, following):
    """Whether `page` is a cover sheet of an unknown kind: short, with a citation of the article
    (title, journal and volume in a row), while the title opens the page after it."""
    title = squeeze(re.sub(r"<[^>]+>", "", (meta.get("title") or [""])[0]))
    volume = squeeze(str(meta.get("volume") or ""))
    text = squeeze(page)
    if len(title) < 15 or not volume or len(text) > SHORT_PAGE or title not in squeeze(following)[:len(title) + 250]:
        return False
    return any(re.search(re.escape(title + squeeze(j)) + r"(?:vol(?:ume)?)?" + re.escape(volume) + r"(?!\d\d\d\d)", text)
               for j in (meta.get("container-title") or []) + (meta.get("short-container-title") or []))


def is_preprint_host(host):
    host = (host or "").lower()
    return any(host == h or host.endswith("." + h) for h in PREPRINT_HOSTS)


def _verdict(version, evidence, stage=None):
    return {"version": version, "stage": stage, "evidence": evidence, "rules": RULES}


def judge(pages_text, page_count, meta, doi, host=None, creator=""):
    """Verdict dict for one PDF. `meta` is the Crossref record; `host` where it was
    downloaded; `creator` the PDF's Creator and Producer fields."""
    if not meta or not meta.get("type"):
        return _verdict(NOT_JUDGED, ["no Crossref record"])
    kind = meta.get("type")
    if kind == "posted-content":
        return _verdict(PREPRINT, ["the DOI itself is a preprint's"])
    if kind not in JUDGED_TYPES or doi.lower().endswith((".supp", ".supplemental")):
        return _verdict(NOT_APPLICABLE, [f"Crossref type {kind}"])

    raw = "\n".join(pages_text)
    if is_preprint_host(host):
        return _verdict(PREPRINT, [f"downloaded from {host}"])
    if len(raw.strip()) < MIN_TEXT:
        return _verdict(UNKNOWN, ["no readable text"])

    pages = [BOILERPLATE.sub(" ", normalise(p)) for p in pages_text]
    front = " ".join(pages[:2])
    everything = " ".join(pages)
    covers = 0
    while covers < len(pages) - 1 and COVER.search(pages[covers]) and "jstor" not in pages[covers]:
        covers += 1
    if covers < len(pages) - 1 and cites_the_article(meta, pages_text[covers], pages_text[covers + 1]):
        covers += 1
    cover = covers > 0
    body_pages = pages[covers:]
    body = " ".join(body_pages)
    squeezed = squeeze(raw)
    body_squeezed = squeeze("\n".join(pages_text[covers:])) if cover else squeezed

    # --- positive signals, from behind any cover sheet ----------------------------------
    journals = [normalise(re.sub(r"<[^>]+>", "", j)) for j in
                (meta.get("container-title") or []) + (meta.get("short-container-title") or []) if j]
    volume = normalise(str(meta.get("volume") or ""))
    start = first_page(meta.get("page") or "") or (meta.get("article-number") or "").lower()
    expected = printed_pages(meta.get("page"))
    journal = any(len(j) > 3 and re.sub(r"\s", "", j) in body_squeezed for j in journals)
    volume_near = bool(volume) and any(
        re.search(rf"\b{re.escape(j)}\b.{{0,80}}?\b{re.escape(volume)}\b", body) for j in journals if j)
    volume_word = bool(volume) and bool(re.search(
        rf"\bvol(?:ume)? ?{re.escape(volume)}\b|\b{re.escape(volume)} \d{{1,3}} {re.escape(start or '~')}\b", body))
    page_label = bool(start) and len(start) > 1 and bool(
        re.search(rf"\b{re.escape(start)}\b", " ".join(body_pages[:2])))
    nature = doi.lower().startswith("10.1038/")
    footer = nature and nature_footer(journals, volume, start, pages_text[covers:])
    if footer:
        volume_near = page_label = True
    issue = footer or abbreviated_citation(journals, volume, body) or (journal and volume_near) or (volume_word and (journal or page_label))
    own_doi = squeeze(doi) in body_squeezed
    issn = any(squeeze(i) in body_squeezed for i in meta.get("ISSN") or [])
    history = bool(HISTORY.search(" ".join(body_pages[:2])))
    fits = None if not expected or not page_count else 0 <= page_count - expected <= MAX_COVERS
    final = (volume_near or volume_word) and page_label and fits
    nature_early = nature and any(NATURE_PLACEHOLDER.search(squeeze(p)) for p in pages_text[covers:])
    placeholder = next((m[0] for p in body_pages if (m := PLACEHOLDER.search(p[:900]))), None)
    if not placeholder and (waiting := NOT_IN_VOLUME.search(" ".join(body_pages[:2]))):
        placeholder = waiting[0]
    # Older ScienceDirect files keep an "Article in press" header above the final volume and pages.
    placeholder = None if final else placeholder or ("Nature without a volume" if nature_early else None)
    too_long = bool(expected and page_count and page_count > expected + (
        MAX_APPENDED if own_doi and (footer or nature_early) else MAX_COVERS))

    title = normalise(re.sub(r"<[^>]+>", "", (meta.get("title") or [""])[0]))
    words = [w for w in title.split() if len(w) > 3]
    front_squeezed = squeeze("\n".join(pages_text[:2]))
    found = sum(w in front_squeezed for w in words) / len(words) if words else 1.0

    signals = {"journal with volume": issue, "page count fits": fits is True, "article DOI": own_doi,
               "ISSN": issn, "history line": history, "first page number": page_label and bool(issue)}
    positive = [name for name, on in signals.items() if on]
    journal_layout = not too_long and sum((bool(issue), fits is True, own_doi and history)) >= 2

    # --- statements the document makes about itself ------------------------------------
    supplement = IS_SUPPLEMENT.search(pages[0][:160])
    if UNEDITED_SUPPLEMENT in front or (supplement and not journal_layout):
        return _verdict(SUPPLEMENT, ["supplementary file"])
    declared = DECLARED_PUBLISHED.search(pages[0]) if cover else None
    if not declared:
        accepted = IS_ACCEPTED.search(front) or (
            IS_ACCEPTED_ONLINE.search(front) if "published online" not in front else None)
        accepted = accepted or (None if journal_layout and fits else MAYBE_ACCEPTED.search(front))
        if accepted:
            return _verdict(ACCEPTED, [f"says '{accepted[0][:80]}'"] + positive)
    preprint = IS_PREPRINT.search(front) or (None if journal_layout else MAYBE_PREPRINT.search(front))
    if preprint:
        return _verdict(PREPRINT, [f"says '{preprint[0][:80]}'"] + positive)
    if sum(bool(MARGIN_NUMBERS.search(p) and PAGE_OF.search(p)) for p in pages) >= 2:
        return _verdict(MANUSCRIPT, ["submission system's line and page numbers"] + positive)
    in_press = IS_IN_PRESS.search(front)
    if in_press:
        return _verdict(IN_PRESS, [f"says '{in_press[0][:80]}'"] + positive)
    if "uncorrectedproof" in squeezed:  # a diagonal watermark comes out in fragments
        return _verdict(IN_PRESS, ["watermark 'uncorrected proof'"] + positive)
    if any(REPOSITORY_LAYOUT.search(p) for p in body_pages):
        return _verdict(UNKNOWN, ["re-typeset by a repository"] + positive)
    layout = any(MANUSCRIPT_LAYOUT.search(p) for p in pages[:2])
    if layout and not journal_layout:
        return _verdict(MANUSCRIPT, ["manuscript layout"] + positive)

    # --- positive evidence for the version of record -----------------------------------
    if found < TITLE_MIN:
        return _verdict(UNKNOWN, [f"only {found:.0%} of the title on the front pages"] + positive)
    if too_long:
        return _verdict(UNKNOWN, [f"{page_count} pages against {expected} printed"] + positive)
    if placeholder:
        # Typeset and not a proof: the journal's layout with its own DOI and an ISSN, history line or the final length.
        # Publishers' author templates print the same stand-ins, so a file made with LaTeX or Word does not count.
        note = [f"placeholder '{placeholder[:40]}'"] + positive
        if AUTHOR_TOOLS.search(creator) or TEX_TOOLS.search(creator):
            return _verdict(UNKNOWN, note + ["made with author software"])
        if own_doi and (issn or history or fits or nature_early):
            proof = PROOF_MARK.search(everything) or MARGIN_NUMBERS.search(everything)
            if proof:
                return _verdict(IN_PRESS, note + [f"proof mark '{proof[0][:20]}'"], "online_first")
            if cover and not (fits or issn):
                return _verdict(UNKNOWN, note + ["cover sheet"], "online_first")
            return _verdict(PUBLISHED, note + (["cover sheet"] if cover else []), "online_first")
    # SAGE numbers an online-first article from 1 ("1-12 (c) The Author(s)") until it is in an issue.
    from_one = bool(expected) and start != "1" and bool(
        re.search(r"\b1 \d{1,3} (?:[ac] )?the author s\b", body_pages[0][:2000]))
    stage = ("online_first" if placeholder else "issue" if issue else
             "online_first" if from_one or ONLINE_FIRST.search(front) else "not_stated")
    strong = [s for s in positive if s in ("journal with volume", "page count fits", "history line")]
    if cover and not (fits or (issue and history)):
        return _verdict(UNKNOWN, ["cover sheet and no page-count match"] + positive, stage)
    head = body_pages[0][:300] + " " + " ".join(p[:250] for p in body_pages[1:])
    running_head = footer or abbreviated_citation(journals, volume, head) or bool(volume) and any(
        re.search(rf"\b{re.escape(j)}\b.{{0,60}}?\b{re.escape(volume)}\b", head) for j in journals if len(j) > 3)
    if AUTHOR_TOOLS.search(creator) and not (issue and (fits or running_head)):
        return _verdict(UNKNOWN, ["made with office or web software, without the journal's layout"] + positive, stage)
    printed = issue and (fits or running_head)
    if TEX_TOOLS.search(creator) and not (printed or ((fits or issue) and own_doi and (issn or history))):
        return _verdict(UNKNOWN, ["made with LaTeX, without the journal's layout"] + positive, stage)
    if WEB_PRINT.search(creator):
        return _verdict(UNKNOWN, ["web page saved as PDF"] + positive, stage)
    if set(positive) <= {"page count fits", "history line"}:
        return _verdict(UNKNOWN, positive or ["no positive evidence"], stage)
    if len(positive) >= 2 and strong:
        return _verdict(PUBLISHED, positive + (["cover sheet"] if cover else []), stage)
    return _verdict(UNKNOWN, positive or ["no positive evidence"], stage)


def read_pdf(path):
    """(text of pages 1-3, page count or None, creator and producer, SHA-256)."""
    def run(*args):
        return subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=90).stdout
    with open(path, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    info = run("pdfinfo", path)
    count = re.search(r"^Pages:\s+(\d+)", info, re.M)
    creator = " ".join(re.findall(r"^(?:Creator|Producer):\s*(.*)$", info, re.M))
    text = [run("pdftotext", "-f", str(n), "-l", str(n), path, "-") for n in (1, 2, 3)]
    return text, int(count.group(1)) if count else None, creator, sha


def crossref(doi):
    request = Request(f"https://api.crossref.org/works/{quote(doi, safe='/')}",
                      headers={"User-Agent": "download-paper/1.0"})
    with urlopen(request, timeout=20) as response:
        return json.load(response)["message"]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--doi", required=True)
    parser.add_argument("pdf")
    args = parser.parse_args()
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", args.doi.strip(), flags=re.I)
    try:
        meta = crossref(doi)
    except (OSError, ValueError, KeyError) as error:
        print(f"Crossref lookup failed: {type(error).__name__}", file=sys.stderr)
        meta = None
    text, count, creator, sha = read_pdf(args.pdf)
    print(json.dumps({"doi": doi, "sha256": sha, "pages": count, **judge(text, count, meta, doi, creator=creator)}))


if __name__ == "__main__":
    main()
