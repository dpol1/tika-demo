#!/usr/bin/env python3
"""Reads the lines ParseBytesBolt wrote and the web server's access log, prints one PASS or FAIL
line per check, exits 1 if any check failed.

    python3 verify.py [out/results.jsonl] [out/access.log] [seeds file] [out/index.log] [out/bykey.jsonl]

The documents under /bad/ are broken on purpose; the checks that expect a clean parse skip them.
With the last argument, the lines FetchByKey wrote for the crawl's WARC are checked too.
"""

import hashlib
import json
import os
import re
import sys
from collections import Counter
from urllib.parse import urlparse

RESULTS = sys.argv[1] if len(sys.argv) > 1 else "out/results.jsonl"
LOG = sys.argv[2] if len(sys.argv) > 2 else "out/access.log"
SEEDS = sys.argv[3] if len(sys.argv) > 3 else "testserver/seeds.txt"
INDEX = sys.argv[4] if len(sys.argv) > 4 else "out/index.log"
BYKEY = sys.argv[5] if len(sys.argv) > 5 else None
with open("crawler-conf.yaml") as f:
    limit = re.search(r"^\s*http\.content\.limit:\s*(\d+)", f.read(), re.M)
if not limit:
    sys.exit("crawler-conf.yaml: http.content.limit is missing, and the truncation check needs it")
CONTENT_LIMIT = int(limit.group(1))

failures = []


def check(name, ok, detail):
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    if not ok:
        failures.append(name)


def path_of(url):
    return urlparse(url).path


results = []
try:
    with open(RESULTS) as f:
        results = [json.loads(line) for line in f if line.strip()]
except FileNotFoundError:
    pass  # reported by "every URL once"

# Every seed plus /p1../p9, which the generated pages link to.
with open(SEEDS) as f:
    seeds = [line.strip() for line in f if line.strip()]
expected = {path_of(u) for u in seeds} | {f"/p{i}" for i in range(1, 10)}

got = Counter(path_of(r["url"]) for r in results)
missing = sorted(expected - set(got))
unexpected = sorted(set(got) - expected)
duplicated = sorted(p for p, n in got.items() if n > 1)

check(
    "every URL once",
    not missing and not unexpected and not duplicated and len(results) == len(expected),
    f"{len(results)} results for {len(expected)} expected URLs"
    + (f", missing {missing}" if missing else "")
    + (f", unexpected {unexpected}" if unexpected else "")
    + (f", duplicated {duplicated}" if duplicated else ""),
)

errors = [r for r in results if r.get("error")]
# Every document Tika answered for; the empty body is never sent.
docs = [r for r in results if not r.get("error") and not r.get("skipped")]
# The documents expected to parse cleanly.
good = [r for r in docs if not path_of(r["url"]).startswith("/bad/")]

check("no rpc errors", not errors, "; ".join(f"{r['url']}: {r['error']}" for r in errors) or "none")

# A document the bolt sent as truncated comes back STATUS_PARTIAL; "truncation flag" checks it.
whole = [r for r in good if not r.get("truncated_sent")]
not_clean = [(path_of(r["url"]), r.get("pipes_status"), r.get("status"), r.get("errors")) for r in whole
             if r.get("pipes_status") != "PARSE_SUCCESS" or r.get("status") != "STATUS_SUCCESS" or r.get("errors")]
check("all parse success", bool(whole) and not not_clean,
      not_clean or f"{len(whole)}/{len(whole)} PARSE_SUCCESS, status STATUS_SUCCESS, no parser errors")

# A distinct correlation id detects replies that only echo the source URL.
bad = [(path_of(r["url"]), r["doc_id"], r.get("reply_correlation_id")) for r in docs
       if not (r["doc_id"] == r["correlation_id"] == r.get("reply_correlation_id") != r["url"])]
check("correlation id echoed", bool(docs) and not bad,
      bad or f"{len(docs)}/{len(docs)}, none equal to the URL")

bad = [(path_of(r["url"]), r.get("origin_source_uri")) for r in docs
       if r.get("origin_source_uri") != r["url"]]
check("source url echoed", bool(docs) and not bad,
      bad or f"{len(docs)}/{len(docs)} origin.source_uri == url")

bad = [(path_of(r["url"]), r["bytes"], r.get("origin_byte_size")) for r in docs
       if r.get("origin_byte_size") != r["bytes"]]
check("byte size echoed", bool(docs) and not bad,
      bad or f"{len(docs)}/{len(docs)} origin.byte_size == bytes sent")

# Both sides hashed the bytes independently; an empty hash on the server side does not count.
bad = [(path_of(r["url"]), r["client_sha256"][:12], r["origin_sha256"][:12]) for r in docs
       if not (r["origin_sha256"] and r["origin_sha256"] == r["client_sha256"])]
check("same sha256", bool(docs) and not bad,
      bad or f"{len(docs)}/{len(docs)} sha256 equal, non-empty")

gets = Counter()
try:
    with open(LOG) as f:
        for line in f:
            parts = line.split()
            if len(parts) != 4 or parts[2] == "/robots.txt":
                continue
            gets[(parts[1], parts[2])] += 1
except FileNotFoundError:
    pass


def key(r):
    u = urlparse(r["url"])
    return (u.hostname, u.path)  # the log records the Host header without the port


counts = {path_of(r["url"]): gets[key(r)] for r in results}
bad = {p: n for p, n in counts.items() if n != 1}
check("one GET per URL", bool(docs) and not bad, bad or f"1 GET each for {len(counts)} URLs")


# Files served from disk; the HTML pages are generated and have no file to compare with.
def on_disk(path):
    if path in ("/fixture.pdf", "/fixture.csv"):
        return os.path.join("testserver", path[1:])
    if path == "/octet/blob":
        return os.path.join("testserver", "docs", "testPDF.pdf")
    if path.startswith("/docs/"):
        return os.path.join("testserver", "docs", os.path.basename(path))
    return None


def sha_file(p):
    with open(p, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


served = [r for r in results if on_disk(path_of(r["url"]))]
mismatch = [path_of(r["url"]) for r in served if r.get("client_sha256") != sha_file(on_disk(path_of(r["url"])))]
check("served files unchanged", bool(served) and not mismatch,
      mismatch or f"{len(served)} served files identical end to end")

by_path = {path_of(r["url"]): r for r in docs}

# PDFParserTest supplies the expected title and author.
real = by_path.get("/docs/testPDF.pdf")
check(
    "test pdf metadata",
    bool(real) and real["content_type"].startswith("application/pdf") and real["title"] == "Apache Tika - Apache Tika"
    and "Bertrand Delacrétaz" in real.get("authors", "") and bool(real.get("created"))
    and real.get("pages") == 1 and real.get("pages_type") == "integers",
    {k: real.get(k) for k in ("content_type", "title", "authors", "created", "pages", "pages_type")} if real else "no result",
)

# Same bytes as testPDF.pdf, served as "blob" with content type application/octet-stream.
octet = by_path.get("/octet/blob")
check(
    "detected without name or type",
    bool(real) and bool(octet) and octet["content_type"].startswith("application/pdf") and octet["origin_sha256"] == real["origin_sha256"],
    (octet or {}).get("content_type", "no result"),
)

child = by_path.get("/docs/testPDF_childAttachments.pdf")
check("pdf with attachments parsed", bool(child) and child["content_type"].startswith("application/pdf"),
      {k: child.get(k) for k in ("content_type", "extra_fields", "parsers_used")} if child else "no result")

# Owner password only, so the file is readable.
prot = by_path.get("/docs/testPDF_protected.pdf")
check("protected pdf parsed", bool(prot) and prot["content_type"].startswith("application/pdf") and bool(prot["title"]),
      {k: prot.get(k) for k in ("pipes_status", "title")} if prot else "no result")

# /big is the only fixture that exceeds http.content.limit.
big = by_path.get("/big")
others_flagged = [path_of(r["url"]) for r in docs if r is not big and (r.get("truncated") or r.get("truncated_sent"))]
check(
    "truncation flag",
    bool(big) and big.get("truncated_sent") and big.get("truncated") and big["bytes"] == CONTENT_LIMIT
    and big.get("status") == "STATUS_PARTIAL" and not others_flagged,
    ({k: big.get(k) for k in ("bytes", "truncated_sent", "truncated", "status")} if big else "no result")
    if not others_flagged else f"truncated set on untruncated documents: {others_flagged}",
)

fixture = by_path.get("/fixture.pdf")
check(
    "small pdf metadata",
    bool(fixture) and fixture["content_type"].startswith("application/pdf") and fixture["title"] == "ParseBytes fixture",
    {k: fixture.get(k) for k in ("content_type", "title")} if fixture else "no result",
)

# A header line and 11 data rows; Tika counts the header. The CSV parser declares
# csv:num-rows as an integer.
table = by_path.get("/fixture.csv")
check(
    "csv row count typed",
    bool(table) and table["content_type"].startswith("text/csv") and table.get("rows") == 12
    and table.get("rows_type") == "integers",
    {k: table.get(k) for k in ("content_type", "rows", "rows_type")} if table else "no result",
)

# Random bytes named .pdf: detected as a PDF by name, and PDFBox cannot read them.
garbage = by_path.get("/bad/garbage.pdf")
check(
    "broken pdf reports why",
    bool(garbage) and garbage.get("status") == "STATUS_FAILED" and "PDFParser" in garbage.get("errors", ""),
    {k: garbage.get(k) for k in ("pipes_status", "status")} | {"error": garbage.get("errors", "").split("\n")[0][:80]}
    if garbage else "no result",
)

# The first 40% of testPDF.pdf. PDFBox recovers the page but not the document information at
# the end of the file, so the title is gone while the status still says success.
cut = by_path.get("/bad/truncated.pdf")
check(
    "truncated pdf parsed leniently",
    bool(cut) and cut["content_type"].startswith("application/pdf") and cut.get("status") == "STATUS_SUCCESS"
    and cut["origin_sha256"] == cut["client_sha256"],
    {k: cut.get(k) for k in ("content_type", "status", "title")} if cut else "no result",
)

# ParseBytes rejects empty content, so the bolt does not send it.
empty = next((r for r in results if path_of(r["url"]) == "/bad/empty"), None)
check("empty body not sent", bool(empty) and empty.get("skipped") == "empty content" and not empty.get("error"),
      {k: empty.get(k) for k in ("bytes", "skipped", "error")} if empty else "no result")

# StdOutIndexer prints "url<TAB>value", then one line per mapped metadata value.
indexed = {}
try:
    with open(INDEX) as f:
        current = None
        for line in f:
            k, _, v = line.rstrip("\n").partition("\t")
            if k == "url":
                current = indexed.setdefault(path_of(v), {})
            elif current is not None:
                current.setdefault(k, []).append(v)
except FileNotFoundError:
    pass
pdf_fields = indexed.get("/docs/testPDF.pdf", {})
failed_fields = indexed.get("/bad/garbage.pdf", {})
check(
    "tika fields reach the indexer",
    pdf_fields.get("tika.title") == ["Apache Tika - Apache Tika"] and pdf_fields.get("tika.status") == ["STATUS_SUCCESS"]
    and pdf_fields.get("tika.pages") == ["1"]
    and failed_fields.get("tika.status") == ["STATUS_FAILED"] and bool(failed_fields.get("tika.errors")),
    f"{sum(1 for d in indexed.values() if 'tika.status' in d)} indexed documents carry tika.status; testPDF.pdf "
    + str({k: v for k, v in pdf_fields.items() if k in ("tika.title", "tika.status", "tika.pages")}),
)

if BYKEY:
    # A record of the WARC has a path of one level; a document inside a record has two.
    with open(BYKEY) as f:
        parts = [json.loads(line) for line in f if line.strip()]
    embedded = [p for p in parts if p["part"] == "embedded"]
    top = [p for p in embedded if p["path"].count("/") == 1]
    records = {p["extra"].get("warc:WARC-Target-URI"): p for p in top}
    fetched = {r["url"] for r in results}
    check(
        "by key: one record per fetched URL",
        bool(top) and len(records) == len(top) and set(records) == fetched,
        f"{len(top)} WARC records for {len(fetched)} fetched URLs",
    )

    sent = [r for r in results if r.get("client_sha256")]
    differ = [path_of(r["url"]) for r in sent
              if records.get(r["url"], {}).get("origin_sha256") != r["client_sha256"]]
    check("by key: same bytes as ParseBytes", bool(sent) and not differ,
          differ or f"{len(sent)}/{len(sent)} records carry the sha256 the bolt computed")

    # The empty body is the only record Tika reports as incomplete.
    not_clean = sorted((path_of(p["extra"].get("warc:WARC-Target-URI") or p["path"]), p.get("status"))
                       for p in embedded if p.get("status") != "STATUS_SUCCESS")
    check("by key: records parsed", bool(embedded) and not_clean == [("/bad/empty", "STATUS_PARTIAL")],
          f"{len(embedded) - len(not_clean)}/{len(embedded)} STATUS_SUCCESS, others: {not_clean}")

    parent = next((p for url, p in records.items()
                   if url and path_of(url) == "/docs/testPDF_childAttachments.pdf"), None)
    attachments = [p for p in embedded if parent and p["path"].startswith(parent["path"] + "/")]
    names = sorted(p["path"].rsplit("/", 1)[1] for p in attachments)
    named = names == ["Press Quality(1).joboptions", "Unit10.doc"]
    # The stream ends with one Document that repeats none of the embedded documents.
    documents = [p for p in parts if p["part"] == "document"]
    last = parts[-1] if parts else {}
    check(
        "by key: attachments and final document",
        named and len(documents) == 1 and last.get("part") == "document"
        and last.get("status") == "STATUS_SUCCESS" and last.get("embedded_in_document") == 0,
        f"{len(attachments) if named else names} documents inside testPDF_childAttachments.pdf; {len(documents)} final document, "
        f"last message: {last.get('part')} {last.get('status')}, "
        f"{last.get('embedded_in_document')} embedded documents repeated in it",
    )

print()
if failures:
    print("FAILED:", ", ".join(failures))
    sys.exit(1)
print("ALL CHECKS PASSED")
