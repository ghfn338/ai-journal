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

## Real Codex demo

Run on Windows with MXC and the verified Codex CLI 0.177.4 on PATH:

~~~sh
python -m ai_journal demo
~~~

On first use, sign in to ChatGPT in the separate local demo profile:

~~~powershell
$previousCodexHome = $env:CODEX_HOME
try {
    $env:CODEX_HOME = Join-Path $env:LOCALAPPDATA 'AIJournal-CodexDemo'
    New-Item -ItemType Directory -Path $env:CODEX_HOME -Force | Out-Null
    codex.exe -c 'cli_auth_credentials_store="file"' login
} finally {
    $env:CODEX_HOME = $previousCodexHome
}
~~~

Select ChatGPT sign-in. The demo uses this profile automatically and leaves the
regular Codex profile untouched. MXC grants the trusted CLI write access to its
demo profile. The model's tool profile does not include it.

The demo generates a fictional telescope calibration chat and a disposable
vault. It creates decision ALPHA, revises it to BETA with history, then checks
that the unchanged run leaves the checkpoint and Markdown byte-for-byte intact
without making another model call. It prints the structured model proposals,
usage if provided, and the generated knowledge and daily Markdown before
removing the temporary files.

The complete CLI process runs under a narrow MXC profile. Application state
goes to the temporary area and saved authentication is available to Codex
only through its native store. The demo uses a text-only model catalog,
disables tool features, and requires structured JSON. Python commits after
the normal update validation. The working update command retains the existing
T-03 block when an approved product transport is unavailable.

## Synthetic demo

```sh
python -m unittest discover -s tests -p test_update.py -k test_synthetic -v
```

This test injects a deterministic fake into the same entry point. Expect two
`Updated` messages with daily paths, then `No changes` and `OK`. It checks
that B supersedes A, both versions retain source links, two events remain
in the daily journal and a new process adds no duplicates. The test removes
its synthetic files on completion.

Set AI_JOURNAL_DEMO_MAX_CALLS before starting the demo to change the per-run
attempt quota. The default is 2. Values from 0 to 999999 are accepted.
An attempt consumes quota when handed to the model runner, including a failed
attempt. The counter resets with the adapter and is not a daily or monetary
limit. The built-in demonstration needs two attempts for its two updates.

Configuration and source JSON are limited to 4 MiB per file. Model output
and diagnostics are captured with separate 512 KiB limits. Setup stdout has a
4 MiB limit for the bundled catalog. Exceeding a limit fails the current
update before canonical commit. See the [security checklist](docs/security-checklist.md)
for open limitations and the [recovery procedure](docs/security-operations.md)
for backup and incident handling.

## Obsidian reading vault

Choose a separate output directory and generate the reading vault from committed
local data. Open that directory in Obsidian and start at AI Journal.md.

~~~powershell
python -m ai_journal present --runtime C:/demo/runtime --vault C:/demo/managed --output C:/demo/reading
~~~

Run the same command with the same absolute output directory after each
update. Open that directory once in Obsidian. The reading vault exposes
Projects, Personal Knowledge, the daily journal, and Needs Attention.
Set the source's project to @personal in the existing source configuration
for personal knowledge.

The inventory and recovery journal are kept in the canonical runtime. Each
changed page is replaced individually. During publication Obsidian can see
an intermediate set. The next run rolls back an unfinished publication before
retrying it, or completes cleanup after a committed publication. User files,
including .obsidian, are outside the inventory. A modified generated file or
a path already used by a user file stops publication. Keep the original
runtime and managed vault available for source and canonical links.

If every generated page was lost, run the same command with --rebuild to
restore the set in place. The flag refuses if any previously managed path
still contains a file. Obsidian settings and unmanaged notes stay in place.
