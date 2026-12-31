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
from .fx import FX_LABELS, FX_MODES, render_fx, render_mini_meter, render_wordmark
from .lyrics import (
    LYRIC_STYLE_LABELS,
    LYRIC_STYLES,
    LyricsData,
    active_lyric_index,
    line_timing,
    lyric_style_short_label,
    parse_lyrics,
    render_lyric_ticker,
    render_lyrics,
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
    party_palette_at,
    save_theme_preference,
)
from .track_table import TrackTable, clock
from .vibe import ALL_BADGES, SessionStats, format_track_dna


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
                "  T / Shift+T   Cycle theme (Adaptive / built-in / custom)\n\n"
                f"[bold {a2}]SOUND & VIBE[/]\n"
                "  1 / 2 / 3     Standard / background / cinematic\n"
                "  4 / 5 / 6     Slowed+Reverb / Nightcore / 8D Spatial\n"
                "  [ / ] / \\     Speed −0.05× / +0.05× / reset 1.00×\n"
                "  V / Shift+V   Cycle FX / fullscreen visualizer stage\n"
                "  W / Shift+W   Sidebar lyrics / fullscreen karaoke stage\n"
                "  K             Lyric style (Spotlight / Typewriter / Banner)\n"
                "  , / .         Jump to previous / next lyric line\n"
                "  G             Track Radio         X       Vibe Roulette\n"
                "  H             Heart track         C       A-B Loop\n"
                "  Z             Sleep timer         I       Vibe stats\n"
                "  Shift+P       Party mode\n\n"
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


class SessionStatsModal(ModalScreen):
    BINDINGS = [("escape,i", "dismiss", "Back")]

    def __init__(
        self,
        stats: SessionStats,
        current: Item | None,
        palette: ThemePalette | None = None,
        *,
        audio_mode: str = "standard",
        speed: float = 1.0,
        fx_mode: str = "wave",
        liked: bool = False,
        party: bool = False,
    ):
        super().__init__()
        self.stats = stats
        self.current = current
        self.palette = palette or MIDNIGHT
        self.audio_mode = audio_mode
        self.speed = speed
        self.fx_mode = fx_mode
        self.liked = liked
        self.party = party

    def compose(self):
        a = self.palette.accent
        a2 = self.palette.accent2
        soft = self.palette.soft
        uptime = clock(time.monotonic() - self.stats.started_at)
        listened = clock(self.stats.listen_seconds)
        top = self.stats.top_artist()
        top_str = f"{top[0]} ({top[1]} spin{'s' if top[1] != 1 else ''})" if top else "—"
        unlocked_ids = set(self.stats.unlocked)
        lines = [
            f"[bold {a}]✦  SESSION VIBE[/]                         [dim]Esc / I to close[/]",
            "",
            f"[bold {a2}]OVERVIEW[/]",
            f"  Listening time   [bold]{listened}[/]  [dim](session {uptime})[/]",
            f"  Tracks played    [bold]{self.stats.plays}[/]",
            f"  Top artist       [bold]{top_str}[/]",
            f"  Hearts toggled   [bold]{self.stats.hearts_toggled}[/]   ·   Radio {self.stats.radios_launched}   ·   Roulette {self.stats.roulettes_spun}",
            f"  Active DSP       [bold]{self.audio_mode.replace('_', ' ').title()}[/]  ·  {self.speed:.2f}×  ·  FX: {FX_LABELS.get(self.fx_mode, self.fx_mode)}",
        ]
        if self.party:
            lines.append(f"  Party mode       [bold {a}]ON ★[/]")
        if self.current:
            dna = format_track_dna(self.current, liked=self.liked)
            lines.extend([
                "",
                f"[bold {a2}]NOW SPINNING[/]",
                f"  [bold]{self.current.title}[/]  [dim]—  {self.current.artist}[/]",
                f"  [{a}]{dna or 'Lossless Audio'}[/]",
            ])
        lines.extend([
            "",
            f"[bold {a2}]BADGES  ({len(unlocked_ids)}/{len(ALL_BADGES)})[/]",
        ])
        for badge in ALL_BADGES:
            if badge.id in unlocked_ids:
                lines.append(f"  [bold {a}]{badge.icon}  {badge.title:<16}[/]  {badge.description}")
            else:
                lines.append(f"  [{soft}]○  {badge.title:<16}  {badge.description}[/]")
        with VerticalScroll(id="stats-sheet"):
            yield Static("\n".join(lines), id="stats-content")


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
        Binding("4", "slowed_reverb", "Slowed + Reverb", show=False),
        Binding("5", "nightcore", "Nightcore", show=False),
        Binding("6", "spatial_8d", "8D Spatial", show=False),
        Binding("left_square_bracket", "speed_down", "Speed −", show=False),
        Binding("right_square_bracket", "speed_up", "Speed +", show=False),
        Binding("backslash", "speed_reset", "Speed 1×", show=False),
        Binding("v", "cycle_fx", "FX"),
        Binding("V", "fullscreen_fx", "FX Stage", show=False),
        Binding("w", "toggle_lyrics", "Lyrics"),
        Binding("W", "fullscreen_lyrics", "Karaoke", show=False),
        Binding("k", "cycle_lyric_style", "Style", show=False),
        Binding("comma", "lyric_prev", "Prev lyric", show=False),
        Binding("full_stop", "lyric_next", "Next lyric", show=False),
        Binding("g", "track_radio", "Radio", show=False),
        Binding("h", "toggle_heart", "Heart", show=False),
        Binding("x", "vibe_roulette", "Roulette", show=False),
        Binding("c", "ab_loop", "A-B Loop", show=False),
        Binding("z", "sleep_timer", "Sleep", show=False),
        Binding("i", "session_stats", "Vibe", show=False),
        Binding("P", "toggle_party", "Party", show=False),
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
        self.playback_speed = 1.0
        self.fx_mode = FX_MODES[0]
        self.fullscreen_stage = "art"
        self.lyrics_open = False
        self.lyric_style = LYRIC_STYLES[0]
        self._lyrics_cache: dict[str, LyricsData] = {}
        self.favorite_ids: set[str] = (
            self.service.demo_favorite_ids()
            if self.demo and hasattr(self.service, "demo_favorite_ids")
            else set()
        )
        self.session_stats = SessionStats()
        self.session_stats.record_theme(self.theme_name)
        self.loop_a: float | None = None
        self.loop_b: float | None = None
        self._last_loop_jump = 0.0
        self.sleep_option: int | str | None = None
        self.sleep_deadline: float | None = None
        self._sleep_saved_volume: int | None = None
        self.party_mode = False
        self._party_phase = 0.0
        self._party_last_step = 0.0
        self._party_last_css = 0.0
        self._last_anim_at = time.monotonic()
        self._anim_tick = 0
        self._anim_was_active = True
        self._last_playing_chrome: bool | None = None
        self._last_key_at = 0.0
        self._last_vibe_pill_text: str | None = None
        self._last_lyrics_render_key: tuple | None = None
        self._last_ticker_key: tuple | None = None
        self._last_time_text: str | None = None
        self._last_vol_text: str | None = None
        self._last_queue_text: str | None = None
        # Cached widget references populated in on_mount() to avoid query() per frame.
        self._w_wordmark = None
        self._w_now = None
        self._w_vibe_pill = None
        self._w_fx = None
        self._w_fs_fx = None
        self._w_cover = None
        self._w_lyrics_panel = None
        self._w_lyrics_text = None
        self._w_fs_lyrics = None
        self._w_fs_lyrics_text = None
        self._w_fs_lyrics_fx = None
        self._w_lyric_ticker = None
        self._w_track_badges = None
        self._w_tracks = None
        self._w_fs_queue = None
        self._w_cover_stage = None
        self._w_progress = None
        self._w_time = None
        self._w_volume = None
        self._w_queue_count = None
        self._w_status = None
        self.play_lock = asyncio.Lock()
        self.view_generation = 0
        self.poll_worker = None
        self.mpris = Mpris(self)

    def _resolved_palette(self) -> ThemePalette:
        if getattr(self, "party_mode", False) and hasattr(self, "_party_palette"):
            return self._party_palette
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

    def _sleep_button_label(self) -> str:
        if self.sleep_option is None:
            return "Z   Sleep: Off"
        if self.sleep_option == "track":
            return "Z   Sleep: Track"
        return f"Z   Sleep: {self.sleep_option}m"

    def _fx_button_label(self) -> str:
        return f"V   FX: {FX_LABELS.get(self.fx_mode, self.fx_mode)}"

    def _lyric_style_button_label(self) -> str:
        return f"K   Lyric: {lyric_style_short_label(self.lyric_style)}"

    def _notify_badges(self, newly_unlocked) -> None:
        for badge in newly_unlocked:
            self.notify(f"{badge.icon} Badge unlocked: {badge.title} — {badge.description}")

    def _update_track_badges(self) -> None:
        widget = self._w_track_badges
        if widget is None:
            if not self.query("#track-badges"):
                return
            widget = self.query_one("#track-badges", Static)
        liked = bool(self.current and self.current.id in self.favorite_ids)
        dna = format_track_dna(self.current, liked=liked)
        widget.update(Text(dna, no_wrap=True, overflow="ellipsis"), layout=False)

    def _update_vibe_pill(self) -> None:
        widget = self._w_vibe_pill
        if widget is None:
            if not self.query("#vibe-pill"):
                return
            widget = self.query_one("#vibe-pill", Static)
        parts: list[str] = []
        if self.party_mode:
            parts.append("★ PARTY")
        if abs(self.playback_speed - 1.0) >= 0.01:
            parts.append(f"{self.playback_speed:.2f}×")
        if self.loop_a is not None and self.loop_b is not None:
            parts.append(f"A-B {clock(self.loop_a)}↔{clock(self.loop_b)}")
        elif self.loop_a is not None:
            parts.append(f"A {clock(self.loop_a)}…")
        if self.sleep_option == "track":
            parts.append("⏱ track")
        elif self.sleep_deadline is not None:
            remaining = max(0, int(self.sleep_deadline - time.monotonic()))
            parts.append(f"⏱ {clock(remaining)}")
        text = "  ·  ".join(parts)
        if text == self._last_vibe_pill_text:
            return
        old = self._last_vibe_pill_text or ""
        self._last_vibe_pill_text = text
        widget.update(Text(text, no_wrap=True), layout=(len(text) != len(old)))

    def _apply_palette_widgets(self, *, fast: bool = False) -> None:
        palette = self.theme_palette
        if self._w_wordmark is not None:
            self._w_wordmark.update(
                render_wordmark(
                    time.monotonic(),
                    playing=self._is_playing(),
                    palette=palette,
                    demo=self.demo,
                    party=self.party_mode,
                ),
                layout=False,
            )
        elif self.query("#wordmark"):
            self.query_one("#wordmark", Static).update(
                render_wordmark(
                    time.monotonic(),
                    playing=self._is_playing(),
                    palette=palette,
                    demo=self.demo,
                    party=self.party_mode,
                ),
                layout=False,
            )
        if self.query("#next_theme"):
            self.query_one("#next_theme", Button).label = self._theme_button_label()
        if not fast:
            if self.query("#cycle_fx"):
                self.query_one("#cycle_fx", Button).label = self._fx_button_label()
            if self.query("#cycle_lyric_style"):
                self.query_one("#cycle_lyric_style", Button).label = self._lyric_style_button_label()
            if self.query("#sleep_timer"):
                self.query_one("#sleep_timer", Button).label = self._sleep_button_label()
            if self.query("#toggle_party"):
                party_btn = self.query_one("#toggle_party", Button)
                party_btn.label = "⇧P  Party: On" if self.party_mode else "⇧P  Party: Off"
                party_btn.set_class(self.party_mode, "active")
        for table in (self._w_tracks, self._w_fs_queue):
            if table is not None:
                table.favorite_ids = set(self.favorite_ids)
                table.set_palette(palette, fast=fast)
        if self._w_tracks is None:
            for table_id in ("#tracks", "#fullscreen-queue"):
                if self.query(table_id):
                    table = self.query_one(table_id, TrackTable)
                    table.favorite_ids = set(self.favorite_ids)
                    table.set_palette(palette, fast=fast)
        if not fast and self.query("#heading"):
            self._render_heading()
        self._last_lyrics_render_key = None
        self._last_ticker_key = None
        self._update_track_badges()
        self._update_vibe_pill()
        if not fast:
            self.refresh_queue_up_next()
        self.render_player()

    def _apply_theme(self, *, save: bool = False, announce: bool = False, fast: bool = False) -> None:
        if self.party_mode:
            palette = self._resolved_palette()
            self.theme_palette = palette
            self.register_theme(palette.to_textual_theme(theme_name="party"))
            if self.theme != "party":
                self.theme = "party"
            else:
                self.refresh_css(animate=False)
            self._apply_palette_widgets(fast=fast)
            return
        self.theme_palette = self._resolved_palette()
        if self.theme_name == ADAPTIVE_THEME_NAME:
            self.register_theme(self._adaptive_palette.to_textual_theme(theme_name=ADAPTIVE_THEME_NAME))
        if self.theme != self.theme_name:
            self.theme = self.theme_name
        else:
            self.refresh_css(animate=False)
        self._apply_palette_widgets(fast=fast)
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
        if self.party_mode:
            self.party_mode = False
        idx = self.theme_order.index(self.theme_name)
        self.theme_name = self.theme_order[(idx + 1) % len(self.theme_order)]
        self._apply_theme(save=True, announce=True)
        self._notify_badges(self.session_stats.record_theme(self.theme_name))

    def action_prev_theme(self) -> None:
        if self.party_mode:
            self.party_mode = False
        idx = self.theme_order.index(self.theme_name)
        self.theme_name = self.theme_order[(idx - 1) % len(self.theme_order)]
        self._apply_theme(save=True, announce=True)
        self._notify_badges(self.session_stats.record_theme(self.theme_name))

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
                yield Button("4   Slowed+Rev", id="slowed_reverb")
                yield Button("5   Nightcore", id="nightcore")
                yield Button("6   8D Spatial", id="spatial_8d")
                yield Label("RANDOM")
                yield Button(self._fx_button_label(), id="cycle_fx")
                yield Button("W   Lyrics", id="toggle_lyrics")
                yield Button(self._lyric_style_button_label(), id="cycle_lyric_style")
                yield Button("G   Track Radio", id="track_radio")
                yield Button("X   Roulette", id="vibe_roulette")
                yield Button("H   Heart", id="toggle_heart")
                yield Button("I   Vibe Stats", id="session_stats")
                yield Button(self._sleep_button_label(), id="sleep_timer")
                yield Button("⇧P  Party: Off", id="toggle_party")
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
                with VerticalScroll(id="lyrics-panel"):
                    yield Static(id="lyrics-text", markup=False)
                yield Static(id="album-name", markup=False)
                yield Static(id="album-artist", markup=False)
                yield Static(id="track-badges", markup=False)
                yield Static(id="fx-canvas", markup=False)
                yield Static(id="up-next", markup=False)
        with Horizontal(id="fullscreen"):
            with Vertical(id="queue-panel"):
                yield Label("PLAYBACK QUEUE")
                yield TrackTable(id="fullscreen-queue", queue=True)
            with Vertical(id="cover-stage"):
                yield CoverImage(id="large-cover")
                yield Static(fallback_cover(), id="fallback-art")
                yield Static("♫\nSelect a track to see its artwork", id="cover-message", markup=False)
                yield Static(id="fullscreen-fx", markup=False)
                with Vertical(id="fullscreen-lyrics"):
                    with VerticalScroll(id="fullscreen-lyrics-scroll"):
                        yield Static(id="fullscreen-lyrics-text", markup=False)
                    yield Static(id="fullscreen-lyrics-fx", markup=False)
        yield Static("Connecting…", id="status", markup=False)
        yield Static(id="transfer", markup=False)
        yield Static(id="lyric-ticker", markup=False)
        with Vertical(id="player"):
            with Horizontal(id="now-line"):
                yield Static("Select a track and press Enter", id="now", markup=False)
                yield Static(id="vibe-pill", markup=False)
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

    def on_key(self, event) -> None:
        # Prioritize user key navigation over background animation paints.
        self._last_key_at = time.monotonic()

    def on_mount(self):
        self._w_wordmark = self.query_one("#wordmark", Static)
        self._w_now = self.query_one("#now", Static)
        self._w_vibe_pill = self.query_one("#vibe-pill", Static)
        self._w_fx = self.query_one("#fx-canvas", Static)
        self._w_fs_fx = self.query_one("#fullscreen-fx", Static)
        self._w_cover = self.query_one("#cover", Static)
        self._w_lyrics_panel = self.query_one("#lyrics-panel")
        self._w_lyrics_text = self.query_one("#lyrics-text", Static)
        self._w_fs_lyrics = self.query_one("#fullscreen-lyrics-scroll")
        self._w_fs_lyrics_text = self.query_one("#fullscreen-lyrics-text", Static)
        self._w_fs_lyrics_fx = self.query_one("#fullscreen-lyrics-fx", Static)
        self._w_lyric_ticker = self.query_one("#lyric-ticker", Static)
        self._w_track_badges = self.query_one("#track-badges", Static)
        self._w_tracks = self.query_one("#tracks", TrackTable)
        self._w_fs_queue = self.query_one("#fullscreen-queue", TrackTable)
        self._w_cover_stage = self.query_one("#cover-stage")
        self._w_progress = self.query_one("#progress", ProgressBar)
        self._w_time = self.query_one("#time", Static)
        self._w_volume = self.query_one("#volume", Static)
        self._w_queue_count = self.query_one("#queue-count", Static)
        self._w_status = self.query_one("#status", Static)
        self._apply_palette_widgets()
        self.query_one("#standard", Button).add_class("active")
        self._w_tracks.focus()
        self.set_interval(1, self.schedule_poll)
        self.set_interval(0.125, self._animate_frame)
        self.boot()
        if not self.demo:
            self.start_desktop()
            self.schedule_echo_check()
            self.set_interval(5, self.schedule_echo_check)

    def _is_playing(self) -> bool:
        return bool(self.current and not self.paused and not self.stopped and not self.finished)

    def _visual_position(self) -> float:
        if not self.current:
            return 0.0
        pos = self.position
        if self._is_playing():
            pos += max(0.0, time.monotonic() - self.position_at) * self.playback_speed
        if self.current.duration:
            return max(0.0, min(float(self.current.duration), pos))
        return max(0.0, pos)

    def _sync_art_panel_visibility(self) -> None:
        if not self.query("#cover") or not self.query("#lyrics-panel") or not self.query("#fx-canvas"):
            return
        self.query_one("#cover").display = not self.lyrics_open
        self.query_one("#lyrics-panel").display = self.lyrics_open
        # Keep the live FX visualizer dancing right underneath the karaoke lyrics!
        self.query_one("#fx-canvas").display = self.fx_mode != "off"
        if self.query("#toggle_lyrics"):
            self.query_one("#toggle_lyrics", Button).set_class(self.lyrics_open, "active")
        self._sync_ticker_visibility()

    def _sync_ticker_visibility(self) -> None:
        widget = self._w_lyric_ticker
        if widget is None:
            return
        data = self._lyrics_cache.get(self.current.id) if self.current else None
        should_show = bool(
            self.current
            and not self.fullscreen
            and not self.lyrics_open
            and data is not None
            and data.synced
            and data.lines
        )
        if widget.display != should_show:
            widget.display = should_show
            if should_show:
                self._last_ticker_key = None

    def _sync_fullscreen_stage(self) -> None:
        if not self.query("#cover-stage"):
            return
        stage = self.fullscreen_stage
        show_art = stage == "art"
        show_fx = stage == "fx"
        show_lyrics = stage == "lyrics"
        large = self.query_one("#large-cover", CoverImage)
        fallback = self.query_one("#fallback-art", Static)
        placeholder = self.query_one("#cover-message", Static)
        has_image = large.image is not None
        large.display = show_art and has_image
        fallback.display = show_art and not has_image
        placeholder.display = show_art and not has_image
        self.query_one("#fullscreen-fx").display = show_fx
        self.query_one("#fullscreen-lyrics").display = show_lyrics
        if self._w_fs_lyrics_fx is not None:
            self._w_fs_lyrics_fx.display = show_lyrics and self.fx_mode != "off"
        self._sync_ticker_visibility()

    def _render_lyrics_views(self, pos: float, *, t: float | None = None, playing: bool | None = None, force: bool = False) -> None:
        now_t = time.monotonic() if t is None else t
        is_play = self._is_playing() if playing is None else playing
        if not self.current:
            data = LyricsData(lines=(), synced=False)
            title, artist, track_id, duration = "", "", "", 0.0
        else:
            track_id = self.current.id
            data = self._lyrics_cache.get(track_id, LyricsData(lines=(), synced=False))
            title, artist = self.current.title, self.current.artist
            duration = float(self.current.duration or 0)
        active_idx = active_lyric_index(data, pos)
        progress, _ = line_timing(data, active_idx, pos, duration)
        sweep_step = int(progress * 14)
        wave_step = int(now_t * 2.5) % 4 if active_idx < 0 else 0
        palette = self.theme_palette

        # 1) Compact 1-line live karaoke ticker above the player bar.
        if (
            self._w_lyric_ticker is not None
            and not self.fullscreen
            and not self.lyrics_open
            and data.synced
            and data.lines
            and not self.has_class("short")
            and not self.has_class("tiny")
        ):
            tw = max(24, (self._w_lyric_ticker.size.width or self.size.width or 80) - 4)
            t_key = (track_id, active_idx, sweep_step, wave_step, int(now_t * 2.5) % 2 if is_play else 0, tw, self.lyric_style, palette.accent)
            if force or t_key != self._last_ticker_key:
                self._last_ticker_key = t_key
                self._w_lyric_ticker.update(
                    render_lyric_ticker(
                        data, pos, palette,
                        width=tw, style_mode=self.lyric_style, t=now_t, duration=duration, playing=is_play,
                    ),
                    layout=False,
                )

        # 2) Sidebar karaoke panel.
        if self.lyrics_open and not self.fullscreen and self._w_lyrics_text is not None and self._w_lyrics_panel is not None:
            w = max(18, self._w_lyrics_panel.size.width - 2) if self._w_lyrics_panel.size.width else 28
            h = max(8, self._w_lyrics_panel.size.height) if self._w_lyrics_panel.size.height else 14
            key = ("side", track_id, active_idx, sweep_step, wave_step, w, h, self.lyric_style, palette.accent)
            if force or key != self._last_lyrics_render_key:
                self._last_lyrics_render_key = key
                self._w_lyrics_text.update(
                    render_lyrics(
                        data, pos, palette,
                        height=h, width=w, title=title, artist=artist,
                        style_mode=self.lyric_style, fullscreen=False,
                        t=now_t, duration=duration, source=data.source, playing=is_play,
                    ),
                    layout=False,
                )
        # 3) Fullscreen concert karaoke stage.
        elif self.fullscreen and self.fullscreen_stage == "lyrics" and self._w_fs_lyrics_text is not None and self._w_fs_lyrics is not None:
            w = max(24, self._w_fs_lyrics.size.width - 4) if self._w_fs_lyrics.size.width else 64
            h = max(10, self._w_fs_lyrics.size.height - 2) if self._w_fs_lyrics.size.height else 20
            sparkle_step = int(now_t * (2.0 if is_play else 0.0)) % 6
            key = ("full", track_id, active_idx, sweep_step, wave_step, sparkle_step, w, h, self.lyric_style, palette.accent)
            if force or key != self._last_lyrics_render_key:
                self._last_lyrics_render_key = key
                self._w_fs_lyrics_text.update(
                    render_lyrics(
                        data, pos, palette,
                        height=h, width=w, title=title, artist=artist,
                        style_mode=self.lyric_style, fullscreen=True,
                        t=now_t, duration=duration, source=data.source, playing=is_play,
                    ),
                    layout=False,
                )

    def _animate_frame(self, *, force: bool = False) -> None:
        now = time.monotonic()
        dt = max(0.0, min(0.5, now - self._last_anim_at))
        self._last_anim_at = now
        playing = self._is_playing()
        if playing:
            self.session_stats.record_listen(dt)

        # Zero idle CPU: render one settled frame when pausing/stopping, then sleep.
        active = playing or self.party_mode or self.sleep_deadline is not None
        if not active and not force:
            if not self._anim_was_active:
                return
            self._anim_was_active = False
        else:
            self._anim_was_active = True

        # Party Mode: rotate vibrant palette smoothly on FX/chrome at 8 FPS,
        # and throttle full CSS theme refresh to every 1.5s so scrolling stays instant.
        if self.party_mode and now - self._party_last_step >= 0.25:
            self._party_last_step = now
            self._party_phase = (self._party_phase + 0.025) % 1.0
            self._party_palette = party_palette_at(self._party_phase)
            self.theme_palette = self._party_palette
            if now - self._party_last_css >= 1.5:
                self._party_last_css = now
                self._apply_theme(save=False, announce=False, fast=True)

        # Sleep timer countdown & soft volume ducking in final 10 seconds.
        if self.sleep_deadline is not None:
            remaining = self.sleep_deadline - now
            if remaining <= 0:
                self._trigger_sleep_pause()
            elif remaining <= 10.0 and self._sleep_saved_volume is not None and playing:
                target_vol = max(5, int(self._sleep_saved_volume * (remaining / 10.0)))
                if target_vol != int(self.volume):
                    self.volume = target_vol
                    if not self.demo:
                        self.run_worker(self.control("set_property", "volume", self.volume), group="player-controls")
                    self.render_player()

        pos = self._visual_position()

        # A-B Loop enforcement.
        if (
            playing
            and self.loop_a is not None
            and self.loop_b is not None
            and pos >= self.loop_b
            and now - self._last_loop_jump >= 0.45
        ):
            self._last_loop_jump = now
            self.position = self.loop_a
            self.position_at = now
            pos = self.loop_a
            if not self.demo:
                self.run_worker(self.control("seek", self.loop_a, "absolute"), group="player-controls")

        # Give rapid key navigation (arrow scrolling) priority over cosmetic paints.
        if not force and now - self._last_key_at < 0.09:
            return

        self._anim_tick += 1
        palette = self.theme_palette
        chrome_due = force or (playing != self._last_playing_chrome) or (self._anim_tick % 2 == 0)
        if chrome_due:
            self._last_playing_chrome = playing
            if self._w_wordmark is not None:
                self._w_wordmark.update(
                    render_wordmark(now, playing=playing, palette=palette, demo=self.demo, party=self.party_mode),
                    layout=False,
                )
            if self.current and self._w_now is not None:
                self._render_now_line(now, playing)
        self._update_vibe_pill()

        seed = (self.current.id + self.current.title) if self.current else "tidal"
        bpm = self.current.bpm if self.current else 0
        if (
            not self.fullscreen
            and self.fx_mode != "off"
            and self._w_fx is not None
            and not self.has_class("narrow")
            and not self.has_class("short")
        ):
            w = self._w_fx.size.width or 28
            h = self._w_fx.size.height or 5
            self._w_fx.update(
                render_fx(
                    self.fx_mode, width=w, height=h, t=now, playing=playing,
                    palette=palette, seed=seed, bpm=bpm, speed=self.playback_speed, volume=self.volume,
                ),
                layout=False,
            )
        elif self.fullscreen and self.fullscreen_stage == "fx" and self._w_fs_fx is not None:
            stage = self._w_cover_stage
            w = max(20, (stage.size.width if stage and stage.size.width else 60) - 4)
            h = max(8, (stage.size.height if stage and stage.size.height else 24) - 2)
            self._w_fs_fx.update(
                render_fx(
                    self.fx_mode, width=w, height=h, t=now, playing=playing,
                    palette=palette, seed=seed, bpm=bpm, speed=self.playback_speed, volume=self.volume,
                ),
                layout=False,
            )
        elif self.fullscreen and self.fullscreen_stage == "lyrics" and self.fx_mode != "off" and self._w_fs_lyrics_fx is not None:
            stage = self._w_cover_stage
            w = max(20, (stage.size.width if stage and stage.size.width else 60) - 4)
            self._w_fs_lyrics_fx.update(
                render_fx(
                    self.fx_mode, width=w, height=3, t=now, playing=playing,
                    palette=palette, seed=seed, bpm=bpm, speed=self.playback_speed, volume=self.volume,
                ),
                layout=False,
            )

        if chrome_due or force:
            self._render_lyrics_views(pos, t=now, playing=playing, force=force)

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
        large = self.query_one("#large-cover", CoverImage)
        large.image = None
        placeholder = self.query_one("#cover-message", Static)
        placeholder.update(message)
        show_art = self.fullscreen_stage == "art"
        fallback.display = show_art
        large.display = False
        placeholder.display = show_art
        if not item.cover_url:
            fallback_palette = palette_from_colors(fallback_cover_colors(art_key))
            self._set_adaptive_palette(fallback_palette)
            return
        cached_palette = self._palette_cache.get(item.cover_url)
        if cached_palette is not None:
            self._set_adaptive_palette(cached_palette)
        try:
            original = await asyncio.to_thread(fetch_cover_image, item.cover_url)
            art = await asyncio.to_thread(fetch_cover, item.cover_url)
            palette = self._palette_cache.get(item.cover_url)
            if palette is None:
                palette = await asyncio.to_thread(extract_palette_from_image, original)
                self._palette_cache[item.cover_url] = palette
            if self.current is item:
                cover.update(art)
                large.image = original
                show_art = self.fullscreen_stage == "art"
                fallback.display = False
                large.display = show_art
                placeholder.display = False
                if cached_palette is not palette:
                    self._set_adaptive_palette(palette)
        except Exception:
            if self.current is item:
                placeholder.update("♫\nCover unavailable")
                if cached_palette is None:
                    self._set_adaptive_palette(palette_from_colors(fallback_cover_colors(art_key)))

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

    async def api(self, method, *args, **kwargs):
        def request():
            with self.api_lock:
                return method(*args, **kwargs)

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
        if self.view_context.kind == "favorites" and not self.demo:
            self.favorite_ids = {item.id for item in self.items if item.kind == "track"}
        self._render_heading()
        active = {"playlist": "playlists", "artist": "search", "album": "search"}.get(
            self.view_context.kind, self.view_context.kind
        )
        for name in ("search", "playlists", "favorites", "queue"):
            self.query_one(f"#{name}", Button).set_class(name == active, "active")
        table = self.query_one("#tracks", TrackTable)
        table.favorite_ids = set(self.favorite_ids)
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
        if self.fullscreen:
            self.fullscreen_stage = "art"
        self.set_class(self.fullscreen, "fullscreen")
        if self.fullscreen:
            self.refresh_queue()
        self._sync_fullscreen_stage()
        self._sync_art_panel_visibility()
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
                    if hasattr(self.player, "set_speed"):
                        default_sp, default_pc = Player.AUDIO_MODE_PRESETS.get(self.audio_mode, (1.0, True))
                        if abs(self.playback_speed - default_sp) >= 0.01:
                            await self.player.set_speed(self.playback_speed, pitch_correction=default_pc)
                if tracks is not None:
                    self.queue = source
                    if self.shuffled:
                        self.shuffle_queue(first=index)
                        index = 0
                    else:
                        self.queue_order = []
                self.index, self.current = index, item
                self.position, self.paused, self.stopped, self.finished = 0, False, False, False
                self.loop_a = None
                self.loop_b = None
                self.position_at = time.monotonic()
                self._notify_badges(self.session_stats.record_play(item))
                self.refresh_queue()
                self.load_cover(item)
                self.load_lyrics(item)
                self._sync_ticker_visibility()
                self.query_one("#album-name", Static).update(Text(item.album, no_wrap=True, overflow="ellipsis"))
                self.query_one("#album-artist", Static).update(Text(item.artist, no_wrap=True, overflow="ellipsis"))
                self._update_track_badges()
                self._update_vibe_pill()
                self.render_player()
                if self.demo:
                    self.status("Silent demo  ·  Space pause  ·  V fx  ·  W lyrics  ·  X roulette  ·  ? keys")
                else:
                    self.status("Playing  ·  Space pause  ·  V fx  ·  W lyrics  ·  F11 art  ·  ? keys")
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

    @work(group="player-controls")
    async def action_slowed_reverb(self):
        await self.action_audio_mode("slowed_reverb")

    @work(group="player-controls")
    async def action_nightcore(self):
        await self.action_audio_mode("nightcore")

    @work(group="player-controls")
    async def action_spatial_8d(self):
        await self.action_audio_mode("spatial_8d")

    async def action_audio_mode(self, mode):
        self.audio_mode = mode
        default_speed, _ = Player.AUDIO_MODE_PRESETS.get(mode, (1.0, True))
        self.playback_speed = default_speed
        for name in Player.AUDIO_MODES:
            if self.query(f"#{name}"):
                self.query_one(f"#{name}", Button).set_class(name == mode, "active")
        self._notify_badges(self.session_stats.record_mode(mode))
        self._notify_badges(self.session_stats.record_speed(self.playback_speed))
        if self.current and not self.demo:
            await self.control_mode(mode)
        self._update_vibe_pill()
        label = mode.replace("_", " ").title()
        speed_note = f" ({self.playback_speed:.2f}×)" if abs(self.playback_speed - 1.0) >= 0.01 else ""
        self.status(f"Listening mode: {label}{speed_note}")

    async def control_mode(self, mode):
        try:
            if hasattr(self.player, "set_audio_mode"):
                await self.player.set_audio_mode(mode)
        except (OSError, TimeoutError, RuntimeError, ValueError):
            self.status("Could not apply the listening mode to mpv.")

    async def _set_speed(self, new_speed: float) -> None:
        clamped = round(max(0.5, min(2.0, new_speed)), 2)
        self.playback_speed = clamped
        self._notify_badges(self.session_stats.record_speed(clamped))
        if self.current and not self.demo and hasattr(self.player, "set_speed"):
            try:
                await self.player.set_speed(clamped)
            except (OSError, TimeoutError, RuntimeError, ValueError):
                self.status("Could not apply playback speed to mpv.")
                return
        self._update_vibe_pill()
        self.status(f"Playback speed: {clamped:.2f}×")

    @work(group="player-controls")
    async def action_speed_down(self):
        await self._set_speed(self.playback_speed - 0.05)

    @work(group="player-controls")
    async def action_speed_up(self):
        await self._set_speed(self.playback_speed + 0.05)

    @work(group="player-controls")
    async def action_speed_reset(self):
        await self._set_speed(1.0)

    def action_cycle_fx(self):
        idx = FX_MODES.index(self.fx_mode) if self.fx_mode in FX_MODES else -1
        self.fx_mode = FX_MODES[(idx + 1) % len(FX_MODES)]
        if self.query("#cycle_fx"):
            self.query_one("#cycle_fx", Button).label = self._fx_button_label()
        self._sync_art_panel_visibility()
        self._notify_badges(self.session_stats.record_fx(self.fx_mode))
        self._animate_frame(force=True)
        self.status(f"Visual FX: {FX_LABELS.get(self.fx_mode, self.fx_mode)}")

    def action_fullscreen_fx(self):
        if self.fx_mode == "off":
            self.fx_mode = FX_MODES[0]
            if self.query("#cycle_fx"):
                self.query_one("#cycle_fx", Button).label = self._fx_button_label()
            if self.query("#cycle_lyric_style"):
                self.query_one("#cycle_lyric_style", Button).label = self._lyric_style_button_label()
        if not self.fullscreen:
            self.fullscreen = True
            self.fullscreen_stage = "fx"
            self.set_class(True, "fullscreen")
            self.refresh_queue()
            self.query_one("#fullscreen-queue", DataTable).focus()
        elif self.fullscreen_stage == "fx":
            self.fullscreen_stage = "art"
        else:
            self.fullscreen_stage = "fx"
        self._sync_fullscreen_stage()
        self._sync_art_panel_visibility()
        self._notify_badges(self.session_stats.record_fx(self.fx_mode))
        self._animate_frame(force=True)
        if self.fullscreen_stage == "fx":
            self.status(f"Fullscreen FX: {FX_LABELS.get(self.fx_mode, self.fx_mode)}  ·  V cycle  ·  ⇧V back")
        else:
            self.status("Artwork view")

    @work(group="lyrics", exclusive=True)
    async def load_lyrics(self, item: Item):
        if item.id in self._lyrics_cache:
            if self.current is item:
                self._sync_ticker_visibility()
                self._render_lyrics_views(self._visual_position(), force=True)
            return
        if not hasattr(self.service, "lyrics_with_source") and not hasattr(self.service, "lyrics"):
            self._lyrics_cache[item.id] = LyricsData(lines=(), synced=False)
            if self.current is item:
                self._sync_ticker_visibility()
                self._render_lyrics_views(self._visual_position(), force=True)
            return
        try:
            if hasattr(self.service, "lyrics_with_source"):
                subtitles, plain, source = await self.api(self.service.lyrics_with_source, item)
            else:
                subtitles, plain = await self.api(self.service.lyrics, item)
                source = ""
            parsed = parse_lyrics(subtitles, plain, source=source)
        except Exception:
            parsed = LyricsData(lines=(), synced=False)
        self._lyrics_cache[item.id] = parsed
        self._last_lyrics_render_key = None
        self._last_ticker_key = None
        if self.current is item:
            self._sync_ticker_visibility()
            self._render_lyrics_views(self._visual_position(), force=True)

    def action_toggle_lyrics(self):
        if self.fullscreen:
            self.fullscreen_stage = "art" if self.fullscreen_stage == "lyrics" else "lyrics"
            active = self.fullscreen_stage == "lyrics"
            self._sync_fullscreen_stage()
        else:
            self.lyrics_open = not self.lyrics_open
            active = self.lyrics_open
            self._sync_art_panel_visibility()
        if active:
            self._notify_badges(self.session_stats.record_lyrics())
            if self.current:
                self.load_lyrics(self.current)
                self._animate_frame(force=True)
                self.status(f"Lyrics: {self.current.title}  ·  K style  ·  ,/. jump line")
            else:
                self._render_lyrics_views(0.0, force=True)
                self.status("Lyrics open  ·  Play a track to see synced lyrics")
        else:
            self.status("Lyrics closed")

    def action_fullscreen_lyrics(self):
        if not self.fullscreen:
            self.fullscreen = True
            self.fullscreen_stage = "lyrics"
            self.set_class(True, "fullscreen")
            self.refresh_queue()
            self.query_one("#fullscreen-queue", DataTable).focus()
        elif self.fullscreen_stage == "lyrics":
            self.fullscreen_stage = "art"
        else:
            self.fullscreen_stage = "lyrics"
        self._sync_fullscreen_stage()
        self._sync_art_panel_visibility()
        if self.fullscreen_stage == "lyrics":
            self._notify_badges(self.session_stats.record_lyrics())
            if self.current:
                self.load_lyrics(self.current)
            self._animate_frame(force=True)
            self.status("Karaoke Stage  ·  K style  ·  V fx  ·  ,/. jump  ·  ⇧W back")
        else:
            self.status("Artwork view")

    def action_cycle_lyric_style(self):
        idx = LYRIC_STYLES.index(self.lyric_style) if self.lyric_style in LYRIC_STYLES else -1
        self.lyric_style = LYRIC_STYLES[(idx + 1) % len(LYRIC_STYLES)]
        if self.query("#cycle_lyric_style"):
            self.query_one("#cycle_lyric_style", Button).label = self._lyric_style_button_label()
        self._last_lyrics_render_key = None
        self._last_ticker_key = None
        self._render_lyrics_views(self._visual_position(), force=True)
        self.status(f"Lyric style: {LYRIC_STYLE_LABELS.get(self.lyric_style, self.lyric_style)}")

    @work(group="player-controls")
    async def _jump_lyric_line(self, delta: int):
        if not self.current:
            return
        data = self._lyrics_cache.get(self.current.id)
        if not data or not data.synced or not data.lines:
            self.status("No synced lyrics to jump through for this track.")
            return
        pos = self._visual_position()
        idx = active_lyric_index(data, pos)
        if delta < 0:
            target_idx = max(0, (idx - 1) if idx > 0 else 0)
        else:
            target_idx = min(len(data.lines) - 1, idx + 1)
        target = data.lines[target_idx]
        target_t = max(0.0, float(target.time or 0.0))
        self.position = target_t
        self.position_at = time.monotonic()
        self.finished = False
        if not self.demo:
            await self.control("seek", target_t, "absolute")
        self._last_lyrics_render_key = None
        self._last_ticker_key = None
        self._render_lyrics_views(target_t, force=True)
        self.render_player()
        self.mpris.player.Seeked(int(target_t * 1_000_000))
        self.status(f"♪ {clock(target_t)}  {target.text}")

    def action_lyric_prev(self):
        self._jump_lyric_line(-1)

    def action_lyric_next(self):
        self._jump_lyric_line(1)

    @work(group="radio", exclusive=True)
    async def action_track_radio(self):
        seed = self.current
        if seed is None and not self.fullscreen and self.items:
            row = self.query_one("#tracks", DataTable).cursor_row
            if 0 <= row < len(self.items) and self.items[row].kind == "track":
                seed = self.items[row]
        if seed is None:
            self.status("Select or play a track to launch Track Radio.")
            return
        if not hasattr(self.service, "track_radio"):
            self.status("Track Radio is unavailable with this service.")
            return
        self.status(f"Tuning Track Radio from {seed.title}…")
        try:
            tracks = await self.api(self.service.track_radio, seed)
        except Exception as error:
            self.status(str(error) if isinstance(error, RuntimeError) else "Could not load Track Radio.")
            return
        if not tracks:
            self.status("No similar tracks found for Track Radio.")
            return
        self.view_generation += 1
        self.leave_fullscreen()
        self.show_items(
            tracks,
            f"RADIO · {seed.title}",
            context=DownloadContext("radio", f"Radio - {seed.title}"),
        )
        self._notify_badges(self.session_stats.record_radio())
        self.play_index(0, tracks)
        self.status(f"📻 Track Radio from {seed.title} · {len(tracks)} tracks")

    @work(group="heart")
    async def action_toggle_heart(self):
        target = None
        if self.fullscreen:
            target = self.current
        elif self.items:
            row = self.query_one("#tracks", DataTable).cursor_row
            if 0 <= row < len(self.items) and self.items[row].kind == "track":
                target = self.items[row]
        if target is None:
            target = self.current
        if target is None or target.kind != "track":
            self.status("Select a track to heart.")
            return
        if not hasattr(self.service, "toggle_favorite"):
            self.status("Favorites toggle is unavailable with this service.")
            return
        currently_liked = target.id in self.favorite_ids
        try:
            liked = await self.api(self.service.toggle_favorite, target, currently_favorite=currently_liked)
        except Exception as error:
            self.status(str(error) if isinstance(error, RuntimeError) else "Could not update favorite.")
            return
        if liked:
            self.favorite_ids.add(target.id)
        else:
            self.favorite_ids.discard(target.id)
        for table_id in ("#tracks", "#fullscreen-queue"):
            if self.query(table_id):
                self.query_one(table_id, TrackTable).set_favorites(self.favorite_ids)
        self._update_track_badges()
        self._notify_badges(self.session_stats.record_heart())
        verb = "Added to" if liked else "Removed from"
        icon = "♥" if liked else "♡"
        self.status(f"{icon}  {verb} Favorites: {target.title}")

    @work(group="roulette", exclusive=True)
    async def action_vibe_roulette(self):
        candidates = [item for item in self.items if item.kind == "track"]
        if not candidates:
            candidates = list(self.queue)
        if not candidates:
            try:
                candidates = await self.api(self.service.browse, "favorites")
            except Exception:
                candidates = []
        if not candidates:
            self.status("No tracks available to spin. Search or open Favorites first.")
            return
        pool = candidates
        target_pool = [t for t in pool if self.current is None or t.id != self.current.id] or pool
        winner = random.choice(target_pool)
        winner_idx = next((i for i, t in enumerate(pool) if t is winner), 0)
        spin_steps = 5 if len(pool) > 1 else 1
        for step in range(spin_steps):
            preview = random.choice(pool) if step < spin_steps - 1 else winner
            self.status(f"🎰 Spinning…  {preview.title}  ·  {preview.artist}")
            await asyncio.sleep(0.06)
        self._notify_badges(self.session_stats.record_roulette())
        self.play_index(winner_idx, pool)
        self.status(f"🎰 Vibe Roulette landed on: {winner.title} — {winner.artist}")

    def action_ab_loop(self):
        if not self.current:
            self.status("Play a track first to set an A-B loop.")
            return
        pos = self._visual_position()
        if self.loop_a is None:
            self.loop_a = pos
            self.loop_b = None
            self._update_vibe_pill()
            self.status(f"A-B Loop: A set at {clock(pos)}  ·  Press C again to set B")
        elif self.loop_b is None:
            if pos <= self.loop_a + 1.0:
                end = min(float(self.current.duration), self.loop_a + 10.0) if self.current.duration else self.loop_a + 10.0
                self.loop_b = end
            else:
                self.loop_b = pos
            self._last_loop_jump = 0.0
            self._notify_badges(self.session_stats.record_loop())
            self._update_vibe_pill()
            self.status(f"🔁 A-B Loop active: {clock(self.loop_a)} ↔ {clock(self.loop_b)}  ·  Press C to clear")
        else:
            self.loop_a = None
            self.loop_b = None
            self._update_vibe_pill()
            self.status("A-B Loop cleared")

    def _trigger_sleep_pause(self) -> None:
        self.sleep_option = None
        self.sleep_deadline = None
        saved_vol = self._sleep_saved_volume
        self._sleep_saved_volume = None
        if not self.paused and self.current:
            self.paused = True
            self.position_at = time.monotonic()
            if not self.demo:
                self.run_worker(self.control("set_property", "pause", True), group="player-controls")
        if saved_vol is not None:
            self.volume = saved_vol
            if not self.demo:
                self.run_worker(self.control("set_property", "volume", self.volume), group="player-controls")
        if self.query("#sleep_timer"):
            self.query_one("#sleep_timer", Button).label = self._sleep_button_label()
        self._update_vibe_pill()
        self.render_player()
        self.notify("⏱ Sleep timer finished — playback paused. Sweet dreams.")
        self.status("⏱ Sleep timer finished — playback paused.")

    def action_sleep_timer(self):
        options: list[int | str | None] = [None, 15, 30, 45, 60, "track"]
        idx = options.index(self.sleep_option) if self.sleep_option in options else 0
        nxt = options[(idx + 1) % len(options)]
        if self._sleep_saved_volume is not None and nxt is None:
            self.volume = self._sleep_saved_volume
            if not self.demo:
                self.run_worker(self.control("set_property", "volume", self.volume), group="player-controls")
        self.sleep_option = nxt
        if nxt is None:
            self.sleep_deadline = None
            self._sleep_saved_volume = None
            msg = "Sleep timer off"
        elif nxt == "track":
            self.sleep_deadline = None
            self._sleep_saved_volume = int(self.volume)
            msg = "Sleep timer: pause at end of current track"
        else:
            self.sleep_deadline = time.monotonic() + nxt * 60
            self._sleep_saved_volume = int(self.volume)
            msg = f"Sleep timer set for {nxt} min"
        if self.query("#sleep_timer"):
            self.query_one("#sleep_timer", Button).label = self._sleep_button_label()
        self._update_vibe_pill()
        self.status(f"⏱ {msg}")

    def action_session_stats(self):
        liked = bool(self.current and self.current.id in self.favorite_ids)
        self.push_screen(
            SessionStatsModal(
                self.session_stats,
                self.current,
                self.theme_palette,
                audio_mode=self.audio_mode,
                speed=self.playback_speed,
                fx_mode=self.fx_mode,
                liked=liked,
                party=self.party_mode,
            )
        )

    def action_toggle_party(self):
        self.party_mode = not self.party_mode
        if self.party_mode:
            now = time.monotonic()
            self._party_phase = random.random()
            self._party_last_step = now
            self._party_last_css = now
            self._party_palette = party_palette_at(self._party_phase)
            self._notify_badges(self.session_stats.record_party())
            self._apply_theme(save=False, announce=False, fast=False)
            self.status("★ Party Mode ON — rotating neon palette! Press ⇧P to stop.")
        else:
            self._apply_theme(save=False, announce=False, fast=False)
            self.status(f"Party Mode off — restored {self.theme_palette.label} theme.")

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
            if self.sleep_option == "track":
                self._trigger_sleep_pause()
            elif self.repeat_mode == "one":
                self.play_index(self.index)
            elif self.index + 1 < len(self.queue) or self.repeat_mode == "all":
                self.action_next()
            else:
                self.paused = True
                self.finished = True
                self.status("Queue finished. Select another track to play.")
                self.render_player()

    def _render_now_line(self, t: float, playing: bool) -> None:
        if not self.current:
            return
        widget = self._w_now
        if widget is None:
            if not self.query("#now"):
                return
            widget = self.query_one("#now", Static)
        now = render_mini_meter(
            t,
            playing=playing,
            paused=self.paused,
            stopped=self.stopped,
            palette=self.theme_palette,
            speed=self.playback_speed,
        )
        now.append(self.current.title, style=f"bold {self.theme_palette.ink}")
        if self.current.id in self.favorite_ids:
            now.append(" ♥", style=self.theme_palette.accent2)
        if self.current.artist:
            now.append(f"  ·  {self.current.artist}", style=self.theme_palette.header_fg)
        widget.update(now, layout=False)

    def render_player(self):
        if self._w_now is None and not self.query("#now"):
            return
        duration = self.current.duration if self.current else 0
        if self.current:
            self._render_now_line(time.monotonic(), self._is_playing())
        progress = self._w_progress or self.query_one("#progress", ProgressBar)
        progress.update(total=max(1, duration), progress=min(self.position, duration))

        time_text = f"{clock(self.position)} / {clock(duration)}"
        if time_text != self._last_time_text:
            old = self._last_time_text or ""
            self._last_time_text = time_text
            (self._w_time or self.query_one("#time", Static)).update(
                time_text, layout=(len(time_text) != len(old))
            )

        vol_text = f"Vol {self.volume:.0f}%"
        if vol_text != self._last_vol_text:
            old = self._last_vol_text or ""
            self._last_vol_text = vol_text
            (self._w_volume or self.query_one("#volume", Static)).update(
                vol_text, layout=(len(vol_text) != len(old))
            )

        queue_text = f"Queue {max(0, self.index + 1)}/{len(self.queue)}"
        if queue_text != self._last_queue_text:
            old = self._last_queue_text or ""
            self._last_queue_text = queue_text
            (self._w_queue_count or self.query_one("#queue-count", Static)).update(
                queue_text, layout=(len(queue_text) != len(old))
            )

        self._update_vibe_pill()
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
