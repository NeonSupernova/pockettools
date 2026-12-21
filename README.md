# pockettools

A Pythonista 3 launcher hosting small iPhone tools in one process.

## Install

Paste into the Pythonista console:

```python
import requests; exec(requests.get('https://raw.githubusercontent.com/NeonSupernova/pockettools/main/install.py').text)
```

Swipe Pythonista away, reopen, and run `pockettools/launcher.py`.

## Updates

On every launch a background thread asks GitHub for the head of `main` (ETag-conditional, so it doesn't eat the anonymous rate limit). A new commit is downloaded pinned to its SHA, every `.py` is compiled before anything is replaced, files swap in one by one with `os.replace`, and the previous version is kept in `data/update/backup/`. It takes effect on the next launch. **Update** on the launcher checks on demand; `AUTO_UPDATE = False` in `launcher.py` pins the current version. `data/` is never touched.

## Apps

| App | Notes |
|---|---|
| Volleyball | **Team** → add a team, then players (jersey #, name, position). **New** picks the team and you tap the starting six in serve order. Court cells show number + name; `SUB ⇄#4` marks a player who came in for #4. The **bench** strip under the court lists everyone not on court (`only for #4` = may only return for #4). Sub: tap `Sub`, tap the player going OUT, tap the green bench player coming IN (`+ #` for someone not on the roster). Pairing and subs-per-set limit are warned, not blocked. Tap a score half to award a rally; tap a player, then a stat: Kill/Ace/Block score for home, Err for away, Dig is stat-only. Serve and rotation are automatic; `Serve ⇄` fixes the server without rotating. Stats lists names and every substitution. Autosaves every action. |
| Counter | Big `+`; tap a row to select, tap the selected row to rename, swipe to delete. |
| Grades | Classes are weighted (weight = % of final) or points-based. Add future work with a blank score to get floor/ceiling and "need on rest". Scale and prior GPA/credits under `Scale`. |
| Network Scan | Single-threaded TCP-connect sweep (no ICMP on iOS), 64 connects in flight. Tap a host for a live latency graph. Allow Local Network on first run. |
| BLE Scan | Raw CoreBluetooth via objc_util. Rescans every 2 s for fresh RSSI. Tap rows to pin them to the graph; ⓘ shows adv data. |
| Classify | **Camera** or **Photo**, then Apple's Vision framework runs on the phone (no network, no key). **Labels**: whole-image classes (~1,300 built in) with confidence bars. **Objects**: detected regions (salient objects, animals, people, faces) boxed on the photo, each named by classifying its crop. **Copy** exports results; **Tag** sends the photo and detections to Tagger. iOS 13+. |
| Tagger | **Camera**/**Photo**, then drag on the photo to box an object: the crop is classified and a tag picker opens (suggestions, your recent tags, or type one). **Detect** proposes boxes automatically; dashed = unconfirmed until you **Tag** it. Tap a box to select, drag to move, corner dot to resize. Autosaves to a library with thumbnails; **Tags** filters by tag. **More**: annotated copy to Photos, JSON export, whole-photo labels. Stored in `data/tagger/<id>/`. |
| Electrical | **Wire gauge**: power or current, volts, one-way length, allowed drop % → sizes for voltage drop (`CM = K·I·2L/Vdrop`, K 10.8 Cu / 17.0 Al) and for ampacity (wire must carry the fuse, fuse = next standard ≥ 1.25×I; chassis or NEC 310.16 75 °C table, optional derate), recommends the thicker and compares neighbouring gauges (drop, V at load, heat, amps). **Presets** for blower motors, fuel pump, fans, lights, 120 V circuit. **Ohm's law**: any two of V/I/R/P. **Clamp meter**: reading ÷ loops, battery vs motor volts → wiring drop, circuit resistance, equivalent gauge, inrush ratio. |
| Chess Clock | Lay the phone between the players: each owns half the screen (the top half is upside down for the far player). Press your half after moving; before the game, the first press starts the other side's clock. **Time**: presets (bullet to classical) or custom per side for handicaps, Fischer increment or US delay, player names. **Pause**/**Reset** in the middle. Tenths under 20 s, red under 10 s, flag at 0 with a haptic. Screen stays on while running; a paused game survives leaving the app. |
| OmniTwin | A phone-only, multi-sensor twin of a room. **New space → Scan the room**: walk around pointing the camera at the walls and floor; ARKit planes become the room automatically (walls *measured*, sides it never saw *estimated*, ceiling height and floor area when seen); **Use this room**, then survey in the same AR session with your cell picked automatically from your position. Or enter a size by hand (grid mode: tap the cell you stand on). A later survey of a scanned room proposes where you are from the walls it re-detects and you confirm (**Yes** / **Other place**), or **Align at A1** (stand in cell A1 facing along row 1). Each **Sample** (3 s) records the magnetic field (µT), Bluetooth RSSI per device, sound level (relative dBFS, audio deleted) and light (EV from the front camera, or ARKit's estimate in AR mode); **Photo** labels objects on-device. **Explorer** layers: magnetic, Bluetooth device, sound, light, objects, coverage, evidence, changes between scans, with walls drawn on the grid. Every value is *measured*, *estimated* (hatched), *conflicted* or *unknown*; candidate sources are dashed regions, *corroborated* only when a different modality agrees. **Insights** answers questions; **Export** JSON (with geometry and evidence) or CSV. If the app ever dies while AR runs, AR switches itself off (back on via ⓘ). No mesh/3D reconstruction; barometer, Wi-Fi, UWB and echo are listed as unsupported, with why. |
| Downloader | yt-dlp front end. **Paste** a link and the options appear once the page is read; download, then the iOS *Save to…* sheet asks where it goes. Three **profiles**, picked automatically and switchable (rules, fields and per-site yt-dlp options in `ptapps/ytdl_sites.toml`; personal overrides in `data/ytdl/sites.toml`; share links such as Facebook's `share/v/…` are followed to the real video page first): **Video** (formats that include sound, or audio only), **Music** (music.youtube.com: best m4a audio, artists/album/album artist/year/genre/track/disc, square album art), **Audiobook** (long + chaptered or titled "audiobook": best m4a audio, cover, author/narrator/description, the page's chapters, saved as **.m4b** with the audiobook media kind for Apple Books/BookPlayer). **Audio language**: when a video has several audio tracks (dubs, YouTube auto-dubs, audio description) a picker appears; it defaults to the original language (or `audio_language` in the TOML) and remembers your choice. Dubbed tracks are audio-only on YouTube, so with no ffmpeg they download as audio, not video. Audio is remuxed out of YouTube's fragmented DASH container in pure Python (`ptlib/mp4edit.py`), with QuickTime + Nero chapters for .m4b. No ffmpeg on iOS: nothing is re-encoded or merged; webm/opus can't hold tags. yt-dlp and mutagen install on first use from PyPI (SHA-256 checked, newest your Python supports); update from the **yt-dlp** button. YouTube may list fewer formats without a JavaScript runtime. |

## Diagnostics

`data/logs/pockettools.log` (flushed per record) and `data/logs/crash.log` (faulthandler stacks on native crashes), both viewable under **Logs**. The launcher flags a session that didn't close cleanly.

**Auto-upload:** Logs → Upload → Settings, paste a fine-grained GitHub token scoped to one repo with *Contents: read and write*. After that the log tail plus crash dumps are committed to `logs/<device>.log` on the `device-logs` branch (created from `main` on first upload) on every launch, a few seconds after any error (max once a minute), and on close. The token stays in `data/logupload/config.json`. Logs include app activity (scanned hosts, BLE names), so if this repo is public, point the upload at a private repo instead.

Deep link: Shortcuts → Run Pythonista Script → `launcher.py` with argument `volley`, `count`, `grades`, `net`, `ble`, `classify`, `tag`, `elec`, `chess`, `twin` or `dl`.
