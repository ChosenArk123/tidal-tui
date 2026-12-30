import asyncio
import shutil
import wave

import pytest
from textual.widgets import Button, DataTable, Input, Static

from tidal_tui.app import TidalApp
from tidal_tui.service import Item, Service


async def settle(pilot):
    await pilot.pause(.15)
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


async def test_search_queue_and_playback():
    app = TidalApp(demo=True)
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        assert app.query_one(DataTable).row_count == 6
        await pilot.press("enter")
        await settle(pilot)
        assert app.current.title == "Weightless"
        assert len(app.queue) == 6
        await pilot.press("space")
        assert app.paused
        await pilot.press("n")
        await settle(pilot)
        assert app.current.title == "Open Eye Signal"
        await pilot.press("slash")
        assert app.query_one(Input).has_focus
        await pilot.press(*"tycho", "enter")
        await settle(pilot)
        assert len(app.items) == 1
        assert app.items[0].title == "A Walk"
        await pilot.press("a")
        assert len(app.queue) == 7
        await pilot.press("e")
        assert app.query_one(DataTable).row_count == 7
        await pilot.press("p")
        await settle(pilot)
        assert app.items[0].kind == "playlist"
        await pilot.press("enter")
        await settle(pilot)
        assert len(app.items) == 6


async def test_buttons_narrow_layout_and_queue_end():
    app = TidalApp(demo=True)
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        await pilot.click("#playlists")
        await settle(pilot)
        assert app.items[0].kind == "playlist"
        await pilot.resize_terminal(65, 24)
        assert app.has_class("compact")
        app.action_favorites()
        await settle(pilot)
        app.queue = [app.items[0]]
        app.play_index(0)
        await settle(pilot)
        app.position = app.current.duration
        await app.tick()
        assert app.paused
        assert "Queue finished" in str(app.query_one("#status", Static).content)
        await pilot.press("space")
        await settle(pilot)
        assert not app.paused and app.position < 2


async def test_failed_request_keeps_app_alive():
    app = TidalApp(demo=True)
    async with app.run_test() as pilot:
        await settle(pilot)
        def fail(*args):
            raise ConnectionError("private request details")
        app.service.browse = fail
        app.action_favorites()
        await settle(pilot)
        status = str(app.query_one("#status", Static).content)
        assert "request failed" in status
        assert "private" not in status


class AccountService:
    demo = False
    ready = True

    def restore(self):
        return self.ready

    def login(self, display):
        self.ready = True

    def browse(self, view, query="", item=None):
        if view == "playlists":
            return [Item("p1", "First playlist", kind="playlist"),
                    Item("p2", "Second playlist", kind="playlist")]
        if view == "playlist":
            return [Item(item.id, item.title + " track", duration=120)]
        return Service(demo=True).browse(view, query, item)

    def stream(self, item):
        return item.id


class StalledPlayer:
    def __init__(self):
        self.polling = asyncio.Event()
        self.release = asyncio.Event()
        self.played = []

    async def play(self, url):
        self.played.append(url)

    async def command(self, *args):
        self.polling.set()
        await self.release.wait()
        return 5 if args[-1] == "time-pos" else False

    async def close(self):
        self.release.set()


async def test_failed_selection_keeps_playing_track_and_shuffled_order():
    def fail(item):
        raise RuntimeError("Track unavailable")

    app = TidalApp(service=AccountService())
    app.player = StalledPlayer()
    app.player.release.set()
    async with app.run_test() as pilot:
        await settle(pilot)
        await pilot.press("down", "down", "enter", "s")
        await settle(pilot)
        queue = app.queue.copy()
        order = app.queue_order.copy()
        app.service.stream = fail
        await pilot.press("slash", *"Kerala", "enter")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        assert "Track unavailable" in str(app.query_one("#status").content)
        assert app.queue == queue and app.queue_order == order
        assert app.current is app.queue[app.index] and app.index == 2
        await pilot.press("s")
        assert app.current is app.queue[app.index] and not app.shuffled


async def test_navigation_and_second_song_while_mpv_poll_is_stalled():
    app = TidalApp(service=AccountService())
    app.player = player = StalledPlayer()
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        assert not app.query_one("#login", Button).display
        assert app.check_action("login", ()) is None
        await pilot.press("enter")
        await settle(pilot)
        app.schedule_poll()
        await asyncio.wait_for(player.polling.wait(), 1)
        # Don't wait for all workers: the polling worker intentionally stays hung.
        await asyncio.wait_for(pilot.press("down", "enter"), 2)
        await pilot.pause(.1)
        assert player.played == ["0", "1"]
        await asyncio.wait_for(pilot.click("#playlists"), 2)
        await pilot.pause(.2)
        assert len(app.items) == 2
        await pilot.press("enter")
        await pilot.pause(.2)
        assert app.items[0].id == "p1"
        await pilot.press("p")
        await pilot.pause(.2)
        await pilot.press("down", "enter")
        await pilot.pause(.2)
        assert app.items[0].id == "p2"
        await pilot.press("slash", *"tycho", "enter")
        await pilot.pause(.2)
        assert app.items[0].title == "A Walk"
        player.release.set()


async def test_login_controls_hide_after_new_login():
    service = AccountService()
    service.ready = False
    app = TidalApp(service=service)
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        assert app.query_one("#login", Button).display
        await pilot.click("#login")
        await settle(pilot)
        assert not app.query_one("#login", Button).display
        assert not app.query_one("#account-label").display


@pytest.mark.skipif(not shutil.which("mpv"), reason="mpv not installed")
async def test_real_playback_progress_replacement_and_browsing(tmp_path, monkeypatch):
    audio = tmp_path / "silence.wav"
    with wave.open(str(audio), "wb") as file:
        file.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        file.writeframes(b"\x00\x00" * 8000 * 30)
    spawn = asyncio.create_subprocess_exec

    async def silent_mpv(*args, **kwargs):
        return await spawn(*args, "--ao=null", **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", silent_mpv)
    service = AccountService()
    service.stream = lambda item: str(audio)
    app = TidalApp(service=service)
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        await pilot.pause(1.2)
        assert app.position > 0
        await pilot.press("down", "enter")
        await settle(pilot)
        assert app.current.title == "Open Eye Signal"
        await pilot.click("#playlists")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        assert app.items[0].id == "p1"
        await pilot.press("slash", *"tycho", "enter")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        assert app.current.title == "A Walk"
    assert app.player.process.returncode is not None


async def test_fullscreen_art_queue_and_resize(monkeypatch):
    from PIL import Image
    from rich.text import Text
    from textual_image.widget import Image as CoverImage

    monkeypatch.setattr("tidal_tui.app.fetch_cover_image", lambda url: Image.new("RGB", (640, 640), "red"))
    monkeypatch.setattr("tidal_tui.app.fetch_cover", lambda url: Text("cover"))
    app = TidalApp(demo=True)
    async with app.run_test(size=(140, 48)) as pilot:
        await settle(pilot)
        app.items[0].cover_url = "https://example.test/cover.jpg"
        await pilot.press("enter")
        await settle(pilot)
        await pilot.press("f11")
        await settle(pilot)
        queue = app.query_one("#fullscreen-queue", DataTable)
        cover = app.query_one("#large-cover", CoverImage)
        stage = app.query_one("#cover-stage")
        assert app.fullscreen and queue.has_focus
        assert queue.row_count == len(app.queue)
        assert cover.image.size == (640, 640)
        assert cover.region.width > 28
        assert cover.region.x >= queue.region.right
        assert abs(cover.region.center[0] - stage.region.center[0]) <= 1
        assert abs(cover.region.center[1] - stage.region.center[1]) <= 1
        await pilot.resize_terminal(65, 24)
        await settle(pilot)
        assert cover.region.right <= stage.region.right
        assert cover.region.bottom <= stage.region.bottom
        await pilot.press("down", "enter")
        await settle(pilot)
        assert app.index == 1 and len(app.queue) == 6
        assert not cover.display
        assert "No cover" in str(app.query_one("#cover-message", Static).content)
        await pilot.press("escape")
        assert not app.fullscreen
        assert app.query_one("#tracks", DataTable).has_focus


async def test_ctrl_f_toggles_fullscreen_and_footer_lists_it():
    app = TidalApp(demo=True)
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        fullscreen_binding = app.screen.active_bindings["f11"][1]
        assert fullscreen_binding.show
        assert app.get_key_display(fullscreen_binding) == "F11 / Ctrl+F"
        await pilot.press("ctrl+f")
        assert app.fullscreen
        await pilot.press("ctrl+f")
        assert not app.fullscreen


async def test_artist_search_opens_tracks_and_title_search_plays():
    app = TidalApp(demo=True)
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        await pilot.press("slash", *"@a Tycho", "enter")
        await settle(pilot)
        assert app.items[0].kind == "artist"
        await pilot.press("enter")
        await settle(pilot)
        assert [item.title for item in app.items] == ["A Walk"]
        await pilot.press("enter")
        await settle(pilot)
        assert app.current.title == "A Walk"
        app.query_one(Input).value = "@t Weightless"
        await pilot.press("slash", "enter")
        await settle(pilot)
        assert [item.title for item in app.items] == ["Weightless"]
        await pilot.press("enter")
        await settle(pilot)
        assert app.current.title == "Weightless"


async def test_album_search_opens_album_tracks():
    app = TidalApp(demo=True)
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        await pilot.press("slash", *"@al Dive", "enter")
        await settle(pilot)
        assert app.items[0].kind == "album"
        assert app.items[0].title == "Dive"
        await pilot.press("enter")
        await settle(pilot)
        assert [item.title for item in app.items] == ["A Walk"]


async def test_tui_download_track_playlist_all_and_layout_toggle(tmp_path, monkeypatch):
    from tests.test_downloads import FakeSession, make_minimal_flac
    from tidal_tui.downloads import DownloadConfig, load_download_config
    from tidal_tui.service import FlacStream

    flac_bytes = make_minimal_flac()
    fake_session = FakeSession({
        "https://cdn.example.test/0.flac": flac_bytes,
        "https://cdn.example.test/p1.flac": flac_bytes,
        "https://cdn.example.test/p2.flac": flac_bytes,
    })
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr("tidal_tui.app.save_download_config", lambda cfg: __import__("tidal_tui.downloads", fromlist=["save_download_config"]).save_download_config(cfg, path=cfg_file))

    class DownloadService(AccountService):
        def browse(self, view, query="", item=None):
            if view == "playlists":
                return [Item("p1", "First playlist", kind="playlist"),
                        Item("p2", "Second playlist", kind="playlist")]
            if view == "playlist":
                return [Item(item.id, item.title + " track", "Tester", "Test Album", duration=120, track_number=1)]
            return Service(demo=True).browse(view, query, item)

        def flac_stream(self, item, quality="hi_res", allow_mpd=True):
            return FlacStream(
                kind="bts",
                urls=[f"https://cdn.example.test/{item.id}.flac"],
                codec="FLAC",
                audio_quality="LOSSLESS",
            )

    cfg = DownloadConfig(tmp_path / "FLACs", layout="folders", embed_cover=False)
    app = TidalApp(service=DownloadService(), download_config=cfg)
    app.downloader.session = fake_session
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        # Single track download from favorites
        await pilot.press("d")
        await settle(pilot)
        assert (tmp_path / "FLACs" / "Favorites" / "Marconi Union - Weightless.flac").exists()

        # Toggle layout with 'o' and verify persistence
        await pilot.press("o")
        await settle(pilot)
        assert app.download_config.layout == "library"
        assert load_download_config(path=cfg_file).layout == "library"
        assert "Library" in str(app.query_one("#cycle_layout", Button).label)

        # Download a playlist row with 'd' under library layout
        await pilot.press("p")
        await settle(pilot)
        await pilot.press("d")
        await settle(pilot)
        assert (tmp_path / "FLACs" / "Library" / "Tester" / "Test Album" / "01 - First playlist track.flac").exists()
        assert (tmp_path / "FLACs" / "Playlists" / "First playlist.m3u8").exists()

        # Shift+D downloads all playlists from playlists view
        await pilot.press("D")
        await settle(pilot)
        assert (tmp_path / "FLACs" / "Playlists" / "Second playlist.m3u8").exists()


async def test_tui_demo_download_guard_and_search_input_ignores_download_keys(tmp_path):
    from tidal_tui.downloads import DownloadConfig

    cfg = DownloadConfig(tmp_path / "FLACs", layout="folders")
    app = TidalApp(demo=True, download_config=cfg)
    async with app.run_test(size=(110, 32)) as pilot:
        await settle(pilot)
        await pilot.press("d")
        await settle(pilot)
        assert "demo mode" in str(app.query_one("#status", Static).content).lower()

        await pilot.press("slash", *"dDo")
        await settle(pilot)
        assert app.query_one(Input).value == "dDo"
        assert app.download_config.layout == "folders"
        assert not app.download_jobs


async def test_fullscreen_visualizer_controls_resize_and_restore():
    from tidal_tui.visualizer import MODES

    app = TidalApp(demo=True)
    async with app.run_test(size=(120, 36)) as pilot:
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        small = app.query_one("#visualizer")
        canvas = app.query_one("#visual-stage")
        assert small.display and small.lines
        first = app.visuals.levels
        await pilot.pause(0.15)
        assert first != app.visuals.levels
        await pilot.press("V")
        await pilot.pause()
        assert app.immersive and canvas.size == app.size
        assert not small.display
        assert not app.query_one("#player").display
        assert not app.query_one("#body").display
        await pilot.press("space")
        frozen = app.visuals.levels
        await pilot.pause(.18)
        assert app.paused and app.visuals.levels == frozen
        previous_palette = app.visuals.palette
        await pilot.press("c", "i")
        assert app.visuals.palette != previous_palette
        assert "Weightless" in str(app.query_one("#visual-info", Static).content)
        assert canvas.size.height == app.size.height - 1
        await pilot.press("i")
        for mode in MODES[1:-1] + MODES[:1]:
            await pilot.press("v")
            assert app.visuals.mode == mode and canvas.size == app.size
        await pilot.resize_terminal(49, 16)
        await pilot.pause(.1)
        assert canvas.size == app.size and len(canvas.lines) == 16
        await pilot.press("space", "n")
        await settle(pilot)
        assert app.index == 1 and app.immersive and not app.paused
        await pilot.press("escape")
        assert not app.immersive and app.query_one("#tracks").has_focus
        await pilot.press("f11", "down")
        queue = app.query_one("#fullscreen-queue")
        previous_row = queue.cursor_row
        await pilot.press("f10")
        assert app.immersive and not queue.is_on_screen
        await pilot.press("escape")
        assert app.fullscreen and not app.immersive and queue.has_focus
        assert queue.cursor_row == previous_row
        await pilot.press("escape")
        assert not app.fullscreen
        for _ in MODES[:-1]:
            await pilot.press("v")
        assert app.visuals.mode == "Off" and not small.display
        await pilot.press("V")
        assert app.immersive and app.visuals.mode == MODES[0]


async def test_fullscreen_start_stop_and_download_progress():
    app = TidalApp(demo=True)
    async with app.run_test(size=(92, 24)) as pilot:
        await settle(pilot)
        await pilot.press("down", "V", "space")
        await settle(pilot)
        assert app.current is app.items[1]
        app.show_transfer("Preparing")
        await pilot.pause()
        assert app.stage_canvas.size == app.size
        assert not app.query_one("#transfer").display
        app.action_stop()
        await settle(pilot)
        assert app.stopped and all(not line.text.strip() for line in app.stage_canvas.lines)
        await pilot.press("escape")
        assert app.query_one("#transfer").display
        assert app.query_one("#tracks").playing is None


async def test_visualizer_shortcuts_and_help_do_not_interfere_with_search():
    app = TidalApp(demo=True)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        await pilot.press("slash", *"vVcirs?")
        assert app.query_one(Input).value == "vVcirs?"
        assert not app.immersive and app.visuals.mode == "Spectrum"
        assert not app.shuffled and app.repeat_mode == "off"
        await pilot.press("escape", "enter", "V", "question_mark")
        assert app.screen.query_one("#key-sheet")
        await pilot.press("escape")
        assert app.immersive
        await pilot.press("f10")
        assert app.query_one("#tracks").has_focus


async def test_shuffle_preserves_current_and_repeat_behaviors(monkeypatch):
    app = TidalApp(demo=True)
    monkeypatch.setattr("tidal_tui.app.random.shuffle", lambda order: order.reverse())
    async with app.run_test() as pilot:
        await settle(pilot)
        await pilot.press("down", "enter")
        original = list(app.queue)
        await pilot.press("s")
        assert app.queue == original[:2] + original[2:][::-1]
        assert app.current == original[1]
        await pilot.press("n", "a", "s")
        assert app.queue == original + [original[1]]
        assert app.index == 5 and app.current == original[5]
        await pilot.press("n", "r")
        assert app.repeat_mode == "all"
        app.position = app.current.duration
        await app.tick()
        await settle(pilot)
        assert app.index == 0 and not app.paused
        await pilot.press("r")
        app.position = app.current.duration
        await app.tick()
        await settle(pilot)
        assert app.repeat_mode == "one" and app.index == 0 and app.position < 2
        await pilot.press("n", "r")
        assert app.index == 1 and app.repeat_mode == "off"


async def test_table_keeps_selection_and_fits_on_resize():
    app = TidalApp(demo=True)
    async with app.run_test(size=(160, 48)) as pilot:
        await settle(pilot)
        table = app.query_one("#tracks")
        await pilot.press("down", "down", "down")
        for size in ((80, 24), (49, 18), (30, 18), (110, 32), (166, 46)):
            await pilot.resize_terminal(*size)
            await pilot.pause(.15)
            assert table.cursor_row == 3
            assert table.virtual_size.width <= table.size.width
            assert not table.show_horizontal_scrollbar
        await pilot.press("enter")
        assert app.current.title == "Kerala"


async def test_cancel_in_flight_then_queue_again_and_switch_layout(tmp_path, monkeypatch):
    import threading

    from tests.test_downloads import FakeSession, make_minimal_flac
    from tidal_tui.downloads import DownloadConfig
    from tidal_tui.service import FlacStream

    entered = threading.Event()
    release = threading.Event()

    def stall_first(url):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)

    class Downloads(AccountService):
        def flac_stream(self, item, **kwargs):
            return FlacStream("bts", [f"https://cdn.example.test/{item.id}"], "FLAC", "LOSSLESS")

    monkeypatch.setattr("tidal_tui.app.save_download_config", lambda cfg: None)
    app = TidalApp(service=Downloads(), download_config=DownloadConfig(tmp_path, embed_cover=False))
    app.downloader.session = FakeSession(
        {f"https://cdn.example.test/{i}": make_minimal_flac() for i in range(2)}, on_get=stall_first
    )
    async with app.run_test(size=(122, 35)) as pilot:
        await settle(pilot)
        await pilot.press("D")
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert app.query_one("#transfer").display
            assert "1/6" in str(app.query_one("#transfer").content)
            # Cancelling while blocked in get() must not lose the next request.
            await pilot.press("ctrl+x", "down", "d", "o")
            assert app.download_config.layout == "library"
        finally:
            release.set()
        await settle(pilot)
        assert not app.query_one("#transfer").display
        assert "1 downloaded" in str(app.query_one("#status").content)
        assert "cancelled" in str(app.query_one("#status").content)
        assert list(tmp_path.rglob("*.flac")) == [tmp_path / "Favorites" / "Jon Hopkins - Open Eye Signal.flac"]
        assert not list(tmp_path.rglob("*.part"))
        await pilot.press("d")
        await settle(pilot)
        assert (tmp_path / "Library/Jon Hopkins/Immunity/Open Eye Signal.flac").exists()


async def test_download_playlist_write_failure_does_not_crash_tui(tmp_path, monkeypatch):
    from tests.test_downloads import FakeSession, make_minimal_flac
    from tidal_tui.downloads import DownloadConfig
    from tidal_tui.service import FlacStream

    def fail(*args, **kwargs):
        raise PermissionError("Playlist folder is read-only")

    monkeypatch.setattr("tidal_tui.downloads.write_m3u8", fail)
    service = AccountService()
    url = "https://cdn.example.test/test.flac"
    service.flac_stream = lambda *a, **kw: FlacStream("bts", [url], "FLAC", "LOSSLESS")
    app = TidalApp(service=service, download_config=DownloadConfig(tmp_path, embed_cover=False))
    app.downloader.session = FakeSession({url: make_minimal_flac()})
    async with app.run_test(size=(116, 32)) as pilot:
        await settle(pilot)
        await pilot.press("D")
        await settle(pilot)
        summary = str(app.query_one("#status").content)
        assert "6 downloaded" in summary
        assert "Playlist update failed" in summary and "read-only" in summary
        await pilot.press("p")
        await settle(pilot)
        assert len(app.items) == 2
