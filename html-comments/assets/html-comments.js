/* html-comments.js
 * Self-contained, dependency-free comment/suggestion overlay for static HTML
 * pages (e.g. Quarto reports on static hosts). Single IIFE, no build step.
 *
 * Backend: a Google Apps Script web app.
 *   WRITE: POST (text/plain) {project,itemId,vote,note,voter,session} -> {ok:true}
 *   READ : GET  ?action=rows&project=<p> -> {ok:true,rows:[...]}  (append-only log)
 *
 * All application data is stored in the `note` field as a JSON string; `vote`
 * is used as the record type (comment|suggestion|reply|edit|resolve|reopen|delete).
 */
(function () {
  'use strict';

  var HC_VERSION = '2026-12-11.1';

  // Loading the overlay twice (e.g. a page that both inlines the script and
  // loads it from the asset host) would produce two sidebars, two toolbars and
  // duplicated posts. First one wins.
  if (window.__hcVersion) {
    console.warn('[html-comments] already loaded (version ' + window.__hcVersion +
      '); ignoring this duplicate inclusion.');
    return;
  }

  /* ------------------------------------------------------------------ *
   * 0. Config capture (currentScript is only valid at top-level exec)  *
   * ------------------------------------------------------------------ */
  // Config comes from the script tag's data-* attributes, or from a
  // window.HC_CONFIG object when the loader injects the script dynamically
  // (which is how pages avoid having a frozen copy inlined into them).
  var SCRIPT = document.currentScript;
  var CFG = (SCRIPT && SCRIPT.dataset && SCRIPT.dataset.project)
    ? SCRIPT.dataset
    : (window.HC_CONFIG || (SCRIPT ? SCRIPT.dataset : {}));
  var ENDPOINT = (CFG.endpoint || '').trim();
  // "local" keeps every record in this tab instead of a shared endpoint: one
  // reviewer, one pass, nothing published. See "Throwaway mode" in SKILL.md.
  var LOCAL = ENDPOINT === 'local';
  var PROJECT = (CFG.project || '').trim();
  var DEBUG_ROWS = CFG.debugRows || ''; // optional inline test rows (JSON)

  var VIA_DATASET = !!(SCRIPT && SCRIPT.dataset && SCRIPT.dataset.project);

  // A misconfigured overlay used to fail silently in the console, which reads to
  // the author exactly like "the comment system is broken". Say what is wrong,
  // on the page, naming the config path actually in use.
  function configError(msg) {
    console.error('[html-comments] ' + msg);
    function paint() {
      var b = document.createElement('div');
      b.className = 'hc-config-error';
      b.textContent = 'html-comments: ' + msg;
      // Inline the essentials: the stylesheet may not be loaded either.
      b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;' +
        'background:#b91c1c;color:#fff;padding:8px 14px;font:13px/1.4 system-ui,sans-serif;' +
        'text-align:center';
      if (document.body) document.body.appendChild(b);
    }
    if (document.body) paint();
    else document.addEventListener('DOMContentLoaded', paint);
  }

  var WHERE = VIA_DATASET
    ? 'the data-endpoint/data-project attributes on the script tag'
    : 'window.HC_CONFIG';

  if (!ENDPOINT || !PROJECT) {
    configError('missing ' + (!ENDPOINT && !PROJECT ? 'endpoint and project' :
      (!ENDPOINT ? 'endpoint' : 'project')) + ' in ' + WHERE + '; overlay disabled.');
    return;
  }
  if (PROJECT === 'UNIQUE-PROJECT-SLUG') {
    configError('replace the UNIQUE-PROJECT-SLUG placeholder with a real project slug in ' +
      WHERE + '; overlay disabled.');
    return;
  }
  if (!LOCAL && !/^https?:\/\//.test(ENDPOINT)) {
    configError('endpoint must be a full http(s) URL (got "' + ENDPOINT + '") in ' +
      WHERE + '; overlay disabled.');
    return;
  }

  var LS = {
    name: 'hc-name',
    // Per-browser, not per-project: it is a reading preference, not document state.
    push: 'hc-push',
    outbox: 'hc-outbox-' + PROJECT,
    cache: 'hc-cache-' + PROJECT,
    showSug: 'hc-showsug-' + PROJECT,
    drafts: 'hc-drafts-' + PROJECT
  };

  // Local mode has exactly one reviewer, so asking who they are is pure
  // friction. Seed a name, and the composer hides the field.
  if (LOCAL) {
    try {
      if (!localStorage.getItem(LS.name)) localStorage.setItem(LS.name, 'Reviewer');
    } catch (e) { /* private window: the composer falls back to asking */ }
  }

  /* ------------------------------------------------------------------ *
   * 1. Small utilities                                                 *
   * ------------------------------------------------------------------ */
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function el(tag, props, kids) {
    var n = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (k) {
        if (k === 'class') n.className = props[k];
        else if (k === 'text') n.textContent = props[k];
        else if (k === 'html') n.innerHTML = props[k]; // only used with pre-escaped strings
        else if (k.slice(0, 2) === 'on' && typeof props[k] === 'function') n.addEventListener(k.slice(2), props[k]);
        else if (k === 'dataset') Object.keys(props[k]).forEach(function (d) { n.dataset[d] = props[k][d]; });
        else if (props[k] != null) n.setAttribute(k, props[k]);
      });
    }
    (kids || []).forEach(function (c) {
      if (c == null) return;
      n.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    });
    return n;
  }

  function genId() {
    return 'hc-' + Date.now().toString(36) + '-' +
      Math.random().toString(36).slice(2, 6);
  }

  // Storage access itself can throw (blocked cookies, some file:// setups,
  // private modes). Every read/write goes through these so a browser that
  // refuses storage costs the reviewer durability, not the whole overlay.
  function safeGet(store, key) {
    try {
      var s = window[store];
      return s ? s.getItem(key) : null;
    } catch (e) { return null; }
  }
  function safeSet(store, key, value) {
    try {
      var s = window[store];
      if (!s) return false;
      s.setItem(key, value);
      return true;
    } catch (e) {
      if (e && /quota/i.test(String(e.name || '') + String(e.message || ''))) {
        console.warn('[html-comments] storage full; ' + key + ' not saved:', e);
        showStorageNote('Local storage is full — offline copies may not be saved.');
      }
      return false;
    }
  }
  function safeRemove(store, key) {
    try {
      var s = window[store];
      if (s) s.removeItem(key);
    } catch (e) {}
  }

  function nowSession() {
    var s = safeGet('sessionStorage', 'hc-session');
    if (!s) { s = genId(); safeSet('sessionStorage', 'hc-session', s); }
    return s;
  }
  var SESSION = nowSession();

  function relTime(iso) {
    var t = Date.parse(iso);
    if (isNaN(t)) return '';
    var d = Math.round((Date.now() - t) / 1000);
    if (d < 45) return 'just now';
    if (d < 90) return 'a minute ago';
    var m = Math.round(d / 60);
    if (m < 45) return m + ' min ago';
    var h = Math.round(m / 60);
    if (h < 24) return h + (h === 1 ? ' hour ago' : ' hours ago');
    var days = Math.round(h / 24);
    if (days < 30) return days + (days === 1 ? ' day ago' : ' days ago');
    var mo = Math.round(days / 30);
    if (mo < 12) return mo + (mo === 1 ? ' month ago' : ' months ago');
    return Math.round(mo / 12) + ' yr ago';
  }

  function truncate(s, n) {
    s = String(s || '').replace(/\s+/g, ' ').trim();
    return s.length > n ? s.slice(0, n - 1) + '…' : s;
  }

  function getName() { return safeGet('localStorage', LS.name) || ''; }
  function setName(v) {
    if (v) safeSet('localStorage', LS.name, v);
    else safeRemove('localStorage', LS.name);
  }

  // Unsubmitted reply drafts, keyed by thread id, so a re-render (or a stray
  // Resolve click, or closing the tab) never silently eats typed text.
  function readDrafts() {
    try { return JSON.parse(safeGet('localStorage', LS.drafts) || '{}'); }
    catch (e) { return {}; }
  }
  function getDraft(threadId) { return readDrafts()[threadId] || ''; }
  function setDraft(threadId, text) {
    var d = readDrafts();
    if (text) d[threadId] = text; else delete d[threadId];
    safeSet('localStorage', LS.drafts, JSON.stringify(d));
  }

  /* ------------------------------------------------------------------ *
   * 2. Networking + outbox (fire-and-forget with retry)               *
   * ------------------------------------------------------------------ */
  // Offline durability rests on two localStorage stores:
  //   outbox — records written here but not yet accepted by the server
  //   cache  — the last successful server read
  // The rendered log is always cache + outbox, so a reviewer working with no
  // network (on a plane, say) still sees the document's existing comments and
  // everything they add, across reloads, until the queue drains.
  function readOutbox() {
    try { return JSON.parse(safeGet('localStorage', LS.outbox) || '[]'); }
    catch (e) { return []; }
  }
  function writeOutbox(arr) {
    safeSet('localStorage', LS.outbox, JSON.stringify(arr));
    renderPending();
  }

  function readCache() {
    try { return JSON.parse(safeGet('localStorage', LS.cache) || '[]'); }
    catch (e) { return []; }
  }
  function writeCache(rows) {
    safeSet('localStorage', LS.cache, JSON.stringify(rows || []));
  }

  // The visible log: server rows plus anything still queued. itemIds are unique
  // per record, so deduping on them also absorbs a replayed post whose response
  // was lost (the server has the row; our outbox copy is the same record).
  function composeRows(serverRows) {
    var seen = {}, out = [];
    (serverRows || []).concat(readOutbox()).forEach(function (row) {
      if (!row || !row.itemId || seen[row.itemId]) return;
      seen[row.itemId] = true;
      out.push(row);
    });
    return out.sort(function (a, b) { return Date.parse(a.ts) - Date.parse(b.ts); });
  }

  var NET_TIMEOUT = 20000;   // ms; a hung request must not wedge refresh forever
  var FLUSH_SPACING = 1000;  // ms between queued posts (the endpoint rate-limits bursts)
  var KEEPALIVE_CAP = 60000; // chars; keepalive fetches are capped near 64KB

  // fetch + JSON parse under one abort timeout. The parse has to be inside the
  // timed window: a server that sends headers and then stalls on the body would
  // otherwise leave r.json() hanging forever, and with it the refreshing flag.
  function fetchJSON(url, opts) {
    var ctl = null;
    try { ctl = new AbortController(); } catch (e) {}
    if (ctl) opts.signal = ctl.signal;
    var timer = setTimeout(function () {
      if (ctl) try { ctl.abort(); } catch (e) {}
    }, NET_TIMEOUT);
    function clear(v) { clearTimeout(timer); return v; }
    function rethrow(e) { clearTimeout(timer); throw e; }
    return fetch(url, opts)
      .then(function (r) { return r.json(); })
      .then(clear, rethrow);
  }

  function rawPost(payload) {
    var body = JSON.stringify(payload);
    var opts = {
      method: 'POST',
      headers: { 'Content-Type': 'text/plain;charset=utf-8' },
      body: body
    };
    // keepalive lets a post survive the page being closed, but browsers cap such
    // bodies near 64KB and throw outright above it — a long suggestion would
    // then fail before it ever left.
    if (body.length < KEEPALIVE_CAP) opts.keepalive = true;
    return fetchJSON(ENDPOINT, opts);
  }

  // Persist before sending so a reload or an overlapping read cannot discard
  // the optimistic change. Only a server read containing its itemId retires it;
  // a POST acknowledgement alone does not make an older GET safe to render.
  var posting = {}; // in-flight or acknowledged writes awaiting read-back
  function postRecord(payload) {
    if (!LOCAL) {
      var box = readOutbox();
      if (!box.some(function (p) { return p.itemId === payload.itemId; })) box.push(payload);
      writeOutbox(box);
    }
    posting[payload.itemId] = true;
    return rawPost(payload).then(function (res) {
      if (!res || res.ok !== true) throw new Error('server rejected');
      return res;
    }).catch(function (err) {
      delete posting[payload.itemId];
      console.warn('[html-comments] POST failed, queued in outbox:', err);
      return { ok: false, queued: true };
    });
  }

  function flushOutbox() {
    var box = readOutbox().filter(function (p) { return !posting[p.itemId]; });
    if (!box.length) return Promise.resolve(0);
    var sent = [];
    return box.reduce(function (chain, payload, i) {
      return chain.then(function () {
        // Space the replay out: the endpoint rate-limits bursts, and a queue
        // fired all at once comes back rejected and re-queues itself.
        return i === 0 ? null : new Promise(function (r) { setTimeout(r, FLUSH_SPACING); });
      }).then(function () {
        return rawPost(payload).then(function (res) {
          if (res && res.ok === true && payload.itemId) {
            sent.push(payload.itemId);
            posting[payload.itemId] = true;
          }
        }).catch(function () {});
      });
    }, Promise.resolve()).then(function () {
      // Keep acknowledged writes until fetchRows observes them, including if
      // the next read fails or was already in flight when the write arrived.
      return sent.length;
    });
  }

  // A read is answered with a 302 to a one-time Google URL that intermittently
  // 404s, so a single failure says nothing about the backend. Retry before
  // concluding it is unreachable — one bad roll of the dice used to put the
  // "server unreachable" banner on a perfectly healthy page.
  var ROWS_READ_TRIES = 3;
  var ROWS_RETRY_MS = 1500;

  function fetchRows(attempt) {
    attempt = attempt || 1;
    var url = ENDPOINT + (ENDPOINT.indexOf('?') >= 0 ? '&' : '?') +
      'action=rows&project=' + encodeURIComponent(PROJECT) +
      '&_hc=' + encodeURIComponent(genId());
    // Apps Script redirects to a response URL. Reusing a cached redirect can
    // return an old log after a successful deletion. Bypass both cache layers.
    return fetchJSON(url, { method: 'GET', cache: 'no-store' }).catch(function (err) {
      if (attempt >= ROWS_READ_TRIES) throw err;
      return new Promise(function (resolve) {
        setTimeout(function () { resolve(fetchRows(attempt + 1)); }, ROWS_RETRY_MS * attempt);
      });
    });
  }

  /* ------------------------------------------------------------------ *
   * 2b. Local transport: the same append-only log, kept in this browser. *
   * ------------------------------------------------------------------ */

  // localStorage, keyed by project, so the log outlives the tab and comes
  // back when the same file is opened again in this browser.
  var LOCAL_KEY = 'hc-local-' + PROJECT;

  function localLog() {
    try { return JSON.parse(localStorage.getItem(LOCAL_KEY) || '[]'); }
    catch (e) { return []; }
  }

  function localAppend(row) {
    var log = localLog();
    log.push(row);
    try { localStorage.setItem(LOCAL_KEY, JSON.stringify(log)); }
    catch (e) { /* a private window can refuse; the tab still works */ }
  }

  function localClear() {
    try { localStorage.removeItem(LOCAL_KEY); } catch (e) {}
    ROWS.length = 0;
    renderAll(true);
  }

  if (LOCAL) {
    rawPost = function (payload) {
      localAppend(payload);
      return Promise.resolve({ ok: true });
    };
    fetchRows = function () {
      return Promise.resolve({ ok: true, rows: localLog() });
    };
  }

  // What the reviewer hands back. Every entry carries the anchor's own context,
  // so a one-word quote is still locatable in the source.
  function localMarkdown() {
    var out = ['Review of ' + (document.title || 'this page'), ''];
    var n = 0;
    buildThreads(localLog()).forEach(function (t) {
      n++;
      var a = t.root.note.anchor || {};
      var suggestion = t.kind === 'suggestion';
      out.push('### ' + n + '. ' + (suggestion ? 'Suggested edit' : 'Comment'));
      out.push('Anchor: "' + (a.quote || '') + '"');
      var pre = (a.prefix || '').slice(-60), suf = (a.suffix || '').slice(0, 60);
      if (pre || suf) {
        out.push('Context: ...' + pre + '[[' + (a.quote || '') + ']]' + suf + '...');
      }
      if (suggestion) out.push('Replace with: "' + (t.root.note.replacement || '') + '"');
      if (t.root.note.text) out.push((suggestion ? 'Note: ' : '') + t.root.note.text);
      t.replies.forEach(function (r) { if (r.note.text) out.push('Reply: ' + r.note.text); });
      out.push('');
    });
    if (!n) out.push('(no comments)');
    return out.join('\n');
  }

  // Two buttons, bottom left, clear of the comment rail on the right:
  // copy the review out, or wipe the stored log to start a fresh round.
  function mountExport() {
    // One flex row, so the buttons never overlap whatever width the font gives them.
    var bar = document.createElement('div');
    bar.className = 'hc-ui hc-local-bar';
    bar.style.cssText = 'position:fixed;bottom:14px;left:14px;z-index:2147483000;display:flex;gap:8px';
    var pill = 'border-radius:999px;' +
      'padding:9px 16px;font:14px system-ui,-apple-system,sans-serif;cursor:pointer;' +
      'box-shadow:0 6px 20px rgba(0,0,0,.22)';
    var clr = document.createElement('button');
    clr.type = 'button';
    clr.className = 'hc-clear';
    clr.textContent = 'Clear';
    clr.title = 'Delete every stored comment on this page';
    clr.style.cssText = pill + ';border:1px solid #12181b;background:#fff;color:#12181b';
    clr.addEventListener('click', function () {
      if (clr.textContent === 'Clear') {
        clr.textContent = 'Really clear?';
        setTimeout(function () { clr.textContent = 'Clear'; }, 2500);
        return;
      }
      localClear();
      clr.textContent = 'Clear';
    });

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'hc-export';
    btn.textContent = 'Copy review for Claude';
    btn.style.cssText = pill + ';border:1px solid #12181b;background:#12181b;color:#fff';
    btn.addEventListener('click', function () {
      var text = localMarkdown();
      function done() {
        btn.textContent = 'Copied';
        setTimeout(function () { btn.textContent = 'Copy review for Claude'; }, 1400);
      }
      function fallback() {
        // file:// is not a secure context, so the clipboard API is unavailable
        var box = document.createElement('textarea');
        box.value = text;
        box.style.cssText = 'position:fixed;opacity:0';
        document.body.appendChild(box);
        box.select();
        try { document.execCommand('copy'); done(); }
        catch (e) { window.prompt('Copy the review:', text); }
        box.remove();
      }
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(done, fallback);
      } else { fallback(); }
    });
    bar.appendChild(btn);
    bar.appendChild(clr);
    document.body.appendChild(bar);
  }

  /* ------------------------------------------------------------------ *
   * 3. Text index: concatenate a container's text nodes with a map     *
   *    back to (node, offset). Skips script/style and overlay UI so    *
   *    matching always runs against clean, original page text.         *
   * ------------------------------------------------------------------ */
  function isSkippable(node) {
    var p = node.parentNode;
    while (p && p.nodeType === 1) {
      var tag = p.tagName;
      if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') return true;
      if (p.classList && (p.classList.contains('hc-ins') || p.classList.contains('hc-ui'))) return true;
      if (p.id === 'hc-root') return true;
      p = p.parentNode;
    }
    return false;
  }

  // Block-level elements whose boundaries get a '\n' in the index. Without one,
  // `<td>A</td><td>B</td>` reads as "AB" and a selection crossing the boundary
  // yields a quote that exists nowhere in the document. This list is
  // deliberately separate from BLOCK_TAGS (which picks the anchor's block
  // element and must not include generic containers).
  var SEP_TAGS = /^(P|LI|TD|TH|DD|DT|BLOCKQUOTE|FIGCAPTION|CAPTION|PRE|H1|H2|H3|H4|H5|H6|DIV|SECTION|ARTICLE)$/;

  function sepBlockOf(node) {
    var e = node.parentNode;
    while (e && e.nodeType === 1) {
      if (SEP_TAGS.test(e.tagName)) return e;
      e = e.parentNode;
    }
    return null;
  }

  function buildIndex(container) {
    var walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
      acceptNode: function (n) {
        if (isSkippable(n)) return NodeFilter.FILTER_REJECT;
        return n.nodeValue.length ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      }
    });
    var segs = [], text = '', node, prevBlock = null, first = true;
    while ((node = walker.nextNode())) {
      var blk = sepBlockOf(node);
      if (!first && blk !== prevBlock) text += '\n';
      first = false;
      prevBlock = blk;
      segs.push({ node: node, start: text.length, end: text.length + node.nodeValue.length });
      text += node.nodeValue;
    }
    return { text: text, segs: segs };
  }

  // Map a character offset in the concatenated text to (node, offset).
  function locate(index, charPos) {
    var segs = index.segs;
    for (var i = 0; i < segs.length; i++) {
      if (charPos >= segs[i].start && charPos <= segs[i].end) {
        return { node: segs[i].node, offset: charPos - segs[i].start };
      }
    }
    return null;
  }

  /* ------------------------------------------------------------------ *
   * 4. Anchoring: create anchors from a selection, re-find them later  *
   * ------------------------------------------------------------------ */
  // Context stored with every anchor. This is not only used to disambiguate
  // re-attachment in the browser: an agent applying suggestions back to the
  // source needs enough context to place a one-word change ("a" -> "the")
  // unambiguously, so store generously.
  var CTX = 120;       // chars of prefix/suffix
  var BLOCK_CAP = 700; // chars of the surrounding block element's text

  // Real text blocks. Generic containers are deliberately absent: a selection
  // spanning two paragraphs would otherwise capture a whole section as its
  // "block". They are used only as a fallback when nothing better exists.
  var BLOCK_TAGS = /^(P|LI|TD|TH|DD|DT|BLOCKQUOTE|FIGCAPTION|CAPTION|PRE|H1|H2|H3|H4|H5|H6)$/;
  var BLOCK_FALLBACK_TAGS = /^(DIV|SECTION|ARTICLE|BODY)$/;

  function nearestBlockEl(node) {
    var e = node.nodeType === 1 ? node : node.parentNode;
    var fallback = null;
    while (e && e.nodeType === 1) {
      if (BLOCK_TAGS.test(e.tagName)) return e;
      if (!fallback && BLOCK_FALLBACK_TAGS.test(e.tagName)) fallback = e;
      e = e.parentNode;
    }
    return fallback;
  }

  function collapse(s) { return String(s || '').replace(/\s+/g, ' ').trim(); }

  // The block's text, windowed around the quote rather than truncated at the
  // head. A quote past char 700 used to be absent from its own block field,
  // which silently breaks source-matching downstream.
  function blockWindowText(blockEl, range) {
    if (!blockEl) return '';
    // Index text, not textContent: an agent matching this block against the
    // source file must not be handed a suggestion's replacement text spliced
    // into the middle of the document's own words.
    var idx = buildIndex(blockEl);
    var raw = idx.text;
    if (raw.length <= BLOCK_CAP) return collapse(raw);
    var s = boundaryPos(idx, range.startContainer, range.startOffset, true);
    var e = boundaryPos(idx, range.endContainer, range.endOffset, false);
    if (s == null || e == null || e < s) { s = 0; e = 0; }
    var qlen = e - s, from, to;
    if (qlen >= BLOCK_CAP) {
      // Quote longer than the cap: no window can hold it. Start at the quote.
      from = s;
      to = Math.min(raw.length, s + BLOCK_CAP);
    } else {
      var pad = Math.floor((BLOCK_CAP - qlen) / 2);
      from = Math.max(0, s - pad);
      to = Math.min(raw.length, from + BLOCK_CAP);
      from = Math.max(0, to - BLOCK_CAP);
    }
    var out = collapse(raw.slice(from, to));
    if (from > 0) out = '…' + out;
    if (to < raw.length) out = out + '…';
    return out;
  }

  // The heading chain in scope at a block: nearest preceding h1, then the
  // nearest h2 after it, and so on down to the block's own level.
  function headingChain(blockEl) {
    var chain = [];
    if (!blockEl || !blockEl.compareDocumentPosition) return chain;
    var hs = document.querySelectorAll('h1,h2,h3,h4,h5,h6');
    var before = [];
    for (var i = 0; i < hs.length; i++) {
      var h = hs[i];
      if (h.closest && h.closest('#hc-root')) continue;
      if (h === blockEl ||
        (blockEl.compareDocumentPosition(h) & Node.DOCUMENT_POSITION_PRECEDING)) before.push(h);
    }
    var level = 7;
    for (var j = before.length - 1; j >= 0; j--) {
      var lv = parseInt(before[j].tagName.charAt(1), 10);
      if (lv < level) {
        chain.push(truncate(buildIndex(before[j]).text, 200));
        level = lv;
        if (lv === 1) break;
      }
    }
    return chain.reverse();
  }

  // Return the nearest id-bearing ancestor as an element, not just its id:
  // ids repeat in generated HTML, and getElementById would hand back the first
  // element with that id — usually the wrong one.
  function nearestIdEl(node) {
    var e = node.nodeType === 1 ? node : node.parentNode;
    while (e && e.nodeType === 1) {
      if (e.id && e.id !== 'hc-root') return { el: e, id: e.id };
      e = e.parentNode;
    }
    return { el: null, id: '' };
  }

  function containerFor(anchor) {
    if (anchor.containerId) {
      var c = document.getElementById(anchor.containerId);
      if (c) return c;
    }
    return document.body;
  }

  // A shown suggestion puts its replacement text on the page in a .hc-ins span.
  // That text is overlay, not document, so the text index ignores it — and a
  // selection touching it has no position in the index at all. Snap such
  // boundaries onto the original text the suggestion replaces, which is what a
  // comment on a suggested edit should anchor to anyway.
  // The range over the original text that this .hc-ins belongs to: the span of
  // its suggestion's marks. The .hc-ins sits directly after the marks, or
  // directly before them for an Edit-mode insertion at the start of a block.
  function insHostRange(insEl) {
    var id = insEl.getAttribute('data-hc-id');
    var entry = id && registry[id];
    var marks = entry && entry.marks;
    var r = document.createRange();
    try {
      if (marks && marks.length) {
        r.setStartBefore(marks[0]);
        r.setEndAfter(marks[marks.length - 1]);
      } else {
        r.selectNode(insEl);
      }
    } catch (e) { return null; }
    return r;
  }

  // Grow a selection so that every suggestion it touches contributes the
  // original text being replaced instead of the inserted replacement. A
  // selection lying wholly inside a replacement then anchors to the text that
  // replacement is proposed for, rather than to nothing.
  function normalizeRangeForAnchor(range) {
    var r;
    try { r = range.cloneRange(); } catch (e) { return range; }
    Array.prototype.forEach.call(document.querySelectorAll('.hc-ins'), function (ins) {
      var hits = false;
      try { hits = range.intersectsNode(ins); } catch (e) {}
      if (!hits) return;
      var hr = insHostRange(ins);
      if (!hr) return;
      try {
        if (r.compareBoundaryPoints(Range.START_TO_START, hr) > 0) r.setStart(hr.startContainer, hr.startOffset);
        if (r.compareBoundaryPoints(Range.END_TO_END, hr) < 0) r.setEnd(hr.endContainer, hr.endOffset);
      } catch (e) {}
    });
    return r;
  }

  // Build an anchor object from the current selection's Range.
  function anchorFromRange(range) {
    range = normalizeRangeForAnchor(range);
    var idNode = range.commonAncestorContainer;
    var found = nearestIdEl(idNode);
    var containerId = found.id;
    var container = found.el || document.body;
    var index = buildIndex(container);
    // Locate the selection's position to derive the quote and prefix/suffix
    // from container text. The quote must come from the index, never from
    // range.toString(): a selection may include a suggestion's inserted
    // replacement text, which no later search of the page can ever find.
    var occ = findOccurrenceOffsets(index, range);
    var bodyIndex = null, bodyOcc = null;
    function ensureBodyIndex() {
      if (!bodyIndex) {
        bodyIndex = container === document.body ? index : buildIndex(document.body);
        bodyOcc = container === document.body ? occ : findOccurrenceOffsets(bodyIndex, range);
      }
      return bodyIndex;
    }
    if (!occ && container !== document.body) {
      // Mapping against the container failed (a boundary outside it, say). The
      // whole-document index is a better answer than range.toString(), which
      // can carry overlay-injected replacement text.
      ensureBodyIndex();
      if (bodyOcc) { container = document.body; containerId = ''; index = bodyIndex; occ = bodyOcc; }
    }
    var quote = occ ? index.text.slice(occ.start, occ.end) : range.toString();
    var prefix = '', suffix = '', nth = null, total = null;
    if (occ && quote) {
      prefix = index.text.slice(Math.max(0, occ.start - CTX), occ.start);
      suffix = index.text.slice(occ.end, occ.end + CTX);
      var all = allOccurrences(index.text, quote);
      total = all.length;
      nth = all.indexOf(occ.start);
      if (nth < 0) nth = null;
    }
    var blockEl = nearestBlockEl(idNode);
    // Where in the document this sits, as a fraction. Survives re-generation of
    // the page better than any id, and lets a reader order orphaned anchors.
    var docPos = null;
    ensureBodyIndex();
    if (bodyOcc && bodyIndex.text.length) {
      docPos = Math.round((bodyOcc.start / bodyIndex.text.length) * 10000) / 10000;
    }
    return {
      quote: quote, prefix: prefix, suffix: suffix, containerId: containerId,
      // Which occurrence of `quote` this is within the container, and the whole
      // sentence/paragraph it sits in — both are for placing short, repeated
      // quotes ("a", "the") in a source file where prefix/suffix alone may not
      // survive markdown/rendering differences.
      nth: nth, total: total,
      block: blockWindowText(blockEl, range),
      blockTag: blockEl ? blockEl.tagName.toLowerCase() : '',
      headings: headingChain(blockEl),
      docPos: docPos
    };
  }

  // Map one range boundary to a char offset in the container index. A boundary
  // that is not itself an indexed text node — it sits on an element (selection
  // ending at a tag boundary) or inside skipped overlay text — is snapped
  // outward to the nearest indexed position rather than abandoned.
  function boundaryPos(index, node, offset, isStart) {
    var segs = index.segs, i;
    for (i = 0; i < segs.length; i++) {
      if (segs[i].node === node) {
        return segs[i].start + Math.min(offset, segs[i].node.nodeValue.length);
      }
    }
    var probe = document.createRange();
    try { probe.setStart(node, offset); probe.collapse(true); }
    catch (e) { return null; }
    try {
      if (isStart) {
        for (i = 0; i < segs.length; i++) {
          if (probe.comparePoint(segs[i].node, 0) >= 0) return segs[i].start;
        }
        return index.text.length;
      }
      for (i = segs.length - 1; i >= 0; i--) {
        if (probe.comparePoint(segs[i].node, segs[i].node.nodeValue.length) <= 0) return segs[i].end;
      }
      return 0;
    } catch (e) { return null; }
  }

  // Given the live range, find its char offsets within the container index.
  function findOccurrenceOffsets(index, range) {
    var startPos = boundaryPos(index, range.startContainer, range.startOffset, true);
    var endPos = boundaryPos(index, range.endContainer, range.endOffset, false);
    if (startPos == null || endPos == null || endPos < startPos) return null;
    return { start: startPos, end: endPos };
  }

  function allOccurrences(text, quote) {
    var out = [], from = 0, idx;
    if (!quote) return out;
    while ((idx = text.indexOf(quote, from)) !== -1) {
      out.push(idx);
      from = idx + 1;
    }
    return out;
  }

  function tailMatchLen(a, b) {
    // How many trailing chars of a equal the trailing chars of b.
    var n = 0, i = a.length - 1, j = b.length - 1;
    while (i >= 0 && j >= 0 && a[i] === b[j]) { n++; i--; j--; }
    return n;
  }
  function headMatchLen(a, b) {
    var n = 0, i = 0;
    while (i < a.length && i < b.length && a[i] === b[i]) { n++; i++; }
    return n;
  }

  // Locate the span between an anchor's recorded prefix and suffix. Used only
  // when the quote itself cannot be found. A prefix that occurs more than once
  // with a plausible suffix after it is treated as unplaceable rather than
  // guessed at — a highlight in the wrong paragraph is worse than none.
  function offsetsFromContext(index, anchor) {
    var pre = anchor.prefix || '', suf = anchor.suffix || '';
    // A suffix is what bounds the end; without one there is nothing to stop the
    // span running to the end of the container. Short contexts are allowed as
    // long as the pair turns out to be unique (checked below) — a selection at
    // the very start of a paragraph legitimately has almost no prefix.
    if (!suf || pre.length + suf.length < 16) return null;
    var cap = Math.max(40, (anchor.quote || '').length * 2 + 40);
    var starts = [], from = 0, p;
    if (!pre) starts.push(0);
    else while ((p = index.text.indexOf(pre, from)) !== -1) {
      starts.push(p + pre.length);
      from = p + 1;
    }
    var best = null;
    for (var i = 0; i < starts.length; i++) {
      var s = starts[i], q = index.text.indexOf(suf, s);
      if (q === -1 || q - s > cap) continue;
      if (best) return null; // ambiguous
      best = { start: s, end: q };
    }
    return best;
  }

  // Re-attach an anchor: return a live Range or null (orphaned).
  function rangeFromAnchor(anchor) {
    if (!anchor || !anchor.quote) return null;
    var container = containerFor(anchor);
    var index = buildIndex(container);
    var occ = allOccurrences(index.text, anchor.quote);
    if (!occ.length && container !== document.body) {
      // Fall back to full document body.
      container = document.body;
      index = buildIndex(container);
      occ = allOccurrences(index.text, anchor.quote);
    }
    if (!occ.length) {
      // Anchors written before the quote was taken from the text index can hold
      // a quote with a suggestion's replacement text spliced into it, which no
      // search of the page will ever match. Their prefix/suffix came from clean
      // text, so place them by context instead of orphaning them forever.
      var ctx = offsetsFromContext(index, anchor);
      if (!ctx) return null;
      var ca = locate(index, ctx.start), cb = locate(index, ctx.end);
      if (!ca || !cb) return null;
      var crange = document.createRange();
      try {
        crange.setStart(ca.node, ca.offset);
        crange.setEnd(cb.node, cb.offset);
      } catch (e) { return null; }
      return crange;
    }

    var best = occ[0], bestScore = -1;
    for (var i = 0; i < occ.length; i++) {
      var s = occ[i], e = s + anchor.quote.length;
      var pre = index.text.slice(Math.max(0, s - CTX), s);
      var suf = index.text.slice(e, e + CTX);
      var score = tailMatchLen(pre, anchor.prefix || '') + headMatchLen(suf, anchor.suffix || '');
      if (anchor.nth === i) score += 0.5; // tiebreak only: same-position occurrence
      if (score > bestScore) { bestScore = score; best = s; }
    }
    var a = locate(index, best);
    var b = locate(index, best + anchor.quote.length);
    if (!a || !b) return null;
    var range = document.createRange();
    try {
      range.setStart(a.node, a.offset);
      range.setEnd(b.node, b.offset);
    } catch (e) { return null; }
    return range;
  }

  /* ------------------------------------------------------------------ *
   * 5. Highlight registry: wrap ranges in <mark>, cleanly reversible   *
   * ------------------------------------------------------------------ */
  // registry: hcId -> { marks:[mark...], ins: span|null }
  var registry = {};

  function splitAndWrap(textNode, start, end, cls, hcId) {
    // Wrap textNode[start:end] in a <mark>, splitting as needed.
    var node = textNode;
    if (start > 0) node = node.splitText(start);
    // node now begins at original `start`; its length is (origLen - start).
    if (end - start < node.nodeValue.length) node.splitText(end - start);
    var mark = document.createElement('mark');
    mark.className = cls;
    mark.setAttribute('data-hc-id', hcId);
    node.parentNode.replaceChild(mark, node);
    mark.appendChild(node);
    return mark;
  }

  // Text sitting directly inside table structure is whitespace between cells:
  // the parser moves any real content out. Wrapping it puts a <mark> straight
  // into a <tr>, and the browser then builds an anonymous cell around it, which
  // shifts every cell in that row one column to the right.
  var TABLE_STRUCT_TAGS = /^(TABLE|THEAD|TBODY|TFOOT|TR|COLGROUP)$/;

  function inTableStructure(textNode) {
    var p = textNode.parentNode;
    return !!(p && p.nodeType === 1 && TABLE_STRUCT_TAGS.test(p.tagName));
  }

  // Wrap all text-node segments intersected by `range` (per node, never across
  // element boundaries). Returns the array of mark elements in document order.
  function wrapRange(range, cls, hcId) {
    // Collect intersecting text nodes first (mutation during walk is unsafe).
    var root = range.commonAncestorContainer;
    if (root.nodeType === 3) root = root.parentNode;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: function (n) {
        if (isSkippable(n)) return NodeFilter.FILTER_REJECT;
        if (!n.nodeValue.length) return NodeFilter.FILTER_REJECT;
        if (inTableStructure(n)) return NodeFilter.FILTER_REJECT;
        return range.intersectsNode(n) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      }
    });
    var nodes = [], n;
    while ((n = walker.nextNode())) nodes.push(n);

    var marks = [];
    nodes.forEach(function (tn) {
      var s = 0, e = tn.nodeValue.length;
      if (tn === range.startContainer) s = range.startOffset;
      if (tn === range.endContainer) e = range.endOffset;
      if (e <= s) return;
      marks.push(splitAndWrap(tn, s, e, cls, hcId));
    });
    return marks;
  }

  function unwrapMark(mark) {
    var parent = mark.parentNode;
    if (!parent) return;
    while (mark.firstChild) parent.insertBefore(mark.firstChild, mark);
    parent.removeChild(mark);
  }

  // Remove every highlight/insertion and restore original text nodes.
  function unwrapAll() {
    Object.keys(registry).forEach(function (id) {
      var r = registry[id];
      if (r.ins && r.ins.parentNode) r.ins.parentNode.removeChild(r.ins);
      (r.marks || []).forEach(unwrapMark);
    });
    registry = {};
    // Merge adjacent text nodes so subsequent indexing sees clean text.
    if (document.body.normalize) document.body.normalize();
  }

  /* ------------------------------------------------------------------ *
   * 6. Record model / reducer: rows -> threads                         *
   * ------------------------------------------------------------------ */
  var ROWS = [];      // raw event log (oldest first)
  var THREADS = [];   // derived, ordered

  function parseNote(row) {
    try { return JSON.parse(row.note || '{}'); } catch (e) { return {}; }
  }

  function buildThreads(rows) {
    var roots = {}, statusEvents = {}, deleted = {}, replies = {}, edits = {};
    rows.forEach(function (row) {
      var note = parseNote(row);
      var rec = {
        itemId: row.itemId, vote: row.vote, ts: note.cts || row.ts,
        voter: row.voter || '', session: row.session || '', note: note
      };
      switch (row.vote) {
        case 'comment':
        case 'suggestion':
          roots[row.itemId] = rec;
          break;
        case 'reply':
          var pid = note.parentId;
          (replies[pid] = replies[pid] || []).push(rec);
          break;
        case 'resolve':
        case 'reopen':
          // Plain row order decides: the last status row wins. Comparing
          // timestamps mixed client-authored cts with server ts — two different
          // clocks — so a resolve written offline and uploaded late could beat a
          // reopen made after it. bin/resolve.py reduces the same way.
          statusEvents[note.parentId] = rec;
          break;
        case 'edit':
          // Rewrites the text (and, on a suggestion, the replacement) of the
          // record it names. Row order decides, as for resolve/reopen: the last
          // edit wins. The anchor is never edited.
          edits[note.parentId] = rec;
          break;
        case 'delete':
          // target may be a thread root or a reply itemId
          deleted[note.parentId] = true;
          break;
      }
    });

    // rec.note is a fresh parse of the row, so editing it in place is safe.
    function applyEdit(rec) {
      var e = edits[rec.itemId];
      if (!e) return rec;
      rec.note.text = e.note.text || '';
      if (typeof e.note.replacement === 'string') rec.note.replacement = e.note.replacement;
      return rec;
    }

    var threads = [];
    Object.keys(roots).forEach(function (id) {
      if (deleted[id]) return; // whole thread deleted
      var root = applyEdit(roots[id]);
      var reps = (replies[id] || [])
        .filter(function (r) { return !deleted[r.itemId]; })
        .map(applyEdit)
        .sort(function (a, b) { return Date.parse(a.ts) - Date.parse(b.ts); });
      var status = statusEvents[id];
      threads.push({
        id: id,
        root: root,
        replies: reps,
        resolved: status ? status.vote === 'resolve' : false,
        anchor: root.note.anchor || null,
        kind: root.note.kind || (root.vote === 'suggestion' ? 'suggestion' : 'comment')
      });
    });
    return threads;
  }

  /* ------------------------------------------------------------------ *
   * 7. Rendering: highlights + suggestions + sidebar                   *
   * ------------------------------------------------------------------ */
  var showSuggestions = safeGet('localStorage', LS.showSug);
  showSuggestions = showSuggestions == null ? null : showSuggestions === '1';
  var activeFilter = 'all'; // all | open | resolved
  var UI = {}; // cached DOM refs

  function applyHighlights() {
    unwrapAll();
    // Assign document order + orphan status by attempting re-attachment.
    THREADS.forEach(function (th) {
      th._range = null; th._orphan = true; th._docPos = Infinity;
      if (th.resolved) return;      // resolved: no page highlight
      if (!th.anchor) return;
      var range = rangeFromAnchor(th.anchor);
      if (!range) return;           // orphaned
      th._orphan = false;
      var isSug = th.kind === 'suggestion' && showSuggestionsEffective();
      var repl = th.root.note.replacement;
      var insAt = isSug ? editInsertionSide(th) : null;
      var cls = !isSug ? 'hc-highlight' : (insAt ? 'hc-highlight hc-anchor' : 'hc-highlight hc-del');
      var marks = wrapRange(range, cls, th.id);
      if (!marks.length) { th._orphan = true; return; }
      var entry = { marks: marks, ins: null };
      if (isSug) {
        var ins = document.createElement('span');
        ins.className = 'hc-ins';
        ins.setAttribute('data-hc-id', th.id);
        var qlen = th.anchor.quote.length;
        ins.textContent = insAt === 'after' ? repl.slice(qlen)
          : insAt === 'before' ? repl.slice(0, repl.length - qlen) : (repl || '');
        if (insAt === 'before') {
          marks[0].parentNode.insertBefore(ins, marks[0]);
        } else {
          var last = marks[marks.length - 1];
          last.parentNode.insertBefore(ins, last.nextSibling);
        }
        entry.ins = ins;
      }
      registry[th.id] = entry;
      // click on highlight -> open sidebar to thread. In Edit mode a click
      // places the caret instead.
      var openThread = function (ev) {
        if (EDIT_MODE || ACTIVE) return;
        ev.stopPropagation();
        openSidebar();
        focusThread(th.id, false);
      };
      marks.forEach(function (m) { m.addEventListener('click', openThread); });
      if (entry.ins && th.root.note.via === 'edit') entry.ins.addEventListener('click', openThread);
    });
    assignDocPositions();
  }

  // Sidebar ordering follows the page. querySelectorAll returns document order,
  // so one pass over the marks just placed gives every thread its position —
  // the previous code re-walked the whole document once per thread.
  function assignDocPositions() {
    var marks = document.querySelectorAll('mark.hc-highlight');
    var pos = 0, seen = {};
    for (var i = 0; i < marks.length; i++) {
      var id = marks[i].getAttribute('data-hc-id');
      if (!id || seen[id]) continue;
      seen[id] = ++pos;
    }
    THREADS.forEach(function (th) {
      th._docPos = seen[th.id] || Infinity;
    });
  }

  // A suggestion made in Edit mode that only adds words keeps the neighbouring
  // word as its quote and repeats it in the replacement. Show just the added
  // words, on the side they were typed, instead of striking the neighbour.
  function editInsertionSide(th) {
    var note = th.root.note, q = (th.anchor && th.anchor.quote) || '';
    var repl = note.replacement || '';
    if (note.via !== 'edit' || !q || repl.length <= q.length) return null;
    if (repl.slice(0, q.length) === q) return 'after';
    if (repl.slice(-q.length) === q) return 'before';
    return null;
  }

  function showSuggestionsEffective() {
    if (EDIT_MODE || SOLO) return true; // the reviewer is looking at their own changes
    if (showSuggestions != null) return showSuggestions;
    // default ON when any suggestion exists
    return THREADS.some(function (t) { return t.kind === 'suggestion'; });
  }

  function sortedThreads() {
    return THREADS.slice().sort(function (a, b) {
      var ao = a._orphan ? 1 : 0, bo = b._orphan ? 1 : 0;
      if (ao !== bo) return ao - bo;
      if (a._docPos !== b._docPos) return a._docPos - b._docPos;
      return Date.parse(a.root.ts) - Date.parse(b.root.ts);
    });
  }

  function openThreadCount() {
    return THREADS.filter(function (t) { return !t.resolved; }).length;
  }

  /* ------------------------------------------------------------------ *
   * 8. Sidebar UI                                                      *
   * ------------------------------------------------------------------ */
  function buildShell() {
    var root = el('div', { id: 'hc-root', class: 'hc-ui' });

    // Toggle button (bottom-right)
    UI.toggleBtn = el('button', {
      class: 'hc-toggle', title: 'Comments',
      onclick: function () { toggleSidebar(); }
    }, ['💬', el('span', { class: 'hc-count' })]);

    UI.editBtn = el('button', {
      class: 'hc-edit-toggle', 'aria-pressed': 'false',
      title: 'Edit mode: type into the page; changes are kept as suggested edits (or double-click one paragraph to edit just that)',
      onclick: function () { setEditMode(!EDIT_MODE); }
    }, ['✏️']);

    // Sidebar panel
    UI.panel = el('aside', { class: 'hc-panel', 'aria-hidden': 'true' });

    // Push vs overlay. Pushing is the default — an overlaid panel hides the
    // right-hand 340px of the document, which is where the text being commented
    // on often is. Below the CSS cutoff the push does not apply either way.
    UI.pushBtn = el('button', {
      class: 'hc-icon-btn hc-push-btn', text: '⇥',
      onclick: function () { setPushMode(!pushMode); }
    });

    UI.pending = el('button', {
      class: 'hc-pending', style: 'display:none',
      title: 'Not yet uploaded — click to retry now',
      onclick: function () { refresh(); }
    });

    var header = el('div', { class: 'hc-head' }, [
      el('div', { class: 'hc-title', text: 'Comments' }),
      el('div', { class: 'hc-head-btns' }, [
        UI.pending,
        UI.pushBtn,
        el('button', { class: 'hc-icon-btn', title: 'Refresh', text: '↻',
          onclick: function () { refresh(); } }),
        el('button', { class: 'hc-icon-btn', title: 'Close', text: '×',
          onclick: function () { closeSidebar(); } })
      ])
    ]);

    UI.sugToggle = el('label', { class: 'hc-sug-toggle' }, [
      el('input', { type: 'checkbox', onchange: function (e) {
        showSuggestions = e.target.checked;
        safeSet('localStorage', LS.showSug, showSuggestions ? '1' : '0');
        renderAll();
      } }),
      document.createTextNode(' Show suggestions')
    ]);

    UI.tabs = el('div', { class: 'hc-tabs' }, ['all', 'open', 'resolved'].map(function (f) {
      return el('button', {
        class: 'hc-tab' + (f === activeFilter ? ' hc-active' : ''),
        dataset: { f: f }, text: f.charAt(0).toUpperCase() + f.slice(1),
        onclick: function () { activeFilter = f; renderSidebar(); }
      });
    }));

    // A name is required for every post; keep that state explicit.
    UI.whoInput = el('input', { class: 'hc-who-input', type: 'text',
      placeholder: 'Your name (required)', value: getName(), required: 'required',
      'aria-required': 'true', autocomplete: 'name' });
    UI.whoInput.addEventListener('input', function () {
      setName(UI.whoInput.value.trim());
      UI.whoInput.classList.remove('hc-invalid');
      renderWho();
      renderSidebar();
    });
    UI.who = el('div', { class: 'hc-who' }, [
      el('span', { class: 'hc-who-lbl', text: 'You:' }), UI.whoInput
    ]);

    UI.list = el('div', { class: 'hc-list' });

    // One-line notice for storage failures (quota). Sits under the header so a
    // reviewer whose offline copy could not be saved is told, not left guessing.
    UI.storageNote = el('div', { class: 'hc-storage-note', style: 'display:none' });

    UI.panel.appendChild(header);
    UI.panel.appendChild(UI.storageNote);
    UI.panel.appendChild(UI.who);
    UI.panel.appendChild(el('div', { class: 'hc-controls' }, [UI.sugToggle, UI.tabs]));
    UI.panel.appendChild(UI.list);

    root.appendChild(UI.toggleBtn);
    root.appendChild(UI.editBtn);
    root.appendChild(UI.panel);
    document.body.appendChild(root);

    renderWho();
    renderPending();
    syncPushMode();
    if (pendingStorageNote) showStorageNote(pendingStorageNote);

    // Banner container (top)
    UI.banner = el('div', { class: 'hc-banner', style: 'display:none' });
    root.appendChild(UI.banner);
  }

  // Push mode: the panel resizes the page rather than covering it. Stored
  // per browser; the media query in the stylesheet suppresses the push on
  // viewports too narrow for two columns.
  var pushMode = safeGet('localStorage', LS.push);
  pushMode = pushMode == null ? true : pushMode === '1';

  function setPushMode(v) {
    pushMode = !!v;
    safeSet('localStorage', LS.push, pushMode ? '1' : '0');
    syncPushMode();
  }
  function syncPushMode() {
    document.documentElement.classList.toggle('hc-push', pushMode);
    if (!UI.pushBtn) return;
    UI.pushBtn.classList.toggle('hc-active', pushMode);
    UI.pushBtn.title = pushMode
      ? 'Panel pushes page aside — click to overlay the page instead'
      : 'Panel overlays page — click to push the page aside instead';
  }

  var pendingStorageNote = null;
  function showStorageNote(msg) {
    pendingStorageNote = msg;
    if (typeof UI === 'undefined' || !UI || !UI.storageNote) return;
    UI.storageNote.textContent = msg;
    UI.storageNote.style.display = '';
  }

  // Queued-but-unsent count. Silence here would look exactly like a successful
  // upload, which is the one thing an offline reviewer must not have to guess at.
  function renderPending() {
    if (!UI.pending) return;
    var n = readOutbox().length;
    UI.pending.style.display = n ? '' : 'none';
    UI.pending.textContent = n === 1 ? '1 pending' : n + ' pending';
    if (UI.toggleBtn) UI.toggleBtn.classList.toggle('hc-pending-dot', n > 0);
  }

  function renderWho() {
    if (!UI.who) return;
    var named = !!getName();
    UI.who.classList.toggle('hc-who-anon', !named);
    UI.who.firstChild.textContent = named ? 'You:' : 'Name required —';
  }

  function syncViewportHeight() {
    var vv = window.visualViewport;
    var h = vv ? vv.height : window.innerHeight;
    if (h) document.documentElement.style.setProperty('--hc-vv-height', h + 'px');
    document.documentElement.style.setProperty('--hc-vv-offset-top', (vv ? vv.offsetTop : 0) + 'px');
    if (lastFocusedInput) keepFocusedInputVisible(lastFocusedInput);
  }

  var lastFocusedInput = null;
  function keepFocusedInputVisible(target) {
    if (!target || !target.matches || !target.matches('input, textarea')) return;
    setTimeout(function () {
      try { target.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' }); } catch (e) {}
    }, 80);
  }

  // The offline banner stays up for as long as there is no network, so unlike a
  // transient warning it would otherwise sit on top of the panel header for the
  // whole session. Publish its height and let the panel start below it.
  function syncBannerHeight() {
    var h = (UI.banner && UI.banner.style.display !== 'none') ? UI.banner.offsetHeight : 0;
    document.documentElement.style.setProperty('--hc-banner-h', h + 'px');
  }
  function showBanner(msg) {
    UI.banner.textContent = msg;
    UI.banner.style.display = 'block';
    syncBannerHeight();
  }
  function hideBanner() {
    UI.banner.style.display = 'none';
    syncBannerHeight();
  }

  function toggleSidebar() {
    if (UI.panel.classList.contains('hc-open')) closeSidebar(); else openSidebar();
  }
  function openSidebar() {
    UI.panel.classList.add('hc-open');
    UI.panel.setAttribute('aria-hidden', 'false');
    document.documentElement.classList.add('hc-panel-open');
  }
  function closeSidebar() {
    UI.panel.classList.remove('hc-open');
    UI.panel.setAttribute('aria-hidden', 'true');
    document.documentElement.classList.remove('hc-panel-open');
  }

  function renderCount() {
    var c = openThreadCount();
    UI.toggleBtn.querySelector('.hc-count').textContent = c ? String(c) : '';
    UI.toggleBtn.classList.toggle('hc-has', c > 0);
  }

  function threadMatchesFilter(th) {
    if (activeFilter === 'open') return !th.resolved;
    if (activeFilter === 'resolved') return th.resolved;
    return true;
  }

  function renderSidebar() {
    // sync tab active state + suggestion toggle
    Array.prototype.forEach.call(UI.tabs.children, function (b) {
      b.classList.toggle('hc-active', b.dataset.f === activeFilter);
    });
    UI.sugToggle.querySelector('input').checked = showSuggestionsEffective();

    UI.list.textContent = '';
    var threads = sortedThreads().filter(threadMatchesFilter);

    if (!threads.length) {
      UI.list.appendChild(el('div', { class: 'hc-empty' }, [
        el('p', { text: activeFilter === 'all'
          ? 'No comments yet.' : 'No ' + activeFilter + ' threads.' }),
        el('p', { class: 'hc-empty-hint',
          text: 'Select any text in the page to add a comment or suggestion, or double-click a paragraph to edit it directly.' })
      ]));
    } else {
      threads.forEach(function (th) { UI.list.appendChild(renderThread(th)); });
    }
    renderCount();
  }

  function renderThread(th) {
    var box = el('div', { class: 'hc-thread' + (th.resolved ? ' hc-resolved' : '') +
      (th._orphan ? ' hc-orphan' : ''), dataset: { thread: th.id } });

    var root = th.root, note = root.note;
    // header
    box.appendChild(el('div', { class: 'hc-thread-head' }, [
      el('span', { class: 'hc-author', text: root.voter || 'Anonymous' }),
      el('span', { class: 'hc-time', text: relTime(root.ts) }),
      th.kind === 'suggestion' ? el('span', { class: 'hc-badge', text: 'suggestion' }) : null,
      th.resolved ? el('span', { class: 'hc-badge hc-badge-done', text: 'resolved' }) : null,
      (th._orphan && !th.resolved) ? el('span', { class: 'hc-badge hc-badge-warn', text: 'original text not found' }) : null
    ]));

    var editingRoot = EDITING && EDITING.id === root.itemId;

    // suggestion old -> new
    if (th.kind === 'suggestion' && !editingRoot) {
      var oldT = (note.anchor && note.anchor.quote) || '';
      var newT = note.replacement || '';
      box.appendChild(el('div', { class: 'hc-sugdiff' }, [
        el('span', { class: 'hc-old', text: truncate(oldT, 80) }),
        el('span', { class: 'hc-arrow', text: ' → ' }),
        newT === '' ? el('span', { class: 'hc-new hc-del-note', text: '(deleted)' })
                    : el('span', { class: 'hc-new', text: truncate(newT, 80) })
      ]));
    }

    if (editingRoot) box.appendChild(editForm(root));
    else if (note.text) box.appendChild(el('div', { class: 'hc-body', text: note.text }));

    // quote snippet
    var q = note.anchor && note.anchor.quote;
    if (q) {
      box.appendChild(el('div', { class: 'hc-quote' + ((th._orphan && !th.resolved) ? ' hc-quote-orphan' : ''),
        text: '“' + truncate(q, 120) + '”' }));
    }

    // replies
    th.replies.forEach(function (rp) {
      var editingReply = EDITING && EDITING.id === rp.itemId;
      var rbox = el('div', { class: 'hc-reply' }, [
        el('div', { class: 'hc-thread-head' }, [
          el('span', { class: 'hc-author', text: rp.voter || 'Anonymous' }),
          el('span', { class: 'hc-time', text: relTime(rp.ts) })
        ]),
        editingReply ? editForm(rp) : el('div', { class: 'hc-body', text: rp.note.text || '' })
      ]);
      if (isOwn(rp) && !editingReply) {
        rbox.appendChild(el('div', { class: 'hc-actions' }, [
          editBtn(rp, false), delBtn(th.id, rp.itemId)
        ]));
      }
      box.appendChild(rbox);
    });

    // reply input
    var rInput = el('input', { class: 'hc-reply-input', type: 'text', placeholder: 'Reply…' });
    rInput.value = getDraft(th.id);

    function sendReply() {
      var text = rInput.value.trim();
      if (!text) return;
      // Replies used to post silently as Anonymous whenever no name was set;
      // send the reviewer to the name field instead.
      if (!getName()) {
        openSidebar();
        UI.whoInput.classList.add('hc-invalid');
        UI.whoInput.focus();
        return;
      }
      rInput.value = '';
      setDraft(th.id, '');
      submitReply(th.id, text);
    }

    rInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') sendReply();
    });
    rInput.addEventListener('input', function () {
      setDraft(th.id, rInput.value.trim());
      syncReplyBtn();
    });

    // Submit sits next to the reply box and appears as soon as there is text,
    // so an unsent reply is never one stray Resolve/Delete click from gone.
    var replyBtn = el('button', { class: 'hc-btn hc-btn-sm hc-btn-primary',
      text: 'Submit', onclick: sendReply });
    function syncReplyBtn() {
      replyBtn.style.display = rInput.value.trim() ? '' : 'none';
      box.classList.toggle('hc-has-draft', !!rInput.value.trim());
    }
    syncReplyBtn();
    box.appendChild(el('div', { class: 'hc-reply-row' }, [rInput, replyBtn]));

    var actions = el('div', { class: 'hc-actions' }, [
      el('button', { class: 'hc-btn hc-btn-sm',
        text: th.resolved ? 'Reopen' : 'Resolve',
        onclick: function () { submitStatus(th.id, th.resolved ? 'reopen' : 'resolve'); } })
    ]);
    if (isOwn(root) && !editingRoot) {
      actions.appendChild(editBtn(root, th.kind === 'suggestion'));
      actions.appendChild(delBtn(th.id, th.id));
    }
    box.appendChild(actions);

    // click thread -> scroll + flash highlight
    box.addEventListener('click', function (e) {
      if (e.target.closest('button, input, textarea, label')) return;
      focusThread(th.id, true);
    });

    return box;
  }

  // What is being edited, and what has been typed into the editor so far. Kept
  // at module level because a background refresh rebuilds the whole sidebar,
  // which would otherwise discard an edit in progress.
  var EDITING = null; // { id, text, replacement } — replacement null unless a suggestion

  function editBtn(rec, isSuggestion) {
    return el('button', { class: 'hc-btn hc-btn-sm', text: 'Edit',
      onclick: function () {
        EDITING = { id: rec.itemId, text: rec.note.text || '',
          replacement: isSuggestion ? (rec.note.replacement || '') : null };
        renderSidebar();
      } });
  }

  function editForm(rec) {
    var frag = [];
    if (EDITING.replacement !== null) {
      var replArea = el('textarea', { class: 'hc-ta', rows: '3',
        placeholder: 'Replacement text (empty = suggest deletion)' });
      replArea.value = EDITING.replacement;
      replArea.addEventListener('input', function () { EDITING.replacement = replArea.value; });
      frag.push(el('label', { class: 'hc-lbl', text: 'Replacement text' }));
      frag.push(replArea);
      frag.push(el('label', { class: 'hc-lbl', text: 'Comment (optional)' }));
    }
    var textArea = el('textarea', { class: 'hc-ta', rows: '3', placeholder: 'Your comment…' });
    textArea.value = EDITING.text;
    textArea.addEventListener('input', function () { EDITING.text = textArea.value; });
    frag.push(textArea);

    function save() {
      var text = EDITING.text.trim();
      // A suggestion carries its point in the replacement, so its comment may be
      // empty; a comment or reply with no text would render as a blank record.
      if (EDITING.replacement === null && !text) { textArea.focus(); return; }
      submitEdit(rec.itemId, text, EDITING.replacement);
    }
    frag.push(el('div', { class: 'hc-composer-btns' }, [
      el('button', { class: 'hc-btn hc-btn-sm', text: 'Cancel',
        onclick: function () { EDITING = null; renderSidebar(); } }),
      el('button', { class: 'hc-btn hc-btn-sm hc-btn-primary', text: 'Save', onclick: save })
    ]));

    var form = el('div', { class: 'hc-edit-form' }, frag);
    form.addEventListener('keydown', function (e) {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); save(); }
    });
    setTimeout(function () { textArea.focus(); }, 0);
    return form;
  }

  function delBtn(threadId, targetId) {
    return el('button', { class: 'hc-btn hc-btn-sm hc-btn-danger', text: 'Delete',
      onclick: function () {
        if (!confirm('Delete this ' + (threadId === targetId ? 'comment' : 'reply') + '?')) return;
        submitDelete(threadId, targetId);
      } });
  }

  function isOwn(rec) {
    var me = getName();
    return me && rec.voter && rec.voter.toLowerCase() === me.toLowerCase();
  }

  function focusThread(threadId, flash) {
    var entry = registry[threadId];
    if (entry && entry.marks && entry.marks.length) {
      entry.marks[0].scrollIntoView({ behavior: 'smooth', block: 'center' });
      if (flash) {
        entry.marks.forEach(function (m) { m.classList.add('hc-flash'); });
        setTimeout(function () {
          entry.marks.forEach(function (m) { m.classList.remove('hc-flash'); });
        }, 1200);
      }
    }
    var node = UI.list.querySelector('[data-thread="' + cssEscape(threadId) + '"]');
    if (node) {
      node.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      node.classList.add('hc-thread-flash');
      setTimeout(function () { node.classList.remove('hc-thread-flash'); }, 1200);
    }
  }

  function cssEscape(s) { return String(s).replace(/["\\]/g, '\\$&'); }

  /* ------------------------------------------------------------------ *
   * 9. Submitting records (optimistic)                                 *
   * ------------------------------------------------------------------ */
  // Show the record immediately and send it. The local row and the payload are
  // the same object plus `project`, so a row that lands in the outbox re-renders
  // identically (same ts, same itemId) after a reload with no network.
  function record(itemId, vote, note, voter) {
    var ts = new Date().toISOString();
    // The server stamps its own timestamp on arrival, which for a queued record
    // is whenever the network came back. Keep the authoring time in the note so
    // a flight's worth of comments doesn't collapse to the moment of landing.
    note.cts = ts;
    var row = {
      ts: ts, itemId: itemId, vote: vote,
      note: JSON.stringify(note), voter: voter || getName() || '', session: SESSION
    };
    ROWS.push(row);
    var payload = {
      project: PROJECT, ts: row.ts, itemId: row.itemId, vote: row.vote,
      note: row.note, voter: row.voter, session: row.session
    };
    postRecord(payload);
  }

  function submitComment(anchor, text, kind, replacement, voter) {
    var itemId = genId();
    var note = { v: 2, text: text || '', kind: kind, anchor: anchor };
    if (kind === 'suggestion') note.replacement = replacement || '';
    setName(voter);
    if (UI.whoInput) { UI.whoInput.value = voter; renderWho(); }
    record(itemId, kind, note, voter);
    renderAll();
  }

  function submitReply(threadId, text) {
    var itemId = genId();
    var note = { v: 2, text: text, parentId: threadId };
    record(itemId, 'reply', note);
    renderAll();
  }

  function submitStatus(threadId, vote) {
    var itemId = genId();
    var note = { v: 2, parentId: threadId };
    record(itemId, vote, note);
    renderAll();
  }

  function submitEdit(targetId, text, replacement) {
    var itemId = genId();
    var note = { v: 2, parentId: targetId, text: text };
    if (replacement !== null) note.replacement = replacement;
    EDITING = null;
    record(itemId, 'edit', note);
    renderAll();
  }

  function submitDelete(threadId, targetId) {
    var itemId = genId();
    var note = { v: 2, parentId: targetId };
    record(itemId, 'delete', note);
    renderAll();
  }

  /* ------------------------------------------------------------------ *
   * 10. Floating toolbar + composer popover                            *
   * ------------------------------------------------------------------ */
  // Captured at selection time: the anchor (not a live Range) plus the rect the
  // toolbar/composer position from. A live Range is destroyed by the
  // body.normalize() every re-render performs, so a background refresh landing
  // between selecting text and pressing 💬 used to corrupt the quote.
  var savedSel = null; // { anchor, quote, rect }

  function clearToolbar() {
    if (UI.toolbar) { UI.toolbar.remove(); UI.toolbar = null; }
  }
  function clearComposer() {
    if (UI.composer) { UI.composer.remove(); UI.composer = null; }
  }

  function selectionInsideUI(sel) {
    if (!sel.rangeCount) return true;
    var node = sel.getRangeAt(0).commonAncestorContainer;
    var e = node.nodeType === 1 ? node : node.parentNode;
    return !!(e && e.closest && e.closest('.hc-ui'));
  }

  function onMouseUp(e) {
    if (e.target.closest && e.target.closest('.hc-ui')) return;
    // Selecting in Edit mode is for overtyping; Comment/Suggest need Edit off.
    if (EDIT_MODE || ACTIVE) { clearToolbar(); return; }
    setTimeout(function () {
      if (ACTIVE) { clearToolbar(); return; }
      var sel = window.getSelection();
      if (!sel || sel.isCollapsed || !sel.toString().trim() || selectionInsideUI(sel)) {
        clearToolbar();
        return;
      }
      var range = sel.getRangeAt(0);
      var anchor;
      try { anchor = anchorFromRange(range); } catch (err) {
        console.warn('[html-comments] could not anchor selection:', err);
        clearToolbar();
        return;
      }
      savedSel = { anchor: anchor, quote: anchor.quote, rect: range.getBoundingClientRect() };
      showToolbar(range);
    }, 10);
  }

  // Margin 💬: hovering a paragraph, list item, heading or table cell shows a
  // small button beside it; clicking it comments on the whole block, with no
  // selecting needed. Not shown in Edit mode or while a block is being edited.
  var hoverBlock = null, hoverHide = null;
  function paraBtn() {
    if (!UI.paraBtn) {
      UI.paraBtn = el('button', { class: 'hc-ui hc-para-btn', type: 'button',
        title: 'Comment on this paragraph', 'aria-label': 'Comment on this paragraph',
        onclick: function (ev) { ev.stopPropagation(); commentOnBlock(UI.paraBtn._block); } }, ['💬']);
      UI.paraBtn.addEventListener('mouseenter', function () { clearTimeout(hoverHide); });
      UI.paraBtn.addEventListener('mouseleave', scheduleParaHide);
      document.body.appendChild(UI.paraBtn);
    }
    return UI.paraBtn;
  }
  function scheduleParaHide() {
    clearTimeout(hoverHide);
    hoverHide = setTimeout(hideParaBtn, 400);
  }
  function hideParaBtn() {
    clearTimeout(hoverHide);
    if (UI.paraBtn) UI.paraBtn.style.display = 'none';
    hoverBlock = null;
  }
  function showParaBtn(b) {
    var btn = paraBtn();
    btn._block = b;
    hoverBlock = b;
    btn.style.display = 'block';
    var r = b.getBoundingClientRect(), w = btn.offsetWidth || 28;
    var cw = document.documentElement.clientWidth;
    // Right margin when there is room, else the left one.
    var left = r.right + 8 + w <= cw - 4 ? r.right + 8 : Math.max(4, r.left - w - 8);
    btn.style.top = (window.scrollY + r.top) + 'px';
    btn.style.left = (window.scrollX + left) + 'px';
  }
  function commentOnBlock(b) {
    if (!b) return;
    var range = document.createRange();
    range.selectNodeContents(b);
    var anchor;
    try { anchor = anchorFromRange(range); } catch (err) {
      console.warn('[html-comments] could not anchor paragraph:', err);
      return;
    }
    savedSel = { anchor: anchor, quote: anchor.quote, rect: b.getBoundingClientRect() };
    hideParaBtn();
    window.getSelection().removeAllRanges();
    openComposer('comment');
  }
  document.addEventListener('mouseover', function (e) {
    var t = e.target;
    if (!t || !t.closest || t.closest('.hc-ui')) return;
    if (EDIT_MODE || ACTIVE) { if (hoverBlock) hideParaBtn(); return; }
    var b = t.closest(EDIT_BLOCK_SEL);
    if (b && !isEditUnit(b)) b = null;
    if (!b || !b.textContent.trim()) { if (hoverBlock) scheduleParaHide(); return; }
    clearTimeout(hoverHide);
    if (b !== hoverBlock) showParaBtn(b);
  });

  function showToolbar(range) {
    clearToolbar();
    var rect = range.getBoundingClientRect();
    UI.toolbar = el('div', { class: 'hc-ui hc-toolbar' }, [
      el('button', { class: 'hc-tb-btn', text: '💬 Comment',
        onclick: function () { openComposer('comment'); } }),
      el('button', { class: 'hc-tb-btn', text: '✏️ Suggest',
        onclick: function () { openComposer('suggestion'); } })
    ]);
    document.body.appendChild(UI.toolbar);
    var below = window.scrollY + rect.bottom + 8;
    var above = window.scrollY + rect.top - UI.toolbar.offsetHeight - 8;
    var viewportBottom = window.scrollY + window.innerHeight;
    // Prefer the natural reading order (below the selection), falling back
    // above only when the toolbar would otherwise leave the viewport.
    var mobile = window.matchMedia && window.matchMedia('(max-width: 899px)').matches;
    var top, left;
    if (mobile) {
      var belowViewport = rect.bottom + 8;
      var aboveViewport = rect.top - UI.toolbar.offsetHeight - 8;
      top = belowViewport + UI.toolbar.offsetHeight <= window.innerHeight - 8
        ? belowViewport : Math.max(4, aboveViewport);
      top = Math.min(top, window.innerHeight - UI.toolbar.offsetHeight - 4);
      left = Math.max(4, Math.min(rect.left,
        document.documentElement.clientWidth - UI.toolbar.offsetWidth - 4));
    } else {
      top = below + UI.toolbar.offsetHeight <= viewportBottom - 8
        ? below : Math.max(window.scrollY + 4, above);
      left = window.scrollX + rect.left;
      left = Math.min(left, window.scrollX + document.documentElement.clientWidth - UI.toolbar.offsetWidth - 8);
      left = Math.max(4, left);
    }
    UI.toolbar.style.top = top + 'px';
    UI.toolbar.style.left = left + 'px';
  }

  function openComposer(kind) {
    if (!savedSel || !savedSel.anchor) return;
    clearToolbar();
    clearComposer();
    var anchor = savedSel.anchor;
    if (!anchor.quote) {
      // Nothing of the document itself is selected (only overlay text, with no
      // original behind it). Anchoring here would orphan the thread on sight.
      showBanner('Select some of the document text to comment on it.');
      setTimeout(hideBanner, 4000);
      return;
    }
    var rect = savedSel.rect;

    var replArea = null, textArea;
    var frag = [];

    if (kind === 'suggestion') {
      replArea = el('textarea', { class: 'hc-ta', rows: '3',
        placeholder: 'Replacement text (empty = suggest deletion)' });
      replArea.value = anchor.quote;
      frag.push(el('label', { class: 'hc-lbl', text: 'Replacement text' }));
      frag.push(replArea);
      textArea = el('textarea', { class: 'hc-ta', rows: '2', placeholder: 'Optional comment…' });
      frag.push(el('label', { class: 'hc-lbl', text: 'Comment (optional)' }));
      frag.push(textArea);
    } else {
      textArea = el('textarea', { class: 'hc-ta', rows: '3', placeholder: 'Your comment…' });
      frag.push(textArea);
    }

    var nameInput = el('input', { class: 'hc-name' + (LOCAL ? ' hc-hidden' : ''),
      type: 'text',
      placeholder: 'Your name (required)', required: 'required',
      'aria-required': 'true', autocomplete: 'name' });
    nameInput.value = getName();
    frag.push(nameInput);

    var submitted = false;

    function doSubmit() {
      // A double click, or Enter landing on an already-fired button, would
      // otherwise post the same comment twice.
      if (submitted) return;
      var voter = nameInput.value.trim();
      if (!voter) { nameInput.focus(); nameInput.classList.add('hc-invalid'); return; }
      var text = textArea.value.trim();
      var repl = replArea ? replArea.value : '';
      if (kind === 'comment' && !text) { textArea.focus(); return; }
      submitted = true;
      submitComment(anchor, text, kind, repl, voter);
      clearComposer();
      window.getSelection().removeAllRanges();
    }
    var submit = el('button', { class: 'hc-btn hc-btn-primary', text: 'Submit',
      onclick: doSubmit });
    var cancel = el('button', { class: 'hc-btn', text: 'Cancel',
      onclick: function () { clearComposer(); } });

    function syncSubmitState() {
      var disabled = !nameInput.value.trim();
      submit.disabled = disabled;
      submit.setAttribute('aria-disabled', disabled ? 'true' : 'false');
    }
    nameInput.addEventListener('input', function () {
      var name = nameInput.value.trim();
      setName(name);
      if (UI.whoInput) { UI.whoInput.value = name; renderWho(); }
      nameInput.classList.remove('hc-invalid');
      syncSubmitState();
    });
    syncSubmitState();

    // Cmd/Ctrl+Enter submits from any field in the composer.
    [replArea, textArea, nameInput].forEach(function (f) {
      if (!f) return;
      f.addEventListener('keydown', function (e) {
        if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); doSubmit(); }
      });
    });

    frag.push(el('div', { class: 'hc-composer-btns' }, [cancel, submit]));

    UI.composer = el('div', { class: 'hc-ui hc-composer' }, [
      el('div', { class: 'hc-composer-title',
        text: kind === 'suggestion' ? 'Suggest an edit' : 'Add a comment' })
    ].concat(frag));
    document.body.appendChild(UI.composer);

    var mobile = window.matchMedia && window.matchMedia('(max-width: 899px)').matches;
    var top, left;
    if (mobile) {
      // CSS makes the composer fixed on small screens. Center it after layout
      // so it cannot be hidden below the selection or browser chrome.
      top = Math.max(8, Math.min((window.innerHeight - UI.composer.offsetHeight) / 2,
        window.innerHeight - UI.composer.offsetHeight - 8));
      left = Math.max(8, (document.documentElement.clientWidth - UI.composer.offsetWidth) / 2);
    } else {
      top = window.scrollY + rect.bottom + 8;
      left = window.scrollX + rect.left;
      left = Math.min(left, window.scrollX + document.documentElement.clientWidth - UI.composer.offsetWidth - 8);
      left = Math.max(4, left);
    }
    UI.composer.style.top = top + 'px';
    UI.composer.style.left = left + 'px';
    if (replArea) {
      // Word-style: the original text is pre-selected, so typing replaces it
      // outright, while arrow keys / a click drop you into editing it in place.
      replArea.focus();
      replArea.setSelectionRange(0, replArea.value.length);
    } else {
      textArea.focus();
    }
  }

  // Dismiss transient UI on outside click / escape.
  document.addEventListener('mousedown', function (e) {
    if (e.target.closest && e.target.closest('.hc-ui')) return;
    if (UI.composer && !UI.composer.contains(e.target)) { /* keep until action */ }
    if (UI.toolbar && !UI.toolbar.contains(e.target)) clearToolbar();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { clearToolbar(); clearComposer(); }
  });

  /* ------------------------------------------------------------------ *
   * 10b. Edit mode: type into the page; each change becomes a suggestion *
   * ------------------------------------------------------------------ */
  // With Edit mode on, text blocks are contenteditable. While a block has
  // focus the reviewer types freely; on blur its text is diffed word by word
  // against the original, each change is posted as an ordinary suggestion
  // record (tagged via:'edit'), and the block's original DOM is put back so
  // the changes render as tracked changes. The page's own text never changes.
  //
  // The editable text of a block is the original with this reviewer's own
  // open Edit-mode suggestions applied. Every edit is diffed against the
  // original, so a second edit to the same words updates the existing
  // suggestion instead of stacking a new one on top of it (see reconcileEdit).
  var EDIT_MODE = false;
  var ACTIVE = null;  // the block being typed into; see beginEdit
  var SOLO = null;    // a block made editable by double-click, with Edit mode off

  var EDIT_BLOCK_SEL = 'p,li,h1,h2,h3,h4,h5,h6,td,th,dd,dt,figcaption,caption,blockquote';
  // A block holding another block (an li wrapping a p or a nested list) is
  // left alone; the inner blocks are the editable units.
  var EDIT_INNER_SEL = EDIT_BLOCK_SEL + ',div,ul,ol,table,pre,section,article,figure';

  function isEditUnit(b) {
    if (b.closest('.hc-ui, #hc-root, pre, [contenteditable]')) return false;
    return !b.querySelector(EDIT_INNER_SEL);
  }

  function editableBlocks() {
    return Array.prototype.filter.call(document.querySelectorAll(EDIT_BLOCK_SEL), isEditUnit);
  }

  function needName() {
    // Every suggestion needs an author.
    if (getName()) return false;
    openSidebar();
    UI.whoInput.classList.add('hc-invalid');
    UI.whoInput.focus();
    return true;
  }

  function setEditMode(on) {
    on = !!on;
    if (on === EDIT_MODE) return;
    if (on && needName()) return;
    if (ACTIVE) commitEdit();
    EDIT_MODE = on;
    if (on) {
      clearToolbar();
      clearComposer();
      hideParaBtn();
      editableBlocks().forEach(function (b) {
        b.setAttribute('contenteditable', 'true');
        b.classList.add('hc-editable');
      });
    } else {
      Array.prototype.forEach.call(document.querySelectorAll('.hc-editable'), function (b) {
        b.removeAttribute('contenteditable');
        b.classList.remove('hc-editable');
      });
    }
    document.documentElement.classList.toggle('hc-edit-mode', on);
    UI.editBtn.classList.toggle('hc-active', on);
    UI.editBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    renderAll(true);
  }

  // The block with every overlay element stripped: what it looked like before
  // the overlay touched it, and what it goes back to after an edit.
  function cleanClone(block) {
    var c = block.cloneNode(true);
    Array.prototype.forEach.call(c.querySelectorAll('.hc-ins'), function (n) { n.remove(); });
    var m;
    while ((m = c.querySelector('mark[data-hc-id]'))) unwrapMark(m);
    c.normalize();
    return c;
  }

  // The text the reviewer currently sees as the block's content: original
  // text, minus what their own suggestions delete, plus what they insert.
  // Other reviewers' proposed insertions are not part of it.
  function editedText(block, mineIds) {
    var out = '', n;
    var walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    outer: while ((n = walker.nextNode())) {
      for (var p = n.parentNode; p && p !== block; p = p.parentNode) {
        if (p.nodeType !== 1) continue;
        if (/^(SCRIPT|STYLE|NOSCRIPT)$/.test(p.tagName)) continue outer;
        var id = p.getAttribute('data-hc-id');
        if (p.classList.contains('hc-ins') && !mineIds[id]) continue outer;
        if (p.tagName === 'MARK' && p.classList.contains('hc-del') && mineIds[id]) continue outer;
      }
      out += n.nodeValue;
    }
    return out.replace(/ /g, ' '); // contenteditable types nbsp for spaces at edges
  }

  function beginEdit(block) {
    var idx = buildIndex(block);
    var mine = [], mineIds = {};
    THREADS.forEach(function (th) {
      if (th.resolved || th.kind !== 'suggestion' || th.root.note.via !== 'edit' || !isOwn(th.root)) return;
      var entry = registry[th.id];
      if (!entry || !entry.marks.length || !block.contains(entry.marks[0])) return;
      var r = document.createRange();
      r.setStartBefore(entry.marks[0]);
      r.setEndAfter(entry.marks[entry.marks.length - 1]);
      var occ = findOccurrenceOffsets(idx, r);
      if (!occ) return;
      mine.push({ id: th.id, start: occ.start, end: occ.end,
        replacement: th.root.note.replacement || '', text: th.root.note.text || '',
        replies: th.replies.length });
      mineIds[th.id] = true;
    });
    var snapshot = cleanClone(block);
    // Text that is not typed into: own deletions (already gone from the
    // reviewer's version) and other reviewers' proposed insertions.
    Array.prototype.forEach.call(block.querySelectorAll('mark.hc-del, .hc-ins'), function (n) {
      var own = !!mineIds[n.getAttribute('data-hc-id')];
      if (n.classList.contains('hc-ins') ? !own : own) n.setAttribute('contenteditable', 'false');
    });
    ACTIVE = { block: block, snapshot: snapshot, orig: idx.text, mine: mine, mineIds: mineIds };
    ACTIVE.before = editedText(block, mineIds);
  }

  function restoreBlock(a) {
    ACTIVE = null;
    a.block.textContent = '';
    while (a.snapshot.firstChild) a.block.appendChild(a.snapshot.firstChild);
    if (SOLO === a.block) {
      SOLO = null;
      a.block.removeAttribute('contenteditable');
      a.block.classList.remove('hc-editable', 'hc-solo');
    }
  }

  // Double-click with Edit mode off: that one block becomes editable, with the
  // caret where the reviewer clicked. It behaves exactly like a block in Edit
  // mode and stops being editable when the edit is committed or abandoned.
  function caretAt(x, y) {
    if (document.caretRangeFromPoint) return document.caretRangeFromPoint(x, y);
    var p = document.caretPositionFromPoint && document.caretPositionFromPoint(x, y);
    if (!p) return null;
    var r = document.createRange();
    r.setStart(p.offsetNode, p.offset);
    return r;
  }

  document.addEventListener('dblclick', function (e) {
    if (EDIT_MODE || ACTIVE) return;
    var t = e.target && (e.target.nodeType === 1 ? e.target : e.target.parentNode);
    if (!t || !t.closest || t.closest('.hc-ui, #hc-root, a, button, input, textarea, select, summary')) return;
    var b = t.closest(EDIT_BLOCK_SEL);
    if (!b || !isEditUnit(b)) return;
    if (needName()) return;
    e.preventDefault();
    clearToolbar();
    clearComposer();
    hideParaBtn();
    SOLO = b;
    renderAll(false); // show this reviewer's suggestions as they will be edited
    b.setAttribute('contenteditable', 'true');
    b.classList.add('hc-editable', 'hc-solo');
    b.focus({ preventScroll: true });
    if (!ACTIVE) beginEdit(b); // focusin normally starts it
    var r = caretAt(e.clientX, e.clientY);
    // A double-click lands inside a word; put the caret at its nearer edge.
    if (r && r.startContainer.nodeType === 3) {
      var tx = r.startContainer.nodeValue, o = r.startOffset, a = o, z = o;
      while (a > 0 && /\S/.test(tx.charAt(a - 1))) a--;
      while (z < tx.length && /\S/.test(tx.charAt(z))) z++;
      r.setStart(r.startContainer, o - a <= z - o ? a : z);
    }
    var sel = window.getSelection();
    sel.removeAllRanges();
    if (r && b.contains(r.startContainer)) { r.collapse(true); sel.addRange(r); }
    else { r = document.createRange(); r.selectNodeContents(b); r.collapse(false); sel.addRange(r); }
  });

  function cancelEdit() {
    var a = ACTIVE;
    if (!a) return;
    restoreBlock(a);
    a.block.blur();
    renderAll(true);
  }

  function commitEdit() {
    var a = ACTIVE;
    if (!a) return;
    var after = editedText(a.block, a.mineIds);
    restoreBlock(a);
    // Focus and blur without typing changes nothing, so it must post nothing.
    if (after !== a.before) reconcileEdit(a, after);
    renderAll(true);
  }

  // Word-level diff. Tokens are runs of whitespace or of non-whitespace; any
  // two whitespace runs count as equal, so the source file's line breaks and
  // indentation inside a paragraph never show up as changes.
  function diffTokens(s) { return s.match(/\s+|\S+/g) || []; }
  function isWs(ch) { return /\s/.test(ch); }
  function tokEq(a, b) { return a === b || (isWs(a.charAt(0)) && isWs(b.charAt(0))); }
  var DIFF_CELL_CAP = 4000000; // LCS table cells; beyond this one change spans the middle

  // Hunks as char ranges: original [os, oe) became edited [es, ee).
  function diffHunks(orig, edited) {
    var A = diffTokens(orig), B = diffTokens(edited);
    var aOff = [0], bOff = [0], i, j;
    for (i = 0; i < A.length; i++) aOff.push(aOff[i] + A[i].length);
    for (j = 0; j < B.length; j++) bOff.push(bOff[j] + B[j].length);
    var p = 0;
    while (p < A.length && p < B.length && tokEq(A[p], B[p])) p++;
    var ea = A.length, eb = B.length;
    while (ea > p && eb > p && tokEq(A[ea - 1], B[eb - 1])) { ea--; eb--; }
    var n = ea - p, m = eb - p;
    if (!n && !m) return [];
    if (n * m > DIFF_CELL_CAP) return [{ os: aOff[p], oe: aOff[ea], es: bOff[p], ee: bOff[eb] }];

    // L[i][j] = length of the longest common subsequence of A[p+i..] and B[p+j..]
    var L = [];
    for (i = 0; i <= n; i++) L.push(new Uint32Array(m + 1));
    for (i = n - 1; i >= 0; i--) {
      for (j = m - 1; j >= 0; j--) {
        L[i][j] = tokEq(A[p + i], B[p + j]) ? L[i + 1][j + 1] + 1
          : Math.max(L[i + 1][j], L[i][j + 1]);
      }
    }
    var hunks = [], cur = null;
    i = 0; j = 0;
    while (i < n || j < m) {
      if (i < n && j < m && tokEq(A[p + i], B[p + j])) {
        if (cur) { cur.oe = aOff[p + i]; cur.ee = bOff[p + j]; hunks.push(cur); cur = null; }
        i++; j++;
        continue;
      }
      if (!cur) cur = { os: aOff[p + i], es: bOff[p + j] };
      if (i < n && (j === m || L[i + 1][j] >= L[i][j + 1])) i++; else j++;
    }
    if (cur) { cur.oe = aOff[ea]; cur.ee = bOff[eb]; hunks.push(cur); }
    return hunks;
  }

  // The block's changes as suggestions over the original, each paired with the
  // reviewer's existing suggestion on exactly the same words, if any. Changes
  // separated only by a space are one change ("one two" -> "uno dos"), unless
  // either already stands as a suggestion of its own.
  function editChanges(a, after) {
    var mineAt = {};
    a.mine.forEach(function (m) { mineAt[m.start + ':' + m.end] = m; });
    function item(h) {
      var c = hunkToChange(a.orig, after, h);
      return c && { h: h, c: c, m: mineAt[c.start + ':' + c.end] || null };
    }
    var out = [];
    diffHunks(a.orig, after).map(item).filter(Boolean).forEach(function (it) {
      var prev = out[out.length - 1];
      if (prev && !prev.m && !it.m && !a.orig.slice(prev.h.oe, it.h.os).trim()) {
        var joined = item({ os: prev.h.os, oe: it.h.oe, es: prev.h.es, ee: it.h.ee });
        if (joined) { out[out.length - 1] = joined; return; }
      }
      out.push(it);
    });
    return out;
  }

  // A hunk as a suggestion over the original: { start, end, replacement }.
  // A pure insertion has no original text to quote, so it quotes the word
  // before it (or, at the very start, the word after it) and repeats that word
  // in the replacement: "two" -> "two extra".
  function hunkToChange(orig, edited, h) {
    var s = h.os, e = h.oe, repl = edited.slice(h.es, h.ee);
    while (s < e && repl && isWs(orig.charAt(s)) && isWs(repl.charAt(0))) { s++; repl = repl.slice(1); }
    while (e > s && repl && isWs(orig.charAt(e - 1)) && isWs(repl.charAt(repl.length - 1))) {
      e--; repl = repl.slice(0, -1);
    }
    if (!orig.slice(s, e).trim() && !repl.trim()) return null;
    if (s < e && !repl) {
      // A deleted phrase takes one of its bordering spaces with it; quote the
      // words alone when the other border keeps the gap.
      if (isWs(orig.charAt(e - 1)) && s > 0 && isWs(orig.charAt(s - 1))) {
        while (e > s && isWs(orig.charAt(e - 1))) e--;
      } else if (isWs(orig.charAt(s)) && e < orig.length && isWs(orig.charAt(e))) {
        while (s < e && isWs(orig.charAt(s))) s++;
      }
    }
    if (s < e) return { start: s, end: e, replacement: repl };
    // "two |and a half |three": insert " and a half" after "two" instead.
    if (s > 0 && isWs(orig.charAt(s - 1)) && isWs(repl.charAt(repl.length - 1))) {
      while (s > 0 && isWs(orig.charAt(s - 1))) s--;
      e = s;
      repl = ' ' + repl.replace(/\s+$/, '');
    }
    var ws = s;
    while (ws > 0 && isWs(orig.charAt(ws - 1))) ws--;
    var w = ws;
    while (w > 0 && !isWs(orig.charAt(w - 1))) w--;
    if (w < ws) return { start: w, end: s, replacement: orig.slice(w, s) + repl };
    var we = e;
    while (we < orig.length && isWs(orig.charAt(we))) we++;
    var w2 = we;
    while (w2 < orig.length && !isWs(orig.charAt(w2))) w2++;
    if (w2 > we) return { start: s, end: w2, replacement: repl + orig.slice(s, w2) };
    return null; // the block had no words to anchor to
  }

  // Turn the block's new text into records. Rule for the reviewer's existing
  // Edit-mode suggestions in this block, each compared with the new changes:
  //   same words, same replacement   -> left as is
  //   same words, new replacement    -> an `edit` record updates it in place
  //                                     (thread and replies kept)
  //   words no longer changed this way -> retired: deleted, or, if someone
  //                                     replied, resolved with a note saying
  //                                     a later edit superseded it
  // Every remaining change becomes a new suggestion.
  function reconcileEdit(a, after) {
    var items = editChanges(a, after);
    var used = {};
    a.mine.forEach(function (m) {
      for (var i = 0; i < items.length; i++) {
        if (used[i] || items[i].m !== m) continue;
        used[i] = true;
        var repl = items[i].c.replacement;
        if (repl !== m.replacement) {
          record(genId(), 'edit', { v: 2, parentId: m.id, text: m.text, replacement: repl });
        }
        return;
      }
      if (m.replies) {
        record(genId(), 'reply', { v: 2, parentId: m.id, text: 'Superseded by a later edit of this passage.' });
        record(genId(), 'resolve', { v: 2, parentId: m.id });
      } else {
        record(genId(), 'delete', { v: 2, parentId: m.id });
      }
    });
    var index = buildIndex(a.block); // the restored, original block
    items.forEach(function (it, i) {
      if (used[i]) return;
      var c = it.c;
      var s = locate(index, c.start), e = locate(index, c.end);
      if (!s || !e) return;
      var range = document.createRange();
      try { range.setStart(s.node, s.offset); range.setEnd(e.node, e.offset); }
      catch (err) { return; }
      var anchor = anchorFromRange(range);
      if (!anchor.quote) return;
      record(genId(), 'suggestion', { v: 2, text: '', kind: 'suggestion', via: 'edit',
        anchor: anchor, replacement: c.replacement });
    });
  }

  function editBlockOf(node) {
    var e = node && (node.nodeType === 1 ? node : node.parentNode);
    return e && e.closest ? e.closest('.hc-editable') : null;
  }

  document.addEventListener('focusin', function (e) {
    if (!EDIT_MODE && !SOLO) return;
    var b = editBlockOf(e.target);
    if (!b || (ACTIVE && ACTIVE.block === b)) return;
    if (ACTIVE) commitEdit();
    beginEdit(b);
  });
  document.addEventListener('focusout', function (e) {
    if (ACTIVE && e.target === ACTIVE.block) commitEdit();
  });
  document.addEventListener('keydown', function (e) {
    if (!ACTIVE || !ACTIVE.block.contains(e.target)) return;
    // A new paragraph cannot be a suggestion on this one: Enter ends the edit.
    if (e.key === 'Enter') { e.preventDefault(); ACTIVE.block.blur(); }
    else if (e.key === 'Escape') { e.preventDefault(); cancelEdit(); }
  }, true);
  // Pasted or dropped markup would become page DOM; only its text is wanted.
  document.addEventListener('paste', function (e) {
    if (!ACTIVE || !ACTIVE.block.contains(e.target)) return;
    e.preventDefault();
    var t = (e.clipboardData && e.clipboardData.getData('text/plain')) || '';
    document.execCommand('insertText', false, t.replace(/\s+/g, ' '));
  });
  document.addEventListener('drop', function (e) {
    if ((EDIT_MODE || SOLO) && editBlockOf(e.target)) e.preventDefault();
  });
  window.addEventListener('pagehide', function () { if (ACTIVE) commitEdit(); });

  /* ------------------------------------------------------------------ *
   * 11. Orchestration                                                  *
   * ------------------------------------------------------------------ */
  function renderAll(rebuildThreads) {
    // Re-rendering unwraps and re-wraps every highlight on the page, which
    // would tear up the block being typed into. Catch up once it is committed.
    // commitEdit and cancelEdit re-render when the block is done.
    if (ACTIVE) return;
    if (rebuildThreads !== false) THREADS = buildThreads(ROWS);
    applyHighlights();
    renderSidebar();
  }

  var refreshing = false;

  function refresh() {
    if (refreshing) return Promise.resolve();
    refreshing = true;
    hideBanner();
    // Drain the queue before reading, so a flushed record comes back in the
    // same GET rather than living on as an outbox entry until the next refresh.
    var done = function () {
      refreshing = false;
      renderPending();
    };
    return flushOutbox().then(fetchRows).then(function (res) {
      if (res && res.ok === true) {
        var rows = res.rows || [];
        // Server truth closes the outbox. A successful POST is often answered
        // with a 302 to a one-time URL that then 404s, so the response cannot be
        // parsed even though the row was written; the record stays queued and
        // gets posted again, duplicating it. If the server has the itemId, the
        // record landed — drop it.
        reconcileOutbox(rows);
        writeCache(rows);
        ROWS = composeRows(rows);
        renderAll(true);
      } else if (res && res.ok === false && /unknown action/i.test(res.error || '')) {
        showBanner('Comments backend needs updating (rows action not deployed)');
        renderAll(true); // still render anything we have locally
      } else {
        showBanner('Comments backend returned an unexpected response.');
      }
    }).catch(function (err) {
      console.warn('[html-comments] rows GET failed:', err);
      // Fall back to the last server read plus the queue, so the reviewer keeps
      // working with a full picture either way.
      try {
        ROWS = composeRows(readCache());
        renderAll(true);
      } catch (e) { console.warn('[html-comments] render after failed refresh:', e); }
      // A TypeError is what fetch throws when the request never reached a
      // server. A timeout (AbortError) or unparseable body is a reachable-but-
      // broken backend, which is a different thing to tell the reviewer.
      var offline = (navigator && navigator.onLine === false) ||
        (err && err.name === 'TypeError');
      if (offline) {
        showBanner(readOutbox().length
          ? 'Offline — showing the last synced comments plus yours; queued edits upload when you reconnect.'
          : 'Offline — showing the last synced comments. Anything you add is saved locally and uploads when you reconnect.');
      } else {
        showBanner(readOutbox().length
          ? 'Comments server unreachable or returned an invalid response — showing the last synced comments plus yours; queued edits upload when it responds again.'
          : 'Comments server unreachable or returned an invalid response — showing the last synced comments.');
      }
    }).then(done, function (e) {
      // Even a throw inside the handlers above must not leave refresh wedged.
      console.warn('[html-comments] refresh failed:', e);
      done();
    });
  }

  function reconcileOutbox(rows) {
    var box = readOutbox();
    if (!box.length) return;
    var have = {};
    (rows || []).forEach(function (r) {
      if (r && r.itemId) { have[r.itemId] = true; delete posting[r.itemId]; }
    });
    var keep = box.filter(function (p) { return !(p && p.itemId && have[p.itemId]); });
    if (keep.length !== box.length) writeOutbox(keep);
  }

  // Debug hook: inspect internal state (harmless; aids testing).
  if (LOCAL) {
    if (document.body) mountExport();
    else document.addEventListener('DOMContentLoaded', mountExport);
  }
  window.__hcLocal = LOCAL ? { markdown: localMarkdown, log: localLog, clear: localClear } : null;
  window.__hcVersion = HC_VERSION;
  // Test hook: drop every record and repaint, so one page can run many cases.
  window.__hcReset = function () {
    ROWS.length = 0;
    renderAll(true);
  };
  window.__hcState = function () {
    return { version: HC_VERSION, rows: ROWS.length, threads: THREADS.length,
      savedSelection: !!savedSel, composer: !!UI.composer,
      editMode: EDIT_MODE, editing: !!ACTIVE, solo: !!SOLO };
  };

  // Debug hook: what anchor would the current selection produce?
  window.__hcAnchorFromSelection = function () {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    return anchorFromRange(sel.getRangeAt(0));
  };
  // Debug hook: can a stored anchor still be found on the page?
  window.__hcCanReattach = function (anchor) { return !!rangeFromAnchor(anchor); };

  // Debug hook: feed fake rows through the exact same render path.
  window.__hcInjectRows = function (rows) {
    ROWS = (rows || []).slice();
    renderAll(true);
    openSidebar();
    return THREADS;
  };

  function init() {
    buildShell();
    syncViewportHeight();
    window.addEventListener('resize', syncViewportHeight, { passive: true });
    if (window.visualViewport) {
      window.visualViewport.addEventListener('resize', syncViewportHeight, { passive: true });
      window.visualViewport.addEventListener('scroll', syncViewportHeight, { passive: true });
    }
    UI.panel.addEventListener('focusin', function (e) {
      lastFocusedInput = e.target;
      keepFocusedInputVisible(e.target);
    });
    document.addEventListener('pointerup', onMouseUp, true);

    // Retry the queue whenever the network plausibly came back. Without this the
    // only trigger is a page load or the Refresh button, so a reviewer who works
    // offline and never reopens the page leaves comments stranded locally.
    window.addEventListener('online', function () { refresh(); });
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && readOutbox().length) refresh();
    });

    if (DEBUG_ROWS) {
      try { window.__hcInjectRows(JSON.parse(DEBUG_ROWS)); } catch (e) {}
      return;
    }
    // Paint from local state first: with no network this is the whole session,
    // and with a network it just avoids an empty sidebar during the round-trip.
    ROWS = composeRows(readCache());
    renderAll(true);
    refresh();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
