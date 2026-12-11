---
name: html-comments
description: >-
  Add a comment and suggested-edit layer to a static HTML page. Use local mode
  for one reviewer's private markup in the browser, or shared mode for several
  reviewers and persistent comments. For publishing to others see deploy-html;
  for reading shared comments back see review-comments.
---

# HTML Comments — reviewer comments + suggested edits on static HTML

A self-contained overlay (`assets/html-comments.js` + `assets/html-comments.css`, no
dependencies) that lets readers select text, leave threaded comments or suggested edits,
resolve/reopen threads, and see everyone else's comments. Storage is a Google Apps Script
endpoint of your own (source + deploy recipe in `apps_script/`), configured in
`~/.claude/html-comments.config.json`.

## Local-only mode: one reader, no shared endpoint

When one reviewer marks up one document once, skip the slug and the Apps Script endpoint:

```sh
~/.claude/skills/html-comments/bin/local-comments.py proposal.html
```

That writes `proposal.commentable.html` with the overlay and its stylesheet inlined, so the
result is one self-contained file that works from disk, an attachment, or any host. It is
the same overlay as the shared mode, with `endpoint: "local"`: records go to the browser's
localStorage instead of the network, keyed by project name, so they survive reloads and
closing the tab. A **Clear** button next to the copy button wipes them for a fresh round. The reviewer selects text, picks Comment or Suggest, and presses **Copy review
for Claude** to hand the whole set back as text. The name field is hidden and seeded, since
there is only one reviewer.

Because the anchoring is the shared mode's, every exported comment carries the quote plus
the text either side of it, so a one-word selection is still locatable in the source.

`--project` overrides the storage key, which otherwise comes from the filename. No shared
slug check is involved; use a distinct key for each document in the same browser.

Reach for the shared endpoint below instead when several people comment on the same page,
when threads have to survive the tab, or when the comments need reading back without the
reviewer pasting them.

`bin/test-local-comments.py` drives local mode, Edit mode and double-click editing included, through 42 cases in
headless Chrome and exits non-zero on any failure. Run it after touching
`assets/html-comments.js`.

## ⚠️ FIRST: choose a unique `data-project` slug

The whole system keys on one string: the project slug. It names the Google Sheet **tab**
every comment on the page reads from and writes to. **The single most important step in
this skill is giving each distinct document its own slug.**

- **Reusing a slug across two different documents** (or forgetting to change the
  `UNIQUE-PROJECT-SLUG` placeholder) points both pages at the *same* tab. Each page then
  tries to anchor the other page's comments into text that doesn't exist there, so comments
  render as orphans, land on the wrong passage, or vanish. This is not recoverable by editing; it corrupts the shared
  log.

## Check the slug before embedding it — always

```sh
~/.claude/skills/html-comments/bin/check-slug.sh <slug>
```

Exit 0 means free, exit 3 means another document already owns it, exit 1 means the check
could not be made — treat that as unsafe too, and do not embed the slug.

Run it whenever you put a slug into a page by hand: a Quarto `comments-include.html`, a
GitHub Pages report, any page not published through `deploy-html`. That skill runs this same
script itself under `--comments`, so a page deployed with the layer is already covered.

**Reserve the slug in the same step**, so a second document cannot take the name in the
window before this page receives its first comment:

```sh
~/.claude/skills/html-comments/bin/check-slug.sh <slug> --claim <page-url>
```

Flags:

- `--claim <url>` — records the slug in the `_slugs` registry against that URL. Re-running
  for the same URL is fine; the registry, not the response, decides who holds it.
- `--allow-existing-at <url>` — a slug already held is fine when the page at that URL *is*
  the document holding it. This is how a redeploy of a revised version passes.
- `--force` — skips the check. Only when you know the slug is that same document.
- `--release` — drops a reservation, freeing the name. Needs `adminToken` in the config, and
  refuses any slug that already has comments: that reservation is what stops a second
  document being pointed at existing feedback. Use it after tearing down a page nobody
  commented on.

A slug counts as taken if the registry holds it **or** comments already exist under it. The
registry is what covers a page that is live but not yet commented on — a tab appears only on
the first write, so the tab list alone would call that slug free.

Rules:
1. **One slug ↔ one document.** Never reuse a slug for different content. Derive it from the
   document (e.g. `zcurve-predictive-accuracy`), not from a generic word like `report` or
   `draft`.
2. **New version you want reviewed separately → new slug** (e.g. append `-v2`). Comments do
   not migrate between slugs.
3. **Stick to `[a-z0-9-]` and ≤90 chars.** The endpoint sanitises `\ / ? * [ ] :` out of
   tab names on write; this can lead to clashes, so avoid.
4. **Deploying a second report? It needs its own slug AND its own deploy target/domain.**
   Confirm you are not overwriting an existing deployment or an existing tab.
5. **State the chosen slug to the user** before putting it in a page, and run
   `bin/check-slug.sh` on it.

## Config

Two URLs live in `~/.claude/html-comments.config.json`: `endpoint` (the Apps Script collect
endpoint) and `assetBase` (the host serving the overlay files). **Read them from that file
and substitute them wherever this document writes `<ENDPOINT>` or `<ASSET-BASE>`.**

If the file is missing, stop and ask the user to create it — never guess a URL, and never
move the file into the skill folder (the endpoint is unauthenticated write access to their
sheet). `README.md` covers first-time setup.

## One canonical copy — never copy the assets into a project

`assets/` here is the source of truth, published to `<ASSET-BASE>` by `bin/publish.sh`.
Every page loads the overlay from that URL, so a fix ships to all reports at once.

Workflow for a change: edit `assets/`, bump `HC_VERSION`, run `bin/publish.sh`. Check what a page is running with `window.__hcVersion` in
its console.

## Enable on a page

The deploy-html skill does this for you when it deploys with `--comments`. Do it by hand for Quarto (see below),
for a page opened locally from disk, or when the page is published somewhere else.

Add before `</body>`, **replacing `UNIQUE-PROJECT-SLUG` with a slug you have just run
`bin/check-slug.sh` on**:

```html
<script>
(function () {
  window.HC_CONFIG = {
    endpoint: '<ENDPOINT>',
    project: 'UNIQUE-PROJECT-SLUG'
  };
  var BASE = '<ASSET-BASE>';
  var link = document.createElement('link');
  link.rel = 'stylesheet'; link.href = BASE + 'html-comments.css';
  document.head.appendChild(link);
  var s = document.createElement('script');
  s.src = BASE + 'html-comments.js';
  document.head.appendChild(s);
})();
</script>
```

Keep the snippet in this form. A plain `<script src>` tag gets inlined by pandoc's
`embed-resources: true`, freezing a copy of the overlay into that rendered HTML so the page
never picks up later fixes; a URL inside a JS string is invisible to it.

For **Quarto**: put the snippet in a `comments-include.html` next to the .qmd and add
`include-after-body: comments-include.html` to the HTML format. Re-rendering keeps the
layer. Note that a `comments-include.html` copied from another project will carry that
project's slug — change it.

### What reviewers see

A floating button bottom-right (badge = open-thread count) opens the sidebar; selecting text
offers 💬 Comment or ✏️ Suggest. Hovering a paragraph, list item, heading or table cell shows a
small 💬 in its margin; clicking it comments on the whole block without selecting anything
(not offered in Edit mode). A double-right-click alternative was rejected: the first right-click
opens the browser's context menu, which swallows the second. Threads can be replied to, resolved and reopened, and
whoever posted a comment or reply can edit or delete it. Posting requires a name, remembered
in that browser.

### Edit mode: type into the page, get tracked changes

The ✏️ button next to 💬 switches Edit mode on. Paragraphs, list items, headings, table
cells and captions become editable, and the reviewer types as in a word processor. When a
block loses focus (click elsewhere, Enter, switching Edit mode off), its text is diffed word
by word against the original and every change becomes an ordinary `suggestion` record, the
same as one made with ✏️ Suggest, tagged `via: "edit"` in the note. The block then goes back
to its original DOM and shows the changes as tracked changes. Escape abandons the block's
edit. The page's own text never changes, so a reload shows the same tracked changes from the
stored records, and sidebar, export, offline queue and review-comments work as for any
suggestion. Edit mode works in local and shared mode; in shared mode it needs a name first.

- **Pure insertion**: the quote is the word before the insertion (or after it, at the start
  of a block), and the replacement repeats that word: `"two"` → `"two and a half"`.
- **Editing again**: the reviewer edits the block's original text with their own Edit-mode
  suggestions applied. A change on the same words as an existing one updates it with an
  `edit` record. A suggestion whose words are no longer changed that way is deleted, or, if
  it has replies, resolved with a "superseded" reply. Typing the original back therefore
  withdraws a suggestion.
- **Other suggestions** (other reviewers', or made with ✏️ Suggest) stay visible but are not
  applied to the editable text.
- **While Edit mode is on**, selecting text does not offer 💬/✏️ and clicking a highlight
  places the caret; switch Edit mode off to comment or open threads from the page.
- **Double-click to edit one block** without switching Edit mode on: double-clicking a
  paragraph, list item, heading or table cell makes just that block editable, with the caret
  where the reviewer clicked. It then behaves exactly like a block in Edit mode (Enter or
  clicking away commits, Escape abandons) and stops being editable afterwards. Links, form
  controls and the overlay are excluded. Because a double-click now edits, comment on a single
  word by drag-selecting it.

Authorship is the name in the browser, so anyone typing the same name can edit or delete
that person's records.

There is no auth and the endpoint is public-by-URL: keep sensitive content off any page
carrying the layer, and treat names as claims, not identities.

## Working offline

Reviewers can work offline: the overlay caches the log and queues new records in
localStorage, retrying when the network returns. One precondition — **the page must have
been opened while online**, because the overlay itself loads from `<ASSET-BASE>`, so tell
reviewers to leave the tab open rather than reloading on a plane. `README.md` has the
mechanics.

## Reading the comments back

Everything after the reviewing — reading the log, reporting what reviewers said, locating
each item in the source, applying suggestions, replying to and resolving threads — is the
**review-comments** skill.

## Debug hooks

`window.__hcVersion` exposes the running version and `window.__hcState()` internal state
(including `editMode` and `editing`).
`window.__hcInjectRows(rows)` renders fake rows through the real pipeline — but a later
server refresh replaces them; to keep injected rows put, pass them as `debugRows` in
`HC_CONFIG` instead, which also skips the server read. A missing/old backend or a
misconfigured page shows a banner instead of failing silently (offline, server-error, and
config errors have distinct messages). See "Working offline" above for how failed POSTs
are queued and retried.
