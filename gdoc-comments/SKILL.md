---
name: gdoc-comments
description: Add inline comments to a Google Doc from HTML comments (<!-- COMMENT/TODO/DISCUSSION -->) in a local markdown file. Use when the user wants to transfer comments from a local manuscript to a Google Doc. Preferred approach is docx with comments, with browser automation as fallback. Works on macOS only.
allowed-tools: Bash, Read, Grep, Write, Skill
---

# Google Docs Comment Automation

Adds anchored inline comments to a Google Doc by extracting `<!-- COMMENT: -->`, `<!-- TODO: -->`, and `<!-- DISCUSSION: -->` blocks from a local markdown file and creating them as Google Doc comments anchored to the correct text.

## Preferred approach: DOCX with comments

The simplest and most reliable method is:

1. **Convert the markdown to a .docx file with comments** using the `/docx` skill or python-docx. Insert each `<!-- COMMENT/TODO/DISCUSSION -->` block as a Word comment anchored to the nearest text.
2. **Upload the .docx to Google Drive** (or have the user upload it). Google Docs automatically converts Word comments into Google Docs comments, properly anchored.

This approach is headless, fast, and works on any OS. **Try this first.**

If the user specifically needs comments added to an *existing* Google Doc (not a new upload), or if the docx approach doesn't preserve anchoring correctly, fall back to the browser automation approach below.

---

## Fallback: Browser automation (macOS only)

### Why this exists

The Google Drive API cannot create properly anchored comments on Google Doc tabs. The internal `kix.*` paragraph IDs required for comment anchoring are not exposed through any API. The only working approach is browser-based keyboard automation through Chrome + macOS System Events.

### Prerequisites

- **macOS** (uses AppleScript / System Events)
- **Google Chrome** with the target Google Doc open and in the foreground
- **"Allow JavaScript from Apple Events"** enabled in Chrome (View > Developer > Allow JavaScript from Apple Events)
- The tab containing the target content **must be the first/default tab** in the Google Doc
- `gws` CLI installed and authenticated (for cleanup of any stale comments)

## Workflow

### Step 1: Extract comments from the markdown file

Read the markdown file and extract all `<!-- COMMENT: ... -->`, `<!-- TODO: ... -->`, and `<!-- DISCUSSION: ... -->` blocks. For each one, identify the text immediately following it (or preceding it) that should serve as the anchor/search string in the Google Doc. The anchor text must be a unique substring that appears in the Google Doc.

### Step 2: Build comment list

Create a list of `(search_text, comment_text)` tuples where:
- `search_text`: A short unique phrase (30-60 chars) from the manuscript text near the comment that can be found via Google Docs' Find feature. Must be unique within the document.
- `comment_text`: The comment content (stripped of the `<!-- COMMENT:` / `-->` wrapper). Keep under ~500 chars. Use `--` instead of em dashes. Avoid special characters that might break clipboard pasting.

### Step 3: Automate comment creation

For each comment, the automation does:

1. **Open Find** (Cmd+F) by dispatching a keyboard event to the Google Docs text event iframe:
   ```javascript
   var iframe = document.querySelector('iframe.docs-texteventtarget-iframe');
   var body = iframe.contentDocument.body;
   body.focus();
   body.dispatchEvent(new KeyboardEvent('keydown', {
     key:'f', code:'KeyF', keyCode:70, metaKey:true, bubbles:true, cancelable:true
   }));
   ```

2. **Type search text** into the Find input: focus `.docs-findinput-input`, then paste from clipboard via System Events `keystroke "v" using {command down}`.

3. **Press Enter** (System Events `key code 36`) to execute the search, then **Escape** (`key code 53`) to close Find while keeping the selection.

4. **Open comment dialog** (Cmd+Option+M) by dispatching to the iframe:
   ```javascript
   body.dispatchEvent(new KeyboardEvent('keydown', {
     key:'m', code:'KeyM', keyCode:77, metaKey:true, altKey:true, bubbles:true, cancelable:true
   }));
   ```

5. **Verify** the comment dialog opened by checking for `.docos-input-textarea.docos-input-contenteditable` being visible.

6. **Paste comment text**: focus the comment input via JS, then paste from clipboard via System Events.

7. **Submit** with `keystroke return using {command down}` via System Events.

8. **Verify** submission by checking the comment input is no longer visible.

### Key implementation details

- **JavaScript events go through the iframe**: Google Docs captures keyboard events in `iframe.docs-texteventtarget-iframe`. Dispatching to `document` directly does nothing.
- **Synthetic JS keyboard events work for Find and Comment dialog** but NOT for typing text or submitting. Those must go through OS-level System Events.
- **System Events requires Chrome to be focused and frontmost.** This cannot run headlessly.
- **Timing**: Use delays between steps (0.5-1.5s). The comment dialog takes ~1s to open. Submission takes ~1.5s to process.
- **Clipboard for text input**: Use `pbcopy` to set clipboard, then System Events `Cmd+V` to paste. This handles special characters and long text reliably.

### Step 4: Cleanup

After all comments are created, optionally verify via the Drive API:
```bash
gws drive comments list --params '{"fileId": "DOC_ID", "fields": "comments(id,content,anchor,quotedFileContent)"}'
```

To delete comments (e.g., stale ones from failed attempts):
```bash
gws drive comments delete --params '{"fileId": "DOC_ID", "commentId": "COMMENT_ID"}'
```

## Reference: Python automation script structure

```python
import subprocess, json, time

def run_applescript(script):
    result = subprocess.run(['osascript', '-e', script], capture_output=True, text=True)
    return result.stdout.strip()

def js_execute(js_code):
    escaped = js_code.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
    script = f'tell application "Google Chrome"\nset result to execute active tab of front window javascript "{escaped}"\nreturn result\nend tell'
    return run_applescript(script)

def set_clipboard(text):
    process = subprocess.Popen(['pbcopy'], stdin=subprocess.PIPE)
    process.communicate(text.encode('utf-8'))

def system_keystroke(key_expr, modifiers=None):
    if modifiers:
        mod_str = ', '.join(modifiers)
        script = f'tell application "System Events"\ntell process "Google Chrome"\nkeystroke {key_expr} using {{{mod_str}}}\nend tell\nend tell'
    else:
        script = f'tell application "System Events"\ntell process "Google Chrome"\nkeystroke {key_expr}\nend tell\nend tell'
    run_applescript(script)

def system_keycode(code, modifiers=None):
    if modifiers:
        mod_str = ', '.join(modifiers)
        script = f'tell application "System Events"\ntell process "Google Chrome"\nkey code {code} using {{{mod_str}}}\nend tell\nend tell'
    else:
        script = f'tell application "System Events"\ntell process "Google Chrome"\nkey code {code}\nend tell\nend tell'
    run_applescript(script)
```

## What does NOT work (and why)

- **Drive API JSON anchors** (`{"a":[{"txt":{"o":N,"l":L}}]}`): Returns "Original content deleted" for non-default tabs. The offset/length format is undocumented and tab-unaware.
- **Drive API with heading IDs** (`h.xxxx`): Same result.
- **Docs API `createNamedRange`**: Returns a `kix.*` ID, but it's a named-range type ID, not a comment-anchor type. Comments created with it show "Original content deleted".
- **DOM element IDs**: Google Docs uses canvas rendering. Paragraph elements with `kix` IDs don't exist in the DOM.
- **Synthetic `KeyboardEvent` for typing/submitting**: Google Docs ignores synthetic keyboard events for text input and comment submission. Only real OS-level keystrokes work for those actions.
