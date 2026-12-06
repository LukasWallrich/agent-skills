---
name: download-paper
description: Download and verify academic PDFs by DOI, reuse Zotero and private caches, add requested papers to Zotero, and file outstanding batch DOIs in its Agent inbox. Use when a paper's content is needed or a scholarly claim must be checked. Supports open-access and entitled browser routes.
allowed-tools: Bash(*download_paper.py*), Bash(*seed_shared_cache.py*), Bash(*harvest_pdfs.py*), Bash(*institutional_fetch*), Bash(*pdf_version.py*), Bash(*label_version.py*), Bash(pdftotext*), Bash(browse*), Bash(curl*), Bash(file *), Bash(ls *), Bash(pandoc*), Bash(sed *), mcp__browse__*
---

# Download & Verify Academic Papers

> **Experimental, and your responsibility.** This skill explores possible routes to papers
> the user may already be entitled to read; it is not a supported or endorsed access method.
> Publisher terms, library licences and institutional policies can restrict automated access,
> systematic downloading or the use of a signed-in session, even when you have a subscription.
> Check the terms that apply to you before using the browser routes, and do not use them to get
> round a paywall you have no entitlement to. Agents: use the open-access routes first, and raise
> any doubt about permission with the user rather than working around it.

`$SKILL_DIR` below is wherever this skill lives (e.g. `~/.claude/skills/download-paper`).

## Step 1: Try downloading the PDF

```bash
PDF_PATH=$($SKILL_DIR/download_paper.py --doi "DOI_HERE" 2>/tmp/download_paper.log)
```

The Chrome step goes through each institution in turn and completes single sign-on by itself. It
waits for the user only at a password, an unfamiliar sign-in page or a bot check, with a
notification and an in-page **Continue** card. Give the command 10 minutes or run it in the
background, tell the user it may ask, and pass `--wait 0` when nobody is there to answer.

Run the script directly — its shebang is `uv run --script`, which installs
[`fetchpdf`](https://github.com/The-Metascience-Observatory/fetchpdf) and `ddgs` into a
managed environment on first use (a few seconds); later runs reuse uv's cache. The fetchpdf version
is pinned to a commit hash in the script's `# dependencies` header; edit that hash to update.

Sources, in order:

1. Local cache (a copy of this DOI fetched earlier on this machine)
2. Existing PDF attachments in Zotero, personal library first and then groups
3. The shared R2 cache (a copy fetched on any device)
4. Addresses that Unpaywall and Crossref give for the published version, then Wiley's API
   (see *Publisher APIs*)
5. The fetchpdf open-access chain: OpenAlex, Unpaywall, PubMed Central, Europe PMC,
   Crossref links, Semantic Scholar, arXiv and other preprint servers, repository
   landing pages, publisher routes
6. Springer Nature's API, only with its key and for its DOIs. See *Publisher APIs* below.
7. Web search — the `ddgs` package (DuckDuckGo and other engines) for `<DOI> pdf`, then
   `"<title>" pdf`. Finds author homepages, course pages and untagged institutional
   repositories that the open-access indexes miss. Only `.pdf` links whose result title
   matches the paper's title are downloaded (at most 5 per query), never from book-summary
   sites. It is free, so it runs before the SerpAPI quota is spent. `ddgs` scrapes search engines; a rate limit or
   failure only means this step found nothing, and the walk carries on. Searches are spaced
   ≥ 1.5 s apart across runs, and non-empty results are cached for a week.
8. Google Scholar via SerpAPI
9. The user's running, signed-in Chrome — one background tab walks the published-version and
   Scholar links plain HTTP could not fetch, then the publisher's own PDF URLs (canonical URL by DOI prefix,
   `citation_pdf_url` from the landing page, ScienceDirect `/pdfft`), then the publisher through the home
   institution, EBSCOhost, and the publisher through each further institution

Every PDF from steps 2–9 is checked against the requested DOI, title and page range. A
different paper, a publisher preview of only the first page, the article's supplement, a book
summary, a list of works (a database export or reading list) or a paper about this one (a
replication naming its author and year) is discarded and
the walk moves on to the next candidate. A hit from the web search or Scholar must also print
the record's first author. `identity_rules.py` has these rules and the cases behind them.
When a plausible PDF fails the automated identity check, follow [the verification steps below](#verify-pdf-identity) before treating it as a miss.

**What the Chrome step needs** (it logs one line and skips when `browse` is missing):

- OpenCode `browse`, installed and paired to the running `Default` Chrome, signed in to the
  publisher or EBSCO. Each run opens its own background tab and closes it on exit. `browse` is
  the only way this skill uses Chrome: never copy a profile, export cookies or drive Chrome
  with AppleScript. If `browse status` shows no connection, tell the user and stop.
- `INSTITUTION_EBSCO_PROFILE` set to the library's EBSCO cluster id, for the EBSCO candidate

Options:

- `--title "Paper Title"` — the Google Scholar query; otherwise taken from Crossref
- `--force` — re-download, ignoring both caches and the library, and replace the shared copy
- `--add-to-zotero` — add the paper to the personal library. See *Zotero* below.
- `--zotero-find-pdf` — with `--add-to-zotero`, also try Zotero's Find Available PDF. See *Zotero* below.
- `--require-version published` — return only the version of record. See *Version* below.
- `--version-report FILE` — append the version report as one JSON line
- `--no-browser` — skip the Chrome step. Zotero write authorization and
  `--zotero-find-pdf` can still open dialogs; omit both Zotero write flags and `--open`
  for an unattended run, and pass `--wait 0` if it keeps the Chrome step.
- `--playwright` — let fetchpdf render JS-heavy pages in a headless browser. Slower, and
  Cloudflare-protected publishers block it, so it is off by default.
- `--accept-xml` — stop at Springer's XML instead of looking further for a PDF
- `--wait SECONDS` — how long the Chrome step waits for the user (default 300). Asked once per
  paper: an unanswered prompt is not repeated. `0` skips the library sign-in and never asks.
- `--open` — on failure, open the best candidate URL in the user's browser for manual download

Exit codes: 0 = success (PDF path on stdout), 1 = failure, 2 = opened in browser for manual
download, 3 = XML full text only, with `--accept-xml`, 4 = the paper was found, but only in versions
below `--require-version`. stdout only ever carries a verified PDF.

### Version

Each PDF is judged from its first three pages, page count and Crossref record. Every call prefers the
published version: after a lesser copy the search goes on, and if nothing better turns up that copy is
returned with a `WARNING` line and a flag in its file name (`<md5>--preprint.pdf`, also `--accepted`,
`--in-press`, `--manuscript`, `--unknown`). Tell the user when a returned copy is flagged. After a copy of
*unknown* version the search uses only steps 4 and 6. A flagged copy already in the cache is returned without a new search, unless
another device has stored the published one; `--force` or a requirement searches again.

Where the version matters (checking errors, quoting page numbers, comparing versions), pass
`--require-version`:

| Level | Accepts |
|---|---|
| `any` | default; everything, best first |
| `accepted` | also identified accepted manuscripts |
| `in_press` | also versions still being edited: proofs and unedited early-access versions |
| `published` | the version of record, including typeset articles that only wait for their volume (online first, Elsevier's "article in press" and "xxx (xxxx) xxx") |
| `issue` | the version of record with its volume printed |

Nothing unknown meets a requirement. Copies that do not are kept in the cache under their flag for
review. `--accept-xml` cannot be combined with a requirement. Exit 4 means only lesser or unknown
versions were found; exit 1 covers everything else, including missing metadata (retry later) and books, chapters or
supplement DOIs, which have no version to judge.

One stderr line reports the result: `PDF_VERSION={"required":…,"met":…,"version":…,"stage":…,"route":…,
"evidence":[…],"rejected":[…]}`. `pdf_version.py --doi DOI file.pdf` judges any file. The rules
can be wrong in either direction (in a blind test on 280 difficult cache files, 260 were
called published: none was a preprint or manuscript, one was a different document, one an online-first copy
with provisional pages; in two later tests on new files, 104
of 111 repository copies and 103 of 110 Nature-family files called published were agreed to be: the others were
a submitted manuscript, a Word manuscript and an article awaiting peer review (the rules now catch all three), a corrigendum, and typeset copies with a placeholder
for the volume, DOI or online date), so look at the first page where an error would matter. When the user has read a file and decides its version, record that with
`label_version.py`; it then stands above the rules for that file.

### Verify PDF identity

Use the first page for a quick check. If it is inconclusive, inspect pages 2–3
(`pdftotext -f 1 -l 3 -layout`) and continue to the first article page if the PDF begins
with a repository or publisher cover. Render and OCR image-only or garbled pages, or
read the rendered page directly. Use the original script for non-Latin titles.

Compare the article's own title, authors and publication year with the full DOI record
in Crossref, at the publisher, or in EBSCO's **Details** view. A small spelling, OCR or
punctuation difference calls for corroboration. Accept a near title when the author
and year agree and the publication details, such as journal, volume and opening page
or article number, corroborate the match. Record which PDF page established identity
and which fields matched. A DOI that appears only in a citation, reference list or
supplement does not identify the main article.

If an automated check rejects a plausible candidate, keep or re-fetch it in a private
temporary location for manual review. If the evidence is still inconclusive, report
the discrepancy and mark the candidate as unverified. Keep it out of named deliverables,
Zotero and shared caches until its identity is confirmed.

### Zotero

When asked for PDFs from Zotero, use the Zotero MCP to search for the requested
DOI or title, list the matching item's attachments, and retrieve the PDF.
Limit the lookup to the requested papers and their attachments. Verify each
PDF's identity before delivering it. Report when the MCP is unavailable.

Each run reports the personal library's state on stderr, whichever route supplies the PDF:
`ZOTERO=in-library key=<key> pdf=yes|no`, `ZOTERO=not-in-library` or `ZOTERO=unavailable`.
Here `pdf=yes` means a PDF attachment is available on this machine. Library searches include
all result pages, and prefer a personal-library copy before consulting group libraries.

#### Zotero Agent inbox for batches

After the download routes for a batch have run, file each DOI still missing
a verified PDF in the personal library's **Agent inbox** through Zotero MCP.
Reuse matching DOI records and add them to the collection when needed. Create
a record from verified DOI metadata when one is missing, and tag outstanding
records `needs-pdf`. Verify that the requested records are in Agent inbox
before reporting the batch. Skip filing for read-only and citation-only tasks.

Give Zotero a few minutes, then use MCP to check those records for PDF
attachments. Verify the identity and version of any PDF that appears, deliver
it through the batch's usual staging and sync workflow, and report the DOIs
that still lack verified PDFs. If a write times out, check collection membership
before retrying.

**When to pass `--add-to-zotero`:** use this flag for an individually requested
paper. For batches, use the Agent inbox follow-up above after the download
attempts. Keep `check-claim` and citation verification read-only.

What it does, in the personal library only:

- An item with this DOI, or the same title within two years, that has a local PDF: nothing.
- Such an item without a local PDF: attaches the PDF to it and leaves its metadata alone,
  removing a stale `needs-pdf` tag after a successful attachment.
- No such item: creates one from doi.org's metadata in the `Agent inbox` collection, tagged
  `agent-added`, with the PDF attached.
- No PDF was found and no matching item exists: creates the record anyway, tagged
  `needs-pdf`. An existing item is left alone. The run still exits 1 (or 3 if XML was found).

The result is a `ZOTERO=already|attached|added|in-library-no-pdf key=<key> pdf=yes|no` line, or
`ZOTERO=not-added (<reason>)`. A failed add never changes the exit code or the PDF on stdout.
Quote the retry command from that line when Zotero was closed.

It needs Zotero 10+, open on this machine, with Settings ▸ Advanced ▸ *Allow other applications
on this computer to communicate with Zotero*. The first add opens a dialog in Zotero, which waits
up to 5 minutes for *Always Allow*; the key is kept in `~/.claude/zotero_local_key.json`.
On a machine without Zotero the library step is skipped and adds report `not-added`.

**`--zotero-find-pdf`**, with `--add-to-zotero`, runs Zotero's *Find Available PDF* on that item
when the run found no PDF. It uses every lookup configured in the user's Zotero, including custom
resolvers, and needs the plugin in `zotero-plugin/` ([install steps](zotero-plugin/README.md)). Do not pass
it if you know that Zotero has a custom resolver that breaks copyright, such as Sci-Hub or Anna's
Archive: the plugin does not filter them, and that use is not allowed. Do not trigger the feature
any other way, and do not read or change the user's resolver setting.

A new file is checked like any other PDF. If it passes, it goes to stdout and the caches, the run
exits 0 and the item loses `needs-pdf`. Otherwise it is removed from the library and reaches no
cache. A failed removal leaves `agent-added` on the item so it can be found for manual cleanup.
The search allows four minutes, plus up to five minutes for first-time authorization.
The outcome is one stderr line, and nothing here fails
the run:

| `ZOTERO_FIND_PDF=` | Meaning |
|---|---|
| `found key=<key> attachment=<key> via=<method>` | Verified PDF added |
| `rejected key=<key> attachment=<key> via=<method> removed=yes\|no (<reason>)` | Failed the check. On `removed=no`, tell the user which attachment to delete |
| `none` | Zotero looked and found nothing |
| `not-installed` | The plugin is not in Zotero |
| `zotero-closed` | Zotero is closed, or this machine has none |
| `skipped (<reason>)` | No `--add-to-zotero`, or the item could not be added |
| `not-eligible` | The item already has a file, or has no DOI, URL or PMCID |
| `busy`, `timeout` | Another lookup is running, or this one ran too long; the plugin attempts to discard a late file |
| `not-authorised`, `local-api-off`, `unsupported`, `item-not-found`, `error` | See the reason in the line, if any |

### Publisher APIs

**Wiley text-and-data-mining API** (`WILEY_TDM_TOKEN`; 10.1002, 10.1111, 10.1046, 10.1034,
10.1348, 10.1113). Returns a PDF, held to the same identity check as every other. Access
depends on entitlement: of 6 papers the rest of the chain had failed on, 1 came back and 5
answered 403 from both the box and the Mac. A 403 means "not entitled", so carry on to the
next route. Requests are spaced 10 s apart across runs.

**Springer Nature Open Access API** (`SPRINGER_OA_API_KEY`; 10.1007, 10.1038, 10.1057,
10.1186, 10.3758). Returns JATS XML, never a PDF, and only for open-access articles; a 404 is
its normal answer for anything else, and fetchpdf usually finds those articles first, so expect
few hits (0 of 28 on one batch of failed papers). 401, 403 and 429 mean the key or the 500-a-day
quota, and switch the route off for the process. An article is kept only if it carries the
requested DOI, the title and a full-text body. It is cached as `<md5 of DOI>.jats.xml`, and
stderr gets the line `FULLTEXT_XML=<path>`.

By default the walk carries on looking for a PDF, and exits 1 if none turns up, with the XML
still on disk. Pass `--accept-xml` when text is enough to read the claim. The walk then stops
before the search and Chrome steps and exits 3. Read the result with:

```bash
XML=$(sed -n 's/^FULLTEXT_XML=//p' /tmp/download_paper.log | head -1)
pandoc -f jats -t plain --standalone "$XML"     # the reference list is in the XML itself; pandoc drops it
```

**Elsevier** (`ELSEVIER_API_KEY`) runs inside fetchpdf. From this network it seems to return only
first-page PDFs and abstract XML (unconfirmed), which the identity check refuses as truncated.

## Step 1b: Bot-blocked but free — two automated routes

When Step 1 fails, first ask whether the paper is actually free: OpenAlex (`api.openalex.org/works/doi:...`,
`oa_status`, `locations`) or a "Free access" marker on the landing page. A 403 on a free
article is bot-detection on this host's IP, not a paywall — and fetchpdf's chain terminates
at those same blocked publisher endpoints, so it will keep failing too. OpenAlex
`locations` also lists repository alternates worth trying directly. Then run, in order:

### Wayback first

```bash
curl -s 'https://archive.org/wayback/available?url=journals.sagepub.com/doi/pdf/10.1177/XXXX'   # availability API survives; CDX gets rate-limited
curl -sL -o paper.pdf 'http://web.archive.org/web/<TS>id_/<SNAPSHOT_URL>'                        # id_ = original bytes, no toolbar
```

Query the exact publisher PDF URL *and* its variants (`/doi/epdf/…`, `/doi/pdfdirect/…`,
repository `bitstream` URLs from OpenAlex locations, blog permalinks). One caveat: a
snapshot of a "PDF" URL can be an interstitial page (PMC's "Preparing to download" page),
so check the bytes, not just the snapshot's existence. Real wins: Sage AMPPS, MDPI,
university-repository bitstreams, blog posts.

The availability API answers HTTP 429 under sustained use, and its body then says nothing about
the URL. Space requests a few seconds apart, back off on a 429, and count that URL as unchecked,
never as "no snapshot". A bulk script that hid these errors reported a false "0 of 87".

### PMC full text without the PMC website

`pmc.ncbi.nlm.nih.gov` reCAPTCHA-blocks datacenter IPs even in a real browser; Europe PMC's
renderer 403s curl and fails quietly from JS (a 57-byte `Failed to retrieve PDF for
pmcid:…` — check small downloads); `pmc/utils/oa/oa.fcgi` is dead (404). The API still works:

```bash
curl -s 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=<PMCID>&rettype=xml' -o paper.xml
pandoc -f jats -t html5 --standalone --metadata title="..." paper.xml -o paper.html
```

Pandoc's JATS reader silently drops the back matter — append the `<ref-list>` from the XML
yourself.

## Step 1c: Batches, and papers only the user can open

For several paywalled papers at once, signing in to each institution only once, and for papers
Step 1 misses, which the user then opens by hand:

```bash
$SKILL_DIR/institutional_fetch.py --doi-file failed.txt --out ./pdfs [--sep=--] [--wait 300]
```

Tell the user before it starts, and run it in the background. It drives the running Chrome
through `browse`, so sign-ins persist there. Sources run as passes over the whole batch,
because OpenAthens holds one institution's session at a time:

1. the publisher, through `INSTITUTION_OPENATHENS_DOMAIN`
2. EBSCOhost (`INSTITUTION_EBSCO_PROFILE`), reached through that institution
3. the publisher, through each institution in `INSTITUTION_OPENATHENS_EXTRA` (comma-separated)
4. the user

APA DOIs (`10.1037/`) go to EBSCOhost only: APA's own site fails under automation.

`--require-version` and `--version-report` work as in Step 1, per DOI. Without a requirement the first verified
copy counts, and a lesser one is saved as `<doi>--accepted.pdf` and so on. With one, lesser copies
do not count as held. Exit 4 means that every missing paper was found only in lesser versions.

Institutional access uses the OpenAthens redirector, one hop for any publisher and subject to
the institution's entitlement (see Step 3b):

```
https://go.openathens.net/redirector/<institution-domain>?url=<publisher-article-url>
```

Give it the publisher's address: with a `doi.org` one, some publishers open without any sign-in.

If OpenAthens refuses the resource or does not cover the publisher, the run logs it and moves on;
signing in would not help. The script removes frames that other extensions put on the page, because
Chrome blocks `browse` from a tab that holds one (Unpaywall adds one on pages with a DOI). If it
still logs that another extension's popup covers the page, ask the user to switch that extension
off for the site.

Self-clearing bot checks get a short grace poll. When a person is needed, the script posts a
macOS notification and shows an in-page **Continue** card on the background tab. If it logs
`notification failed`, tell the user about the card yourself. In the last pass the tab opens on
`INSTITUTION_OPENURL` (a catalogue OpenURL resolver with `{doi}`) or the DOI, and after
**Continue** the script inspects every tab in the run's tab group (including `target="_blank"`
popups) and saves the first PDF that passes the identity check.

Copies already in `--out`, the local cache, Zotero or R2 count as done and need no browser. They
can be preprints: pass `--require-version published` when the user wants the published article. A DOI
with no Crossref title may need `--title`, which works with a single `--doi` only.

Complete the [Agent inbox follow-up](#zotero-agent-inbox-for-batches)
for any outstanding DOIs before reporting the batch.

**Batches stop at 30 DOIs.** Library licences often prohibit systematic downloading, and a
publisher can respond by blocking the institution, so report the cap to the user rather than
looping to get round it.

## Step 2: Read the downloaded PDF

```bash
pdftotext "$PDF_PATH" - | head -200           # First 200 lines
pdftotext "$PDF_PATH" - | grep -A5 "keyword"  # Search for specific claims
```

## Step 3: When the download fails

The script lists its candidate URLs on stderr, each with a note:

1. `[Scholar link, no PDF by plain HTTP]` — a PDF link Google Scholar offered that returned
   403, a bot check, or a landing page. The Chrome step tries these first when it runs.
   `[web-search link, no PDF by plain HTTP]` is the same for a title-matched web-search hit,
   which is not yet known to be this paper.
2. `[Scholar link, a different paper]` — fetched, but not this DOI's paper. Skip it.
3. `[publisher page]` — `https://doi.org/DOI_HERE`, which honours institutional access

Four manual routes (Step 1b's automated routes come first for free content; these are for
paywalled papers and truly unreachable copies), in the order worth trying.

### 3a: Get the institution's session into Chrome

Steps 1 and 1c sign in through every configured institution. If
the prompt went unanswered, ask the user whether they are there and re-run Step 1.

If a DOI still lands on "Buy article" / "Pay-per-view" after signing in, the institution
does not subscribe to that journal (or that year), and another sign-in will not change it.
Check the library's A–Z list before spending time.

### 3b: When the institution simply has no entitlement

Expect this to be the common outcome for a recent-paper batch, and say so plainly rather
than retrying flows. Patterns from one batch of 93 at one UK institution; yours will differ:

- **Springer (10.1007/10.1057)** and **Emerald (10.1108)**: pages show *Buy article* /
  *Pay-Per-View* even after OpenAthens.
- **SAGE (10.1177)**: the session can say *I have access via: <institution>* and still
  return 403 for `/doi/pdf/…` and redirect `/doi/epdf/…` to `/doi/abs/`. Google Scholar's
  CASA hop does not change this. Treat SAGE PDFs as frequently unavailable even when HTML
  full text is not.
- **Cambridge (10.1017)**, **OUP handbook chapters (10.1093/oxfordhb, 10.1093/oso)**:
  abstract-only for non-subscribed titles.

### 3c: Read the paper off the page

When no PDF exists to download (a landing page with the full text in HTML, an
Academia.edu or ResearchGate record), read the content instead. OpenCode `browse` (the
`browse` MCP or `~/.local/bin/browse` CLI) drives your running `Default` Chrome in a
background tab without stealing focus and returns compact structured snapshots — abstract,
key findings, figure captions, references — which is often enough for claim verification.

```bash
browse execute --file - <<'JS'
try {
  await page.goto("PAPER_URL");
  return await snapshot();
} finally {
  await page.close();
}
JS
```

Always close any tab you opened (`page.close()` or `browse tabs close --tab <id>`).

### 3d: Run EBSCO on its own

`institutional_fetch.py` holds the Chrome layer Step 1 uses. `--ebsco` runs only EBSCO, for one DOI,
without waiting for the user:

```bash
$SKILL_DIR/institutional_fetch.py --doi "10.1037/edu0000827" --ebsco 2>/tmp/inst.log
$SKILL_DIR/institutional_fetch.py --doi "..." --ebsco --all-db   # beyond PsycInfo
```

Success prints the verified PDF's path on stdout (same contract as `download_paper.py`).

### Critical gotchas (learned the hard way)

- **A printed DOI and title do not make a PDF the paper.** Each of these was once returned as
  verified, and the identity check now refuses it:
  - the article's supplement, which repeats its title, authors and DOI on page 1;
  - the original study for its replication, or the reverse: a replication's registered title is
    often the original's, and it prints the original's DOI ("Replication Registered Report of
    Bastian et al. (2012)");
  - a book-summary site's PDF of a book or chapter (Bookey and similar), or another document
    with the same title. Crossref often registers only the part before the colon as the title
    ("Countering Misinformation"), so a copy must also print the subtitle;
  - a list of works that includes it, such as a database export of DOIs and titles. Fragments
    of the other rows' titles add up to a title match, so a page 1 with ten or more DOIs and no
    first author is refused.

  When reading a returned PDF, compare its first author and year with the citation.

- **Browser and archive downloads need an identity check.** Confirm the PDF signature,
  check for truncation and follow [Verify PDF identity](#verify-pdf-identity).
  The scripted check already inspects the front pages and guards against false positives
  when a different paper cites the target DOI or a supplement prints it
  ([fetchpdf#5](https://github.com/The-Metascience-Observatory/fetchpdf/issues/5)).
- **Navigate before you fetch.** Cross-origin fetch of a publisher PDF is CORS-blocked. The
  Chrome step navigates the tab to the PDF URL first, waits until
  `document.contentType == 'application/pdf'`, then fetches same-origin with credentials —
  the asset host (`pdf.sciencedirectassets.com`, silverchair, `content.ebscohost.com`) is
  same-origin once the tab is on it. The wait also covers publishers' browser-check pages,
  which finish on their own in a normal browser and never under curl.
- **`browse` can fail to save a PDF it fetched.** The log then says so, and it is not "no PDF".
  The relay keeps the temp folder of whatever started it, which can be a deleted agent-run
  folder; the skill writes to a private absolute folder instead. Do not restart the relay
  without asking: other agents use it.
- **`Content-Disposition: attachment` URLs never reach the viewer.** Chrome drops the file
  in `~/Downloads` and the tab stays put. The skill then fetches the URL from the article page,
  which works only on the same host. Prefer inline PDF URLs, such as Wiley's `/doi/pdfdirect/…`
  without `?download=true` (`/doi/pdf/…` opens an HTML viewer).
- **EBSCO PDF viewer stalls.** If the viewer stays on “Loading…” or a signed transfer
  returns HTTP 200 and then times out, inspect the viewer's observed
  `/api/researcher-edge-aggregator/v1/records/<id>/fulltext/pdf` request in the signed-in
  browser. Reuse its query parameters with `intent=download` and read the `url` from the
  JSON response. Fetch the resulting `content.ebscohost.com/cds/retrieve` URL with
  `curl -fSL --http1.1` and a bounded timeout. The signed URL authenticates itself.
  Check that the transfer completed and [verify the PDF](#verify-pdf-identity) before
  saving it under the requested name. The download intent and HTTP/1.1 together
  recovered all 13 stalled transfers in one batch.
- **Distinguish a stalled EBSCO viewer from a link-out.** An empty resource-timing lookup
  can occur while EBSCO has a hosted PDF. Check the download endpoint and the record's
  access options. Record a publisher link-out when the record shows “Linked Full Text”
  with only an external link.
- **Off-campus IP gating is real.** Even in a logged-in real Chrome, SAGE / Wiley / T&F / OUP
  / IOS / Springer / BMJ direct routes are frequently campus-IP-gated. EBSCO is not. Keep a
  VPN / on-campus batch list rather than retrying.
- **Expect a low yield on paywalled batches.** One real batch: 62 paywalled papers → 8
  fetched. Plan around partial coverage.

## Environment Variables

Keys are read from the environment, then from `~/.claude/api_keys.env`.

- `SERPAPI_API_KEYS` (comma-separated) or `SERPAPI_API_KEY` — enables the Google Scholar
  step. Keys are tried in order; an exhausted or invalid key moves on to the next.
- `INSTITUTION_EBSCO_PROFILE` — the library's EBSCO cluster id, the `<cluster>` in the
  `research.ebsco.com/c/<cluster>/...` URL Chrome lands on after an institutional login.
  Enables the EBSCO candidate in the Chrome step.
- `INSTITUTION_OPENATHENS_DOMAIN` — the OpenAthens redirector slug, e.g. `example.ac.uk`
  (not the publisher URL), for Steps 1 and 1c. Without it, they go to the publisher directly.
- `INSTITUTION_OPENATHENS_EXTRA` — further OpenAthens slugs, comma-separated, tried after EBSCO.
- `INSTITUTION_OPENATHENS_LOGIN` — which option to choose where an institution's OpenAthens page
  offers several, as `domain=Option text`, with `;` between institutions, e.g.
  `example.ac.uk=Login for Library Members`. Without it, the user is asked to choose.
- `INSTITUTION_LOGIN_EMAIL` — the email address a sign-in page asks for before single sign-on, as
  `sign-in host=address`, with `;` between hosts. It is entered on that host only. Without it, the
  user is asked.
- `INSTITUTION_OPENURL` — the library catalogue's OpenURL resolver, with `{doi}` in it, for
  Step 1c's last pass.
- `WILEY_TDM_TOKEN`, `SPRINGER_OA_API_KEY` — enable the publisher APIs. `SPRINGER_META_API_KEY`
  gives metadata only, and this skill does not use it.
- `CORE_API_KEY`, `ELSEVIER_API_KEY`, `OPENALEX_API_KEY` — optional; passed to fetchpdf's
  CORE, Elsevier text-mining and OpenAlex sources.
- `RESEARCHER_EMAIL` or `EMAIL` — contact address for the open-access APIs (Unpaywall
  requires one; Crossref gives a higher rate limit with one).

## Cache

Every machine has one local cache, `~/.claude/cache/pdfs/`, named by the MD5 of the lowercase DOI.
Each verified PDF and Springer XML also goes to a private R2 bucket under `paper-cache/`, with
the same file name and the route it came from as metadata, so any device can reuse it.
`institutional_fetch.py` stores verified downloads in both caches. With `--ebsco` it
goes straight to EBSCO, writes to the local cache by default (or `--out`), and shares the file in R2.
Use `download_paper.py --force` to bypass cached copies and replace the shared copy.
One DOI has one entry: `<md5>.pdf` is the published copy or one whose version could not be judged, and
lesser copies share the prefix with a flag. `<md5>.version.json` holds the verdicts, locally and in R2,
and counts only while its SHA-256 is the file's. A published copy replaces a lesser one under the plain name,
which is set aside under its flag; a lesser one never replaces a published one, `--force` included.
Older entries were labelled in bulk by the rules (`"provisional": true`) and are judged again when read. Scripts
must use the path the skill returns, not build the plain name themselves.
Legacy PDF cache names are migrated to the lowercase key on first use when the DOI's original
case is supplied. A local cache entry is checked again once whenever the identity rules change
(`identity_rules.RULES`, recorded in its label), and on every call that requires a version; copies
restored from Zotero or R2 are checked every time. An entry that turns out to be another document
moves to `rejected/` in the cache folder, with a line in `rejected/rejected.jsonl`; an R2 copy that
fails is skipped, not deleted. Shared XML is checked for the DOI, title (when available) and a full-text body.

The R2 step needs `PAPER_CACHE_R2_BUCKET`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` and
`R2_ENDPOINT` (`PAPER_CACHE_R2_PREFIX` overrides `paper-cache`). Without them it is skipped. The
bucket must never have a public URL, because it can hold paywalled PDFs. Missing settings or
failed client setup disable the R2 step. A transfer error is logged and switches it off for that
run without failing an otherwise successful download. Concurrent uploads preserve an existing
object unless replacement was explicitly requested, using R2's
[conditional writes](https://developers.cloudflare.com/r2/api/s3/extensions/).

Seed or harvest only when the user asks to populate the shared cache; an ordinary paper
request does not authorize scanning and uploading other files.

`$SKILL_DIR/seed_shared_cache.py` uploads a machine's existing skill cache. It trusts those
already-verified entries, skips objects already in R2, and never renames or deletes local files.
Where it recovers the DOI behind a legacy name, it uploads under the lowercase key.

`$SKILL_DIR/harvest_pdfs.py <folder>...` collects papers scattered across a machine into the same bucket,
so they need not be fetched again. A file qualifies only if a DOI from its name or front pages
passes the identity check against Crossref. Files are not moved or changed, each upload carries
`route=harvest-<device>`, and `harvest-ledger.jsonl` in the cache folder lets a re-run skip
successful, unchanged files. Failed uploads, failed checks, interrupted records and changed
files are retried. `--report results.jsonl` adds a report without replacing the resume ledger.
`--dry-run` checks files and reports `would-upload` without uploading or using the ledger;
it still reads R2 and Crossref. `--sample N` and `--workers N` limit the sample and concurrency.
`--zotero` also reads stored and absolute linked PDFs from `~/Zotero` through a read-only
SQLite connection, including committed changes while Zotero is open, and excludes the bin.
It is intended for the default Zotero data directory; ordinary DOI lookups use the local API.

Run the isolated regression suite from the repository root with
`uv run --no-project --with pytest --with requests pytest -q download-paper`.
The tests replace Zotero, R2 and the local cache with temporary stand-ins.

Web-search results live in `~/.claude/cache/pdfs/web-search/` (MD5 of the query) for a week;
delete that folder to search afresh.
