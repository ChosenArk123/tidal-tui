# TIDAL TUI

[![Python 3.11–3.14](https://img.shields.io/badge/python-3.11--3.14-blue.svg)](https://www.python.org/downloads/)
[![Built with Textual](https://img.shields.io/badge/built%20with-Textual-teal.svg)](https://textual.textualize.io/)
[![Powered by mpv](https://img.shields.io/badge/audio-mpv-purple.svg)](https://mpv.io/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A fast, keyboard-first TIDAL client for Linux terminals. Built with [Textual](https://textual.textualize.io/) and [mpv](https://mpv.io/), featuring real-time search, favorites, personal playlists, playback queues, volume & seek controls, true-color in-terminal album artwork, and desktop MPRIS integration.

---

## ✨ Features

- **🎹 Keyboard-Driven Interface**: Intuitive, high-speed keyboard navigation designed for terminals.
- **🖼️ In-Terminal True-Color Album Artwork**: Compact 28×28 album covers rendered using half-block Unicode cells (`▀`) with 24-bit RGB foreground and background colors. Works in any modern terminal without requiring Sixel, Kitty, or iTerm graphics protocols. Artwork loads asynchronously and never blocks playback. Press **F11** for large album art centered beside a selectable queue on the left. This view retains the original 640×640 cover and uses native terminal graphics when supported (via [textual-image](https://github.com/lnqs/textual-image)), with a text fallback on other terminals. The cover fits the available space as you resize.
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
- **[uv](https://docs.astral.sh/uv/)** (recommended) or `pip` / `pipx`
- An active **TIDAL** subscription (for live streaming)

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
| <kbd>/</kbd> | Focus search bar (<kbd>Enter</kbd> to submit query) |
| <kbd>F11</kbd> | Toggle fullscreen album art and left-hand queue |
| <kbd>Esc</kbd> | Exit fullscreen / return focus to results table |
| <kbd>↑</kbd> / <kbd>↓</kbd> | Navigate tracks or playlists |
| <kbd>Enter</kbd> | Play selected track, or open selected playlist |
| <kbd>F</kbd> | View favorite tracks |
| <kbd>P</kbd> | View personal playlists |
| <kbd>A</kbd> | Append selected track to current playback queue |
| <kbd>E</kbd> | View current playback queue |
| <kbd>Space</kbd> | Pause / Resume playback |
| <kbd>N</kbd> | Skip to next track in queue |
| <kbd>B</kbd> | Return to previous track in queue |
| <kbd>←</kbd> / <kbd>→</kbd> | Seek backward / forward 10 seconds |
| <kbd>+</kbd> / <kbd>−</kbd> | Increase / decrease volume (5% increments) |
| <kbd>1</kbd> | Standard listening mode |
| <kbd>2</kbd> | Background Noise listening mode |
| <kbd>3</kbd> | Cinematic listening mode |
| <kbd>L</kbd> | Connect / authorize TIDAL account |
| <kbd>Q</kbd> or <kbd>Ctrl</kbd>+<kbd>Q</kbd> | Quit application |

> [!NOTE]
> Standard single-key bindings (like <kbd>Space</kbd> or <kbd>N</kbd>) are suppressed while typing into the search input bar. Press <kbd>Esc</kbd> at any time to return focus to the track table.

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
- Streams unencrypted HTTPS BTS (Basic Track Stream) tracks via `mpv`. Encrypted or DASH-only manifests will display an unsupported stream error.
- Full pagination support for personal and favorited playlists.
- Music playback requires an active TIDAL subscription with streaming access.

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
