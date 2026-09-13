import asyncio
import shutil
import wave

import pytest

from textual.widgets import Button, DataTable, Input, Static

from tidal_tui.app import TidalApp
from tidal_tui.service import Service, Item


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
