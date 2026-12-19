# Tika demo

StormCrawler crawls a local web server and hands each page, PDF and CSV it fetches to Tika
over gRPC with `ParseBytes` (empty bodies aside). Tika parses the bytes the crawler already
has, so nothing is downloaded twice, and sends back a typed `Document`.

The crawl also writes what it fetched to a WARC file. After the crawl the file goes to an S3
store and Tika gets its key with `FetchAndParseStream`. Tika fetches the object itself and
answers with one message per WARC record, then one final `Document`. `verify.py` checks both
results.

`ParseBytes`, `FetchAndParseStream` and `Document` aren't released yet. Tika is built from the
[`tika-demo-3`](https://github.com/ai-pipestream/tika/tree/tika-demo-3) tag of
ai-pipestream/tika: `main` plus [TIKA-4766](https://issues.apache.org/jira/browse/TIKA-4766),
[TIKA-4795](https://issues.apache.org/jira/browse/TIKA-4795) and the streaming calls of
[TIKA-4771](https://issues.apache.org/jira/browse/TIKA-4771).

## Run it

You need Java 25, Maven, Docker and Python 3.9+ (Linux, macOS or WSL2).

```sh
git clone https://github.com/dpol1/tika-demo.git
git clone --depth 1 --branch tika-demo-3 https://github.com/ai-pipestream/tika.git tika-4795-demo
cd tika-4795-demo
./mvnw -q clean package dependency:build-classpath -pl tika-grpc -am -Pfast \
  -Dmdep.includeScope=runtime -Dmdep.outputFile="$PWD/tika-grpc/target/cp.txt"
cd ../tika-demo
./run.sh
```

It starts Tika, RustFS (the S3 store), URLFrontier and the web server, crawls for two minutes,
parses the WARC by key and runs the checker.
Everything lands in `out/`. Exit code 0 means all checks passed. A recorded run is in
[`sample-run/`](sample-run/).

## How it works

```mermaid
flowchart LR
    frontier[URLFrontier] --> fetcher[fetcher]
    web[web server] --> fetcher
    fetcher --> bolt[ParseBytesBolt]
    bolt -- ParseBytes --> tika[Tika] -- Document --> bolt
    bolt --> jsoup[JSoupParserBolt] --> indexer
    bolt --> results[out/results.jsonl] --> verify[verify.py]
    indexer -- out/index.log --> verify
    web -- access log --> verify
```

[`ParseBytesBolt`](src/main/java/e2e/ParseBytesBolt.java) only uses the classes generated from
Tika's protos. It copies Tika's results into the crawl metadata as `tika.*` and writes one JSON
line per document. For `testPDF.pdf`:

```json
{
  "url": "http://parsebytes.127.0.0.1.nip.io:8099/docs/testPDF.pdf",
  "client_sha256": "8035bc3f748d8b97b8a9978bd812197bf40cf2b294a7e9b30e39d7167ddc720e",
  "origin_sha256": "8035bc3f748d8b97b8a9978bd812197bf40cf2b294a7e9b30e39d7167ddc720e",
  "content_type": "application/pdf",
  "title": "Apache Tika - Apache Tika",
  "status": "STATUS_SUCCESS",
  "pages": 1
}
```

A failed parse is still a normal reply, so the document goes on to the indexer. If Tika is
down, the bolt retries twice and then fails the tuple.

```mermaid
flowchart LR
    fetcher[fetcher] --> warc[out/warc] --> store[RustFS]
    client[FetchByKey] -- key --> tika[Tika]
    store -- object --> tika
    tika -- one message per record --> client
    client --> bykey[out/bykey.jsonl] --> verify[verify.py]
```

StormCrawler's `WARCHdfsBolt` writes the WARC. [`FetchByKey`](src/main/java/e2e/FetchByKey.java)
sends its key and writes one JSON line per message: one for each record, one for each document
inside a record (the two attachments of `testPDF_childAttachments.pdf`), and the final
`Document`. Two settings in [`tika/config.template.json`](tika/config.template.json) matter
here. With `spoolToTemp: false` the S3 fetcher hands Tika the object as a stream. With
`skipContainerDocumentDigest: true` Tika does not read the whole WARC to hash it before the
first record.

## What gets checked

- One GET per URL, and the SHA-256 of the bytes sent matches the one Tika reports.
- Every request gets a matching reply, with no RPC errors.
- PDF title, author, date and page count; a PDF with no extension is still a PDF; PDFs with
  attachments or an owner password parse; the CSV row count comes back as an integer.
- A garbage PDF fails with the parser's error, a cut-off PDF still parses, an empty body is
  never sent.
- `/big`, which the crawler truncates, is sent as truncated and comes back `STATUS_PARTIAL`.
- The `tika.*` fields reach the indexer.
- By key: one WARC record per fetched URL, with the SHA-256 the bolt computed; every record
  parses except the empty body; the two PDF attachments arrive; one final `Document` ends the
  stream.

Details in [`verify.py`](verify.py).

## Typed values

Page and row counts come back as integers. The type comes from the Tika
class that declares the key, but the CSV parser only runs in Tika's child processes, so the
server can't know it. `"typedValues": true` in [`tika/config.template.json`](tika/config.template.json)
makes the child processes report it
([TIKA-4969](https://issues.apache.org/jira/browse/TIKA-4969)).

## Not covered

- `Document` has no extracted text. JSoup still does text and links.
- The bolt does not read the embedded documents of a `ParseBytes` reply. Only the by-key path
  checks embedded documents.
- The checker does not measure when a by-key message arrives or whether Tika writes temp files.
- The two calls answer differently for three fixtures. By key, the garbage PDF has no file
  name and comes back as `application/octet-stream`, `/big` comes back `STATUS_SUCCESS`, and
  the empty body is a `STATUS_PARTIAL` record.
- No content type or charset is sent; Tika detects them. Plain ASCII HTML comes back as
  `windows-1252`.

## Options

| Variable | Default |
|---|---|
| `TIKA_DIR` | `../tika-4795-demo` |
| `TIKA_TARGET` | unset; `host:port` of your own tika-grpc server (the by-key part is skipped) |
| `TIKA_PORT` | 50052, or a free port |
| `RUN_MINUTES` | 2 |
| `FIXTURE_HOST` | a nip.io name for 127.0.0.1 (needs DNS; offline, use `/etc/hosts`) |
| `FIXTURE_BIND` | 127.0.0.1 |
| `S3_PORT` | 9000, or a free port |
| `SC_VERSION`, `STORM_VERSION`, `URLFRONTIER_VERSION`, `RUSTFS_VERSION` | 4.0.0, 3.2.0, 2.6, 1.0.0 |

URLFrontier listens on 7072 and the web server on 8099. Tika listens on all interfaces with no
TLS. Your own server needs the same build and a config like `tika/config.template.json`;
[`run.sh`](run.sh) shows how it's started.

If something breaks, look at `out/tika-server.log` and `out/topology.log`.

## Updating the protos

If `run.sh` says the protos differ, update your Tika checkout and rebuild it first. If they
still differ, copy `document.proto` and `tika_v2.proto` from
`tika-grpc-api/src/main/proto/org/apache/tika/grpc/v2/` into `proto/org/apache/tika/grpc/v2/`,
run [`gen-stubs.sh`](gen-stubs.sh) and put the Tika commit in [NOTICE](NOTICE).

## License

[Apache License 2.0](LICENSE). The protos, generated classes and test PDFs come from Apache
Tika; see [NOTICE](NOTICE).
