# Timestream Collector

Timestream Collector records your Marvel Rivals matches from the screen while you play and passes them to [Timestream](https://github.com/imadothisforeverfr-sketch/timestream), a free companion app for match reviews, hero guides and rank progress.

[**⬇ Get Timestream**](https://github.com/imadothisforeverfr-sketch/timestream/releases/latest) · [Install](#install) · [How it works](#how-it-works) · [What it reads](#what-it-reads) · [Privacy](#privacy-and-the-game) · [Known issues](#known-issues) · [Problems?](#problems)

It never touches the game: it looks at the picture on your screen, the way recording software does. It is optional, and Timestream works without it.

## Install

You need Windows 10 or 11 (64-bit) and Timestream 3.0.0 or newer.

1. Install [Timestream](https://github.com/imadothisforeverfr-sketch/timestream/releases/latest).
2. Open **Settings > Collector** and press **Install the collector**.
3. Start the game. The collector runs in the background and stops when you close it.

Timestream downloads the newest release from this page (about 20 MB, everything included), checks that it is exactly the file GitHub lists, unpacks it to `%LocalAppData%\Timestream-Collector` and turns it on. It looks for a newer version about once a day while the game is closed.

**In the game:** use borderless or windowed mode, press **Tab** once or twice during a match, and leave the end scoreboard up for about 10 seconds.

## How it works

```mermaid
flowchart LR
    G["Marvel Rivals<br/>on your screen"] -- "picture of the window" --> C["Collector<br/>reads text, numbers, hero pictures"]
    C -- "one file per match" --> F["Inbox folder<br/>on your PC"]
    F --> T["Timestream<br/>review, stats, advice"]
    T -. "starts it with the game" .-> C
```

1. **Start.** Timestream sees that Marvel Rivals is running, by the program's name, and starts the collector in the background. There is no window.
2. **While you play.** Every 2 seconds it looks at the game's window. In a fight it checks the kill feed about every half second. Your screen size is found by itself.
3. **At the end.** It reads the scoreboard several times and keeps what the readings agree on. If you leave before the scoreboard comes up, it uses the line-up screen and your last look at Tab, and marks the match for review.
4. **Hand over.** The match is checked against a [published format](https://github.com/imadothisforeverfr-sketch/timestream/blob/main/docs/INGEST_CONTRACT.md) and written as one small file to `%AppData%\Timestream\inbox`. Timestream picks it up within seconds.
5. **Stop.** About 20 seconds after you close the game, the collector ends.

The two are separate programs that share nothing but that file.

## What it reads

| From | What Timestream gets |
|---|---|
| Match number in the corner, loading screen | map, and Quick Play or Competitive |
| Your hero's picture, bottom left | every hero you played and for how long, and when you were dead |
| Kill feed | kills and deaths of both teams with the time, and from those the fights and who was up |
| Your ult charge | when your ult was ready and when you used it |
| Tab scoreboard | your hero, and your numbers so far |
| End scoreboard | result, map, length, and hero and numbers for all 12 players |

## Known issues

Current limitations, as of version 0.9.4.

- The end scoreboard is the reliable part. The kill feed isn't complete: in real matches so far it caught between 74 and 84 of every 100 kills. In seven later Quick Play games it caught 380 of 394. Timestream shows how much was seen.
- 16:9 and 16:10 screens work. Ultrawide (21:9 and 32:9) is new and has only been tried with test pictures, not yet in a real match.
- The game has to be in English.
- If you leave before VICTORY or DEFEAT is on screen, that match isn't saved. If you leave after it but before the scoreboard, your numbers are only known if you had Tab open in the last 3 minutes. Timestream 3.0.2 or newer lists the match either way.
- A hero in a new skin can stay unknown until the collector has learned it. It never guesses.
- In 18v18 only your own row is read.
- The mode comes from the number of the map, which is different in Quick Play and Competitive. On a map that is newer than this version the loading screen has to say it; otherwise the match says "Other".
- This is an early release that has been tested on few PCs. If something doesn't work on yours, please [open an issue](https://github.com/imadothisforeverfr-sketch/timestream-collector/issues).

## Privacy and the game

- **Only the screen.** No game memory, no game files or logs, nothing injected, nothing drawn over the game, no keys pressed. It looks at the list of running programs only to see whether the game is open.
- **One exception, off unless you turn it on:** with `enrich` on in `collector.json`, it also looks for your own saved replay file of the match in the game's replay folder. It only reads, and it leaves an encrypted file alone. So far the game has not been seen to leave such a file.
- **No names.** Other players are kept as team, hero and numbers. No player names or player IDs go into a match file, not even yours.
- **Nothing is sent.** Match files stay on your PC. The collector makes no internet connections unless you set up the optional [match history lookup](docs/TECHNICAL.md#your-match-history-from-marvelrivalsapicom-external_adapter-opt-in) yourself.
- **Kept on your PC:** a short log, a list of matches already sent, and small pictures of heroes it couldn't recognize, all in the collector's `state` folder. Such a picture is about the size of a thumbnail and can catch the edge of a name next to it.
- NetEase has not reviewed or approved it. Using it is your choice.

## Problems?

| What you see | What to do |
|---|---|
| A match is missing | Leave the end scoreboard up for about 10 seconds. If you often leave early, open Tab near the end. |
| No match ever arrives | Use borderless or windowed mode: exclusive full screen can come out black. Then look at **Settings > Collector** in Timestream, which shows the collector's state. |
| "The collector stopped" | The reason is on the last line of `state\auto.log` in `%LocalAppData%\Timestream-Collector`. |
| Text isn't read at all | Windows needs a language with text recognition, and English has it: Windows Settings > Time & language > Language & region. |

Still stuck? [Open an issue](https://github.com/imadothisforeverfr-sketch/timestream-collector/issues) with that last log line. Please don't post screenshots that show other players' names.

**Remove it:** turn it off in **Settings > Collector**, then delete `%LocalAppData%\Timestream-Collector`.

## For developers

Python 3.10 or newer, Windows only:

```powershell
git clone https://github.com/imadothisforeverfr-sketch/timestream-collector
```
```powershell
cd timestream-collector
```
```powershell
python -m venv .venv
```
```powershell
.venv\Scripts\python -m pip install -r requirements-cv.txt
```
```powershell
.venv\Scripts\python -m unittest discover -s tests
```

A copy named `Timestream-Collector` in the folder next to Timestream is used instead of the installed one. Copy `collector.example.json` to `collector.json` for your settings.

- [docs/TECHNICAL.md](docs/TECHNICAL.md): commands, settings, how each part is read, the rules every file has to pass
- [calibration/README.md](calibration/README.md): measuring a screen layout
- `tools\package.py` makes the download, `tools\pack_art.py` the hero pictures that come with it
- `tools\lord_art.py` makes the Lord icons for it, from the [Marvel Rivals Wiki](https://marvelrivals.fandom.com/wiki/Avatars)

## License

**© 2026 imadothisforeverfr-sketch. All rights reserved.** You may download and use the official releases for free and read the code. Copying, modifying or redistributing it, or any part of it, needs written permission. The Python runtime and packages in the download keep their own licenses, which are included.

*Not affiliated with Marvel, NetEase or Marvel Rivals. Hero art is © Marvel / NetEase.*
