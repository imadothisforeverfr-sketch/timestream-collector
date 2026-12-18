# Timestream Collector: handoff

## START HERE

**Goal:** a separate tool that feeds Timestream through its `match-ingest.v1` inbox
(`%AppData%\Timestream\inbox\`), with no coupling to Timestream's code, repo or release zip. Same code for the
user's own build and the public one; only `collector.json` (key, `own_uid`, `my_name`) and `state\` differ.

**Status (2026-12-18):** v0.4.0, synced to the 2.0.2 additions in Timestream's `docs/INGEST_CONTRACT.md`
("Collector sync checklist (2.0.2)", all 7 items). 102 tests pass (system Python and `.venv`). Not committed yet
(the last commit is v0.3.1).
- `contract.py`: top-level `proficiency` rows (`clean_proficiency()` keeps good rows and drops bad ones the same
  way Timestream skips them, never a rejection); `fight` events (`data.end >= at`, `result` win / loss);
  `kill_event()` / `death_event()` / `fight_event()` helpers (hero IDs only); known event types may carry only
  their documented `data` keys (no names can ride along); `me.killMatrix` is retired (`build()` drops it,
  `validate()` refuses it); `SERVER_ONLY` became `OWN_SOURCE_ONLY` (old name kept as an alias):
  `healingReceived`, `damageBoostReceived`, `abilities` only when your own source returns your own value.
- `manual_import`: full v1 files lose `killMatrix` and bad proficiency rows; short imports may carry `proficiency`.
- `sample.py`: uses every new field (fight, kill / death with hero IDs, minimap `pos`, ult ready / used,
  a proficiency row); `source.name` still contains `sample`.
- `local_cv\live.py` (new, **off by default**, `local_cv.live.enabled`): kill-feed rows naming you -> kill / death
  events; ult ring -> ult ready / used; minimap arrow -> `pos {x, y, space: "minimap"}` on those events;
  kill-feed team tints -> `fight` windows; proficiency screen -> `proficiency[]` (sent with the next match).
  Wired into `adapters\local_cv.py`; drafts keep the events too.

**Live check (2026-12-18):** Timestream (running build) took the new `--sample` file into `inbox\done\`, nothing in
`rejected\`. Separately, Timestream's own `ExternalIngestSource.Validate` (lines 1-227 of `src\Ingest17.cs`
copied to scratch, loaded in memory with `Add-Type`, then deleted) accepted the sample in both profiles and a
selftest file with an extra bad proficiency row (read 1 row, skipped 1). The event digest (`Capture202.cs`) was
read, not run: the sample's fight (55-75 s, win) holds its first kill (61 s), so it counts as an opening kill, fight won.

**local_cv live events: what's missing before it can be turned on**
- **No real in-match frame has been looked at.** Every region and colour in `live.DEFAULTS` (kill feed top right,
  ult ring bottom centre, minimap top left, arrow / ally / enemy colours, ring brightness) is a guess. One
  borderless 16:9 screenshot mid-match (kill feed showing, ult charging and full) is needed to set them.
- **Portrait templates:** hero IDs in kill / death events need the user's own captures of the kill-feed portraits
  in `state\portraits\<heroId>.png`. None exist; without them the hero is `null` (Timestream still counts it).
  A small capture helper (crop the portrait next to a row naming you, ask which hero) would make this easy.
- **Kill-feed layout:** assumed `[portrait] killer  [icon]  [portrait] victim`, split at the widest gap. Assists,
  self-kills, environment kills and long names are untested. The same killer / victim pair twice within 8 s counts once.
- **Fight tint:** assumes ally rows are tinted blue and enemy rows red. If the game tints only the names, `_side()`
  must sample the name boxes instead.
- **Minimap:** if the minimap rotates or follows you, positions are useless; the tracker then sends none (arrow
  always within 0.06 of the middle). If it rotates without centring, nothing detects that yet. The map pack's
  `calibration.minimap` must match the crop set in `minimap_roi`.
- **Ult ring:** read as "share of the ring brighter than 170"; heroes with two ults or a different HUD, and the
  ring's colour while charging vs full, are untested.
- **Proficiency screen:** parsed like Timestream's own screenshot reader (`LV n` + `a / b`), one hero per screen;
  without `level_xp` any `a / b` with 50 <= b <= 20000 is taken. A screen seen on its own (`--image`) is not sent
  until a match file goes out.
- **Speed:** each poll already OCRs the whole window once (the kill feed is taken from those words). If small
  kill-feed text is missed, an extra OCR of the enlarged crop is needed.

**Still from before:** the opt-in API path and a real end-of-match scoreboard read have not been tried live.
The collector stays stricter than the contract: it never sends any player ID, even your own in `me`.

**Next step:** with the game in borderless, take one mid-match screenshot (kill feed, ult ring and minimap
visible) and one of a hero's proficiency screen; tune `live.DEFAULTS` against them (a test per picture, the
pictures kept out of the repo), capture a few portraits, then one real match with `--watch` and
`"live": {"enabled": true}`.

**Waiting on the user:** those screenshots; `collector.json` `my_name`; commit go-ahead for v0.4.0; the earlier
API items (key + `own_uid`, reading MarvelRivalsAPI.com's terms).

**Files (v0.4.0):** `timestream_collector\contract.py`, `sample.py`, `config.py`, `__init__.py`,
`adapters\local_cv.py`, `adapters\manual_import.py`, new `local_cv\live.py`; `tests\test_live.py` (new, 26 tests),
`tests\test_collector.py`, `tests\test_local_cv.py`, `tests\test_external.py`; `README.md`, `collector.example.json`.

## Log

- 2026-12-18: v0.4.0: contract 2.0.2 sync (proficiency, fight, kill / death events, killMatrix retired,
  own-source-only fields), local_cv live events (off by default), 102 tests, sample accepted live.
- 2026-12-18: v0.3.1: confirmed contract sync (enums, `*uid` rule, confidence number + needs_review), 76 tests.
- 2026-12-18: v0.3.0: opt-in MarvelRivalsAPI adapter, cascade router, cross-source ledger, 68 tests.
- 2026-12-18: v0.2.0: local_cv engine, compat profiles, ledger, own-UID check, 51 tests.
- 2026-12-18: v0.1.0 skeleton; contract audit and tests; git repo (local only).

## Parent Session Handoff

- **Version:** Timestream-Collector v0.4.0 (uncommitted; last commit v0.3.1).
- **Tests:** 102 pass (76 before + 26 in `tests\test_live.py`), on system Python and `.venv`.
- **Contract changes:** `proficiency[]` built and checked (bad rows dropped, never a rejection); `fight` events;
  `kill` / `death` events with `victimHeroId` / `killerHeroId` (hero IDs only, no other `data` keys allowed);
  `me.killMatrix` no longer sent or accepted; `SERVER_ONLY` -> `OWN_SOURCE_ONLY` (`healingReceived`,
  `damageBoostReceived`, `abilities`: own source only, else `null`); `pos.space: "minimap"` from local_cv.
  Sample / selftest names, atomic `.json.tmp` -> rename, and the uid rules are unchanged and covered by tests.
- **Live check:** `--sample` (every new field) -> `inbox\done\` on the running Timestream; Timestream's own
  `Validate` (scratch copy, in memory, deleted) accepted the sample in both profiles and read its proficiency row.
- **Blockers:** local_cv live events are built and tested on synthetic frames only and are off by default:
  screen regions / colours need one real mid-match screenshot, hero IDs need portrait templates the user
  captures, and the minimap may follow the player (see "local_cv live events: what's missing").

