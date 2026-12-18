# Recorded run

`manifest.txt` records the commits, versions, system and file hashes of the run.
`results.jsonl` contains one result per document, `access.log` the HTTP requests,
`verify.txt` the checker output, `index.log` the indexer lines the checker reads, and
`bykey.jsonl` one line per message of the by-key stream.

The run was recorded with `ARCHIVE=1 ./run.sh`, which refuses to start when the demo
checkout or the Tika checkout has uncommitted changes or untracked files. The six files
were then copied from `out/`.
