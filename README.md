# agent-skills

Agent skills I use for research work. Vibe-coded, and they work for me — read the
code, expect sharp edges, and use at your own risk.

Companion repo: [revealjs-tools](https://github.com/LukasWallrich/revealjs-tools) (skills for
Reveal.js decks).

## Install

Each directory is one skill. Clone the repo somewhere and symlink the skills you want into
`~/.claude/skills/`:

```sh
git clone https://github.com/LukasWallrich/agent-skills.git ~/Documents/Coding/agent-skills
ln -s ~/Documents/Coding/agent-skills/html-comments  ~/.claude/skills/html-comments
ln -s ~/Documents/Coding/agent-skills/download-paper ~/.claude/skills/download-paper
ln -s ~/Documents/Coding/agent-skills/upload-public  ~/.claude/skills/upload-public
ln -s ~/Documents/Coding/agent-skills/metacheck     ~/.claude/skills/metacheck
```

Symlinking rather than copying means one source of truth — a fix reaches every project at
once instead of leaving stale vintages behind.

## Skills

### `pdf-evidence-crops`

Crops source-PDF evidence (a table cell or a quoted passage) into page images with
highlight boxes, for audit and coding-check pages. Finds a cell by intersecting the row
label with the column header, falls back to Tesseract OCR for scans and embedded table
images, handles rotated tables, and reports a status per item instead of guessing when an
occurrence is ambiguous. Writes a labelled contact sheet for visual checking.

### `request-secret`

Requests API keys, tokens and passwords in a masked macOS dialog or a private
localhost form, then saves directly to a mode-`0600` env file. Works through the
ordinary shell tool in T3 Code with either Codex or Claude. Only names, paths and
status return to the conversation. Refuses tracked or non-ignored Git targets;
includes a literal env loader with child output suppressed by default.

Symlink `request-secret` into `~/.codex/skills/` and `~/.claude/skills/`.
See [the skill](request-secret/SKILL.md) for usage and
[compatibility](request-secret/references/compatibility.md) for its privacy limits.

### `metacheck`

Reviews a scientific manuscript with the `metacheck` R package, then has an agent
adjudicate flagged items against the paper and linked evidence. It records quoted
evidence, validates findings, and produces an HTML report. This is a pilot: agent
judgements appear beside the package's original traffic lights and do not replace them.
See [the skill README](metacheck/README.md) for requirements, installation for Codex,
and the test commands.

### `html-comments`

A Google-Docs-style comment and suggested-edit layer for any static HTML page — Quarto
reports, plain HTML, anything you can deploy. Reviewers select text and leave threaded
comments or suggested edits; threads resolve, reopen, and round-trip between reviewers.
Comments live in a Google Sheet behind an Apps Script endpoint, so the page itself stays
static and can be hosted anywhere.

The overlay is dependency-free vanilla JS, loaded at runtime from one host you control, so
every document runs the same version. Suggestions store enough surrounding context
(paragraph text, occurrence index, 120 chars either side) that an agent can place even a
one-word change back into the source `.qmd`.

**Setup:** copy `config.example.json` to `config.local.json` and fill in your own Apps
Script endpoint and asset host. Both are yours to deploy — the endpoint is public-by-URL
and writes into your Google Sheet, so don't point it at someone else's.

### `gsheet-collect-endpoint`

The HTTP contract for FORRT's shared Google Apps Script endpoint, which appends votes or
other records to a Google Sheet (one tab per `project`) and returns raw rows or per-item
tallies. Covers the `text/plain` POST that avoids CORS preflight, and the quirks clients
must handle: successful posts that return HTTP errors, rate limits, and silent writes to a
`default` tab. The script source lives in FORRT's shop repository.

The endpoint is unauthenticated: anyone with the URL can write rows, and anyone who also
knows a project name can read them. It writes into FORRT's sheet, so deploy your own copy
for other uses.

**Setup:** copy `config.example.json` to `~/.claude/gsheet-collect.config.json` and fill in
the endpoint URL.

### `download-paper`

> **Experimental, and your responsibility.** This skill explores possible routes to papers
> the user may already be entitled to read; it is not a supported or endorsed access method.
> Publisher terms, library licences and institutional policies can restrict automated access,
> systematic downloading or the use of a signed-in session, even when you have a subscription.
> Check the terms that apply to you before using the browser routes, and do not use them to get
> round a paywall you have no entitlement to. Agents: use the open-access routes first, and raise
> any doubt about permission with the user rather than working around it.

Downloads academic PDFs by DOI for claim verification: local cache, Zotero libraries and an
optional private shared R2 cache, then the
[`fetchpdf`](https://github.com/The-Metascience-Observatory/fetchpdf) open-access chain
(OpenAlex, Unpaywall, PubMed Central, Crossref links, preprint servers, repositories,
publisher routes), then Wiley's text-and-data-mining API and the Springer Nature Open Access
API when their keys are set, then a free web search for author copies (`ddgs`: `<DOI> pdf`, then the
quoted title), then Google Scholar via SerpAPI, then your own running, signed-in Chrome
for whatever is paywalled. Every downloaded PDF is checked against the requested DOI, title
and page range, so a topically-similar paper or a first-page preview is rejected and the
search continues rather than being cached under the wrong DOI. Springer's API returns JATS XML
rather than a PDF, so that text comes back as a separate, documented outcome (`--accept-xml`).

`--add-to-zotero` adds an individually requested paper to the personal library.
`--zotero-find-pdf` also runs Zotero's Find Available PDF through the
[local API plugin](download-paper/zotero-plugin/README.md). Do not use that lookup with
custom resolvers that break copyright. The shared-cache helpers can seed an existing
skill cache or harvest identity-checked papers from folders when requested.

The Chrome step needs OpenCode `browse` paired to your running Chrome. It
opens a background tab of its own to walk the publisher's PDF URLs and EBSCOhost through your
existing logins; it never copies your profile or cookies. Set `INSTITUTION_EBSCO_PROFILE` to your
library's EBSCO cluster id to include EBSCO. Without `browse` the step is skipped.
`--no-browser` skips Chrome; Zotero write authorization and PDF lookup can still open dialogs.

`download_paper.py` is a `uv run --script` file: run it directly, and uv installs its
dependencies on first use. `institutional_fetch.py` holds the Chrome layer. Its CLI
works through a batch with your library access; `--ebsco` runs EBSCO only. Both scripts wait for
you at sign-ins and bot checks by default (`--wait 0` in `download_paper.py` does not).

`SERPAPI_API_KEYS` (comma-separated, tried in order; enables the Google Scholar step) and
`RESEARCHER_EMAIL` (contact address for the open-access APIs) are read from the
environment, then from `~/.claude/api_keys.env`.

### `upload-public`

Uploads a screenshot, image, video or any other file to your own Cloudflare R2 bucket and
prints a public URL plus a ready-to-paste markdown snippet — for pasting a screenshot into
a GitHub issue or PR, or anywhere else that cannot read a local path. Takes the macOS
clipboard image directly with `--clipboard`. Object keys carry a content hash, so the same
file keeps the same URL.

`--gif` converts a screen recording to an animated GIF before uploading, because GitHub's
`media-src` policy lists only GitHub's own hosts: an externally hosted `.mp4` renders as a
player that never loads, while a GIF goes through GitHub's camo image proxy and animates.

**Setup:** needs the `aws` CLI, and `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`,
`R2_ENDPOINT`, `R2_PUBLIC_BUCKET` and `R2_PUBLIC_BASE` in `~/.claude/api_keys.env`. Create
the bucket with `wrangler r2 bucket create <name>` and `wrangler r2 bucket dev-url enable
<name>`, which prints the public base. R2's free tier is 10 GB with no egress charge. The
bucket is public: anything uploaded is readable by anyone with the URL.

### `t3-launch`

Starts a new top-level conversation in a T3 project using native tools in the connected
environment. Includes a small Node protocol-2 transport for remote servers such as the
box when native tools cannot target them. Remote launches retain a saved request to
support inspection and safe recovery after connection failures.

Symlink `t3-launch` into `~/.claude/skills/` or `~/.codex/skills/`.

### `gh-pr-media`

Puts screenshots and videos into GitHub PRs, issues and comments with `gh --attach`
(gh 2.101+). The files are uploaded to GitHub's own attachment storage, as with
drag-and-drop in the web editor. `--attach` needs write access to the repository. Without
it, for example on a PR from a fork, the skill falls back to an orphan branch on your fork.

Symlink `gh-pr-media` into `~/.claude/skills/` or `~/.codex/skills/`.

### `handoff`

Writes a handoff document summarising the current conversation, so a fresh agent can
continue the work. Saved as a `scratch_handoff_*` file in the workspace root. Invoked
explicitly with `/handoff`.

### `gdoc-comments`

Turns `<!-- COMMENT/TODO/DISCUSSION -->` blocks in a local markdown file into anchored
Google Docs comments. The main route writes a .docx with Word comments, which Google Docs
keeps anchored on upload; the Drive API cannot anchor comments itself. A macOS browser
automation fallback covers existing Google Docs.

### PR and code review skills from tstack

Adapted from [t3dotgg/tstack](https://github.com/t3dotgg/tstack) at
[`1085050`](https://github.com/t3dotgg/tstack/tree/1085050f3baed1ac724caa4a8166145fb2ac88af).
Each imported skill retains Theo Browne's MIT licence in its own `LICENSE` file.

- `sol-loop`: bounded code review with GPT Sol 6.2 through the Codex CLI.
- `babysit-pr`: monitor CI and review findings, using T3's native watcher when
  available and the bundled `pr-wait` helper elsewhere.
- `full-stop`: implement, prove, review, file, and monitor a PR, leaving it unmerged.
  Keeps the upstream trigger, including emphatic “Full stop.” wording.
- `full-send`: the same complete workflow through an authorized merge. Keeps the
  upstream “full send” trigger.
- `council`: three independent reviewers: Astra 6.3 (`codex`), Opus 5.6 (`claude`),
  and Gemini Neon High (`agy`). They run as T3 delegates inside T3 and through
  their own CLIs elsewhere; never OpenCode or OpenRouter. Defaults to at most
  three rounds.
- `file-pr` and `leaving-pr-comments`: dependencies for filing PRs and writing
  attributed comments. Posting still requires authorization for the task.

Local changes pin the review models and routes, bound council rounds, preserve
important research-integrity findings in sol-loop, register PRs with T3, and retain
unresolved review comments across pushes. The watcher documents the no-bot and
no-CI cases. `modernize` and `takeover` are not included.

Symlink these directories into both `~/.codex/skills/` and `~/.claude/skills/`.
Install the seven together: `full-stop` uses `full-send`, which uses `sol-loop`,
`file-pr`, and `babysit-pr`; the PR skills use `leaving-pr-comments`.

## Licence

MIT.
