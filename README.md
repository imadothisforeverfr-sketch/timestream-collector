# Timestream Collector

A small, separate tool that hands finished matches to the Timestream desktop app as `match-ingest.v1`
JSON files in `%AppData%\Timestream\inbox\`. It shares nothing with Timestream except that file format
(Timestream's `docs\INGEST_CONTRACT.md`): no shared code, not in Timestream's folder, repo or release zip.

It can fetch your own post-match history from MarvelRivalsAPI.com (`external_adapter`, off unless you turn it
on), take hand-written match files (`manual_import`), read your end-of-match scoreboard off the screen
(`local_cv`), and write a test file (`--sample`).

## Setup (first time)

1. **Python 3.10+.** The core and `--sample` need nothing else.
2. **For screen reading**, make a local environment once, in this folder:
   ```powershell
   python -m venv .venv
   ```
   ```powershell
   .venv\Scripts\python -m pip install -r requirements-cv.txt
   ```
   That installs `mss` (screen copy) and Windows' own text recognition bindings (`winrt-*`). Windows needs a
   language with text recognition (Settings > Time & language > Language & region); English has it.
3. **Your settings:** copy `collector.example.json` to `collector.json` and set `local_cv.my_name` to your
   in-game name exactly as the scoreboard shows it. That's how your row is found. `collector.json` stays on
   this PC (it's in `.gitignore`).
4. **Turn on Timestream's inbox:** close Timestream, add `"external_ingest": true` to its `config.json`
   (a JSON `true`, not `"true"`), start Timestream again.
5. **Run it while you play:**
   ```powershell
   .venv\Scripts\python collector.py --watch
   ```
   Play in borderless or windowed (exclusive full screen can capture black). When the end-of-match
   scoreboard is up for two reads in a row, one file goes to the inbox.

## Commands

| Command | What it does |
|---|---|
| `--sample` | one valid test file to the inbox |
| `--watch` | run `external_adapter` (if on) → `manual_import` → `local_cv` every `interval_sec` until Ctrl+C |
| `--once` | run the adapters once (default `external_adapter` (if on) + `manual_import`) |
| `--once --image shot.png` | read one saved scoreboard screenshot instead of the screen |
| `--status` | files waiting, in `done\`, in `rejected\`, `.tmp` leftovers, and the collector's own drafts / rejects |
| `--validate FILE` | check a JSON file against the contract without sending it |
| `--inbox PATH` | another inbox folder (created if missing) |
| `--adapter NAME` | `local_cv`, `manual_import`, `external_adapter` (repeatable) |
| `--config PATH` | another settings file |

## How screen reading works (`local_cv`)

- Finds the game window by its title (like the taskbar does) and copies only that rectangle of the screen.
  The game's process is never opened; no game files, memory, logs, hooks or Overwolf.
- Windows OCR reads the picture. It's the end-of-match scoreboard when **MEDALS** and **FINAL HITS** are both on
  screen. Columns come from the header (DAMAGE, HEALING, DAMAGE BLOCKED, FINAL HITS); if the header can't be
  read, the usual order is assumed and the file is flagged for review. The result comes from VICTORY / DEFEAT,
  or from the strip down the left edge (gold = win, blue = loss).
- Only **your** row is used. Other players' names and numbers help find the columns and are then dropped:
  no lobby, no names (not even yours), no player IDs in the file.
- States: IDLE → MATCH_END_BANNER → SCOREBOARD_STABLE → CONSENSUS_LOCKED (two frames agree) → EMIT_READY →
  COOLDOWN (nothing more until the scoreboard has gone).
- Each file carries `source.method: "ocr"`, `source.confidence` (one number 0..1), `source.confidenceDetail`
  (frames, per field; Timestream ignores it) and `source.needs_review` (true when anything was below 0.6 or guessed).
- Missing your hero, the result or your row? Nothing is sent. A draft goes to `state\drafts\`: fill in what's
  missing (for example `"heroId": "1036"`), move it to `imports\`, run `--once`.
- Hero names and map names come from `timestream_collector\local_cv\game_names.json` (a snapshot; add new ones
  there). Heroes are portraits on the scoreboard, so if no hero name is written in your row set
  `local_cv.default_hero` to the hero ID you play most; it is flagged for review.

### In-match events (contract 2.0.2, opt-in, not yet checked on a real match)

Off by default. `"local_cv": {"live": {"enabled": true}}` in `collector.json` turns it on; the same window
frames then also feed `timestream_collector\local_cv\live.py`, and the next scoreboard file carries:

- **kill / death events** from the kill feed (top right): only rows that show **your** name. Your name on the left
  = a kill you made (`victimHeroId`), on the right = your death (`killerHeroId`). Hero IDs come from matching the
  other player's portrait against your own captures in `state\portraits\<heroId>.png` (none ship with this tool;
  without them the hero is `null`). No name is kept; a row on screen for several frames counts once.
- **ult events** from your ult charge ring (bottom centre): lit for two frames = `ready`, then dark = `used`.
- **positions** (`pos` with `"space": "minimap"`) from your own arrow on the minimap, on each of those events.
  If your arrow never leaves the middle of the minimap (a minimap that follows you), no positions are sent.
- **fight events** (`fight {end, result}`) from every kill-feed row's team tint: rows under 20 s apart are one
  fight; more kills for your team = win. Counts only, no names.
- **proficiency[]** when your hero's proficiency screen is on screen (`LV 12 ... 340 / 400`), sent with the next match.

Every screen region and colour in `live.DEFAULTS` is a first guess; each can be set under `local_cv.live`
(`killfeed_roi`, `ult_ring`, `minimap_roi`, `arrow_rgb`, `ally_rgb`, `enemy_rgb`, `level_xp` ...).

## Your match history from MarvelRivalsAPI.com (`external_adapter`, opt-in)

Off by default. It does nothing, and makes no network calls, until `collector.json` has all three:
```json
"own_uid": "<your player ID>",
"external": { "enabled": true, "api_key": "<your key>" }
```
(the key can also come from the `TIMESTREAM_COLLECTOR_API_KEY` environment variable instead of the file).
Keys come from your MarvelRivalsAPI.com dashboard. `collector.json` and `state\` stay on this PC (`.gitignore`).

- One call: `GET https://marvelrivalsapi.com/api/v2/player/<own_uid>/match-history` with the `x-api-key`
  header, and `season`, `page`, `limit`, `skip`, `game_mode`, `timestamp` from `collector.json` when set.
  Always by your player ID, never by name, and never about anyone else.
- **Your row only.** A match whose `match_player.player_uid` isn't `own_uid` goes to `state\rejected\` with a
  `.why.txt`. MVP/SVP IDs and everything about other players are dropped; nothing about them is cached.
- Files are `"kind": "external_adapter"` with the `confirmed` profile (`"kind": "other"` + `"method": "api"` on a
  2.0.1 inbox). Not in the v2 reply, so `null` (Timestream shows "Not captured locally"): replay ID, damage blocked,
  final hits, healing received, damage boost, abilities. `game_mode_id` / `match_map_id` become names only if
  you list them in `external.game_modes` / `external.maps` (the API docs don't publish the list); otherwise the
  mode is `"Other"` + `"modeName": "game_mode <id>"`. `match_time_stamp` is read as the match start.
- Polite by default: at most one call every `min_interval_sec` (120 s), replies cached `cache_ttl_sec` (300 s)
  in `state\api-cache.json`, `429` waits until `X-RateLimit-Reset`, timeouts and server errors back off
  30 s → 15 min, a refused key (401/403) stops calls until you restart. On first run it looks back
  `backfill_hours` (6 h).
- MarvelRivalsAPI.com is a third-party service, not NetEase; its docs say the game API it relies on "may be
  subject to change at any time". Read its terms before you turn this on.
- Never: scraping, live-match / ban-pick / enemy-roster lookups, other players' histories.

### Which copy of a match is sent (`router`)

Order: API → hand entry → screen read. One inbox file per match:
- With the API on, a screen read waits up to `router.ocr_grace_sec` (240 s). If the API or a hand entry brings the
  same match in that time, the screen read is dropped. It's sent at once if the API fails (timeout, 429, error,
  bad key, 404), when the wait runs out (API miss), for modes in `router.ocr_direct_modes` (18v18), or when
  the collector stops.
- "Same match" = same `matchId` / `replayId`, or: end times within `router.match_window_sec` (15 min), same
  result, same hero and same K/D/A wherever both copies know them.
- A draft in `state\drafts\` that the API or a hand entry covers moves to `state\drafts\resolved\`.
- Timestream keeps the first copy it gets. A screen read already sent isn't replaced by a later API copy
  (that copy is skipped, not sent twice).

## Contract versions (`contract.profile`)

- **`timestream-2.0.1`** (the default when there's no `collector.json`): modes Quick Play / Competitive / Other,
  kinds screen-capture / manual / replay-review / other. 18v18 goes in as `"mode": "Other"` + `"modeName": "18v18"`;
  screen reads as `"kind": "screen-capture"` + `"method": "ocr"`; API files as `"kind": "other"` + `"method": "api"`.
  Accepted by older and newer Timestream builds.
- **`confirmed`** (set in `collector.example.json`): the contract confirmed on 2026-12-18. Kinds `screen-capture`,
  `ocr`, `manual`, `replay-review`, `external_adapter`, `other`; modes `Quick Play`, `Competitive`, `18v18`, `Other`;
  results `win`, `loss`, `draw`. 18v18 goes in as `"mode": "18v18"` (modeName kept), screen reads as `"kind": "ocr"`,
  API files as `"kind": "external_adapter"`. `modes` / `kinds` `null` = these built-in lists; a list there
  replaces them, and a value is used only if it's in its list. Needs a Timestream build with the update.
- Timestream keeps the first file for a match; all reconciling happens here, before the inbox.

## Rules this tool keeps

- Checked with the same rules as Timestream's inbox (plus stricter ones) before writing; a document that
  fails goes to `state\rejected\` (or `imports\failed\`) with a `.why.txt`, never to the inbox.
- Written as `name.json.tmp` in the inbox folder, flushed, then renamed to `name.json`; on any error the
  `.tmp` is removed.
- `healingReceived`, `damageBoostReceived` and `abilities` are filled only when your own source really returns
  your own value (your own match detail screen, or the external adapter's reply about you); no adapter has such a
  source yet, so today they are `null`. Unknown stats are `null`, never `0`.
- `me.killMatrix` is never sent (Timestream doesn't read it): who-killed-whom goes in `kill` / `death` events with
  hero IDs only. Known event types may carry only their documented `data` keys, so no name can ride along.
- `proficiency` rows that don't fit (no 4-digit `heroId`, `level` outside 1-999, negative `points`) are dropped,
  never a reason to refuse the file. Sample / test files keep `sample`, `selftest` or `smoke` in `source.name`.
- No player IDs leave this tool. Like Timestream, any key named `uid`, `playerId`, `player_id` or ending in `uid`
  (`player_uid`, `mvp_uid` ...) counts as one; outside `me` it always rejects the file. A file in `imports\` with an ID in `me` is refused unless it equals
  `own_uid` in `collector.json`, and even then the ID is removed before sending.
- The same match is never sent twice, from any source: `matchId` / `replayId`, for screen reads a
  fingerprint of your stat line for 3 hours, and across sources the match check above (`state\sent.json`).

## Checking a file reached Timestream

```powershell
python collector.py --sample
```
```powershell
python collector.py --status
```
A good file moves to `inbox\done\` within a second or two; a bad one to `inbox\rejected\` with a `.why.txt`.

## Tests

```powershell
python -m unittest discover -s tests -v
```
The scoreboard fixtures in `tests\fixtures\` are synthetic OCR word lists (made-up names, no IDs, no paths),
and the `api_*` fixtures are synthetic v2 replies with made-up player IDs; `python tests\fixtures\make_fixtures.py`
regenerates them. The API tests never touch the network.
