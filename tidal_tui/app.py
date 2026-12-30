import asyncio
import random
import threading
import time
from collections import deque
from dataclasses import dataclass, replace

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Footer, Input, Label, ProgressBar, Static
from textual_image.widget import Image as CoverImage

from .artwork import fallback_cover, fallback_cover_colors, fetch_cover, fetch_cover_image
from .downloads import (
    BatchResult,
    DownloadConfig,
    DownloadContext,
    Downloader,
    load_download_config,
    save_download_config,
)
from .echo_sync import (
    EchoDevice,
    EchoSyncConfig,
    EchoSynchronizer,
    detect_echo_nano,
    discover_device_playlists,
    load_echo_sync_config,
)
from .mpris import Mpris
from .player import Player
from .service import Item, Service
from .themes import (
    ADAPTIVE_THEME_NAME,
    MIDNIGHT,
    ThemePalette,
    extract_palette_from_image,
    load_all_themes,
    load_theme_preference,
    palette_from_colors,
    save_theme_preference,
)
from .track_table import TrackTable, clock


@dataclass
class DownloadJob:
    config: DownloadConfig
    context: DownloadContext
    tracks: list[Item]
    collection: Item | None = None
    single: bool = False


class Shortcuts(ModalScreen):
    BINDINGS = [("escape,question_mark", "dismiss", "Back")]

    def __init__(self, palette: ThemePalette | None = None):
        super().__init__()
        self.palette = palette or MIDNIGHT

    def compose(self):
        a = self.palette.accent
        a2 = self.palette.accent2
        with VerticalScroll(id="key-sheet"):
            yield Static(
                f"[bold {a}]◆  TIDAL    /    KEYBOARD[/]                 [dim]Esc to close[/]\n\n"
                f"[bold {a2}]LISTEN[/]\n"
                "  F11 / Ctrl+F  Album artwork and queue\n"
                "  Space         Play / pause        N / B   Next / previous\n"
                "  ← / →         Seek 10 seconds     + / −   Volume\n"
                "  S             Shuffle queue       R       Repeat all / one\n"
                "  1 / 2 / 3     Standard / background noise / cinematic\n"
                "  T / Shift+T   Cycle theme (Adaptive / built-in / custom)\n\n"
                f"[bold {a2}]LIBRARY[/]\n"
                "  /             Search   ·   @t title   @a artist   @al album\n"
                "  F / P / E     Favorites / playlists / queue\n"
                "  Enter         Play or open        A       Add to queue\n"
                "  D / Shift+D   Download selection / entire view as FLAC\n"
                "  O             Change layout       Ctrl+X  Cancel downloads\n"
                "  Y             Sync playlists to Echo Nano\n"
                "  L             Connect TIDAL       Q       Quit\n\n"
                f"[bold {a2}]ECHO NANO SYNC (CLI)[/]\n"
                "  tidal-tui sync status              Check device & playlists\n"
                "  tidal-tui sync --dry-run           Preview changes (no writes)\n"
                "  tidal-tui sync                     Sync playlists on Nano\n"
                '  tidal-tui sync --playlist "Name"   Sync a specific playlist\n'
                "  tidal-tui sync --all               Sync every TIDAL playlist\n"
                "  tidal-tui sync --quality lossless  Save space (16-bit FLAC)\n"
                "  tidal-tui sync watch [--auto]      Watch for plug-in events\n"
                "  tidal-tui sync install-service     Run watcher in background\n"
                "  tidal-tui sync guide               Full command cheat sheet"
            )


class EchoSyncConfirm(ModalScreen[bool]):
    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("y,enter", "confirm", "Sync Now"),
    ]

    def __init__(self, device: EchoDevice, config: EchoSyncConfig, palette: ThemePalette | None = None):
        super().__init__()
        self.device = device
        self.config = config
        self.palette = palette or MIDNIGHT

    def compose(self) -> ComposeResult:
        lines = [f"[bold {self.palette.accent}]◆  SYNC TO ECHO NANO[/]", ""]
        for vol in self.device.volumes:
            role_note = "sync target" if vol == self.device.target_volume else "scan existing tracks"
            lines.append(f"  {vol.display_name}  [dim]({role_note})[/]")
        if self.config.playlists:
            scope = ", ".join(self.config.playlists)
        elif self.config.existing_only:
            on_device = discover_device_playlists(self.device, self.config)
            if on_device:
                scope = f"Existing playlists on Echo Nano ({len(on_device)})"
            else:
                scope = "Existing playlists on Echo Nano (none found)"
        else:
            scope = "All TIDAL playlists"
        if self.config.include_favorites:
            scope += " + Favorites"
        lines.extend([
            "",
            f"[dim]Scope:[/]  {scope}",
            "[dim]Reuses existing FLAC tracks on SD and internal memory.[/]",
        ])
        with Vertical(id="echo-sheet"):
            yield Static("\n".join(lines), id="echo-summary")
            with Horizontal(id="echo-actions"):
                yield Button("Sync Now", id="echo-sync-confirm", classes="active")
                yield Button("Cancel", id="echo-sync-cancel")

    @on(Button.Pressed)
    def handle_button(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "echo-sync-confirm")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class TidalApp(App):
    TITLE = "TIDAL / terminal"
    CSS_PATH = "tidal.tcss"
    BINDINGS = [
        Binding("f11,ctrl+f", "fullscreen", "Art", key_display="F11 / Ctrl+F", priority=True),
        Binding("question_mark", "shortcuts", "Keys", key_display="?"),
        Binding("s", "shuffle", "Shuffle", show=False),
        Binding("r", "repeat", "Repeat", show=False),
        Binding("slash", "search", "Search"),
        Binding("space", "pause", "Play / pause", key_display="Space"),
        Binding("b", "previous", "Prev"),
        Binding("n", "next", "Next"),
        Binding("a", "enqueue", "Add"),
        Binding("d", "download", "FLAC"),
        Binding("D", "download_all", "Save all", key_display="Shift+D"),
        Binding("l", "login", "Login", show=False),
        Binding("f", "favorites", "Favorites", show=False),
        Binding("p", "playlists", "Playlists", show=False),
        Binding("e", "queue", "Queue", show=False),
        Binding("o", "cycle_layout", "Layout", show=False),
        Binding("t", "next_theme", "Theme"),
        Binding("T", "prev_theme", "Prev theme", show=False),
        Binding("y", "sync_echo", "Echo sync", show=False),
        Binding("ctrl+x", "cancel_downloads", "Cancel download", show=False),
        Binding("right", "seek(10)", "Seek +10s", show=False),
        Binding("left", "seek(-10)", "Seek −10s", show=False),
        Binding("equals,plus", "volume(5)", "Volume +", show=False),
        Binding("minus", "volume(-5)", "Volume −", show=False),
        Binding("1", "standard", "Standard mode", show=False),
        Binding("2", "background_noise", "Background noise mode", show=False),
        Binding("3", "cinematic", "Cinematic mode", show=False),
        Binding("escape", "unfocus", "Browse", show=False),
        Binding("q,ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, demo=False, service=None, download_config=None, echo_config=None, themes_file=None, config_file=None):
        super().__init__()
        self.service = service or Service(demo)
        self.demo = self.service.demo
        self._themes_file = themes_file
        self._config_file = config_file
        self.themes: dict[str, ThemePalette] = load_all_themes(themes_file)
        self.theme_order: list[str] = [ADAPTIVE_THEME_NAME, *self.themes.keys()]
        saved_theme = load_theme_preference(config_file)
        self.theme_name: str = saved_theme if saved_theme in self.theme_order else ADAPTIVE_THEME_NAME
        self._adaptive_palette: ThemePalette = replace(MIDNIGHT, name=ADAPTIVE_THEME_NAME, label="Adaptive")
        self._palette_cache: dict[str, ThemePalette] = {}
        self.theme_palette: ThemePalette = self._resolved_palette()
        self._register_all_themes()
        self.download_config = download_config or load_download_config()
        self.echo_config = echo_config or load_echo_sync_config()
        self.echo_device: EchoDevice | None = None
        self.echo_fingerprint: str | None = None
        self._echo_initialized = False
        self.echo_sync_worker = None
        self.echo_sync_cancel = threading.Event()
        self._echo_poll_worker = None
        self.api_lock = threading.Lock()
        self.downloader = Downloader(self.service, self.download_config, api_lock=self.api_lock)
        self.view_context = DownloadContext(kind="favorites", name="Favorites")
        self.download_jobs = deque()
        self.download_worker = None
        self.download_cancel = threading.Event()
        self.player = Player()
        self.fullscreen = False
        self.position_at = time.monotonic()
        self.shuffled = False
        self.queue_order = []
        self.repeat_mode = "off"
        self.items = []
        self.queue = []
        self.index = -1
        self.current = None
        self.paused = False
        self.stopped = False
        self.finished = False
        self.position = 0
        self.volume = 60
        self.audio_mode = "standard"
        self.play_lock = asyncio.Lock()
        self.view_generation = 0
        self.poll_worker = None
        self.mpris = Mpris(self)

    def _resolved_palette(self) -> ThemePalette:
        if self.theme_name == ADAPTIVE_THEME_NAME:
            return self._adaptive_palette
        return self.themes.get(self.theme_name, MIDNIGHT)

    def _register_all_themes(self) -> None:
        self.register_theme(self._adaptive_palette.to_textual_theme(theme_name=ADAPTIVE_THEME_NAME))
        for name, palette in self.themes.items():
            self.register_theme(palette.to_textual_theme(theme_name=name))
        self.theme = self.theme_name

    def _theme_button_label(self) -> str:
        palette = self._resolved_palette()
        return f"T   {palette.label}"

    def _apply_palette_widgets(self) -> None:
        palette = self.theme_palette
        if self.query("#wordmark"):
            name = "◆◆◆  T I D A L" + (f"   [{palette.accent2}]DEMO[/]" if self.demo else "")
            self.query_one("#wordmark", Static).update(name)
        if self.query("#next_theme"):
            self.query_one("#next_theme", Button).label = self._theme_button_label()
        for table_id in ("#tracks", "#fullscreen-queue"):
            if self.query(table_id):
                self.query_one(table_id, TrackTable).set_palette(palette)
        if self.query("#heading"):
            self._render_heading()
        self.refresh_queue_up_next()
        self.render_player()

    def _apply_theme(self, *, save: bool = False, announce: bool = False) -> None:
        self.theme_palette = self._resolved_palette()
        if self.theme_name == ADAPTIVE_THEME_NAME:
            self.register_theme(self._adaptive_palette.to_textual_theme(theme_name=ADAPTIVE_THEME_NAME))
        if self.theme != self.theme_name:
            self.theme = self.theme_name
        else:
            self.refresh_css(animate=False)
        self._apply_palette_widgets()
        if save:
            try:
                save_theme_preference(self.theme_name, self._config_file)
            except OSError:
                if announce:
                    self.status(f"Theme: {self.theme_palette.label} (could not save preference).")
                return
        if announce:
            idx = self.theme_order.index(self.theme_name) + 1
            total = len(self.theme_order)
            note = " (from album art)" if self.theme_name == ADAPTIVE_THEME_NAME else ""
            self.status(f"Theme: {self.theme_palette.label}{note} ({idx}/{total})")

    def action_next_theme(self) -> None:
        idx = self.theme_order.index(self.theme_name)
        self.theme_name = self.theme_order[(idx + 1) % len(self.theme_order)]
        self._apply_theme(save=True, announce=True)

    def action_prev_theme(self) -> None:
        idx = self.theme_order.index(self.theme_name)
        self.theme_name = self.theme_order[(idx - 1) % len(self.theme_order)]
        self._apply_theme(save=True, announce=True)

    def _layout_button_label(self) -> str:
        return f"O   {self.download_config.layout.title()}"

    def compose(self) -> ComposeResult:
        with Horizontal(id="brand"):
            name = "◆◆◆  T I D A L" + (f"   [{self.theme_palette.accent2}]DEMO[/]" if self.demo else "")
            yield Static(name, id="wordmark")
            yield Button("?  Keys", id="shortcuts")
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield Label("LIBRARY")
                yield Button("/   Search", id="search")
                yield Button("F   Favorites", id="favorites")
                yield Button("P   Playlists", id="playlists")
                yield Button("E   Queue", id="queue")
                yield Label("ACCOUNT", id="account-label")
                yield Button("L   Connect TIDAL", id="login")
                yield Label("LISTENING MODE")
                yield Button("1   Standard", id="standard")
                yield Button("2   Background", id="background_noise")
                yield Button("3   Cinematic", id="cinematic")
                yield Label("THEME")
                yield Button(self._theme_button_label(), id="next_theme")
                yield Label("DOWNLOADS")
                yield Button("D   Save FLAC", id="download")
                yield Button(self._layout_button_label(), id="cycle_layout")
                yield Button("Y   Sync Echo Nano", id="sync_echo")
            with Vertical(id="content"):
                yield Static("FAVORITES", id="heading")
                yield Input(placeholder="Search TIDAL   ·   @t title   @a artist   @al album", id="query")
                yield TrackTable(id="tracks")
            with Vertical(id="art-panel"):
                yield Label("NOW PLAYING")
                yield Static(fallback_cover(), id="cover", markup=False)
                yield Static(id="album-name", markup=False)
                yield Static(id="album-artist", markup=False)
                yield Static(id="up-next", markup=False)
        with Horizontal(id="fullscreen"):
            with Vertical(id="queue-panel"):
                yield Label("PLAYBACK QUEUE")
                yield TrackTable(id="fullscreen-queue", queue=True)
            with Vertical(id="cover-stage"):
                yield CoverImage(id="large-cover")
                yield Static(fallback_cover(), id="fallback-art")
                yield Static("♫\nSelect a track to see its artwork", id="cover-message", markup=False)
        yield Static("Connecting…", id="status", markup=False)
        yield Static(id="transfer", markup=False)
        with Vertical(id="player"):
            with Horizontal(id="now-line"):
                yield Static("Select a track and press Enter", id="now", markup=False)
                yield Button("S  Shuffle", id="shuffle")
                yield Button("R  Repeat", id="repeat")
                yield Static("Vol 60%", id="volume")
            with Horizontal(id="timeline"):
                yield Static("0:00 / 0:00", id="time")
                yield ProgressBar(total=100, show_eta=False, show_percentage=False, id="progress")
                yield Static("Queue 0/0", id="queue-count")
        yield Footer(show_command_palette=False)

    def on_resize(self, event):
        width, height = event.size
        self.set_class(width < 80, "compact")
        self.set_class(width < 108, "narrow")
        self.set_class(width < 62, "small")
        self.set_class(height < 30, "short")
        self.set_class(height < 21, "tiny")
        self.set_class(height >= 42, "tall")
        self.query_one(Footer).compact = width < 105
        self.query_one(Input).placeholder = (
            "Search   ·   @t   @a   @al" if width < 91 or 108 <= width < 120
            else "Search TIDAL   ·   @t title   @a artist   @al album"
        )

    def on_mount(self):
        self._apply_palette_widgets()
        self.query_one("#standard", Button).add_class("active")
        self.query_one(DataTable).focus()
        self.set_interval(1, self.schedule_poll)
        self.boot()
        if not self.demo:
            self.start_desktop()
            self.schedule_echo_check()
            self.set_interval(5, self.schedule_echo_check)

    @work
    async def start_desktop(self):
        if not await self.mpris.start():
            self.notify("Desktop media integration unavailable: no session D-Bus connection.", severity="warning")

    def _set_adaptive_palette(self, palette: ThemePalette) -> None:
        self._adaptive_palette = palette
        if self.theme_name == ADAPTIVE_THEME_NAME:
            self._apply_theme(save=False, announce=False)

    @work(group="artwork", exclusive=True)
    async def load_cover(self, item):
        cover = self.query_one("#cover", Static)
        fallback = self.query_one("#fallback-art", Static)
        art_key = item.album or item.title
        message = "Loading cover…" if item.cover_url else "♫\nNo cover available"
        generated = fallback_cover(art_key)
        cover.update(generated)
        fallback.update(generated)
        fallback.display = True
        large = self.query_one("#large-cover", CoverImage)
        large.image = None
        large.display = False
        placeholder = self.query_one("#cover-message", Static)
        placeholder.update(message)
        placeholder.display = True
        fallback_palette = palette_from_colors(fallback_cover_colors(art_key))
        self._set_adaptive_palette(fallback_palette)
        if not item.cover_url:
            return
        try:
            original = await asyncio.to_thread(fetch_cover_image, item.cover_url)
            art = await asyncio.to_thread(fetch_cover, item.cover_url)
            palette = self._palette_cache.get(item.cover_url)
            if palette is None:
                palette = await asyncio.to_thread(extract_palette_from_image, original)
                self._palette_cache[item.cover_url] = palette
            if self.current is item:
                cover.update(art)
                fallback.display = False
                large.image = original
                large.display = True
                placeholder.display = False
                self._set_adaptive_palette(palette)
        except Exception:
            if self.current is item:
                placeholder.update("♫\nCover unavailable")

    def update_account(self):
        for selector in ("#login", "#account-label"):
            self.query_one(selector).display = not self.service.ready
        self.refresh_bindings()

    def check_action(self, action, parameters):
        if action == "login" and self.service.ready:
            return None
        return True

    def action_shortcuts(self):
        self.push_screen(Shortcuts(self.theme_palette))

    def schedule_poll(self):
        # Timer callbacks run on Textual's message pump. Never await mpv there:
        # a stalled IPC reply would also stall keyboard input and screen updates.
        if self.poll_worker is None or self.poll_worker.is_finished:
            self.poll_worker = self.run_worker(self.tick(), group="playback-poll")

    def status(self, message):
        if self.query("#status"):
            self.query_one("#status", Static).update(message)

    async def api(self, method, *args):
        def request():
            with self.api_lock:
                return method(*args)

        return await asyncio.to_thread(request)

    @work
    async def boot(self):
        try:
            if await self.api(self.service.restore):
                self.update_account()
                self.load_view("favorites")
            else:
                self.status("Welcome. Press L to connect your TIDAL account, or run with --demo to explore.")
        except Exception:
            self.status("Saved login could not be restored. Press L to reconnect.")

    @work
    async def action_login(self):
        if self.service.ready:
            return
        if self.api_lock.locked():
            self.status("An account request is already running. Please wait.")
            return
        self.status("Requesting a browser login link…")
        try:
            await self.api(self.service.login, lambda url: self.call_from_thread(
                self.status, f"Open this link in your browser to sign in:\n{url}"))
            self.update_account()
            self.load_view("favorites")
        except Exception:
            self.status("Login failed or expired. Press L to try again.")

    def load_view(self, view, query="", item=None):
        self.view_generation += 1
        self.fetch_view(self.view_generation, view, query, item)

    def _context_for_view(self, view, query="", item=None):
        if view == "favorites":
            return DownloadContext("favorites", "Favorites")
        if view == "playlists":
            return DownloadContext("playlists", "Playlists")
        if view == "playlist":
            return DownloadContext("playlist", item.title if item else "Playlist")
        if view == "album":
            return DownloadContext("album", item.title if item else "Album", artist=item.artist if item else "")
        if view == "artist":
            return DownloadContext("artist", item.title if item else "Artist")
        if view == "search":
            return DownloadContext("search", query)
        return DownloadContext(view, item.title if item else view.title())

    @work
    async def fetch_view(self, generation, view, query, item):
        self.status("Loading…")
        try:
            items = await self.api(self.service.browse, view, query, item)
            if generation == self.view_generation:
                self.show_items(
                    items,
                    item.title if item else view.upper(),
                    context=self._context_for_view(view, query, item),
                )
        except Exception as error:
            if generation == self.view_generation:
                self.status(str(error) if isinstance(error, RuntimeError) else "TIDAL request failed. Check your connection and login, then retry.")

    def _render_heading(self):
        heading = getattr(self, "_heading_text", "FAVORITES")
        label = Text(heading, no_wrap=True, overflow="ellipsis")
        if self.items:
            kind = self.items[0].kind
            detail = f"  ·  {len(self.items)} {kind}{'s' if len(self.items) != 1 else ''}"
            if kind == "track":
                detail += f"  ·  {clock(sum(item.duration for item in self.items))}"
            label.append(detail, style=self.theme_palette.soft)
        self.query_one("#heading", Static).update(label)

    def show_items(self, items, heading, context=None):
        self.items = list(items)
        self._heading_text = heading
        if context is not None:
            self.view_context = context
        self._render_heading()
        active = {"playlist": "playlists", "artist": "search", "album": "search"}.get(
            self.view_context.kind, self.view_context.kind
        )
        for name in ("search", "playlists", "favorites", "queue"):
            self.query_one(f"#{name}", Button).set_class(name == active, "active")
        table = self.query_one("#tracks", TrackTable)
        table.populate(self.items, self.playing_row())
        if not self.fullscreen:
            table.focus()
        self.status("Enter play / open  ·  A add to queue  ·  D save FLAC" if items else "No results. Try a search or another collection.")

    def playing_row(self):
        if not self.current or self.stopped:
            return None
        if self.view_context.kind == "queue":
            return self.index
        match = None
        for i, item in enumerate(self.items):
            if item is self.current:
                return i
            if match is None and item.kind == "track" and item.id == self.current.id:
                match = i
        return match

    @on(Button.Pressed)
    def button_pressed(self, event):
        self.run_worker(self.run_action(event.button.id))

    @on(Input.Submitted)
    def search_submitted(self, event):
        if event.value.strip():
            self.load_view("search", event.value.strip())

    @on(DataTable.RowSelected)
    def selected(self, event):
        row = int(event.row_key.value)
        if event.data_table.id == "fullscreen-queue" or self.view_context.kind == "queue":
            self.play_index(row)
        elif self.items[row].kind == "track":
            self.play_selection(row)
        else:
            self.load_view(self.items[row].kind, item=self.items[row])

    def play_selection(self, row):
        tracks = [t for t in self.items if t.kind == "track"]
        index = sum(t.kind == "track" for t in self.items[:row])
        self.play_index(index, tracks)

    def shuffle_queue(self, first=None):
        # Keep a permutation so restoring the order also works with duplicates.
        order = list(range(len(self.queue)))
        if first is not None:
            order.remove(first)
            random.shuffle(order)
            order.insert(0, first)
        else:
            start = self.index + 1
            upcoming = order[start:]
            random.shuffle(upcoming)
            order[start:] = upcoming
        self.queue_order = order
        self.queue = [self.queue[i] for i in order]

    def action_shuffle(self):
        if self.play_lock.locked():
            self.status("Wait for the track to load before shuffling.")
            return
        self.shuffled = not self.shuffled
        if self.shuffled:
            self.shuffle_queue()
        else:
            if self.index >= 0:
                self.index = self.queue_order[self.index]
            self.queue = [item for _, item in sorted(zip(self.queue_order, self.queue))]
            self.queue_order = []
        self.query_one("#shuffle", Button).set_class(self.shuffled, "active")
        self.refresh_queue()
        self.render_player()
        self.status("Shuffle on  ·  Upcoming tracks shuffled" if self.shuffled else "Shuffle off  ·  Original order restored")

    def action_repeat(self):
        self.set_repeat({"off": "all", "all": "one", "one": "off"}[self.repeat_mode])

    def set_repeat(self, mode):
        self.repeat_mode = mode
        button = self.query_one("#repeat", Button)
        button.set_class(mode != "off", "active")
        button.label = "R  Repeat" if mode == "off" else f"R  Repeat {mode}"
        self.status(f"Repeat {mode}")
        self.mpris.player.publish()

    def action_fullscreen(self):
        self.fullscreen = not self.fullscreen
        self.set_class(self.fullscreen, "fullscreen")
        if self.fullscreen:
            self.refresh_queue()
        self.query_one("#fullscreen-queue" if self.fullscreen else "#tracks", DataTable).focus()

    def refresh_queue_up_next(self):
        if not self.query("#up-next"):
            return
        next_track = self.queue[self.index + 1] if self.index + 1 < len(self.queue) else None
        up_next = Text("UP NEXT\n", style=f"bold {self.theme_palette.soft}") if next_track else Text()
        if next_track:
            up_next.append(next_track.title, style=self.theme_palette.button_text)
        self.query_one("#up-next", Static).update(up_next)

    def refresh_queue(self):
        if self.fullscreen:
            table = self.query_one("#fullscreen-queue", TrackTable)
            table.populate(self.queue, None if self.stopped else self.index, self.index)
        if self.view_context.kind == "queue" and self.items != self.queue:
            self.show_items(self.queue, "PLAYBACK QUEUE")
        self.query_one("#tracks", TrackTable).mark(self.playing_row())
        self.refresh_queue_up_next()

    def leave_fullscreen(self):
        if self.fullscreen:
            self.action_fullscreen()

    def action_search(self):
        self.leave_fullscreen()
        self.query_one(Input).focus()

    def action_unfocus(self):
        self.leave_fullscreen()
        self.query_one(DataTable).focus()

    def action_favorites(self):
        self.leave_fullscreen()
        self.load_view("favorites")

    def action_playlists(self):
        self.leave_fullscreen()
        self.load_view("playlists")

    def action_queue(self):
        if self.fullscreen:
            self.query_one("#fullscreen-queue", DataTable).focus()
            return
        self.view_generation += 1
        self.show_items(self.queue, "PLAYBACK QUEUE", context=DownloadContext("queue", "Queue"))

    def action_enqueue(self):
        if self.fullscreen:
            return
        row = self.query_one(DataTable).cursor_row
        if row < len(self.items) and self.items[row].kind == "track":
            if self.shuffled:
                self.queue_order.append(len(self.queue))
            self.queue.append(self.items[row])
            self.refresh_queue()
            self.render_player()
            self.status(f"Added {self.items[row].title} · {len(self.queue)} tracks in queue")

    def _downloads_allowed(self) -> bool:
        if self.demo:
            self.status("Downloads require a signed-in TIDAL account (unavailable in demo mode).")
            return False
        if not self.service.ready:
            self.status("Press L to connect your TIDAL account.")
            return False
        return True

    def action_cycle_layout(self):
        self.download_config.layout = "library" if self.download_config.layout == "folders" else "folders"
        if self.query("#cycle_layout"):
            self.query_one("#cycle_layout", Button).label = self._layout_button_label()
        try:
            save_download_config(self.download_config)
        except OSError:
            self.status(f"Using {self.download_config.layout} for this session. Could not save download settings.")
            return
        self.status(f"Download layout: {self.download_config.layout.title()} ({self.download_config.download_dir})")

    def enqueue_download(self, context, tracks=(), *, collection=None, single=False):
        self.download_jobs.append(DownloadJob(
            replace(self.download_config), context, list(tracks), collection, single
        ))
        if self.download_worker is None or self.download_worker.is_finished:
            self.download_worker = self.run_worker(self.process_downloads(), group="downloads")

    def enqueue_collection(self, item):
        self.enqueue_download(self._context_for_view(item.kind, item=item), collection=item)

    def action_download(self):
        if not self._downloads_allowed():
            return
        if self.fullscreen:
            table = self.query_one("#fullscreen-queue", DataTable)
            row = table.cursor_row
            if not 0 <= row < len(self.queue):
                self.status("Select a track to download.")
                return
            track = self.queue[row]
            ctx = DownloadContext("queue", "Queue", index=row + 1, total=len(self.queue))
            self.enqueue_download(ctx, [track], single=True)
            self.status(f"Queued download: {track.title}")
            return

        row = self.query_one("#tracks", DataTable).cursor_row
        if not 0 <= row < len(self.items):
            self.status("Select a track, playlist, album, or artist to download.")
            return
        item = self.items[row]
        if item.kind == "track":
            if self.view_context.kind in ("playlist", "album", "queue"):
                track_index = sum(1 for entry in self.items[:row + 1] if entry.kind == "track")
                track_total = sum(1 for entry in self.items if entry.kind == "track")
                ctx = DownloadContext(
                    self.view_context.kind,
                    self.view_context.name,
                    artist=self.view_context.artist,
                    index=track_index,
                    total=track_total,
                )
            else:
                ctx = DownloadContext(
                    self.view_context.kind,
                    self.view_context.name,
                    artist=self.view_context.artist,
                )
            self.enqueue_download(ctx, [item], single=True)
            self.status(f"Queued download: {item.title}")
        elif item.kind in ("playlist", "album", "artist"):
            self.enqueue_collection(item)
            self.status(f"Queued {item.kind} download: {item.title}")

    def action_download_all(self):
        if not self._downloads_allowed():
            return
        if self.fullscreen:
            if not self.queue:
                self.status("Playback queue is empty.")
                return
            self.enqueue_download(DownloadContext("queue", "Queue"), self.queue)
            self.status(f"Queued {len(self.queue)} track(s) from queue for FLAC download.")
        elif self.view_context.kind == "playlists":
            playlists = [it for it in self.items if it.kind == "playlist"]
            if not playlists:
                self.status("No playlists to download.")
                return
            for playlist in playlists:
                self.enqueue_collection(playlist)
            self.status(f"Queued {len(playlists)} playlist(s) for FLAC download.")
        else:
            tracks = [it for it in self.items if it.kind == "track"]
            if not tracks:
                self.status("No tracks in this view to download.")
                return
            self.enqueue_download(self.view_context, tracks)
            self.status(
                f"Queued {len(tracks)} track(s) from {self.view_context.name or self.view_context.kind} for FLAC download."
            )

    def action_cancel_downloads(self):
        self.download_jobs.clear()
        self.download_cancel.set()
        echo_active = self.echo_sync_worker is not None and not self.echo_sync_worker.is_finished
        self.echo_sync_cancel.set()
        self.status("Cancelled Echo Nano sync." if echo_active else "Cancelled pending downloads.")

    def _update_echo_button(self, device: EchoDevice | None) -> None:
        if not self.query("#sync_echo"):
            return
        button = self.query_one("#sync_echo", Button)
        connected = bool(device and device.connected)
        button.set_class(connected, "connected")
        button.label = "Y   Sync Echo ●" if connected else "Y   Sync Echo Nano"

    def schedule_echo_check(self) -> None:
        if self._echo_poll_worker is None or self._echo_poll_worker.is_finished:
            self._echo_poll_worker = self.run_worker(self._check_echo_device(), group="echo-poll")

    async def _check_echo_device(self) -> None:
        device = await asyncio.to_thread(detect_echo_nano, self.echo_config)
        self.echo_device = device
        self._update_echo_button(device)
        fingerprint = device.fingerprint if device.connected else None
        if not self._echo_initialized:
            self._echo_initialized = True
            self.echo_fingerprint = fingerprint
            return
        if not device.connected:
            self.echo_fingerprint = None
            return
        if fingerprint != self.echo_fingerprint:
            self.echo_fingerprint = fingerprint
            if self.service.ready and (self.echo_sync_worker is None or self.echo_sync_worker.is_finished):
                target = device.target_volume
                label = target.label if target else "Echo Nano"
                if self.echo_config.auto_sync:
                    self.notify(f"Echo Nano ({label}) connected — starting playlist sync.")
                    self.start_echo_sync(device)
                else:
                    self.notify(f"Echo Nano ({label}) plugged in — press Y to sync playlists.")

    def action_sync_echo(self) -> None:
        if not self._downloads_allowed():
            return
        if self.echo_sync_worker is not None and not self.echo_sync_worker.is_finished:
            self.status("Echo Nano sync is already running. Press Ctrl+X to cancel.")
            return
        self.run_worker(self._open_echo_sync_prompt(), group="echo-prompt")

    async def _open_echo_sync_prompt(self) -> None:
        device = await asyncio.to_thread(detect_echo_nano, self.echo_config)
        self.echo_device = device
        self._update_echo_button(device)
        if not device.connected:
            self.status("No Echo Nano detected. Plug in your Echo Nano and press Y.")
            return
        self.echo_fingerprint = device.fingerprint
        self.push_screen(
            EchoSyncConfirm(device, self.echo_config, self.theme_palette),
            lambda confirmed: self.start_echo_sync(device) if confirmed else None,
        )

    def start_echo_sync(self, device: EchoDevice) -> None:
        if self.echo_sync_worker is None or self.echo_sync_worker.is_finished:
            self.echo_sync_worker = self.run_worker(self.run_echo_sync(device), group="echo-sync")

    async def run_echo_sync(self, device: EchoDevice) -> None:
        self.echo_sync_cancel = cancel = threading.Event()
        synchronizer = EchoSynchronizer(
            self.service,
            self.echo_config,
            downloader=self.downloader,
            api_lock=self.api_lock,
        )
        last_update = 0.0

        def on_progress(message: str) -> None:
            nonlocal last_update
            now = time.monotonic()
            if cancel.is_set() or (now - last_update < 0.15 and "%" in message):
                return
            last_update = now
            self.call_from_thread(self.show_transfer, f"Echo Nano  {message}")

        self.show_transfer("Echo Nano  Starting playlist sync…")
        try:
            report = await asyncio.to_thread(
                synchronizer.sync,
                device,
                on_progress=on_progress,
                cancel_event=cancel,
            )
            summary = report.summary_line
            severity = "warning" if report.failed else "information"
        except Exception as error:
            summary = f"Echo sync failed: {error if isinstance(error, RuntimeError) else 'Check device and connection.'}"
            severity = "warning"
        self.show_transfer("")
        self.status(summary)
        self.notify(summary, severity=severity)

    def show_transfer(self, message):
        transfer = self.query_one("#transfer", Static)
        transfer.set_class(bool(message), "running")
        queued = f"  ·  {len(self.download_jobs)} queued" if self.download_jobs else ""
        transfer.update(Text(f"↓  {message}{queued}  ·  Ctrl+X cancel", no_wrap=True, overflow="ellipsis"))

    def run_download_job(self, job, cancel):
        """Run the same downloader as the CLI, including skips and playlist writes."""
        self.downloader.config = job.config
        last_update = 0

        def progress(index, total, track, done=0, size=0):
            nonlocal last_update
            now = time.monotonic()
            if cancel.is_set() or (done and done != size and now - last_update < 0.2):
                return
            last_update = now
            if size:
                percent = min(100, done * 100 // size)
                filled = percent // 10
                amount = f"{'━' * filled}{'─' * (10 - filled)} {percent:3d}%"
            elif done:
                amount = f"{done / 1048576:.1f} MiB"
            else:
                amount = "Preparing"
            self.call_from_thread(self.show_transfer, f"FLAC  {index}/{total}  {amount}  ·  {track.title}")

        if job.single:
            track = job.tracks[0]
            progress(1, 1, track)
            result = self.downloader.download_track(
                track, job.context, on_progress=lambda done, size: progress(1, 1, track, done, size),
                cancel_event=cancel, update_playlist=True,
            )
            return BatchResult(job.context, [result])
        return self.downloader.download_collection(
            job.tracks, job.context, on_item_start=progress, on_progress=progress, cancel_event=cancel
        )

    async def process_downloads(self):
        downloaded = skipped = failed = cancelled = 0
        last_error = ""
        while self.download_jobs:
            job = self.download_jobs.popleft()
            # Ctrl+X only cancels the active job and those already queued. A new
            # request may arrive while the previous transfer is cleaning up.
            self.download_cancel = cancel = threading.Event()
            try:
                if job.collection:
                    item = job.collection
                    self.show_transfer(f"Fetching tracks for {item.title}…")
                    job.tracks = await self.api(self.service.browse, item.kind, "", item)
                if cancel.is_set():
                    cancelled += 1
                    continue
                if not job.tracks:
                    raise RuntimeError(f"No tracks found in {job.context.name}.")
                batch = await asyncio.to_thread(self.run_download_job, job, cancel)
                downloaded += batch.downloaded
                skipped += batch.skipped
                failed += batch.failed
                cancelled += batch.cancelled + len(job.tracks) - len(batch.results)
                if batch.failed:
                    last_error = next(r.error for r in batch.results if r.status == "failed")
                if batch.playlist_error:
                    failed += 1
                    last_error = batch.playlist_error
            except Exception as error:
                failed += 1
                last_error = str(error) if isinstance(error, RuntimeError) else "TIDAL request failed."

        self.show_transfer("")
        summary = f"FLAC  ·  {downloaded} downloaded  ·  {skipped} skipped  ·  {failed} failed"
        if cancelled:
            summary += f"  ·  {cancelled} cancelled"
        summary += f"  ·  {last_error or self.download_config.download_dir}"
        self.status(summary)
        self.notify(summary, severity="warning" if failed else "information")

    @work
    async def play_index(self, index, tracks=None):
        async with self.play_lock:
            source = self.queue if tracks is None else list(tracks)
            if not 0 <= index < len(source):
                return
            item = source[index]
            self.status(f"Loading {item.title}…")
            try:
                if not self.demo:
                    url = await self.api(self.service.stream, item)
                    await self.player.play(url)
                    if hasattr(self.player, "set_audio_mode"):
                        await self.player.set_audio_mode(self.audio_mode)
                if tracks is not None:
                    self.queue = source
                    if self.shuffled:
                        self.shuffle_queue(first=index)
                        index = 0
                    else:
                        self.queue_order = []
                self.index, self.current = index, item
                self.position, self.paused, self.stopped, self.finished = 0, False, False, False
                self.position_at = time.monotonic()
                self.refresh_queue()
                self.load_cover(item)
                self.query_one("#album-name", Static).update(Text(item.album, no_wrap=True, overflow="ellipsis"))
                self.query_one("#album-artist", Static).update(Text(item.artist, no_wrap=True, overflow="ellipsis"))
                self.render_player()
                if self.demo:
                    self.status("Silent demo  ·  Space pause  ·  ←/→ seek  ·  +/− volume  ·  ? keys")
                else:
                    self.status("Playing  ·  Space pause  ·  ←/→ seek  ·  +/− volume  ·  F11 artwork")
            except Exception as error:
                self.status(str(error) if isinstance(error, RuntimeError) else "Playback failed. Check your account, connection, and track availability.")

    @work(group="player-controls")
    async def action_standard(self):
        await self.action_audio_mode("standard")

    @work(group="player-controls")
    async def action_background_noise(self):
        await self.action_audio_mode("background_noise")

    @work(group="player-controls")
    async def action_cinematic(self):
        await self.action_audio_mode("cinematic")

    async def action_audio_mode(self, mode):
        self.audio_mode = mode
        for name in Player.AUDIO_MODES:
            self.query_one(f"#{name}", Button).set_class(name == mode, "active")
        if self.current and not self.demo:
            await self.control_mode(mode)
        self.status(f"Listening mode: {mode.replace('_', ' ').title()}")

    async def control_mode(self, mode):
        try:
            if hasattr(self.player, "set_audio_mode"):
                await self.player.set_audio_mode(mode)
        except (OSError, TimeoutError, RuntimeError, ValueError):
            self.status("Could not apply the listening mode to mpv.")

    def action_next(self):
        if self.index + 1 == len(self.queue) and self.repeat_mode == "all":
            self.play_index(0)
        else:
            self.play_index(self.index + 1)

    def action_previous(self):
        if self.index == 0 and self.repeat_mode == "all":
            self.play_index(len(self.queue) - 1)
        else:
            self.play_index(max(0, self.index - 1))

    @work(group="player-controls")
    async def action_pause(self):
        if not self.current:
            if self.queue:
                self.play_index(self.index if 0 <= self.index < len(self.queue) else 0)
            elif self.items:
                row = self.query_one("#tracks", DataTable).cursor_row
                if 0 <= row < len(self.items) and self.items[row].kind == "track":
                    self.play_selection(row)
                else:
                    first = next((i for i, item in enumerate(self.items) if item.kind == "track"), None)
                    if first is not None:
                        self.play_selection(first)
            return
        if (
            self.stopped
            or self.finished
            or (self.paused and self.current.duration and self.position >= self.current.duration)
        ):
            self.play_index(self.index)
            return
        self.paused = not self.paused
        self.position_at = time.monotonic()
        await self.control("set_property", "pause", self.paused)
        self.render_player()

    @work(group="player-controls")
    async def action_stop(self):
        await self.control("stop")
        self.stopped, self.paused, self.finished, self.position = True, True, False, 0
        self.refresh_queue()
        self.render_player()

    @work(group="player-controls")
    async def action_seek(self, amount):
        if self.current:
            self.position = min(self.current.duration, max(0, self.position + amount))
            self.position_at = time.monotonic()
            self.finished = False
            await self.control("seek", amount, "relative")
            self.render_player()
            self.mpris.player.Seeked(int(self.position * 1_000_000))

    @work(group="player-controls")
    async def action_volume(self, amount):
        self.volume = min(100, max(0, self.volume + amount))
        await self.control("set_property", "volume", self.volume)
        self.render_player()

    async def control(self, *args):
        try:
            return await self.player.command(*args)
        except (OSError, TimeoutError, RuntimeError):
            self.status("Lost connection to mpv. Select a track to restart playback.")

    async def tick(self):
        if not self.current or self.stopped or self.play_lock.locked() or not self.query("#now"):
            return
        current = self.current
        if self.demo:
            if not self.paused:
                self.position += time.monotonic() - self.position_at
                self.position_at = time.monotonic()
            ended = self.position >= self.current.duration
        else:
            position = await self.control("get_property", "time-pos")
            if self.current is not current or self.stopped:
                return
            if position is not None:
                self.position = position
                self.position_at = time.monotonic()
            ended = await self.control("get_property", "eof-reached") is True
            if self.current is not current or self.stopped:
                return
        self.render_player()
        if ended and not self.paused:
            if self.repeat_mode == "one":
                self.play_index(self.index)
            elif self.index + 1 < len(self.queue) or self.repeat_mode == "all":
                self.action_next()
            else:
                self.paused = True
                self.finished = True
                self.status("Queue finished. Select another track to play.")
                self.render_player()

    def render_player(self):
        if not self.query("#now"):
            return
        duration = self.current.duration if self.current else 0
        if self.current:
            symbol = "■" if self.stopped else "Ⅱ" if self.paused else "▶"
            now = Text(f"{symbol}  ", style=f"bold {self.theme_palette.accent}", no_wrap=True, overflow="ellipsis")
            now.append(self.current.title, style=f"bold {self.theme_palette.ink}")
            if self.current.artist:
                now.append(f"  ·  {self.current.artist}", style=self.theme_palette.header_fg)
            self.query_one("#now", Static).update(now)
        self.query_one("#progress", ProgressBar).update(total=max(1, duration), progress=min(self.position, duration))
        self.query_one("#time", Static).update(f"{clock(self.position)} / {clock(duration)}")
        self.query_one("#volume", Static).update(f"Vol {self.volume:.0f}%")
        self.query_one("#queue-count", Static).update(f"Queue {max(0, self.index + 1)}/{len(self.queue)}")
        self.mpris.player.publish()

    async def on_unmount(self):
        self.download_cancel.set()
        self.echo_sync_cancel.set()
        self.mpris.close()
        await self.player.close()


def main():
    from .cli import main as cli_main

    cli_main()


if __name__ == "__main__":
    main()
