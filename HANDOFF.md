# Timestream Collector: handoff

## START HERE

**Goal:** a separate tool that feeds Timestream through its `match-ingest.v1` inbox
(`%AppData%\Timestream\inbox\`), with no coupling to Timestream's code, repo or release.

**Status (2026-12-18):** v0.1.0 skeleton. CLI (`--sample`, `--once`, `--watch`, `--status`,
`--validate`), contract checks, atomic inbox writer, `manual_import` adapter working; `local_cv` and
`external_adapter` are empty placeholders. 20 stdlib unit tests pass.

**What worked:**
- Contract checks in `contract.py` mirror Timestream's `ExternalIngestSource.Validate` and are a bit stricter
  (whole numbers, role/accuracy/replayId/abilities/lobby row shapes, 160-char notes).
- Cross-check: a scratch copy of Timestream's validator class loaded with PowerShell `Add-Type` accepted
  two `--sample` files (7 events, 2 lobby rows) and rejected a negative-kills file and a lobby-UID file
  with the same reasons this tool gives.

**What failed and why:**
- Running a freshly compiled `.exe` from the temp folder is blocked on this PC ("Access is denied"), so the
  C# cross-check uses `Add-Type` instead.
- End-to-end with the real app not done yet: `external_ingest` is off in Timestream's `config.json`, and
  this project never edits Timestream.

**Files:** `collector.py`, `timestream_collector\{__init__,cli,contract,inbox,sample}.py`,
`timestream_collector\adapters\{__init__,base,manual_import,local_cv,external_adapter}.py`,
`tests\test_collector.py`, `imports\example.json.txt`, `README.md`, `.gitignore`.

**Next step:** user enables `"external_ingest": true`, restarts Timestream, runs `python collector.py --sample`,
checks `--status` shows the file in `done\`.

**Waiting on the user:** the end-to-end run above. Git: local repo on `master`, first commit 573efcc, no remote yet.

## Log

- 2026-12-18: project created; contract audit and tests added.
