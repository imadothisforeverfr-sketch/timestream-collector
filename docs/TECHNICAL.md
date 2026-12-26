# Timestream Collector: technical notes

[Back to the front page](../README.md)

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
| `--watch` | run `external_adapter` (if on) → `manual_import` → `local_cv` every `interval_sec` (1 s; 0.25 s once the scoreboard is up) until Ctrl+C |
| `--watch --with-game` | the way Timestream starts it: no window, ends by itself about 20 s after Marvel Rivals closes, writes to `state\auto.log` (started over each time). Exit code 3 = another collector is already watching |
| `--watch --timing` | the same, printing each poll's cost (grab, OCR band / full / kill feed, live) |
| `--once` | run the adapters once (default `external_adapter` (if on) + `manual_import`) |
| `--once --image shot.png` | read one saved scoreboard screenshot instead of the screen |
| (setting) `"send": false` | in `collector.json`: finished files go to `state\held\` for you to look at, nothing reaches Timestream. `--inbox` overrides it |
| `--status` | files waiting, in `done\`, in `rejected\`, `.tmp` leftovers, and the collector's own drafts / rejects |
| `--validate FILE` | check a JSON file against the contract without sending it |
| `--inbox PATH` | another inbox folder (created if missing) |
| `--calibrate` / `--calibration-check` | in-match reading: measure the reference / dry run on unseen frames (`--profile`, `--out`) |
| `--adapter NAME` | `local_cv`, `manual_import`, `external_adapter` (repeatable) |
| `--config PATH` | another settings file |

## How screen reading works (`local_cv`)

- Finds the game window by its title (like the taskbar does) and copies only that rectangle of the screen.
  The game's process is never opened; no game files (except your own saved replay files, opt-in, see [extras](#extras-before-a-match-is-sent-enrich-opt-in)), memory, logs, hooks or Overwolf.
- **The current scoreboard is read by its layout** (`local_cv\board.py`): the 12 rows and their columns sit at known
  places, numbers are read by shape (`digits.py`), your row is the lilac one with gold numbers, and the map, map type
  and match length come from the top right. On a window that isn't 16:9 (1680x1050) the board first shows at one size
  and, after the splash, at another; both are read. Several frames vote; the match is held back up to 20 s until the
  length and the other rows are in, and a splash over the board doesn't split it into two matches.
- **18v18** (since 0.8.0): your own row, when it is among the 12 rows in view, with result, length and hero. No other rows, no `timeline`.
- **The mode** isn't on that board: it comes from the loading screen before the match (`board.read_card_mode`), else from the match
  ID, whose third part starts with the number of the map: a map has one number in Quick Play and another in Competitive (`mapIds` in `game_names.json`).
- **The board shows for three seconds**, often before VICTORY / DEFEAT. The MVP / SVP marks beside it tell who won; if the result or the length is still open
  when it closes, the match waits up to 75 s for the next screens to say it.
- **Your hero** is read all match from the picture at the bottom left (`board.read_hud`). `me.heroIds` starts with the one played longest, and `me.heroSeconds` has the seconds on each (left out when most of the match wasn't watched). While you're dead the picture moves and shows
  the player you watch: that places deaths the kill feed missed. A look with no labelled picture is named by the hero pick screen, Tab or the scoreboard, and learned.
- **Ultrawide**: the picture is turned into a 16:9 one first (`capture.widescreen`): the middle, plus the corners of the window when the HUD sits there.
- **No end scoreboard seen:** the line-up screen gives result, map and length, the last Tab scoreboard (at most 3 minutes before the end) your numbers,
  plus your kills and deaths seen after it; the file is marked `needs_review`. Without a late look at Tab the match goes without your numbers, when your own HUD was watched for at least two minutes up to the end; else nothing is sent. (Timestream before 3.0.2 lists a match only with kills, deaths, assists and a length; from 3.0.2 a length is enough.)
- **A length the game never showed** is worked out from the match ID, which holds the time the match was made (`board.length_from_id`); the file is marked `needs_review`.
- **What it doesn't read:** the scoreboard layout of seasons before September 2026.
- Windows OCR reads the rest. It's the end-of-match scoreboard when **MEDALS** and **FINAL HITS** are both on
  screen. Columns come from the header (DAMAGE, HEALING, DAMAGE BLOCKED, FINAL HITS); if the header can't be
  read, the usual order is assumed and the file is flagged for review. The result comes from VICTORY / DEFEAT,
  or from the strip down the left edge (gold = win, blue = loss).
- Speed: one screen grabber kept open, one OCR event loop; mid-match only the top 40 % of the window is OCR'd
  (kill feed, end banner, scoreboard header) and the whole frame only when a trigger word shows (MEDALS, FINAL HITS,
  VICTORY, DEFEAT, DRAW, PROFICIENCY), while the scoreboard stays up, or every 15th poll. Measured on a
  1680x1050 window: a mid-match poll 41.6 ms → 16.2 ms; scoreboard showing → file written 3.0 s → 1.0 s (median).
- Your row: the one with `local_cv.my_name`, else the one the game highlights (lighter lilac background, or gold
  numbers). When it can't be read you get a draft, never someone else's row.
- The other 11 rows leave only as team, hero ID and numbers (`lobby`, `timeline`): no names (not even yours), no
  player IDs. The corner line with the match ID also holds your player ID; that part is cut off before anything is kept.
- States: IDLE → MATCH_END_BANNER → SCOREBOARD_STABLE → CONSENSUS_LOCKED (two frames agree) → EMIT_READY →
  COOLDOWN (nothing more until the scoreboard has gone).
- Each file carries `source.method: "ocr"`, `source.confidence` (one number 0..1), `source.confidenceDetail`
  (frames, per field; Timestream ignores it) and `source.needs_review` (true when anything was below 0.6 or guessed).
- Missing your hero, the result or your row? Nothing is sent. A draft goes to `state\drafts\`: fill in what's
  missing (for example `"heroId": "1036"`), move it to `imports\`, run `--once`.
- Hero names and map names come from `timestream_collector\local_cv\game_names.json` (a snapshot; add new ones
  there).

### Hero pictures

A hero at Lord proficiency is drawn with another picture. `tools\lord_art.py` makes those crops from the Lord icons on the [Marvel Rivals Wiki](https://marvelrivals.fandom.com/wiki/Avatars); the collector itself never contacts the wiki.

Heroes are pictures on the scoreboard and in the kill feed. They are compared with the set that comes with the tool
(`timestream_collector\data\heroart.npz`), or with **your own labelled captures** when you have any, in
`calibration\art\strip\<hero>.<n>.png` and `calibration\art\feed\<hero>.<n>.png` (git-ignored).
Without a match the hero stays unknown, never a guess: that happens with skins nobody labelled yet. Pictures the live
reader didn't know are kept in `state\unknown_art\` (scoreboard: `state\unknown_strips\`) so you can name them once; a skin known in one
of the two places names the other by itself (`state\learned_art\`). If your own hero can't be read, set
`local_cv.default_hero` to the hero ID you play most; it is flagged for review.

### In-match events (on in the download, off in a copy you set up yourself)

A copy without settings has this off, and it stays off even with `"local_cv": {"live": {"enabled": true}}` until the screen you play
on (resolution + display scale) has a calibration profile (one comes with the tool) that passed `--calibration-check`, or
is any other 16:9 to 16:10 size (the measured places are scaled to it, also when the size changes while it runs): see
[calibration\README.md](../calibration/README.md). Then the same window frames also feed `local_cv\track.py` (`live.py` for older HUDs), and the next scoreboard file carries:

- **kill / death events** from the kill feed (top right): rows with **you**, which the game highlights white (the
  enemy's name in them is red: on the right = a kill you made, `victimHeroId`; on the left = your death,
  `killerHeroId`), or rows naming `my_name`. A highlighted row OCR misses is found by its white alone. Hero IDs come
  from the hero pictures above (older HUDs: your crops in the profile's `portraits\`), else `null`. No name is kept; a row on screen for
  several frames counts once (OCR variants of one row too; two kills by one player differ in the victim).
- **ult events** from the ult % box (bottom right; it turns yellow when ready; older HUDs: the ring): ready for
  two frames = `ready`; `used` when the number is low afterwards. While you're dead the game shows another player's
  ult there: that isn't counted.
- **positions** (`pos` with `"space": "minimap"`) only on HUDs with a minimap (`regions.minimap_roi`); the
  1680x1050 HUD measured has none, so its events carry no position.
- **fight events** (`fight {end, result}`) from every kill-feed row's team (the killer's name pill: purple = your
  team, dark red = the enemy): 2+ kills with gaps of at most 15 s are one fight; 2 more kills than them = win, 2 fewer = loss, else even.
- **timeline** (new in 0.7.0, optional, only with the match length known): `lob` the 12 rows, `kl` every kill as teams,
  rows and hero IDs, `ft` fights, `uc` your ult charge, `tm` team totals and your share, `rounds`, and `seen` = how much of
  the match was watched and how many of its kills. "Alive" counts assume 12 s down after a death. Rules:
  `contract.check_timeline`. Timestream needs a build that reads it; older ones ignore it.
- **proficiency[]** when your hero's proficiency screen is on screen (`LV 12 ... 340 / 400`) and names the hero,
  sent with the next match. The Missions tab shows the hero only as art: nothing is read there.

Regions, colours and thresholds come from the profile's `calibration.json`. The scoreboard stays the source of
truth: in-match detections are events only (each kill / death carries `"hint": {"src": "live_cv", "heroConf": n}`),
and a part that would get the match file refused is left out, the rest stays (`source.liveDropped` says which).

```powershell
python collector.py --calibrate --profile 1680x1050@100
```
```powershell
python collector.py --calibration-check --profile 1680x1050@100
```
Both write only to `calibration\` and `out\` (`--out` picks another folder; the inbox is refused).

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

## Extras before a match is sent (`enrich`, opt-in)

`"enrich": {"enabled": true}` in `collector.json`. `enrich.py` runs in `Router.send`, after the duplicate check and before the atomic write. It only fills empty fields; if anything goes wrong the match goes out as it was.
`state\sent.json` notes which fields were added. The older contract profile gets the match without them.

| Field in `me` | From | Status |
|---|---|---|
| `finalHitsByAbility`, `deathsByAbility`: `[{heroId, name, count}]` | the icon between the two names in the kill feed (`local_cv/abilityart.py`) | works on recorded clips, not yet seen in a live match |
| `healingReceivedBySource`, `damageByAbility`, `damageByEnemy` | your own replay file (`replay_parser.py`) | no source: no replay file has been seen and none is decoded |

- **Abilities.** The killer's hero is known from the picture, so only that hero's icons are compared (424 icons, 56 heroes, `data/abilityart.npz`, made by `tools/pack_abilities.py` from the official hero pages). It counts final hits, not damage.
  A name needs a score of 0.62 and a lead of 0.10; otherwise it counts under `name: null`. On 26 clips not used to set those limits: 697 kill rows, 424 named, checked by eye, 3 doubtful (a white flash over the icon).
  Some weapons have a second look with no official icon, or one the feed draws differently. `data/abilityseen.npz` holds eleven of those (nine abilities of Gorr, Emma Frost, Black Cat, Jubilee and Squirrel Girl), cut out of half of the clips; the pixels are the icon only, no name.
  Measured on the other half, without the kills both halves show (48 of your own rows, 256 in all): your own named 30 -> 39, all 145 -> 158, every new name right by eye. It also corrects a wrong one: the sword of Gorr's ultimate (Annihilablade) was called All-Black; the HUD shows the ultimate running in each of those kills.
  Still unknown: Psylocke's and Rogue's second looks, plain melee hits. The strips can hold names, so they stay in memory.
- **The replay after your death** (`board.view`, always on). "PAST LIVES" next to the countdown is your death as your killer saw it: the kill feed comes again with the teams swapped, and the killer's own kills on the white bar that otherwise marks yours. Those rows are not counted. Under "SPECTATING" the white rows are the teammate's, so they are not taken for yours.
  The two words are told by shape: 0.64 and up on 32 recordings when there, at most 0.35 when not (limit 0.5). On 16 clips with deaths 4 rows went, all wrong; one was the enemy's kill of you counted as your kill.
- **`--inspect-replay PATH`** says what a file is (Unreal replay container, RivalsData export, video, archive) and what can be read from it. Read only, nothing is sent, no names, IDs or keys are printed; logs, packages and settings are refused.
  `DECODERS` is empty on purpose: a reader goes in only after a real file has been checked against its scoreboard. Until then the answer is "Not captured locally".

- **`replay_service`** (opt-in, off, nothing built in) sends the replay ID and your key to the https address you enter, and takes back only your own numbers and events in the format `timestream-replay.v1` (see `adapters/replay_service_adapter.py`).
  No known service answers this. It waits 3 s by default, 5 s at most; without an answer the match goes out as it was.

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

Set `OPENBLAS_NUM_THREADS=1` first (the collector does so itself), above all when running test files at the same time: numpy's helper threads otherwise wait for each other and the ban test runs into its 20 s limit.

```powershell
python -m unittest discover -s tests -v
```
The scoreboard fixtures in `tests\fixtures\` are synthetic OCR word lists (made-up names, no IDs, no paths),
and the `api_*` fixtures are synthetic v2 replies with made-up player IDs; `python tests\fixtures\make_fixtures.py`
regenerates them. The API tests never touch the network.
