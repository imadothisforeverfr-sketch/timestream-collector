# Timestream Collector: handoff

## START HERE

**Goal:** a separate tool that feeds Timestream through its `match-ingest.v1` inbox
(`%AppData%\Timestream\inbox\`), with no coupling to Timestream's code, repo or release zip. Same code for the
user's own build and the public one; only `collector.json` (key, `own_uid`, `my_name`) and `state\` differ.

**Status (2026-12-18):** v0.3.1, synced to the contract the main Timestream session confirmed on 2026-12-18
(kinds incl. `ocr` / `external_adapter`, mode `18v18`, result `draw`, any `*uid` key outside `me` rejected,
`source.confidence` a 0..1 number, `source.needs_review`). `collector.example.json` uses `profile: confirmed`;
with no `collector.json` the collector still writes the 2.0.1 form. 76 tests pass (system Python and `.venv`);
Timestream's current validator (loaded in memory from a scratch copy, then deleted) accepted all 8 sample files
from both profiles. Earlier, v0.3.0: sources, in cascade order: `external_adapter` (MarvelRivalsAPI.com v2, your
own post-match history, opt-in, off by default) → `manual_import` → `local_cv` (screen reading). `router.py`
holds screen reads while the API may still bring the same match, and falls back to them on 429 / timeout /
error / miss. Ledger now matches the same match across sources and resolves drafts. Neither the API nor a real scoreboard has been tried live.

**Decision (user, 2026-12-18):** the API adapter is allowed, overriding the earlier "no unofficial API" pause,
for own-player post-match history only. Still never: scraping, game memory/DLL hooks, Overwolf, live
ban/pick or enemy-roster lookups. The user updates Timestream's `INGEST_CONTRACT.md` in the main chat; this
repo never edits it.

**What worked:**
- Windows OCR from Python (winrt packages) works on this PC; saved screenshots decode with Windows' own decoder.
- Parser reads the synthetic scoreboard fixtures the same way at 720p, 1080p, 1440p ultrawide, 125/150/200% scaling.
- Timestream's validator code (copied to scratch, loaded in memory with `Add-Type`, then deleted) accepted the
  sample, the quick play, competitive and 18v18 OCR files, and the native `mode 18v18` / `kind ocr` form.
- API path tested only with fake replies built from the public docs' field list (no network in tests).

**What failed and why:**
- A compiled `.exe` in Temp was flagged by antivirus and blocked; validator cross-checks use `Add-Type` only now.
- No real scoreboard has been read yet (game not running during the build).
- marvelrivalsapi.com itself returned 502 when read on 2026-12-18; only docs.marvelrivalsapi.com loaded. Not
  found there: parameter types/defaults, the `game_mode_id` / map id lists, whether `match_time_stamp` is the
  start or the end, and the terms of service. The adapter reads it as the start (end = start + duration).

**Open questions for the live API check:** the real `player_uid` / `match_uid` types, `match_play_duration`
units (seconds assumed), `X-RateLimit-Reset` form (epoch assumed, small values read as seconds), the id → name
lists for `external.game_modes` / `external.maps`. Timestream's validator wasn't re-run on an API file (method
`api`, kind `other`): the collector's own check passes.

**Contract notes:** `docs/INGEST_CONTRACT.md` and the validator were updated together (11:28-11:29, 2026-12-18)
and agree. Timestream is first-write-wins; reconciling stays in the collector. The collector stays stricter than
the contract: it never sends any player ID, even your own in `me`.

**Files:** `collector.py`, `collector.example.json`, `requirements-cv.txt`, `timestream_collector\{cli,config,compat,
contract,inbox,ledger,router,sample}.py`, `timestream_collector\adapters\*.py`, `timestream_collector\local_cv\{parse,
machine,ocr,capture}.py` + `game_names.json`, `tests\test_collector.py`, `tests\test_local_cv.py`,
`tests\test_external.py`, `tests\fixtures\*`.

**Next step:** the live check, with Timestream restarted on the build that has the 2026-12-18 contract:
copy `collector.example.json` to `collector.json` (sets `profile: confirmed`, add `my_name`), then
`python collector.py --sample` and `--status` (file in `done\`). Then, if they want the API: key + `own_uid` +
`external.enabled` in `collector.json`, `python collector.py --once`, check the file in `done\` and fill
`external.game_modes` from what comes back. Then one real match with `--watch` to tune the parser.

**Waiting on the user:** confirmation of the Timestream build; `collector.json` (`my_name`, and for the API the
key + `own_uid`); reading MarvelRivalsAPI.com's terms.

## Log

- 2026-12-18: v0.3.1: confirmed contract sync (enums, `*uid` rule, confidence number + needs_review), 76 tests.
- 2026-12-18: v0.3.0: opt-in MarvelRivalsAPI adapter, cascade router, cross-source ledger, 68 tests.
- 2026-12-18: v0.2.0: local_cv engine, compat profiles, ledger, own-UID check, 51 tests.
- 2026-12-18: v0.1.0 skeleton; contract audit and tests; git repo (local only).
