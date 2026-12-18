# Timestream Collector

A small, separate tool that hands finished matches to the Timestream desktop app as `match-ingest.v1`
JSON files in `%AppData%\Timestream\inbox\`. It shares nothing with Timestream except that file format
(Timestream's `docs\INGEST_CONTRACT.md`): no shared code, not in Timestream's folder, repo or release zip.

It can read your end-of-match scoreboard off the screen (`local_cv`), take hand-written match files
(`manual_import`), and write a test file (`--sample`).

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
| `--watch` | run `local_cv` + `manual_import` every `interval_sec` until Ctrl+C |
| `--once` | run the adapters once (default `manual_import`) |
| `--once --image shot.png` | read one saved scoreboard screenshot instead of the screen |
| `--status` | files waiting, in `done\`, in `rejected\`, `.tmp` leftovers, and the collector's own drafts / rejects |
| `--validate FILE` | check a JSON file against the contract without sending it |
| `--inbox PATH` | another inbox folder (created if missing) |
| `--adapter NAME` | `local_cv`, `manual_import`, `external_adapter` (repeatable) |
| `--config PATH` | another settings file |

## How screen reading works (`local_cv`)

- Finds the game window by its title (like the taskbar does) and copies only that rectangle of the screen.
  The game's process is never opened; no game files, memory, logs, hooks, Overwolf or web APIs.
- Windows OCR reads the picture. It's the end-of-match scoreboard when **MEDALS** and **FINAL HITS** are both on
  screen. Columns come from the header (DAMAGE, HEALING, DAMAGE BLOCKED, FINAL HITS); if the header can't be
  read, the usual order is assumed and the file is flagged for review. The result comes from VICTORY / DEFEAT,
  or from the strip down the left edge (gold = win, blue = loss).
- Only **your** row is used. Other players' names and numbers help find the columns and are then dropped:
  no lobby, no names (not even yours), no player IDs in the file.
- States: IDLE → MATCH_END_BANNER → SCOREBOARD_STABLE → CONSENSUS_LOCKED (two frames agree) → EMIT_READY →
  COOLDOWN (nothing more until the scoreboard has gone).
- Each file carries `source.method: "ocr"`, `source.confidence` (overall, frames, per field, 0..1) and
  `source.needsReview` (true when anything was below 0.6 or guessed).
- Missing your hero, the result or your row? Nothing is sent. A draft goes to `state\drafts\`: fill in what's
  missing (for example `"heroId": "1036"`), move it to `imports\`, run `--once`.
- Hero names and map names come from `timestream_collector\local_cv\game_names.json` (a snapshot; add new ones
  there). Heroes are portraits on the scoreboard, so if no hero name is written in your row set
  `local_cv.default_hero` to the hero ID you play most; it is flagged for review.

## Contract versions (`contract.profile`)

- **`timestream-2.0.1`** (default): modes Quick Play / Competitive / Other, kinds screen-capture / manual /
  replay-review / other. 18v18 goes in as `"mode": "Other"` + `"modeName": "18v18"`; screen reads as
  `"kind": "screen-capture"` + `"method": "ocr"`. Accepted by older and newer Timestream builds.
- **`confirmed`**: once the Timestream build you run accepts more values, list them in `modes` / `kinds` and the
  collector uses `grind_mode` / `ocr_kind` natively. A value is used only if it's in its list.

## Rules this tool keeps

- Checked with the same rules as Timestream's inbox (plus stricter ones) before writing; a document that
  fails goes to `state\rejected\` (or `imports\failed\`) with a `.why.txt`, never to the inbox.
- Written as `name.json.tmp` in the inbox folder, flushed, then renamed to `name.json`; on any error the
  `.tmp` is removed.
- `healingReceived`, `damageBoostReceived`, `abilities` and `killMatrix` are `null`; unknown stats are `null`, never `0`.
- No player IDs leave this tool. A file in `imports\` with an ID in `me` is refused unless it equals
  `own_uid` in `collector.json`, and even then the ID is removed before sending.
- The same match is never sent twice: `matchId` / `replayId`, and for screen reads a fingerprint of your stat
  line for 3 hours (`state\sent.json`).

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
The scoreboard fixtures in `tests\fixtures\` are synthetic OCR word lists (made-up names, no IDs, no paths);
`python tests\fixtures\make_fixtures.py` regenerates them.
