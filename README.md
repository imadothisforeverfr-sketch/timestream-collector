# Timestream Collector

A small, separate tool that hands finished matches to the Timestream desktop app as
`match-ingest.v1` JSON files in `%AppData%\Timestream\inbox\`. It shares nothing with
Timestream except that file format (Timestream's `docs\INGEST_CONTRACT.md`): no shared code,
not in Timestream's folder, repo or release zip.

Python 3.10+ and the standard library only. Nothing to install.

## Commands

Run from this folder:

```powershell
python collector.py --sample
```
Writes one valid test match (required fields, server-only stats as `null`, a 2-row lobby with no
UIDs, one event of each documented type) and prints its path.

| Command | What it does |
|---|---|
| `--sample` | one test file to the inbox |
| `--once` | run the adapters once (default `manual_import`) |
| `--watch [--interval 5]` | run the adapters every few seconds until Ctrl+C |
| `--status` | list files waiting, in `done\`, in `rejected\`, and any `.tmp` leftovers |
| `--validate FILE` | check a JSON file against the contract without sending it |
| `--inbox PATH` | use another inbox folder (created if missing) |
| `--adapter NAME` | `manual_import`, `local_cv`, `external_adapter` (repeatable) |

## Adapters

`timestream_collector\adapters\`. Each one only produces documents; `inbox.py` checks and writes them.

- **manual_import**: JSON files you drop in `imports\`. Only `endedAt`, `mode`, `result` and
  `heroId`/`heroIds` are needed; every other stat stays `null`. A full `match-ingest.v1` file passes
  through (lobby UIDs removed). Sent files go to `imports\sent\`, bad ones to `imports\failed\` with a
  `.why.txt`. See `imports\example.json.txt`.
- **local_cv**: placeholder for reading the end-of-match scoreboard from screen pixels. Finds nothing yet.
- **external_adapter**: placeholder for a bridge from another tool you run. Finds nothing yet.

## Rules this tool keeps

- Files are checked with the same rules as Timestream's inbox watcher before they're written, so they
  don't land in `rejected\`.
- Written as `name.json.tmp` in the inbox folder, flushed to disk, then renamed to `name.json`. If
  anything fails, the `.tmp` is removed.
- `healingReceived`, `damageBoostReceived` and `abilities` are `null` unless a source really has them.
  Unknown stats are `null`, never `0`.
- Lobby rows keep only the contract's fields: other players' UIDs never leave this tool.
- Never reads game files, memory, logs or process internals; no Overwolf, scraping or unofficial APIs.

## Testing it with Timestream

1. Close Timestream.
2. In Timestream's `config.json`, add `"external_ingest": true` (a JSON `true`, not `"true"`).
3. Start Timestream. The watcher starts when the window loads.
4. Send a sample and check where it went:

```powershell
python collector.py --sample
```
```powershell
python collector.py --status
```

A good file moves to `inbox\done\` within a second or two and Timestream shows "Match file from
timestream-collector-sample received". A bad one goes to `inbox\rejected\` next to a `.why.txt`.
Timestream 1.7 doesn't save inbox matches yet; it only checks and files them.

To turn it off again, remove the line or set it to `false`.

## Tests

```powershell
python -m unittest discover -s tests -v
```
