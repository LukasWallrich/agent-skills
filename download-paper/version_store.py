"""Where copies of a paper are kept by version, and the gate every candidate passes.

One paper has one cache entry. `<md5>.pdf` holds the version of record, or a copy whose
version was never judged. A lesser copy has the same prefix and a flag, such as
`<md5>--preprint.pdf`. `<md5>.version.json` holds the verdicts by file name, and counts
only while the SHA-256 in it is the file's: scripts that write the plain name directly
leave a verdict that no longer matches, and the file is judged again.
"""

import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import identity_rules
import pdf_version as pv

FLAGS = {pv.IN_PRESS: "--in-press", pv.UNKNOWN: "--unknown", pv.ACCEPTED: "--accepted",
         pv.MANUSCRIPT: "--manuscript", pv.PREPRINT: "--preprint"}
#: Lesser copies, best first.
ORDER = [pv.PUBLISHED, pv.IN_PRESS, pv.UNKNOWN, pv.ACCEPTED, pv.MANUSCRIPT, pv.PREPRINT]
LEVELS = {"issue": {pv.PUBLISHED}, "published": {pv.PUBLISHED},
          "in_press": {pv.PUBLISHED, pv.IN_PRESS},
          "accepted": {pv.PUBLISHED, pv.IN_PRESS, pv.ACCEPTED}}
CHOICES = ["any", "accepted", "in_press", "published", "issue"]
VERSION_HELP = ("The least version accepted: any (default; published preferred, anything else is "
                "returned with a warning), accepted, in_press (still being edited: proofs), published "
                "(the version of record) or issue (the version of record with its volume printed)")


def log(msg):
    print(msg, file=sys.stderr)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def flagged(path, version, sha=""):
    """`path` with the version's flag before the extension (and a short hash, if given)."""
    stem, ext = os.path.splitext(str(path))
    return f"{stem}{FLAGS[version]}{'-' + sha[:8] if sha else ''}{ext}"


def meets(verdict, level):
    version = verdict["version"]
    if level == "any":
        return version != pv.SUPPLEMENT
    if level == "issue" and verdict.get("stage") != "issue":
        return False
    return version in LEVELS[level]


def rank(verdict):
    """Smaller is better; a copy that cannot be judged ranks with an unknown one."""
    version = verdict["version"]
    if version == pv.PUBLISHED:
        return 0 if verdict.get("stage") == "issue" else 1
    return 1 + ORDER.index(version if version in ORDER else pv.UNKNOWN)


class VersionStore:
    """One DOI's copies, locally and in the shared cache."""

    def __init__(self, doi, plain, record, r2=None, share=None, force=False):
        """`record()` gives the Crossref record, and is called only when a file must be judged.
        `share(path, name, route, overwrite)` uploads one file."""
        self.doi = doi
        self.plain = str(plain)
        self._record = record
        self._record_value = None
        self.r2 = r2
        self._share = share
        self.force = force
        self._remote = None

    # ---- verdicts -----------------------------------------------------------------
    @property
    def record(self):
        if self._record_value is None:
            self._record_value = self._record() or {}
        return self._record_value

    @property
    def is_preprint_doi(self):
        return self.record.get("type") == "posted-content"

    @property
    def sidecar(self):
        return os.path.splitext(self.plain)[0] + ".version.json"

    def _local_labels(self):
        try:
            with open(self.sidecar) as f:
                return json.load(f).get("files", {})
        except (OSError, ValueError, AttributeError):
            return {}

    def remote_labels(self):
        if self._remote is None:
            data = self.r2.fetch_json(os.path.basename(self.sidecar)) if self.r2 else None
            files = data.get("files") if isinstance(data, dict) else None
            self._remote = files if isinstance(files, dict) else {}
        return self._remote

    def _stored(self, sha, labels):
        """A verdict for these bytes: one a person gave, or one by the current rules."""
        found = [v for v in labels.values() if isinstance(v, dict) and v.get("sha256") == sha]
        manual = [v for v in found if v.get("by") == "manual"]
        return next(iter(manual or [v for v in found if v.get("rules") == pv.RULES]), None)

    def judge(self, path, host=None):
        sha = sha256(path)
        local = self._stored(sha, self._local_labels())
        if local and (local.get("by") == "manual" or not host):
            return local
        remote = self._stored(sha, self.remote_labels())
        if remote and remote.get("by") == "manual":
            return remote
        try:
            text, count, creator, _ = pv.read_pdf(path)
            verdict = pv.judge(text, count, self.record, self.doi, host, creator)
        except (OSError, subprocess.SubprocessError) as error:
            verdict = {"version": pv.NOT_JUDGED, "stage": None, "rules": pv.RULES,
                       "evidence": [f"could not be read: {type(error).__name__}"]}
        return {**verdict, "sha256": sha, "host": host, "by": "rules"}

    def _save_labels(self, changes):
        """`changes` maps a file name to its label, or to None when the file has moved away."""
        labels = {k: v for k, v in {**self._local_labels(), **changes}.items() if v}
        try:
            os.makedirs(os.path.dirname(self.sidecar), exist_ok=True)
            self._write(self.sidecar, json.dumps({"doi": self.doi.lower(), "files": labels}, indent=1).encode())
        except OSError as error:
            log(f"The version label could not be saved: {error}")

    def save_remote_labels(self, changes):
        if not self.r2:
            return
        self._remote = None               # another device may have added a label meanwhile
        labels = {k: v for k, v in {**self.remote_labels(), **changes}.items() if v}
        self._remote = labels
        self.r2.store_json(os.path.basename(self.sidecar), {"doi": self.doi.lower(), "files": labels})

    def label_shared(self, name, verdict):
        """Record what a shared object was judged to be, if its label does not say so already."""
        there = self.remote_labels().get(name) or {}
        if self._labelled(verdict) and any(there.get(k) != verdict.get(k) for k in ("sha256", "version", "stage", "rules")):
            self.save_remote_labels({name: self._label(verdict, there.get("route"))})

    @staticmethod
    def _write(path, data):
        folder = os.path.dirname(path)
        handle, part = tempfile.mkstemp(dir=folder, prefix="part-")
        try:
            with os.fdopen(handle, "wb") as f:
                f.write(data)
            os.replace(part, path)
        finally:
            if os.path.exists(part):
                os.unlink(part)

    @staticmethod
    def _label(verdict, route):
        return {**{k: v for k, v in verdict.items() if k != "path"},
                "route": route or verdict.get("route"), "judged": time.strftime("%Y-%m-%d")}

    def _labelled(self, verdict):
        return verdict["version"] != pv.NOT_JUDGED

    # ---- local files ----------------------------------------------------------------
    def local_paths(self):
        stem = os.path.splitext(self.plain)[0]
        return [p for p in [self.plain] + sorted(glob.glob(glob.escape(stem) + "--*.pdf")) if os.path.exists(p)]

    def local(self, valid):
        """[(path, verdict)] of the copies held here, best first. A plain copy shown to be a
        lesser version moves to its flagged name."""
        held = []
        for path in self.local_paths():
            if not valid(path):
                continue
            verdict = self.judge(path)
            if path == self.plain:
                if verdict["version"] in FLAGS and verdict["version"] != pv.UNKNOWN and not self.is_preprint_doi:
                    path = self._move_aside(verdict)
                elif self._labelled(verdict) and self._local_labels().get(os.path.basename(path)) != verdict:
                    self._save_labels({os.path.basename(path): self._label(verdict, None)})
            held.append((path, verdict))
        return sorted(held, key=lambda item: rank(item[1]))

    def mark_checked(self, path, verdict):
        """Record that `path` passed the current identity rules. Returns its verdict."""
        verdict = {**verdict, "identity": identity_rules.RULES}
        if self._labelled(verdict):
            self._save_labels({os.path.basename(path): self._label(verdict, verdict.get("route"))})
        return verdict

    def set_aside(self, path, reason):
        """Move a copy that is not this paper to `rejected/`, where no lookup finds it."""
        folder = os.path.join(os.path.dirname(self.plain), "rejected")
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, os.path.basename(path))
        sha = sha256(path)
        if os.path.exists(dest):
            dest = flagged(dest, pv.UNKNOWN, sha)
        os.replace(path, dest)
        self._save_labels({os.path.basename(path): None})
        with open(os.path.join(folder, "rejected.jsonl"), "a") as f:
            f.write(json.dumps({"doi": self.doi.lower(), "file": os.path.basename(dest), "sha256": sha,
                                "reason": reason, "date": time.strftime("%Y-%m-%d")}) + "\n")
        return dest

    def _flag_path(self, verdict):
        path = flagged(self.plain, verdict["version"])
        if os.path.exists(path) and sha256(path) != verdict["sha256"] and verdict["version"] == pv.UNKNOWN:
            path = flagged(self.plain, pv.UNKNOWN, verdict["sha256"])
        return path

    def _move_aside(self, verdict):
        # A published copy (online first, replaced by the issue) has no flag of its own; its label keeps the verdict.
        flag = verdict["version"] if verdict["version"] in FLAGS else pv.UNKNOWN
        dest = self._flag_path({**verdict, "version": flag})
        if os.path.exists(dest) and sha256(dest) != verdict["sha256"]:
            dest = flagged(self.plain, flag, verdict["sha256"])
        os.replace(self.plain, dest)
        self._save_labels({os.path.basename(self.plain): None,
                           os.path.basename(dest): self._label(verdict, None)})
        return dest

    def place(self, tmp, verdict, route, share=True):
        """Move `tmp` to the name its version has. Returns (path, verdict) of the copy now held there."""
        version = verdict["version"]
        plain = version not in FLAGS or self.is_preprint_doi
        dest = self.plain if plain else self._flag_path(verdict)
        if plain and os.path.exists(dest) and sha256(dest) != verdict["sha256"]:
            held = self.judge(dest)
            better = rank(verdict) < rank(held)
            if not better and not (self.force and rank(verdict) == rank(held)):
                if held["version"] == pv.PUBLISHED and version != pv.PUBLISHED:
                    dest = flagged(self.plain, pv.UNKNOWN, verdict["sha256"])     # cannot be judged
                else:
                    os.unlink(tmp)
                    return dest, held
            elif better:
                self._move_aside(held)
        elif not plain and os.path.exists(dest) and sha256(dest) != verdict["sha256"]:
            dest = flagged(self.plain, version, verdict["sha256"])
        os.replace(tmp, dest)
        if self._labelled(verdict):
            self._save_labels({os.path.basename(dest): self._label(verdict, route)})
        if share and self._share:
            self._share_copy(dest, verdict, route)
        return dest, verdict

    def _share_copy(self, path, verdict, route):
        """Upload. A published copy replaces a lesser plain one, which is first copied to its flagged
        name; nothing else replaces a published one."""
        name = os.path.basename(path)
        overwrite = self.force
        if self.r2 and self.r2.exists(name):
            there = self.remote_labels().get(name) or {}
            known = there.get("version")
            if there.get("sha256") == verdict["sha256"]:
                return
            if path == self.plain and verdict["version"] == pv.PUBLISHED:
                overwrite = self.force or known != pv.PUBLISHED or rank(verdict) < rank(there)
                if overwrite and not self._set_aside_shared(name, there):
                    log("The shared copy was left as it is: it could not be set aside")
                    return
            elif known == pv.PUBLISHED:
                overwrite = False
            if not overwrite:
                return          # the copy already shared stays
        if self._share(path, name, route, overwrite) and self._labelled(verdict):
            self.save_remote_labels({name: self._label(verdict, route)})

    def _set_aside_shared(self, name, label):
        """Copy a shared object that is about to be replaced to its flagged name."""
        flag = label.get("version") if label.get("version") in FLAGS else pv.UNKNOWN
        aside = os.path.basename(flagged(self.plain, flag))
        if self.r2.exists(aside):
            aside = os.path.basename(flagged(self.plain, flag, label.get("sha256") or f"{time.time_ns():x}"[-8:]))
        if not self.r2.copy(name, aside):
            return False
        if label:
            self.save_remote_labels({aside: label})
        return True


class Gate:
    """Judges candidates against the version wanted, and keeps what it has seen for the report."""

    def __init__(self, store, level="any"):
        self.store = store
        self.level = level
        self.accepted = None      # (path, verdict, route)
        self.best = None          # the best copy that is not accepted outright
        self.rejected = []
        self.from_shared = False  # a lesser copy came from R2: no new search in an ordinary call

    @property
    def strict(self):
        return self.level != "any"

    def satisfied_by(self, verdict):
        """Whether the search can stop. In an ordinary call only a lesser version keeps it going."""
        if self.strict:
            return meets(verdict, self.level)
        return verdict["version"] not in FLAGS and verdict["version"] != pv.SUPPLEMENT or self.store.is_preprint_doi

    def _note(self, verdict, route, path=None):
        self.rejected.append({"route": route, "source": verdict.get("host"), "version": verdict["version"],
                              "stage": verdict.get("stage"), "sha256": verdict.get("sha256"),
                              "evidence": verdict.get("evidence", [])[:4], "kept": path})

    def consider(self, tmp, route, host=None, shared=False):
        """File `tmp`, an identity-checked PDF, under its version. True when it is good enough."""
        verdict = self.store.judge(tmp, host)
        if verdict["version"] == pv.SUPPLEMENT:
            log(f"    {route}: a supplementary file, not the article")
            self._note(verdict, route)
            os.unlink(tmp)
            return False
        verdict = {**verdict, "identity": identity_rules.RULES}
        if shared:
            self.store.label_shared(shared, verdict)
        path, verdict = self.store.place(tmp, verdict, route, share=not shared)
        return self.offer(path, verdict, route, bool(shared))

    def offer(self, path, verdict, route, shared=False):
        """The same for a copy that is already filed."""
        if self.satisfied_by(verdict):
            self.accepted = (path, verdict, route)
            return True
        log(f"    {route}: {verdict['version']} ({'; '.join(verdict.get('evidence', [])[:2])})")
        if verdict["version"] != pv.SUPPLEMENT:
            self._note(verdict, route, path)
            if not self.best or rank(verdict) < rank(self.best[1]):
                self.best = (path, verdict, route)
        self.from_shared = self.from_shared or shared
        return False

    def only_lookups_left(self):
        """Ordinary call holding a copy of unknown version: published locations and publisher APIs only."""
        return not self.strict and bool(self.best) and self.best[1]["version"] == pv.UNKNOWN

    @property
    def result(self):
        """(path, verdict, route) to return, or None."""
        return self.accepted or (None if self.strict else self.best)

    @property
    def wrong_version_only(self):
        """The paper was found, and every copy was judged to be a version that is not good enough."""
        return (not self.result and bool(self.rejected)
                and all(r["version"] not in (pv.NOT_JUDGED, pv.NOT_APPLICABLE) for r in self.rejected))

    def report(self):
        path, verdict, route = self.result or (None, {}, None)
        kept = {path}
        return {"doi": self.store.doi, "required": self.level, "met": bool(self.accepted),
                "version": verdict.get("version"), "stage": verdict.get("stage"), "route": route,
                "source": verdict.get("host"), "sha256": verdict.get("sha256"), "path": path,
                "by": verdict.get("by"), "rules": pv.RULES, "evidence": verdict.get("evidence", []),
                "rejected": [r for r in self.rejected if r["kept"] not in kept or not r["kept"]]}

    def print_report(self, file=None):
        line = json.dumps(self.report(), ensure_ascii=False)
        log(f"PDF_VERSION={line}")
        if self.result and not self.accepted:
            log(f"WARNING: not shown to be the published version ({self.result[1]['version']}): {self.result[0]}")
        if file:
            with open(file, "a") as f:
                f.write(line + "\n")


def copy_to_temp(path, folder):
    handle, part = tempfile.mkstemp(dir=folder, prefix="part-", suffix=".pdf")
    os.close(handle)
    shutil.copyfile(path, part)
    return part
