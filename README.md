# TIDAL TUI

[![Python 3.11–3.14](https://img.shields.io/badge/python-3.11--3.14-blue.svg)](https://www.python.org/downloads/)
[![Built with Textual](https://img.shields.io/badge/built%20with-Textual-teal.svg)](https://textual.textualize.io/)
[![Powered by mpv](https://img.shields.io/badge/audio-mpv-purple.svg)](https://mpv.io/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A fast, keyboard-first TIDAL client for Linux terminals. Built with [Textual](https://textual.textualize.io/) and [mpv](https://mpv.io/), featuring real-time search, favorites, personal playlists, playback queues, volume & seek controls, true-color in-terminal album artwork, and desktop MPRIS integration.

---

## ✨ Features

- **🎹 Keyboard-Driven Interface**: Intuitive, high-speed keyboard navigation designed for terminals.
- **💾 Lossless FLAC Downloads**: Save tracks, albums, artists, playlists, favorites, or your queue as tagged `.flac` files with embedded cover art and `.m3u8` playlists—from either the TUI or the CLI.
- **📻 Echo Nano & SD Card Sync**: Sync your TIDAL playlists one-way to a Snowsky/FiiO Echo Nano and its `MUSIC` SD card with Echo-compatible CRLF `d:\` / `c:\` `.m3u` playlists, automatic reuse of existing tracks across both internal memory and SD, in-app plug-in detection, and optional desktop notification prompts on plug-in.
- **🔀 Playback Controls**: Shuffle (**S**), repeat (**R**), A-B Loop (**C**), sleep timer with gentle fade-out (**Z**), and keyboard shortcuts (**?**).
- **✨ Live Kinetic Visual FX**: Reactive animations woven right into the player—dancing header shimmer, groove meter, Braille oscilloscope **Wave**, **Neon Bars**, spinning **Vinyl**, **Orbit**, and **Sonic Rain**—in the sidebar and immersive fullscreen stage (**V** / **Shift+V**).
- **🎤 Kinetic Karaoke Lyrics**: Live 1-line karaoke ticker above the player bar, sidebar karaoke panel with dancing FX underneath (**W**), and immersive fullscreen concert stage with ambient sparkles (**Shift+W**). Switch between **Spotlight**, **Typewriter**, and **Neon Banner** styles (**K**), jump lines with **,** / **.** — powered by TIDAL lyrics with automatic free **LRCLIB** synced fallback.
- **🎚️ Fun DSP & Speed Dial**: Real-time `mpv` presets for **Slowed + Reverb** (**4**), **Nightcore** (**5**), and **8D Spatial** (**6**), plus fine playback speed control (**[** / **]** / **\\**).
- **🎲 Discovery & Vibe Stats**: Launch **Track Radio** (**G**), spin **Vibe Roulette** (**X**), heart/unheart tracks live (**H**), inspect Track DNA (quality, BPM, key, year), trigger **Party Mode** (**Shift+P**), and unlock session badges in **Session Vibe** (**I**).
- **🎨 Adaptive & Custom Themes**: Automatically adapts the UI palette to the currently playing song's album art (`adaptive` mode), or swivel through 11 built-in themes (`midnight`, `sunset`, `forest`, `violet`, `ocean`, `amber`, `rose`, `mono`, `vaporwave`, `synthwave`, `matcha`) and your own themes in `~/.config/tidal-tui/themes.json` with **T** / **Shift+T**.
- **🎛️ Desktop MPRIS Integration**: Publishes track metadata and playback controls over the D-Bus session bus as **TIDAL TUI** (`org.mpris.MediaPlayer2`). Fully compatible with desktop media keys, `playerctl`, Waybar, and Omarchy's Dynamic Island (`akshit.island`).
- **⚡ Robust Audio Engine**: Powered by a headless `mpv` process communicating over a private Unix IPC socket for rock-solid, low-latency audio streaming.
- **🔐 Secure OAuth Device Authentication**: Authenticate directly against TIDAL using official browser-based device authorization. Your TIDAL password is never entered into the application. Session tokens are saved with restricted permissions (`0600`) at `$XDG_STATE_HOME/tidal-tui/session.json`.
- **🧪 Offline Demo Mode**: Run with `--demo` to explore the full interface and simulated playback without logging in or using network resources.
- **📱 Responsive Layout**: Automatically adapts to narrow windows (<108 columns) by gracefully collapsing the artwork panel and sidebar.

---

## 📋 Requirements

- **Linux** (tested on Arch Linux / Omarchy, Ubuntu, Fedora, etc.)
- **Python 3.11–3.14**
- **mpv**: Audio backend player
  - Arch / Omarchy: `sudo pacman -S mpv`
  - Debian / Ubuntu: `sudo apt install mpv`
  - Fedora: `sudo dnf install mpv`
- **ffmpeg** *(optional)*: Only needed when downloading Hi-Res MPEG-DASH FLAC streams (standard 16-bit BTS FLAC downloads work without `ffmpeg`)
- **[uv](https://docs.astral.sh/uv/)** (recommended) or `pip` / `pipx`
- An active **TIDAL** subscription (for live streaming and downloads)

---

## 🚀 Installation & Quick Start

### Option 1: Install globally with `uv tool` (Recommended)

```sh
uv tool install --python 3.14 git+https://github.com/ChosenArk123/tidal-tui.git
tidal-tui
```

If an existing install fails with `ImportError: cannot import name 'no_type_check_decorator'`, reinstall it with Python 3.14. The current `dbus-next` dependency uses a function removed in Python 3.15.

```sh
uv tool install --force --python 3.14 git+https://github.com/ChosenArk123/tidal-tui.git
```

### Option 2: Clone and run locally

```sh
# Clone the repository
git clone https://github.com/ChosenArk123/tidal-tui.git
cd tidal-tui

# Run demo mode (no TIDAL account required)
uv run tidal-tui --demo

# Run live player
uv run tidal-tui
```

---

## 🔑 Authentication

1. Launch `tidal-tui`.
2. Press <kbd>L</kbd> to initiate the device authorization flow.
3. Open the displayed URL in your browser and authorize the application with your TIDAL account.
4. Once authorized, the terminal interface automatically updates with your favorites and playlists.
5. Saved session tokens persist at `$XDG_STATE_HOME/tidal-tui/session.json` (defaults to `~/.local/state/tidal-tui/session.json`). To log out, remove this file while the application is closed.

---

Search with `@t Weightless` for track titles, `@a Marconi Union` for artists/authors, or `@al Immunity` for albums. Press Enter on an artist to browse their top tracks or on an album to browse its tracks, then Enter on a track to play it. Prefixes are case-insensitive; searches without a prefix keep broad matching.

## ⌨️ Keybindings

| Key | Action |
| --- | --- |
| <kbd>F11</kbd> or <kbd>Ctrl</kbd>+<kbd>F</kbd> | Toggle fullscreen album art and left-hand queue |
| <kbd>?</kbd> | Show keyboard shortcut sheet |
| <kbd>/</kbd> | Focus search bar (<kbd>Enter</kbd> to submit query) |
| <kbd>Esc</kbd> | Exit fullscreen / return focus to results table |
| <kbd>↑</kbd> / <kbd>↓</kbd> | Navigate tracks or playlists |
| <kbd>Enter</kbd> | Play selected track, or open selected playlist |
| <kbd>F</kbd> | View favorite tracks |
| <kbd>P</kbd> | View personal playlists |
| <kbd>A</kbd> | Append selected track to current playback queue |
| <kbd>E</kbd> | View current playback queue |
| <kbd>D</kbd> | Download highlighted track, playlist, album, or artist as FLAC |
| <kbd>Shift</kbd>+<kbd>D</kbd> | Download all tracks or playlists in the current view as FLAC |
| <kbd>O</kbd> | Toggle download layout (`folders` / `library`) |
| <kbd>Y</kbd> | Sync TIDAL playlists to Echo Nano (`MUSIC` SD card) |
| <kbd>Ctrl</kbd>+<kbd>X</kbd> | Cancel active and queued downloads / Echo sync |
| <kbd>S</kbd> / <kbd>R</kbd> | Toggle shuffle / cycle repeat (`off` → `all` → `one`) |
| <kbd>Space</kbd> | Pause / Resume playback |
| <kbd>N</kbd> | Skip to next track in queue |
| <kbd>B</kbd> | Return to previous track in queue |
| <kbd>←</kbd> / <kbd>→</kbd> | Seek backward / forward 10 seconds |
| <kbd>+</kbd> / <kbd>−</kbd> | Increase / decrease volume (5% increments) |
| <kbd>1</kbd> / <kbd>2</kbd> / <kbd>3</kbd> | Standard / Background Noise / Cinematic listening modes |
| <kbd>4</kbd> / <kbd>5</kbd> / <kbd>6</kbd> | Slowed + Reverb / Nightcore / 8D Spatial audio modes |
| <kbd>[</kbd> / <kbd>]</kbd> / <kbd>\\</kbd> | Playback speed −0.05× / +0.05× / reset to 1.00× |
| <kbd>V</kbd> / <kbd>Shift</kbd>+<kbd>V</kbd> | Cycle live FX visualizer / toggle fullscreen FX stage |
| <kbd>W</kbd> / <kbd>Shift</kbd>+<kbd>W</kbd> | Toggle sidebar karaoke lyrics / fullscreen concert karaoke stage |
| <kbd>K</kbd> | Cycle lyric style (`Spotlight` / `Typewriter` / `Neon Banner`) |
| <kbd>,</kbd> / <kbd>.</kbd> | Jump playback to previous / next synced lyric line |
| <kbd>G</kbd> | Launch Track Radio from current or selected track |
| <kbd>X</kbd> | Spin Vibe Roulette |
| <kbd>H</kbd> | Heart / unheart track (Favorites toggle) |
| <kbd>C</kbd> | Set A-B Loop points (press 3 times to clear) |
| <kbd>Z</kbd> | Cycle sleep timer (`15m` / `30m` / `45m` / `60m` / `track` / `off`) |
| <kbd>I</kbd> | Open Session Vibe stats & unlocked badges |
| <kbd>Shift</kbd>+<kbd>P</kbd> | Toggle Party Mode (rotating neon palette) |
| <kbd>T</kbd> / <kbd>Shift</kbd>+<kbd>T</kbd> | Cycle theme (`adaptive` from album art, built-ins, and custom themes) |
| <kbd>L</kbd> | Connect / authorize TIDAL account |
| <kbd>Q</kbd> or <kbd>Ctrl</kbd>+<kbd>Q</kbd> | Quit application |

> [!NOTE]
> Standard single-key bindings (like <kbd>Space</kbd>, <kbd>D</kbd>, or <kbd>N</kbd>) are suppressed while typing into the search input bar. Press <kbd>Esc</kbd> at any time to return focus to the track table.

---

## 💾 FLAC Downloads & CLI

Downloads default to `$XDG_MUSIC_DIR/TIDAL` (or `~/Music/TIDAL`). Settings persist in `$XDG_CONFIG_HOME/tidal-tui/config.json` (defaults to `~/.config/tidal-tui/config.json`) and can also be overridden via flags or `TIDAL_TUI_DOWNLOAD_DIR`, `TIDAL_TUI_DOWNLOAD_LAYOUT`, and `TIDAL_TUI_DOWNLOAD_QUALITY`.

### Organization Layouts

- **`folders`** *(default)*: Organizes downloads by source:
  - `Playlists/<Playlist>/01 - Artist - Title.flac` (+ `<Playlist>.m3u8`)
  - `Albums/<Artist>/<Album>/01 - Title.flac`
  - `Artists/<Artist>/<Album>/01 - Title.flac`
  - `Favorites/Artist - Title.flac` (+ `Favorites.m3u8`)
  - `Queue/01 - Artist - Title.flac` (+ `Queue.m3u8`)
  - `Tracks/Artist - Title.flac`
- **`library`**: Stores each track once under `Library/<Album Artist>/<Album>/<Track> - <Title>.flac` and writes relative `.m3u8` playlists in `Playlists/<Name>.m3u8` (no duplicates across playlists).

### CLI Examples

```sh
# View or update saved defaults
tidal-tui config
tidal-tui config --download-dir ~/Music/TIDAL --layout library --quality hi_res

# Download collections or individual items
tidal-tui download favorites
tidal-tui download playlist "Late night / deep focus"
tidal-tui download playlists                      # or: download playlist --all
tidal-tui download album "Immunity" --layout library
tidal-tui download artist "Marconi Union"
tidal-tui download track "Weightless"
tidal-tui download url "https://tidal.com/browse/album/..." --no-cover

# Launch the TUI with temporary overrides
tidal-tui --download-dir ~/FLACs --layout library
```

Use `--quality hi_res` (default; falls back to 16-bit lossless when unavailable or when `ffmpeg` is absent) or `--quality lossless`, `--no-cover` to skip embedding artwork, `--overwrite` to re-download existing files, and `--login` to authenticate from the CLI when no saved session exists.

---

## 📻 Echo Nano & SD Card (`MUSIC`) Sync

Sync your TIDAL playlists one-way to an Echo Nano player and its `MUSIC` microSD card. Existing FLAC files on **both** the SD card (`MUSIC`) and internal memory (`ECHO NANO`) are indexed (via `tidal_track_id`, TIDAL URL comments, `ISRC`, and normalized artist/title tags) and reused without re-downloading. New FLACs are written to `<SD>/Music/<Album Artist>/<Album>/<Title> - <Artist>.flac` and playlists are written to `<SD>/Playlists/<Name>.m3u` using Echo Nano firmware formatting (CRLF, backslashes, `d:\` for SD tracks and `c:\` for internal tracks). Unrelated files and folders (like `All My Tracks/`) are never deleted.

```sh
# Check if your Echo Nano, MUSIC SD card, and existing playlists are detected
tidal-tui sync status

# Preview what would be downloaded and reused (no writes)
tidal-tui sync --dry-run

# Sync playlists that already have a .m3u on the Echo Nano (default)
tidal-tui sync

# Sync every TIDAL playlist, or specific ones (plus optional Favorites)
tidal-tui sync --all
tidal-tui sync --playlist "Focus Mix" --include-favorites

# Watch for plug-in events (desktop notification prompt by default, or --auto)
tidal-tui sync watch
tidal-tui sync watch --auto

# Install/remove a systemd user service so plug-in prompts work anytime
tidal-tui sync install-service           # prompts via desktop notification
tidal-tui sync install-service --auto    # auto-syncs immediately on plug-in
tidal-tui sync uninstall-service

# Persist Echo Nano sync preferences in config.json
tidal-tui config --echo-sd-label MUSIC --echo-internal-label "ECHO NANO" --no-echo-auto-sync
```

Inside the TUI, `tidal-tui` detects when your Echo Nano is plugged in, highlights the **Sync Echo Nano** button in the sidebar, and notifies you to press <kbd>Y</kbd> to review and start the sync (or press <kbd>Ctrl</kbd>+<kbd>X</kbd> to cancel an active sync).

---

## 🖥️ Desktop & MPRIS Controls

When running in account mode, `tidal-tui` exposes the `org.mpris.MediaPlayer2` and `org.mpris.MediaPlayer2.Player` interfaces on the D-Bus session bus.

You can inspect and control playback using standard tools like `playerctl`:

```sh
playerctl -p tidal_tui play-pause
playerctl -p tidal_tui next
playerctl -p tidal_tui metadata
```

Desktop widgets like Waybar, Polybar, or Omarchy's Dynamic Island (`akshit.island`) will automatically detect active playback and display current track title, artist, and playback status.

---

## 🎧 Stream & Service Support

- Uses the community-maintained [tidalapi](https://tidalapi.netlify.app/) library.
- Streams unencrypted HTTPS BTS (Basic Track Stream) tracks via `mpv`. Encrypted or DASH-only manifests will display an unsupported stream error for live playback.
- Downloads unencrypted FLAC BTS streams directly and Hi-Res FLAC MPEG-DASH streams via `ffmpeg` remuxing (never transcodes lossy AAC to FLAC).
- Full pagination support for personal/favorited playlists, favorites, and album tracks.
- Music playback and downloads require an active TIDAL subscription.

---

## 🛠️ Development & Testing

Setup development environment with `uv`:

```sh
# Sync dependencies including dev group
uv sync --group dev

# Run test suite
uv run pytest -q

# Run with an isolated D-Bus session (recommended to avoid interfering with desktop players)
dbus-run-session -- uv run pytest -q
```

---

## 📄 License

Distributed under the MIT License. See [LICENSE](LICENSE) for more details.
