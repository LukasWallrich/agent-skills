"""Documents that carry the requested DOI or title but are not the requested paper.

fetchpdf's identity check accepts a PDF on one signal: the DOI printed, or the title on the
front pages. These documents pass it, and each one was returned as a verified paper:

- the article's own supplement, which repeats its title, authors and DOI on page 1
  (10.1038/ng.175, 10.1037/edu0000141 and four other Nature files);
- the original study when a replication was requested, because the replication's registered
  title is the original's ("Forming Impressions of Personality", Nauts et al. 2014, got Asch
  1946), and the replication when the original was requested, because it prints the original's
  DOI and title ("... Replication Registered Report of Bastian et al. (2012)");
- a commercial book summary that prints the book's title and author (cdn.bookey.app);
- other documents with the same title, found by searching for it (a press kit for another
  book, a book chapter for a journal article).

The checks here read text only: the first three pages, as pdftotext gives them, and the
Crossref record's authors and years. They only ever refuse. A year that does not match the
record is not one of them: on 1,064 cache files it flagged 22, almost all right copies
(manuscripts printing only their references' years, reprints of old papers).
"""

import re
import subprocess
import unicodedata

#: Raise on any rule change: a cache entry checked under an older number is checked again.
RULES = 1

#: Text of the first page that a supplement opens with. Measured on 494 texts from one batch:
#: it flagged the 6 supplements and nothing else. "View supplementary material" is a Taylor &
#: Francis cover line, and an article mentions its supplement further down, past HEAD_CHARS.
SUPPLEMENT_HEAD = re.compile(
    r"(?<!view )\bsupplement(?:ary|al) (?:information|materials?)\b|\bsupplementary (?:table|figure) s?\d"
    r"|\bin the format provided by the authors and unedited\b", re.I)
HEAD_CHARS = 300

#: Book-summary and study-guide sites. Their PDFs print the book's title and author.
SUMMARY_HOSTS = ("bookey.app", "blinkist.com", "getabstract.com", "shortform.com",
                 "supersummary.com", "sparknotes.com", "cliffsnotes.com", "litcharts.com",
                 "gradesaver.com", "bookrags.com", "enotes.com", "coursehero.com",
                 "studocu.com", "bartleby.com", "instaread.co", "fourminutebooks.com")
SUMMARY_HEAD = re.compile(r"\bwritten by bookey\b|\b(?:bookey|blinkist|getabstract|shortform|supersummary)\b", re.I)

#: A title about another study: "Replication Registered Report of Bastian et al. (2012)",
#: "A Replication and Review of Asch's (1946) Evidence", "Failures to Replicate Williams and
#: Bargh (2008)". The author must follow "of", "on" or "to" (or the verb itself), and their year
#: must follow within a few words: running heads ("Replication Studies 2 of 32 Errington et
#: al. eLife 2021") and citation lines ("Registered report. Cite this article: Chan M, Feldman
#: G. 2025") of the requested paper itself do not count.
ABOUT_WORDS = (r"(?:replicat\w*|registered reports?|revisit\w*|re ?analys[ie]s|re ?examin\w*"
               r"|comments?|commentary|reply|response|critique)")
ABOUT_VERBS = r"(?:replicat(?:e|ing)|revisit(?:ing)?|re ?analy[sz]ing|re ?examining)"

#: Routes that find a PDF by searching for its title. What they find shares the title, so the
#: first author must be printed too. Elsewhere a missing name is common in a right copy: of
#: 1,064 cache files, three anonymised manuscripts found by DOI printed no author at all.
TITLE_SEARCH_ROUTES = {"web-search", "google-scholar"}

#: Below this many letters on the first three pages a missing name says nothing (a scan).
LEGIBLE = 400


def fold(text):
    """Lowercase ASCII words separated by single spaces: accents, ligatures and punctuation go."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def squash(text):
    return fold(text).replace(" ", "")


def front_text(path):
    """pdftotext's text of the first three pages, or None. pypdf, which fetchpdf reads with,
    drops the "SUPPLEMENTARY INFORMATION" banner of Nature's supplements."""
    try:
        return subprocess.run(["pdftotext", "-l", "3", str(path), "-"], capture_output=True, text=True,
                              errors="replace", timeout=90).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def summary_host(host):
    host = (host or "").lower()
    return next((h for h in SUMMARY_HOSTS if host == h or host.endswith("." + h)), None)


def problem(front, record, route=None):
    """Why the PDF whose first three pages read `front` is not the paper `record` describes,
    or None. `record` has `authors` (family names, in order) and `years` (ints); `route` is
    how the PDF was found."""
    head = " ".join((front or "").split())[:HEAD_CHARS]
    found = SUPPLEMENT_HEAD.search(head)
    if found:
        return f'a supplement, not the article: page 1 opens with "{found[0]}"'
    if SUMMARY_HEAD.search(head):
        return "a book summary, not the work"

    words = fold(front)
    if len(words.replace(" ", "")) < LEGIBLE or not record.get("authors"):
        return None
    first = record["authors"][0]
    name, years = re.escape(fold(first)), "|".join(str(int(y)) for y in record.get("years") or [] if y)
    if name and years:
        about = re.search(rf"\b(?:{ABOUT_WORDS}(?: [a-z]+){{0,3}}? (?:of|on|to)|{ABOUT_VERBS}) (?:the )?"
                          rf"{name}\b(?: [a-z]+){{0,6}}? (?:{years})\b", words)
        if about:
            return f'about {first}\'s paper, not the paper: "{about[0][:90]}"'
    if route in TITLE_SEARCH_ROUTES and squash(first) not in words.replace(" ", ""):
        return f"the first author, {first}, is not on the first three pages"
    return None
