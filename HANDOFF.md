# Timestream Collector: handoff

## START HERE

**Goal:** a separate tool that feeds Timestream through its `match-ingest.v1` inbox
(`%AppData%\Timestream\inbox\`), with no coupling to Timestream's code, repo or release zip. Same code for the
user's own build and the public one; only `collector.json` (key, `own_uid`, `my_name`) and `state\` differ.

**Status (2026-12-18):** v0.6.0 (uncommitted, includes v0.5.0; v0.4.0 = commit 2ffc034): live read made fast
and calibrated on the user's own screenshots and clips. 142 tests pass (`.venv`). The profile
`calibration\profiles\1680x1050@100\` PASSES `--calibration-check` (10 frames: 2 PNGs, 7 clip frames, 1 clip
stretch 0-177 s). Live events still stay off until the user sets `local_cv.live.enabled`.

**v0.6.0, what the user's HUD turned out to be (1680x1050, 16:10, measured):** no minimap; ult is a % box bottom
right `[0.893, 0.875, 0.976, 0.965]` that turns yellow (~191,131,3) when ready; kill feed top right
`[0.76, 0.02, 0.995, 0.175]` (stops above the FPS overlay), newest row on top, rows ~5-6 s; rows with you are
highlighted white with the enemy's name red (red right = your kill, left = your death) and the two portraits
INSIDE the white at its ends; ally name pill purple, enemy dark red. Scoreboard own row: lighter lilac background
(~140,110,230 vs ~60,40,120) with orange numbers.
- `live.py`: ult box reader (`ult_level`, ring kept for older HUDs), hue-rule team side, highlighted rows
  (`_white_extent`, `_red_side`, pixel-only `_white_rows` for rows OCR misses), portrait boxes inside the
  highlight, PortraitMatcher now a colour histogram (same hero 0.72-0.94, others 0.22-0.42), fuzzy dedupe per
  killer / victim part (two kills by one killer stay two), `minimap_roi` null = no positions.
- Speed: persistent mss grabber, one OCR event loop, top-40 % band triage OCR (full frame on trigger words,
  while the scoreboard stays up, end-of-match states, every 15th poll), kill-feed crop OCR (2x below 900 px),
  `interval_sec` 1, `fast_interval_sec` 0.25 in BANNER / STABLE / LOCKED, `cli.watch` schedules from poll start,
  `--timing`. Before / after (1680x1050, real OCR): grab 15.2 -> 12.3 ms; in-match poll 41.6 -> 16.2 ms;
  scoreboard poll 54.1 -> 49.7 ms; scoreboard showing -> file written 3.04 s -> 0.96 s median (max 3.97 -> 1.20, 6 runs).
- Own row without `my_name`: `row_hilite` = max(gold numbers, lilac background); bar 0.3 with a 0.15 lead
  (measured: own row 0.81, every other row <= 0.10).
- Calibration: `clips.json` (single frames and from / to / step stretches through the tracker, frames read in
  memory via WinRT `MediaComposition`), `sides` expectation, `same_shape` (a 1152x720 clip checks a 1680x1050
  profile), `resolve_key` (same window size, other scale), my_name optional, portrait crops from clip rows.

**Known limits (v0.6.0):**
- On the lossy scoreboard screenshot Windows OCR does not read the own row at all (orange on lilac); tried
  recolouring, binarising, per-cell OCR at 1-3x: no usable numbers. Result: a draft, never another player's row.
  A lossless live grab may read it; unverified until a real match.
- Two victims whose names differ by one character within 8 s count as one kill (indistinguishable from an OCR misread).
- Proficiency Missions tab shows no hero name: nothing is read there (correct, not a guess).
- Only own kills seen in the clip (no own death, no ult ready in a clip); deaths are covered by synthetic tests only.

**Calibration (v0.5.0):** layout and steps in `calibration\README.md`.
- `calibration\profiles\<w>x<h>@<scale>\` (e.g. `1920x1080@100`): `mid_match_ref.png` (lossless), `calibration.json`
  (regions, colours, thresholds, "marks" the user fills, "measured", "check"), `portraits\<hero name>[.ally|.enemy].png`,
  `checks\<frame>.png` + `.expect.json`. Everything but the README is git-ignored (pictures can show the user's name).
- `--calibrate [--profile K] [--out D]`: makes the folders, measures the reference (arrow colour from
  `marks.arrow_at`, ult brightness from `marks.ult_state`, ally / enemy tints from `marks.killfeed_sides`), writes
  crops to `out\calibration\<profile>\`, clears the check.
- `--calibration-check [--profile K] [--out D]`: runs the reader on every unseen `checks\*.png` (a copy of the
  reference fails), compares with `.expect.json`, writes validated dry-run files to `out\dryrun\<profile>\` with
  `source.name` `collector-selftest-calibration`; passes only when every frame matches; exit 1 on fail.
- Neither ever writes to the inbox (`--out` inside or above it is refused).
- Live gate: `local_cv.live.enabled` alone is not enough; the game window's profile (size + `GetDpiForWindow`
  scale) must have `check.passed`. Portraits never guess: confidence >= 0.6 and a 0.15 lead over the next hero,
  else `null`. Kill / death events carry `"hint": {"src": "live_cv", "heroConf": n}` (extra field, ignored by
  Timestream). If in-match extras would get a match file refused they are dropped and the match is sent
  without them (`source.liveDropped`). The scoreboard numbers are never touched by live reading.
- `local_cv\pngio.py`: standard-library PNG reader / writer (8-bit, all filters), Windows decoder as fallback.

**Live check (2026-12-18):** Timestream (running build) took the new `--sample` file into `inbox\done\`, nothing in
`rejected\`. Separately, Timestream's own `ExternalIngestSource.Validate` (lines 1-227 of `src\Ingest17.cs`
copied to scratch, loaded in memory with `Add-Type`, then deleted) accepted the sample in both profiles and a
selftest file with an extra bad proficiency row (read 1 row, skipped 1). The event digest (`Capture202.cs`) was
read, not run: the sample's fight (55-75 s, win) holds its first kill (61 s), so it counts as an opening kill, fight won.

**Still from before:** the opt-in API path and a real end-of-match scoreboard read have not been tried live.
The collector stays stricter than the contract: it never sends any player ID, even your own in `me`.

**Next step:** play one real match with `local_cv.live.enabled: true` and `--watch --timing`; check the
scoreboard own row is read from the lossless grab (else a draft appears in `state\drafts\`), and that kills /
deaths / ult events look right. Add portrait crops of heroes met (`out\calibration\1680x1050@100\portraits\`).

**Waiting on the user:** commit go-ahead for v0.5.0 + v0.6.0; `my_name` (optional now); one real match; the
earlier API items (key + `own_uid`, reading MarvelRivalsAPI.com's terms).

**Files (v0.6.0):** `local_cv\live.py`, `local_cv\calibration.py`, `local_cv\capture.py`, `local_cv\ocr.py`,
`local_cv\parse.py`, `adapters\local_cv.py`, `cli.py`, `config.py`, `__init__.py`, `requirements-cv.txt`,
`tests\test_live.py`, `tests\test_calibration.py`, new `tests\test_speed.py`, `README.md`, `calibration\README.md`,
`collector.example.json`; local only (git-ignored): `calibration\profiles\1680x1050@100\`, `calibration\_inputs\`.

**Files (v0.5.0):** new `timestream_collector\local_cv\calibration.py`, `local_cv\pngio.py`, `calibration\README.md`,
`tests\test_calibration.py` (20 tests); changed `local_cv\live.py`, `local_cv\capture.py`, `adapters\local_cv.py`,
`cli.py`, `__init__.py`, `tests\test_live.py`, `.gitignore`, `README.md`, `collector.example.json`.

**Files (v0.4.0):** `timestream_collector\contract.py`, `sample.py`, `config.py`, `__init__.py`,
`adapters\local_cv.py`, `adapters\manual_import.py`, new `local_cv\live.py`; `tests\test_live.py` (new, 26 tests),
`tests\test_collector.py`, `tests\test_local_cv.py`, `tests\test_external.py`; `README.md`, `collector.example.json`.

## Log

- 2026-12-18: v0.6.0: live read calibrated on the user's screenshots + clips (1680x1050 profile passes), ult box,
  white-highlight own rows, hue sides, histogram portraits, band triage OCR, 1 s / 0.25 s polls; post-match
  3.0 s -> 1.0 s; 142 tests.
- 2026-12-18: v0.5.0: calibration intake (profiles by resolution + scale, reference, portraits with tint variants)
  and dry-run check; live events gated on a passed check; match files safe from bad extras; 122 tests.
- 2026-12-18: v0.4.0: contract 2.0.2 sync (proficiency, fight, kill / death events, killMatrix retired,
  own-source-only fields), local_cv live events (off by default), 102 tests, sample accepted live.
- 2026-12-18: v0.3.1: confirmed contract sync (enums, `*uid` rule, confidence number + needs_review), 76 tests.
- 2026-12-18: v0.3.0: opt-in MarvelRivalsAPI adapter, cascade router, cross-source ledger, 68 tests.
- 2026-12-18: v0.2.0: local_cv engine, compat profiles, ledger, own-UID check, 51 tests.
- 2026-12-18: v0.1.0 skeleton; contract audit and tests; git repo (local only).

## Parent Session Handoff

- **Version:** Timestream-Collector v0.6.0, uncommitted (with v0.5.0; v0.4.0 = commit 2ffc034).
- **Tests:** 142 pass on `.venv` (122 before; +20 across test_live / test_calibration / new test_speed).
- **Contract changes:** none. Same extra fields as v0.5.0 (`events[].hint`, `source.liveDropped`, dry-run
  `source.calibration`).
- **Live check:** `--calibrate` and `--calibration-check --profile 1680x1050@100` on the user's frames and clip:
  PASSED (exit 0), 10/10 frames; clip 0-177 s gives kills 1, deaths 0, ult_ready 0, fights 3. Nothing written to
  the inbox. Not yet run during a real match.
- **Blockers:** own-row OCR on the scoreboard unproven on a lossless grab (lossy screenshot: unreadable -> draft);
  a real match with live on; commit go-ahead.
