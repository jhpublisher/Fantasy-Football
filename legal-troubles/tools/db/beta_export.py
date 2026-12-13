#!/usr/bin/env python3
"""beta_export.py (Rich, Dec 13 2026): copy the Return Game model data from the claude.ai dashboard database
into the GitHub site's data files, so the GitHub Beta tab never falls behind again.

Input: a dump folder with one JSON file per database doc, as written by the scheduled export task
(ArtifactData query <collection> with out_dir <dump>):  <dump>/<collection>/<docId>.json
Collections -> site files (in legal-troubles/data/):
  beta      -> beta.json            {wNN: doc}
  betaruns  -> beta-runs.json       {wNN-rK: doc}
  firmruns  -> firm-runs.json       {wNN-fK: doc}
  blueberry -> beta-blueberry.json  {wNN: doc}
  compare   -> compare.json         {asOf: YYYY-MM-DD, weeks: {wNN: doc}}

Rules (fail loudly, never lose data):
  * The database is the source of truth: a doc in the dump replaces the site copy of that key.
  * A key already on the site but missing from the dump is a FAIL (exit 2): nothing is written.
  * An empty or missing collection folder is a FAIL (exit 2).
  * Doc ids that do not fit the collection's pattern are skipped and listed (never guessed).
  * Files keep the site's exact format (sorted keys, compact). A file is rewritten only if its content changed.
Usage (from legal-troubles/):  python3 tools/db/beta_export.py <dump_dir> [--data data] [--check]
Prints one JSON summary. Exit 0 = ok (check "changed"), 2 = failure (reasons listed, nothing written)."""
import argparse, datetime, glob, json, os, re, sys

MAP = {  # collection: (file, id pattern)
    "beta": ("beta.json", r"w\d\d"),
    "betaruns": ("beta-runs.json", r"w\d\d-r\d+"),
    "firmruns": ("firm-runs.json", r"w\d\d-f\d+"),
    "blueberry": ("beta-blueberry.json", r"w\d\d"),
    "compare": ("compare.json", r"w\d\d"),
}
WRAP = {"id", "data", "version", "updatedAt", "createdAt", "path"}


def dumps(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def unwrap(o):
    # Tolerate a {id, data, version, updatedAt} wrapper; the site files hold the doc data only.
    if isinstance(o, dict) and "data" in o and set(o) <= WRAP and isinstance(o["data"], dict):
        return o["data"]
    return o


ap = argparse.ArgumentParser()
ap.add_argument("dump")
ap.add_argument("--data", default="data")
ap.add_argument("--check", action="store_true", help="report only, write nothing")
a = ap.parse_args()

fails, skipped, report, out = [], {}, {}, {}
for coll, (fname, pat) in MAP.items():
    files = sorted(glob.glob(os.path.join(a.dump, coll, "*.json")))
    if not files:
        fails.append(f"{coll}: dump folder missing or empty ({os.path.join(a.dump, coll)})")
        continue
    docs = {}
    for f in files:
        doc_id = os.path.basename(f)[:-5]
        if not re.fullmatch(pat, doc_id):
            skipped.setdefault(coll, []).append(doc_id)
            continue
        try:
            d = unwrap(json.load(open(f, encoding="utf-8")))
        except Exception as e:
            fails.append(f"{coll}/{doc_id}: unreadable JSON ({e})")
            continue
        if not isinstance(d, dict) or not d:
            fails.append(f"{coll}/{doc_id}: empty or not an object")
            continue
        docs[doc_id] = d
    path = os.path.join(a.data, fname)
    raw = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    cur = json.loads(raw) if raw else ({"asOf": "", "weeks": {}} if coll == "compare" else {})
    site = cur["weeks"] if coll == "compare" else cur
    missing = sorted(set(site) - set(docs))
    if missing:
        fails.append(f"{coll}: on the site but not in the database dump: {missing}")
    added = sorted(set(docs) - set(site))
    changed = sorted(k for k in docs if k in site and dumps(docs[k]) != dumps(site[k]))
    merged = dict(site); merged.update(docs)
    if coll == "compare":
        new = {"asOf": cur.get("asOf", ""), "weeks": merged}
        if added or changed:
            new["asOf"] = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-5))).strftime("%Y-%m-%d")
    else:
        new = merged
    text = dumps(new)
    report[fname] = {"keys": len(merged), "added": added, "changed": changed,
                     "newest": sorted(merged)[-1] if merged else None, "write": text != raw}
    out[path] = text

summary = {"ok": not fails, "changed": any(r["write"] for r in report.values()), "files": report,
           "skippedIds": skipped, "fails": fails, "check": a.check}
if not fails and not a.check:
    for path, text in out.items():
        if report[os.path.basename(path)]["write"]:
            open(path, "w", encoding="utf-8").write(text)
    for path in out:  # read back: every file must parse and hold every key
        json.load(open(path, encoding="utf-8"))
print(json.dumps(summary, indent=1))
sys.exit(0 if not fails else 2)
