# Calibration for in-match reading

In-match reading (kill feed, ult meter, minimap if your HUD has one, proficiency screen) stays **off** until the
screen you play on has a calibration profile that passed the check. Everything in this folder except this file
stays on your PC (git-ignored).

**Own player only.** Scoreboard, hero-select and history screens show other players' names: never save them here.
Black out the UID line (bottom left) on every frame you save. Kill-feed names in a saved frame should be cropped
or blurred too; frames read from clips (`clips.json`) are read in memory and never saved.

```
calibration\
  profiles\
    1680x1050@100\                    <width>x<height>@<Windows display scale %> of the GAME WINDOW
      mid_match_ref.png               one frame of the game window mid-match, UID line blacked out
      calibration.json                made by --calibrate; you fill in "marks", the tools fill the rest
      portraits\
        spider-man.png                a kill-feed portrait crop, named by hero (game_names.json spelling, any case)
        spider-man.clip68.png         more variants of one hero: <hero>.<anything>.png
        1026.png                      a 4-digit hero ID as the name works too
      checks\
        spawn_ult_0.png               frames calibration has NOT seen (never a copy of the reference)
        spawn_ult_0.expect.json       what that frame shows (below)
        clips.json                    frames and stretches of your own recorded clips, read in memory (below)
    1920x1080@100\ ...                one folder per screen setup
```

While the game runs, `--calibrate` / `--calibration-check` without `--profile` use the game window's size and
scale; a window of the same size at another display scale uses the only profile of that size (it says so).
Frames of the same shape (a 1152x720 clip for a 1680x1050 profile: both 16:10) are checked too: regions are
fractions of the picture.

## Steps

1. Game in **borderless window** at your normal resolution. Mid-match, save the game window as `mid_match_ref.png`
   (PNG; a lossy screenshot or video still works, see "Lossy sources").
2. `python collector.py --calibrate --profile 1680x1050@100` makes the folders and `calibration.json`.
3. In `calibration.json`, fill `"marks"`: `"ult_state": "ready"` (ult box yellow) or `"empty"`, and
   `"arrow_at": [x, y]` only if your HUD has a minimap (`regions.minimap_roi` not null).
   Adjust `"regions"` if the boxes in `out\calibration\<profile>\regions.png` miss the HUD.
4. Run `--calibrate` again: it sets the ult-ready colour (and the arrow colour) from the marks, and writes
   `killfeed.png`, `ult.png`, `regions.png` to `out\calibration\<profile>\`, plus, from your `clips.json` frames,
   `portraits\<clip>_<t>s_row<n>_<kill|death>_<other|you>.png`: portrait pixels only, from rows with you.
5. Copy portrait crops into `portraits\` named by hero (yours, and the heroes you meet). An unknown hero is `null`.
6. Add 2 or more unseen frames to `checks\` (PNG + `.expect.json`) and / or entries in `clips.json`, then
   `python collector.py --calibration-check --profile 1680x1050@100`. It passes only if every frame matches; then
   `"local_cv": {"live": {"enabled": true}}` in `collector.json` takes effect for that profile.

Running `--calibrate` again clears the pass: run the check again after any change.

## `.expect.json` (every part optional)

```json
{
  "killfeed": [ { "mine": "kill", "hero": "Black Panther", "side": "ally" },
                { "mine": "death", "hero": null } ],
  "sides": ["enemy", "ally"],
  "ult": "ready",
  "arrow": [0.42, 0.58],
  "proficiency": { "hero": "Hela", "level": 12, "points": 340 }
}
```

- `killfeed`: only rows with you (the game highlights them white), top first. `hero: null` = no hero should be
  matched. `side`: whose team got the kill.
- `sides`: every kill-feed row's team, top first (`null` = not readable): what fight results are made from.
- `ult`: `"ready"` or `"not_ready"`. `arrow`: inside the minimap crop, 0..1, or `null` for none (5 % tolerance).

## `clips.json`

```json
[
  { "clip": "E:\\Clips\\match.mp4", "at": 66, "expect": { "killfeed": [ { "mine": "kill", "hero": null } ] } },
  { "clip": "E:\\Clips\\match.mp4", "from": 0, "to": 177, "step": 1,
    "expect": { "kills": 1, "deaths": 0, "ult_ready": 0, "fights": 3 } }
]
```

`"at"`: one frame, with the same `expect` as an `.expect.json`. `"from"`/`"to"`/`"step"`: a stretch played through
the live tracker, counting the events it would send (a kill on screen for 5 s must count once). Reading clips needs
`pip install -r requirements-cv.txt` (Windows' own video decoder; nothing else).

## Lossy sources

Webp screenshots and H.264 clips blur thin text and shift colours. The thresholds are set for that: team side
comes from the hue of a name pill (not an exact colour), the ult box needs 20 % of it in the ready colour
(measured 0.32-0.44 ready, 0.00 empty; orange scene light through the box stays under it at tolerance 60),
highlighted rows need 10 % white, and portraits match by colour histogram (same hero 0.72-0.94, another hero
0.22-0.42 on your clip). Windows OCR misses some highlighted rows in video: they are found by their white alone.

## What it never does

- Never writes to `%AppData%\Timestream\inbox\` (an `--out` inside or above it is refused). Dry-run match files go
  to `out\dryrun\<profile>\` with `source.name` `collector-selftest-calibration` (Timestream never saves "selftest" files).
- Never changes post-match numbers: the end-of-match scoreboard stays the source of truth. In-match detections are
  events only, each with `"hint": {"src": "live_cv", "heroConf": n}`; a portrait below the confidence threshold,
  or too close to another hero's, gives `null`, never a guess. If the extras would get a match file refused, they
  are dropped and the match is sent without them (`source.liveDropped` says why).
