import asyncio
from collections import deque
import threading
import time

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Footer, Input, Label, ProgressBar, Static

from textual_image.widget import Image as CoverImage

from .downloads import (
    DownloadContext,
    DownloadResult,
    Downloader,
    load_download_config,
    pick_target_path,
    resolve_m3u_path,
    save_download_config,
    write_m3u8,
)
from .player import Player
from .service import Service

from .artwork import fetch_cover, fetch_cover_image
from .mpris import Mpris


def clock(seconds):
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60}:{seconds % 60:02d}"


class TidalApp(App):
    TITLE = "TIDAL / terminal"
    CSS = """
    Screen { background: #101419; color: #d5dce5; }
    #brand { height: 3; padding: 1 2 0 2; color: #73e0cf; text-style: bold; }
    #body { height: 1fr; }
    #sidebar { width: 23; padding: 1; border-right: solid #29343e; overflow-y: auto; }
    #sidebar Label { margin: 1 1; color: #71818f; }
    #cover { width: 28; height: 14; margin-top: 1; color: #71818f; content-align: center middle; }
    #art-panel { width: 32; padding: 1; border-left: solid #29343e; }
    #art-panel Label { color: #71818f; }
    .narrow #art-panel { display: none; }
    Button { width: 100%; margin-bottom: 1; background: #18212a; border: none; }
    Button:focus { background: #23534e; color: #afffed; }
    Button.active { background: #23534e; color: #afffed; }
    #content { padding: 1 2; }
    #heading { height: 2; text-style: bold; color: #73e0cf; }
    Input { margin-bottom: 1; border: tall #29343e; }
    Input:focus { border: tall #73e0cf; }
    DataTable { height: 1fr; background: #101419; }
    DataTable > .datatable--header { background: #18212a; color: #8e9ca9; }
    DataTable > .datatable--cursor { background: #23534e; color: #e7fff8; }
    #status { height: auto; min-height: 2; max-height: 6; padding: 0 2; color: #a8bac8; }
    #player { height: 6; border-top: solid #29343e; padding: 0 2; }
    #now { height: 2; padding-top: 1; color: #e7fff8; }
    #time { height: 1; color: #8e9ca9; }
    ProgressBar { height: 1; width: 100%; }
    ProgressBar Bar { width: 1fr; }
    Footer { background: #18212a; }
    .compact #sidebar { display: none; }
    #fullscreen { display: none; height: 1fr; }
    .fullscreen #body, .fullscreen #brand { display: none; }
    .fullscreen #fullscreen { display: block; }
    #queue-panel { width: 28%; min-width: 16; max-width: 40; border-right: solid #29343e; padding: 1; }
    #queue-panel Label { height: 2; color: #73e0cf; text-style: bold; }
    #cover-stage { width: 1fr; height: 1fr; align: center middle; padding: 1 2; }
    #large-cover { width: auto; height: auto; }
    #cover-message { width: 100%; height: auto; content-align: center middle; color: #71818f; }

    """
    BINDINGS = [
        Binding("f11,ctrl+f", "fullscreen", "Fullscreen", key_display="F11 / Ctrl+F", priority=True),
        Binding("slash", "search", "Search"),
        Binding("l", "login", "Login"),
        Binding("f", "favorites", "Favorites"),
        Binding("p", "playlists", "Playlists"),
        Binding("a", "enqueue", "Add to queue"),
        Binding("e", "queue", "Queue"),
        Binding("d", "download", "Download"),
        Binding("D", "download_all", "Download all", key_display="Shift+D"),
        Binding("o", "cycle_layout", "Layout", show=False),
        Binding("ctrl+x", "cancel_downloads", "Cancel download", show=False),
        Binding("space", "pause", "Pause"),
        Binding("n", "next", "Next"),
        Binding("b", "previous", "Previous", show=False),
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

    def __init__(self, demo=False, service=None, download_config=None):
        super().__init__()
        self.service = service or Service(demo)
        self.demo = self.service.demo
        self.download_config = download_config or load_download_config()
        self.downloader = Downloader(self.service, self.download_config)
        self.view_context = DownloadContext(kind="favorites", name="Favorites")
        self.download_jobs = deque()
        self.download_worker = None
        self.download_cancel = threading.Event()
        self.player = Player()
        self.fullscreen = False
        self.items = []
        self.queue = []
        self.index = -1
        self.current = None
        self.paused = False
        self.stopped = False
        self.position = 0
        self.volume = 60
        self.audio_mode = "standard"
        self.api_lock = asyncio.Lock()
        self.play_lock = asyncio.Lock()
        self.view_generation = 0
        self.poll_worker = None
        self.mpris = Mpris(self)

    def _layout_button_label(self) -> str:
        return "Layout: Folders" if self.download_config.layout == "folders" else "Layout: Library"

    def compose(self) -> ComposeResult:
        yield Static("◆ ◆ ◆   T I D A L   /   terminal" + ("    DEMO" if self.demo else ""), id="brand")
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield Label("YOUR MUSIC")
                yield Button("⌕  Search", id="search")
                yield Button("♡  Favorites", id="favorites")
                yield Button("≡  Playlists", id="playlists")
                yield Button("↳  Queue", id="queue")
                yield Label("ACCOUNT", id="account-label")
                yield Button("Connect TIDAL", id="login")
                yield Label("LISTENING MODE")
                yield Button("Standard", id="standard")
                yield Button("Background Noise", id="background_noise")
                yield Button("Cinematic", id="cinematic")
                yield Label("DOWNLOADS")
                yield Button("↓  Download FLAC", id="download")
                yield Button(self._layout_button_label(), id="cycle_layout")
            with Vertical(id="content"):
                yield Static("FAVORITES", id="heading")
                yield Input(placeholder="Search: @t track · @a artist · @al album · or anything…", id="query")
                yield DataTable(id="tracks", cursor_type="row", zebra_stripes=True)
            with Vertical(id="art-panel"):
                yield Label("ALBUM COVER")
                yield Static("♫\nAlbum artwork", id="cover", markup=False)
        with Horizontal(id="fullscreen"):
            with Vertical(id="queue-panel"):
                yield Label("PLAYBACK QUEUE")
                yield DataTable(id="fullscreen-queue", cursor_type="row", show_header=False)
            with Vertical(id="cover-stage"):
                yield CoverImage(id="large-cover")
                yield Static("♫\nSelect a track to see its artwork", id="cover-message", markup=False)
        yield Static("Connecting…", id="status", markup=False)
        with Vertical(id="player"):
            yield Static("Nothing playing — select a track and press Enter", id="now", markup=False)
            yield ProgressBar(total=100, show_eta=False, show_percentage=False, id="progress")
            yield Static("0:00 / 0:00    ·    Volume 60%", id="time")
        yield Footer()

    def on_resize(self, event):
        self.set_class(event.size.width < 80, "compact")
        self.set_class(event.size.width < 108, "narrow")

    def on_mount(self):
        self.query_one("#fullscreen-queue", DataTable).add_columns("", "Track / Artist")
        self.query_one(DataTable).add_columns("#", "Track / Playlist / Artist", "Artist", "Album", "Time")
        self.query_one("#standard", Button).add_class("active")
        self.query_one(DataTable).focus()
        self.set_interval(1, self.schedule_poll)
        self.boot()
        if not self.demo:
            self.start_desktop()

    @work
    async def start_desktop(self):
        if not await self.mpris.start():
            self.notify("Desktop media integration unavailable: no session D-Bus connection.", severity="warning")

    @work(group="artwork", exclusive=True)
    async def load_cover(self, item):
        cover = self.query_one("#cover", Static)
        message = "Loading cover…" if item.cover_url else "♫\nNo cover available"
        cover.update(message)
        large = self.query_one("#large-cover", CoverImage)
        large.image = None
        large.display = False
        placeholder = self.query_one("#cover-message", Static)
        placeholder.update(message)
        placeholder.display = True
        if not item.cover_url:
            return
        try:
            original = await asyncio.to_thread(fetch_cover_image, item.cover_url)
            art = await asyncio.to_thread(fetch_cover, item.cover_url)
            if self.current is item:
                cover.update(art)
                large.image = original
                large.display = True
                placeholder.display = False
        except Exception:
            if self.current is item:
                cover.update("♫\nCover unavailable")
                placeholder.update("♫\nCover unavailable")

    def update_account(self):
        for selector in ("#login", "#account-label"):
            self.query_one(selector).display = not self.service.ready
        self.refresh_bindings()

    def check_action(self, action, parameters):
        if action == "login" and self.service.ready:
            return None
        return True

    def schedule_poll(self):
        # Timer callbacks run on Textual's message pump. Never await mpv there:
        # a stalled IPC reply would also stall keyboard input and screen updates.
        if self.poll_worker is None or self.poll_worker.is_finished:
            self.poll_worker = self.run_worker(self.tick(), group="playback-poll")

    def status(self, message):
        if self.query("#status"):
            self.query_one("#status", Static).update(message)

    async def api(self, method, *args):
        async with self.api_lock:
            return await asyncio.to_thread(method, *args)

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

    def show_items(self, items, heading, context=None):
        self.items = list(items)
        if context is not None:
            self.view_context = context
        self.query_one("#heading", Static).update(Text(heading))
        table = self.query_one(DataTable)
        table.clear()
        for i, item in enumerate(self.items):
            table.add_row(str(i + 1), Text(item.title), Text(item.artist), Text(item.album),
                          clock(item.duration) if item.kind == "track" else "—", key=str(i))
        if not self.fullscreen:
            table.focus()
        self.status(f"{len(items)} items · Enter to play/open · A to add to queue · D to download FLAC" if items else "No results. Try a search or another collection.")

    @on(Button.Pressed)
    def button_pressed(self, event):
        self.run_worker(self.run_action(event.button.id))

    @on(Input.Submitted)
    def search_submitted(self, event):
        if event.value.strip():
            self.load_view("search", event.value.strip())

    @on(DataTable.RowSelected)
    def selected(self, event):
        if event.data_table.id == "fullscreen-queue":
            self.play_index(int(event.row_key.value))
            return
        item = self.items[int(event.row_key.value)]
        if item.kind in ("playlist", "artist", "album"):
            self.load_view(item.kind, item=item)
        else:
            self.queue = [t for t in self.items if t.kind == "track"]
            self.play_index(self.queue.index(item))

    def action_fullscreen(self):
        self.fullscreen = not self.fullscreen
        self.set_class(self.fullscreen, "fullscreen")
        if self.fullscreen:
            self.refresh_queue()
        self.query_one("#fullscreen-queue" if self.fullscreen else "#tracks", DataTable).focus()

    def refresh_queue(self):
        table = self.query_one("#fullscreen-queue", DataTable)
        cursor = table.cursor_row
        table.clear()
        for index, item in enumerate(self.queue):
            table.add_row("▶" if index == self.index else str(index + 1),
                          Text(f"{item.title} — {item.artist}"), key=str(index))
        if self.queue:
            table.move_cursor(row=min(cursor, len(self.queue) - 1))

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
            self.queue.append(self.items[row])
            self.refresh_queue()
            self.mpris.player.publish()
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
            pass
        self.status(f"Download layout: {self.download_config.layout.title()} ({self.download_config.download_dir})")

    def enqueue_download(self, job):
        self.download_jobs.append(job)
        if self.download_worker is None or self.download_worker.is_finished:
            self.download_cancel.clear()
            self.download_worker = self.run_worker(self.process_downloads(), group="downloads")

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
            self.enqueue_download(("tracks", [track], ctx, True))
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
            self.enqueue_download(("tracks", [item], ctx, True))
            self.status(f"Queued download: {item.title}")
        elif item.kind in ("playlist", "album", "artist"):
            self.enqueue_download(("browse_and_download", item))
            self.status(f"Queued {item.kind} download: {item.title}")

    def action_download_all(self):
        if not self._downloads_allowed():
            return
        if self.fullscreen:
            if not self.queue:
                self.status("Playback queue is empty.")
                return
            self.enqueue_download(("tracks", list(self.queue), DownloadContext("queue", "Queue"), False))
            self.status(f"Queued {len(self.queue)} track(s) from queue for FLAC download.")
        elif self.view_context.kind == "playlists":
            playlists = [it for it in self.items if it.kind == "playlist"]
            if not playlists:
                self.status("No playlists to download.")
                return
            for playlist in playlists:
                self.enqueue_download(("browse_and_download", playlist))
            self.status(f"Queued {len(playlists)} playlist(s) for FLAC download.")
        else:
            tracks = [it for it in self.items if it.kind == "track"]
            if not tracks:
                self.status("No tracks in this view to download.")
                return
            self.enqueue_download(("tracks", tracks, self.view_context, False))
            self.status(
                f"Queued {len(tracks)} track(s) from {self.view_context.name or self.view_context.kind} for FLAC download."
            )

    def action_cancel_downloads(self):
        self.download_jobs.clear()
        self.download_cancel.set()
        self.status("Cancelled pending downloads.")

    async def process_downloads(self):
        total_downloaded = 0
        total_skipped = 0
        total_failed = 0
        total_cancelled = 0
        last_error = ""

        while self.download_jobs and not self.download_cancel.is_set():
            job = self.download_jobs.popleft()
            if job[0] == "browse_and_download":
                item = job[1]
                self.status(f"Fetching tracks for {item.title}…")
                try:
                    tracks = await self.api(self.service.browse, item.kind, "", item)
                except Exception as error:
                    total_failed += 1
                    last_error = str(error)
                    self.status(f"Download failed for {item.title}: {error}")
                    continue
                context = DownloadContext(item.kind, item.title, artist=item.artist)
                single_mode = False
            else:
                _, tracks, context, single_mode = job

            entries = []
            total = len(tracks)
            for idx, track in enumerate(tracks, start=1):
                if self.download_cancel.is_set():
                    total_cancelled += total - idx + 1
                    break
                if single_mode:
                    track_ctx = context
                else:
                    track_ctx = DownloadContext(
                        context.kind,
                        context.name,
                        artist=context.artist,
                        index=idx,
                        total=total,
                    )

                try:
                    _, already_exists = await asyncio.to_thread(
                        pick_target_path, track, self.download_config, track_ctx
                    )
                except Exception as error:
                    result = DownloadResult(track, None, "failed", error=str(error))
                else:
                    if already_exists and not self.download_config.overwrite:
                        result = await asyncio.to_thread(
                            self.downloader.download_track,
                            track,
                            track_ctx,
                            None,
                            None,
                            self.download_cancel,
                            single_mode,
                        )
                    else:
                        try:
                            flac_stream = await self.api(
                                self.service.flac_stream,
                                track,
                                self.download_config.quality,
                                self.downloader.has_ffmpeg(),
                            )
                        except Exception as error:
                            result = DownloadResult(track, None, "failed", error=str(error))
                        else:
                            last_update = [0.0]

                            def _progress(done, size, i=idx, count=total, title=track.title):
                                now = time.monotonic()
                                if now - last_update[0] < 0.25 and (not size or done < size):
                                    return
                                last_update[0] = now
                                if size:
                                    pct = min(100, int(done * 100 / size))
                                    msg = f"Downloading [{i}/{count}] {title} ({pct}%)…"
                                else:
                                    msg = f"Downloading [{i}/{count}] {title}…"
                                try:
                                    self.call_from_thread(self.status, msg)
                                except RuntimeError:
                                    pass

                            self.status(f"Downloading [{idx}/{total}] {track.title}…")
                            result = await asyncio.to_thread(
                                self.downloader.download_track,
                                track,
                                track_ctx,
                                flac_stream,
                                _progress,
                                self.download_cancel,
                                single_mode,
                            )

                if result.status == "downloaded":
                    total_downloaded += 1
                    if result.path is not None:
                        entries.append((result.item, result.path))
                elif result.status == "skipped":
                    total_skipped += 1
                    if result.path is not None:
                        entries.append((result.item, result.path))
                elif result.status == "cancelled":
                    total_cancelled += 1
                    break
                else:
                    total_failed += 1
                    last_error = result.error

            if not single_mode and entries:
                m3u_path = resolve_m3u_path(self.download_config, context)
                if m3u_path is not None:
                    await asyncio.to_thread(write_m3u8, m3u_path, entries, context.name)

        if total_failed == 1 and total_downloaded == 0 and total_skipped == 0 and last_error:
            summary = f"FLAC download failed: {last_error}"
        else:
            parts = [
                f"{total_downloaded} downloaded",
                f"{total_skipped} skipped",
                f"{total_failed} failed",
            ]
            if total_cancelled:
                parts.append(f"{total_cancelled} cancelled")
            summary = f"FLAC download complete: {', '.join(parts)} · {self.download_config.download_dir}"
        self.status(summary)
        self.notify(summary, severity="warning" if total_failed else "information")

    @work
    async def play_index(self, index):
        async with self.play_lock:
            if not 0 <= index < len(self.queue):
                return
            item = self.queue[index]
            self.status(f"Loading {item.title}…")
            try:
                if not self.demo:
                    url = await self.api(self.service.stream, item)
                    await self.player.play(url)
                    if hasattr(self.player, "set_audio_mode"):
                        await self.player.set_audio_mode(self.audio_mode)
                self.index, self.current = index, item
                self.position, self.paused, self.stopped = 0, False, False
                self.refresh_queue()
                self.load_cover(item)
                self.render_player()
                self.status("Demo playback simulation — no audio" if self.demo else "Playing · Space to pause · ←/→ seek · +/− volume")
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
        self.play_index(self.index + 1)

    def action_previous(self):
        self.play_index(max(0, self.index - 1))

    @work(group="player-controls")
    async def action_pause(self):
        if self.stopped and self.current:
            self.play_index(self.index)
            return
        if self.current:
            self.paused = not self.paused
            await self.control("set_property", "pause", self.paused)
            self.render_player()

    @work(group="player-controls")
    async def action_stop(self):
        await self.control("stop")
        self.stopped, self.paused, self.position = True, True, 0
        self.render_player()

    @work(group="player-controls")
    async def action_seek(self, amount):
        if self.current:
            self.position = min(self.current.duration, max(0, self.position + amount))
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
        ended = False
        if self.demo:
            if not self.paused:
                self.position += 1
            ended = self.position >= self.current.duration
        else:
            position = await self.control("get_property", "time-pos")
            if position is not None:
                self.position = position
            ended = await self.control("get_property", "eof-reached") is True
        self.render_player()
        if ended and not self.paused:
            if self.index + 1 < len(self.queue):
                self.action_next()
            else:
                self.paused = True
                self.status("Queue finished. Select another track to play.")
                self.render_player()

    def render_player(self):
        if not self.query("#now"):
            return
        duration = self.current.duration if self.current else 0
        if self.current:
            self.query_one("#now", Static).update(f"{'Ⅱ' if self.paused else '▶'}  {self.current.title}  —  {self.current.artist}")
        self.query_one("#progress", ProgressBar).update(total=max(1, duration), progress=min(self.position, duration))
        self.query_one("#time", Static).update(f"{clock(self.position)} / {clock(duration)}    ·    Volume {self.volume}%    ·    Queue {max(0, self.index + 1)}/{len(self.queue)}")
        self.mpris.player.publish()

    async def on_unmount(self):
        self.download_cancel.set()
        self.mpris.close()
        await self.player.close()


def main():
    from .cli import main as cli_main

    cli_main()


if __name__ == "__main__":
    main()
