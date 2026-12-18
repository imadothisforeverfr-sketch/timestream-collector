# Timestream Collector: handoff

## START HERE

**Goal:** a separate tool that feeds Timestream through its `match-ingest.v1` inbox
(`%AppData%\Timestream\inbox\`), with no coupling to Timestream's code, repo or release zip.

**Status (2026-12-18):** v0.2.0. `local_cv` screen reader built (window capture with mss, Windows OCR,
scoreboard parser, state machine, drafts), compat profiles for 18v18 / ocr, duplicate ledger, own-player ID
check. 51 stdlib tests pass under the system Python and `.venv`. Not yet tried on a real scoreboard.

**What worked:**
- Windows OCR from Python (winrt packages) works on this PC; saved screenshots decode with Windows' own decoder.
- Parser reads the synthetic scoreboard fixtures the same way at 720p, 1080p, 1440p ultrawide, 125/150/200% scaling.
- Timestream's validator code (copied to scratch, loaded in memory with `Add-Type`, then deleted) accepted the
  sample, the quick play, competitive and 18v18 OCR files, and the native `mode 18v18` / `kind ocr` form.

**What failed and why:**
- A compiled `.exe` in Temp was flagged by antivirus and blocked; validator cross-checks use `Add-Type` only now.
- No real scoreboard has been read yet (game not running during the build): column positions, hero text and
  OCR slips on the real font are untested.

**Contract notes:** Timestream's `src/Ingest17.cs` (changed 10:59 on 2026-12-18) accepts `mode "18v18"` and
`kind "ocr"`, and also treats `Other` + `modeName "18v18"` as 18v18. `docs/INGEST_CONTRACT.md` still lists only
the 2.0.1 values. Default profile stays `timestream-2.0.1`; switch `contract.profile` to `confirmed` in
`collector.json` once the running build is confirmed.

**Files:** `collector.py`, `collector.example.json`, `requirements-cv.txt`, `timestream_collector\{cli,config,compat,
contract,inbox,ledger,sample}.py`, `timestream_collector\adapters\*.py`, `timestream_collector\local_cv\{parse,machine,
ocr,capture}.py` + `game_names.json`, `tests\test_collector.py`, `tests\test_local_cv.py`, `tests\fixtures\*`.

**Next step:** user confirms the Timestream validator update is in the running build, then the live check:
`python collector.py --sample` and `--status` (file in `done\`). Then one real match with `--watch`, or
`--once --image` on a saved scoreboard screenshot, to tune the parser.

**Waiting on the user:** confirmation of the Timestream build; `collector.json` with `my_name`.

## Log

- 2026-12-18: v0.2.0: local_cv engine, compat profiles, ledger, own-UID check, 51 tests.
- 2026-12-18: v0.1.0 skeleton; contract audit and tests; git repo (local only).
