# Timestream Collector: handoff

## START HERE (2026-12-23: v0.9.1, public on GitHub, installed from inside Timestream)

**New in 0.9.2** (on master, not pushed or published yet):
- `me.heroSeconds` (`MatchTracker._seconds`): seconds per hero, only when at least 60 s were seen and no more than half is unknown. Needs Timestream 3.0.2 to be used; older ones ignore it.
- The killer's picture is searched 12 units to both sides (`feed.BY_SLACK`), because its place comes from where OCR saw the name begin. Measured on the 123 packed pictures moved by 8:
  28 found before, 123 now, and no more wrong names than before (1 of 123 with the hero left out of the set).
- **Tests:** 232.
- **Lord icons** (user, 2026-12-23): at Lord proficiency a hero gets another picture in the kill feed and on the scoreboard. That is what most "unknown" pictures are. Named by the user and packed: Psylocke, Black Panther, White Fox, The Thing, Hulk, Winter Soldier, Star-Lord, Spider-Man, Scarlet Witch (`*.lord*.png`).
  The scoreboard draws them about 1.5 times larger than the kill feed usually does. **All 56 heroes** are covered since: `tools\lord_art.py` makes the crops from the Marvel Rivals Wiki's Lord icons (page Avatars, link from the user; downloaded by hand at 150 px, 7 crops each, at 0.30 and 0.45 of the file). With the captured Lord icons left out, these alone named 12 of 13 captures, none wrongly (1 of 13 without them); ordinary pictures lost none. Not yet seen in a live match. For a new hero: save its icon, run lord_art.py, then pack_art.py.

**New in 0.9.1** (from comparing eight games with both sites, one lost game watched live, and the log of a player on 3440x1440):
- **Your hero from the HUD** (`board.read_hud`, about 2 ms a poll): the picture at the bottom left matches the kill feed's drawings at 1.25 times the size, always in
  the same place (0.55-0.82, anything else <= 0.41). `me.heroIds` = longest played first. Before, the hero on the end scoreboard (the last one) came first.
- **Dead** = the HUD moves (1.35 times, other place) and shows the player you watch. Your own HUD stays up about 4 s after a death. `MatchTracker._deaths` joins that
  with the kill feed: rows on an earlier hero, deaths nobody saw, and never more than the scoreboard counts.
- **New looks** (`_new_look`, `_settle_looks`): named by the hero pick screen, Tab or the end scoreboard, kept in `state\learned_art\feed`.
- **Lost games:** the board shows for 3 s, often before DEFEAT is up, and "result is missing" made it a draft. Now `mvp_result` (MVP / SVP marks) and
  `_finish` (the next screens, up to 40 s for the length, 75 s for the result) complete it.
- **Match ID -> map and mode** (`from_match_id`, `mapIds` in `game_names.json`): third part = map number + 3 digits; one number per map in Quick Play, another in
  Competitive. Checked on 115 past games, no exception. Missing numbers: Competitive for Celestial Husk, God Quarry, Royal Palace, Shin-Shibuya, Thebes.
- **Ultrawide** (`capture.widescreen`): made pictures only. Whether the HUD sits at the edges or in the middle is found from the hero picture. Needs a real 21:9 game.
- `state\auto.log` lines have the time now, and the last five logs stay.
- **A length never shown** is worked out from the match ID (`length_from_id`): Timestream lists no game without one.
- **Tests:** 227. The new code was replayed on pictures and readings of the lost game (result, both heroes, 5 of 5 deaths in the recorded part). Not yet run in a live match.

- **Repo:** https://github.com/imadothisforeverfr-sketch/timestream-collector (public). The newest release's `Timestream-Collector-win64.zip`
  is what Timestream's "Install the collector" button downloads (its `src/Install206.cs` checks name, size and SHA-256, and looks for a newer one every four hours and after a game).
- **To release:** bump `timestream_collector/__init__.py`, run the tests, `.venv\Scripts\python tools\package.py`, commit, push, then
  `gh release create v<version> dist\Timestream-Collector-win64.zip`. The asset name must stay the same; the tag is the version the app compares.
- **What a new user gets:** its own Python, `data\heroart.npz` (56 heroes) and one measured layout, made by `tools\pack_art.py` from
  `calibration\`. LOOK at new pictures before packing: three held bits of player names on 2026-12-23 (`SKIP` / `BLANK` there).
- **Front page:** `README.md`; everything technical is in `docs\TECHNICAL.md`.

### Before that (v0.8.1)

**New in 0.8.1 (user: only the record arrived, no fights / review; "make sure it automatically detects the games resolution"):**
- Why: the game now runs at 2560x1440 and only 1680x1050 had a profile, so in-match reading switched itself off.
  `calibration.scaled_settings` works the places out for any 16:9 to 16:10 window from the profile that passed its check
  (the HUD hangs on the right / top / bottom edge, in units of min(w/1920, h/1080)). Another size while running is followed
  too. Other shapes (ultrawide) stay off for in-match reading. Seen live at 2560x1440: kills, own kills, ult charge, ults.
- Match ID at 2560x1440: Windows' OCR drops it because of the underscores; `board.no_underscores` paints them over.
- New skins name themselves (`MatchTracker._learn`): the kill feed's picture names the scoreboard's and the other way round,
  kept in `state\learned_art`. Scoreboard pictures nobody knows go to `state\unknown_strips`.
- Backup before: `Timestream-Collector-backups\2026-12-23-before-sizes\`.
- Hero shown twice on one team (the game itself had that wrong on 2026-12-23): left unnamed on both rows. An extra hero on a row
  needs two sightings. New labels: Star-Lord, Iron Fist, Elsa Bloodstone skins.
- Domination with only one round seen: the round gets no result (it said "round 1 won").
- **Live, 2026-12-23, 2560x1440, sizes scaled from 1680x1050:** a 16:26 win on Celestial Husk read in full: board, 12 rows,
  12 fights, 7 of 11 deaths, 3 ults, ult charge. 107 of 144 kills (74 %; a match score needs 80 %). Three hero names corrected by hand.
- Second live match: Birnin T'Challa, win, 7:45, sent by itself; 38 of 47 kills (81 %).
- **Mode:** the loading screen says "QUICK MATCH - DOMINATION" (`board.read_card_mode`); used when that card was up less than 7 minutes
  before the match clock started. At the real 2560x1440 the dash and "DOMINATION" come out misread ("NDMINATION"), so the first
  version only worked on half-size pictures: close is now enough, and two letter sizes are tried. Two real pictures read right at five
  sizes; not yet seen live end to end. "COMPETITIVE - ..." is a guess: no ranked loading screen seen yet.
- Third live match (0.6 s feed): Celestial Husk, win, 9:14, 52 of 62 kills (84 %), match ID read. On a recorded match: 101 kills at
  every 0.5 s, 95 at 1 s, 87 at 2 s.
- **Kill feed in fights:** the corner alone is read every 0.6 s while kills are coming in (`_feed_only`).
- **Tab scoreboard** (`board.read_tab`): K/D/A of all twelve and your own damage, blocked, healing, accuracy; checked on six real pictures.
- **No end scoreboard** (a match was lost that way on 2026-12-23: the user left at the line-up): result, map and length come from the
  line-up, the numbers from the last Tab view (at most 3 minutes before the end) plus your kills and deaths seen after it, marked
  needs_review (`_no_board`). Tested with made-up screens only. Without a late look at Tab nothing is sent and the log says so.

**New in 0.8.0 (user: "everything should be automatic"):**
- `--watch --with-game` (`auto.py`): Timestream starts it when Marvel Rivals opens (`src\Auto206.cs` there, checks every 10 s,
  gives up after 3 failures until the game was closed). It ends itself ~20 s after the game closes. Only program NAMES are looked at.
  Only one `--watch` runs at a time (a second one exits with code 3). What it says is in `state\auto.log`.
- 18v18 boards: `board.read_own18` reads your gold row (one saved 1280x720 picture: every number of that row right).
  The mode words are read even when OCR makes an 8 a B. No timeline and no other rows for 18v18.
- Checked and ruled out: the last number of the match ID is NOT the mode (Quick Play and Competitive both use 11 and 12).
- 183 tests pass. NOT tried in a real match. Backup of the state before: `Timestream-Collector-backups\2026-12-22-before-auto\`.

**State of 0.7.0, still true:** 172 tests passed then, the 1680x1050 screen check passes, three clips gave complete match files. NOT tried in a real match. Nothing committed, published or sent to Timestream's inbox.

**Settings:** live reading is ON, `"send": true` in `collector.json` (2026-12-22, user's go): finished matches go to Timestream's inbox.
Timestream reads `timeline` since 2026-12-22 (late evening), so the real test match is next.
`interval_sec` is 2 there (the example says 1): 1 is better for the match, the board is first up for only ~3 s.

**Goal:** supply what Timestream 2.0.6's match page needs. User, 2026-12-22: nothing (collector or Timestream) is
published until the collector catches up with the app. Limits: own screen pixels only, no game files / logs /
memory, no other players' names or IDs, no rivalsvision.com/api, don't edit `C:\xprogram\Timestream` from here.

**Done this evening:**
- The last failing test was out of date: the match ends at the first scoreboard frame, not the second.
- Bug: on a 16:10 window (the user's 1680x1050) the board first shows 11 % bigger (sized by height), after the splash
  sized by width. Only the second size was read. `board.scales` tries both; 12-18 18-36 now reads from its first second.
- Bug: a false "ult used": while dead, the HUD shows another player's lit ult box. `MatchTracker._not_yours`, plus the charge
  number right after a death is ignored.
- Bug: your row in `lob` could differ from `me` (healing 13901 against the real 33903 in a blurry clip). It now follows `me`.
- `tests\test_match_page.py`: 30 tests (numbers, board, feed, tracker, timeline rules, hold / skip / votes, splash,
  `send`). With the first two fixes switched off, exactly the 3 tests for them fail.
- `sample.py` has a `timeline`; README, `collector.example.json`, version 0.7.0.

**Clips (read against the picture):**
- 10-12 14-00: the first with kills AND a settled board: all 12 rows right by eye, 5 kills, 2 own deaths, 1 fight, 1 ult
  (the ult checked against the picture, the kills not one by one). 5 of 70 kills, because the clip only holds the last 50 s.
- 12-13 01-03 and 12-18 18-36: complete files (own row, map, length, 12 rows; no kills in them).
- 09-11 20-32 and 10-12 12-20: the clip ends ~2 s into the board, so no result: a draft, as it should be.
- 05-02 14-18: its row can't be read because that season's board had another layout (K/D/A ~120 px further left). Not a bug.
- 06-07 is the Tab board, 07-06 an old match opened from the history: neither gives a match file.

**Known gaps:**
- 18v18: only your own row, and only when it is among the 12 rows in view (proven on one picture).
- Quick Play reads as "Other"; Competitive only when OCR catches "Ban" (missed on 12-18).
- Heroes with a skin nobody labelled stay unknown (1 or 2 per board in the clips). Ultron has no picture.
- Positions, other players' ults: not on screen.
- A full board takes ~0.9 s to read (2-3 s with several clip runs at once).

**Files changed:** see `git status`; everything since commit 4551810 is uncommitted. Backup of v0.6.0:
`C:\xprogram\Timestream-Collector-backups\2026-12-22-before-match-page\` (no `send` switch: it WOULD send).

**Timestream import side: DONE 2026-12-22 (late evening), all five points below** (`src\Timeline206.cs` in Timestream, rules in its
`docs\INGEST_CONTRACT.md`, "`timeline`"). The three clip files and the `--sample` file were read by it and drawn. Two rules to keep in mind here:
a timeline with anything wrong in it is left out whole, and with under 80 % of the kills seen the game gets no match score.
The list, kept for the shapes:
Where, from reading the app's code (read only, line numbers may have moved): `ExternalIngestSource` in `src\Ingest17.cs`
drops unknown root keys; `src\Capture202.cs` (around 138 and 154) already merges `IngestResult.Replay` into the saved match;
`HasFull206` in `src\Match206.cs` needs `ft` non-empty and more than one `lob` row.
1. Accept optional top-level `timeline` {v, lob, kl, ft, uc, tm, rounds, seen}; clean it (rules: `contract.check_timeline`)
   and store lob / kl / ft / uc / tm / rounds under those names, as `IngestResult.Replay` does. Today it is ignored, so
   the full match page won't show. Don't set `rv` (it drives the replay upgrade logic in `src\Pass202.cs`).
   Shapes (times in seconds from match start; rows are indexes into `lob`, -1 = unknown):
   - `v`: 1. `lob`: [{s 1 = your team / 0, me 1/0, h [hero IDs], k, d, a, fh final hits, dmg, heal, blk, fk first kills,
     fd first deaths, kw kills in won fights}], any unread number is left out.
   - `kl`: [[time, 1 = enemy died / -1 = ally died, killer row, victim row, killer hero ID or "", victim hero ID or ""]].
   - `ft`: [{s start, e end, w 1 win / 0 loss / -1 even, us kills, th their kills}]. `uc`: [[time, ult percent]].
   - `tm`: {us, them team final hits; kp, dmg, heal = your share in %}. `rounds`: [{at, w 1/0 only when known}].
   - `seen`: {from, to, gap seconds not watched, kills seen, of total or null}.
2. Missing values are absent, not 0: fight damage / healing / ults, damage taken, others' ults. Show a dash, not "0 v 0".
3. Wording such as "not in the file" and "from the replay file" needs a screen-read version.
4. Show `seen` (from, to, gap, kills seen of total) when only part of a match was watched.
5. Already accepted: even fights, us / them / open, death us / them / life, ult team / us / them, `match.matchId`.

**Next steps, in order:**
1. Done: Timestream reads `timeline`.
2. One real match at 1680x1050 (sending is on): just play with Timestream open (it starts the collector), press Tab once or twice, leave
   the end scoreboard up about 10 s, compare the file with what happened.
3. Commit and publish only on the user's word.

**Waiting on the user:** one real match; commit go-ahead. `my_name` is optional.

## Before this: v0.6.0 (2026-12-18)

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

- 2026-12-22 (evening): v0.7.0: 16:10 first scoreboard, false ult while dead, own row in `lob`; 30 new tests (172), screen
  check passes, first clip with kills and an end scoreboard in one file.
- 2026-12-22: match page work, stopped partway: digit, hero art, board, kill feed and match tracker modules; adapter
  half integrated; 141 of 142 tests pass; `send` switch added and set to false; not run live.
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

- **Version:** v0.7.0, uncommitted, on top of commit 4551810.
- **Tests:** 172 of 172 pass; `--calibration-check` for 1680x1050@100 passes.
- **Contract changes:** new optional top-level `timeline`; death `us` / `them` / `life`, ult `team` / `us` / `them`, fight `us` / `them` /
  `open` and result `even` (Timestream already reads those).
- **Live check:** none in a real match; three clips gave complete files. Nothing written to the inbox.
- **Blockers:** the Timestream import change, then one real match.
