#!/usr/bin/env python3
"""Breaks the sample run one field at a time; the named check has to fail and name the document.

    python3 test_verify.py
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

ROWS = [json.loads(line) for line in Path("sample-run/results.jsonl").read_text().splitlines()]
LOG = Path("sample-run/access.log").read_text().splitlines(keepends=True)
INDEX = Path("sample-run/index.log")
BYKEY = [json.loads(line) for line in Path("sample-run/bykey.jsonl").read_text().splitlines()]
EMBEDDED, DOCUMENT = BYKEY[:-1], BYKEY[-1]
# The two documents inside a record: the attachments of testPDF_childAttachments.pdf.
FIRST, SECOND = [p for p in EMBEDDED if p["path"].count("/") > 1]
P5 =next(r["url"] for r in ROWS if urlparse(r["url"]).path == "/p5")


def run(rows, log=LOG, bykey=BYKEY):
    with tempfile.TemporaryDirectory() as tmp:
        results, access, by_key = Path(tmp, "results.jsonl"), Path(tmp, "access.log"), Path(tmp, "bykey.jsonl")
        results.write_text("".join(json.dumps(r) + "\n" for r in rows))
        access.write_text("".join(log))
        by_key.write_text("".join(json.dumps(p) + "\n" for p in bykey))
        return subprocess.run([sys.executable, "verify.py", results, access, "testserver/seeds.txt", INDEX, by_key],
                              capture_output=True, text=True).stdout


def broken(path, **fields):
    return [dict(r, **fields) if urlparse(r["url"]).path == path else r for r in ROWS]


def record(path, **fields):
    return [dict(p, **fields) if p["extra"].get("warc:WARC-Target-URI", "").endswith(path) else p
            for p in EMBEDDED] + [DOCUMENT]


def failed(out, name, path=""):
    return any(line.startswith(f"FAIL  {name}: ") and path in line for line in out.splitlines())


MUST_FAIL_WHEN_EMPTY = ["correlation id echoed", "source url echoed", "byte size echoed", "same sha256",
              "one GET per URL"]
BY_KEY_CHECKS = ["by key: one record per fetched URL", "by key: same bytes as ParseBytes",
                 "by key: records parsed", "by key: attachments and final document"]
CASES = [
    ("correlation id echoed", "/p5", run(broken("/p5", doc_id="crawl:other"))),
    ("correlation id echoed", "/p5", run(broken("/p5", correlation_id=P5, doc_id=P5, reply_correlation_id=P5))),
    ("source url echoed", "/p6", run(broken("/p6", origin_source_uri="http://elsewhere/p6"))),
    ("byte size echoed", "/p7", run(broken("/p7", origin_byte_size=1))),
    ("same sha256", "/p8", run(broken("/p8", origin_sha256="0" * 64))),
    ("same sha256", "/p1", run(broken("/p1", origin_sha256="", client_sha256=""))),
    ("one GET per URL", "/p2", run(ROWS, LOG + [line for line in LOG if line.split()[2] == "/p2"])),
    ("broken pdf reports why", "", run(broken("/bad/garbage.pdf", status="STATUS_SUCCESS", errors=""))),
    ("empty body not sent", "", run(broken("/bad/empty", skipped=None, error="INVALID_ARGUMENT"))),
    ("by key: one record per fetched URL", "", run(ROWS, bykey=BYKEY[1:])),
    ("by key: same bytes as ParseBytes", "/p8", run(ROWS, bykey=record("/p8", origin_sha256="0" * 64))),
    ("by key: records parsed", "/p3", run(ROWS, bykey=record("/p3", status="STATUS_FAILED"))),
    ("by key: attachments and final document", "", run(ROWS, bykey=BYKEY[:-1])),
    ("by key: attachments and final document", "", run(ROWS, bykey=BYKEY + [DOCUMENT])),
    ("by key: attachments and final document", "",
     run(ROWS, bykey=EMBEDDED + [dict(DOCUMENT, embedded_in_document=len(EMBEDDED))])),
    ("by key: attachments and final document", SECOND["path"].rsplit("/", 1)[1],
     run(ROWS, bykey=[SECOND if p is FIRST else p for p in EMBEDDED] + [DOCUMENT])),
]

assert run(ROWS) == Path("sample-run/verify.txt").read_text(), "sample run output changed"
empty = run([])
assert all(failed(empty, name) for name in MUST_FAIL_WHEN_EMPTY), "a check passed with no results"
no_stream = run(ROWS, bykey=[])
assert all(failed(no_stream, name) for name in BY_KEY_CHECKS), "a by-key check passed with no messages"
for name, path, out in CASES:
    assert failed(out, name, path), f"{name} did not fail naming {path}"
print(f"ok: sample run unchanged, empty run fails, {len(CASES)} broken runs fail")
