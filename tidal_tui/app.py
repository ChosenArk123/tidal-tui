import argparse
import asyncio

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Footer, Input, Label, ProgressBar, Static

from textual_image.widget import Image as CoverImage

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
    #sidebar { width: 23; padding: 1; border-right: solid #29343e; }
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

    def __init__(self, demo=False, service=None):
        super().__init__()
        self.service = service or Service(demo)
        self.demo = self.service.demo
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

    @work
    async def fetch_view(self, generation, view, query, item):
        self.status("Loading…")
        try:
            items = await self.api(self.service.browse, view, query, item)
            if generation == self.view_generation:
                self.show_items(items, item.title if item else view.upper())
        except Exception as error:
            if generation == self.view_generation:
                self.status(str(error) if isinstance(error, RuntimeError) else "TIDAL request failed. Check your connection and login, then retry.")

    def show_items(self, items, heading):
        self.items = list(items)
        self.query_one("#heading", Static).update(Text(heading))
        table = self.query_one(DataTable)
        table.clear()
        for i, item in enumerate(self.items):
            table.add_row(str(i + 1), Text(item.title), Text(item.artist), Text(item.album),
                          clock(item.duration) if item.kind == "track" else "—", key=str(i))
        if not self.fullscreen:
            table.focus()
        self.status(f"{len(items)} items · Enter to play/open · A to add to queue" if items else "No results. Try a search or another collection.")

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
        self.show_items(self.queue, "PLAYBACK QUEUE")

    def action_enqueue(self):
        if self.fullscreen:
            return
        row = self.query_one(DataTable).cursor_row
        if row < len(self.items) and self.items[row].kind == "track":
            self.queue.append(self.items[row])
            self.refresh_queue()
            self.mpris.player.publish()
            self.status(f"Added {self.items[row].title} · {len(self.queue)} tracks in queue")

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
        self.mpris.close()
        await self.player.close()


def main():
    parser = argparse.ArgumentParser(description="TIDAL terminal player for Linux")
    parser.add_argument("--demo", action="store_true", help="Explore offline with simulated playback")
    args = parser.parse_args()
    TidalApp(demo=args.demo).run()


if __name__ == "__main__":
    main()
