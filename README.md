# AI Journal

Run from the repository root with Python 3.13 and the standard library.
Keep configuration, authorized local copies, runtime and managed directory
outside the repository. Use separate absolute directories without links.
Create the managed directory first. Reserve its immediate `knowledge/*.md`
and `daily/*.md` for generated notes. Keep the same runtime for snapshot links.

```sh
python -m ai_journal update --config C:/demo/sources.local.json --vault C:/demo/managed
```

Example UTF-8 `sources.local.json`

```json
{"input_root":"C:/demo/input","runtime":"C:/demo/runtime","chats":{
  "demo":{"path":"demo.json","platform":"local","project":"P","origin_ref":"chat-1"}
}}
```

Every listed chat is required. Keep its key stable. Example `C:/demo/input/demo.json`

```json
{"complete":true,"messages":[{"author":"user","content":"A"}]}
```

The runtime filesystem must support hard links. A run recovers interrupted
transactions before loading chat files. Changed inputs can produce local
snapshots, but the product command exits with code 1 and reports T-03 blocked
because isolated Codex transport is unavailable. It cannot commit changed
inputs or substitute a fake. Unchanged snapshots return `No changes` (code 0).

## Synthetic demo

```sh
python -m unittest discover -s tests -p test_update.py -k test_synthetic -v
```

This test injects a deterministic fake into the same entry point. Expect two
`Updated` messages with daily paths, then `No changes` and `OK`. It checks
that B supersedes A, both versions retain source links, two events remain
in the daily journal and a new process adds no duplicates. The test removes
its synthetic files on completion.
