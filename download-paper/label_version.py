#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "fetchpdf @ git+https://github.com/The-Metascience-Observatory/fetchpdf@82a4c474178a3e4245da82542c3a25434674e48e",
#   "requests",
#   "ddgs",
#   "boto3",
# ]
# ///
"""Record a person's verdict on one PDF's version, which then stands above the rules.

    label_version.py --doi 10.1234/x --version published --reason "read the first page" file.pdf

The verdict is tied to the file's SHA-256 and kept beside the cache entry, locally and in the
shared cache. It neither copies nor uploads the PDF. Only for a verdict the user gave.
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import download_paper as dp
import pdf_version as pv
import version_store as vs


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--doi", required=True)
    ap.add_argument("--version", required=True, choices=vs.ORDER + [pv.SUPPLEMENT])
    ap.add_argument("--stage", choices=["issue", "online_first"], help="with --version published")
    ap.add_argument("--reason", required=True)
    ap.add_argument("pdf")
    args = ap.parse_args()
    if not dp.validate_pdf(args.pdf):
        raise SystemExit(f"{args.pdf} is not a PDF")
    store = dp.make_gate(args.doi).store
    sha = vs.sha256(args.pdf)
    label = {"version": args.version, "stage": args.stage if args.version == pv.PUBLISHED else None,
             "evidence": [args.reason], "by": "manual", "rules": pv.RULES, "sha256": sha,
             "judged": time.strftime("%Y-%m-%d")}
    names = {n for labels in (store._local_labels(), store.remote_labels())
             for n, v in labels.items() if v.get("sha256") == sha} or {f"manual-{sha[:8]}"}
    for name in names:
        store._save_labels({name: label})
        store.save_remote_labels({name: label})
    print(f"{args.version}: {sha}")


if __name__ == "__main__":
    main()
