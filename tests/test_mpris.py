import os

import pytest
from dbus_next.aio import MessageBus

from tidal_tui.app import TidalApp
from tidal_tui.mpris import PATH
from tidal_tui.service import Item


@pytest.mark.skipif(not os.environ.get("DBUS_SESSION_BUS_ADDRESS"), reason="Needs a session bus (dbus-run-session)")
async def test_desktop_metadata_controls_and_cleanup():
    app = TidalApp(demo=True)
    async with app.run_test(size=(120, 35)) as pilot:
        await pilot.pause(.2)
        await app.workers.wait_for_complete()
        app.queue = [Item("a", "First", "Artist", "Album", 120), Item("b", "Second", duration=90)]
        app.play_index(0)
        await app.workers.wait_for_complete()
        assert await app.mpris.start()
        client = await MessageBus().connect()
        try:
            info = await client.introspect(app.mpris.name, PATH)
            proxy = client.get_proxy_object(app.mpris.name, PATH, info)
            root = proxy.get_interface("org.mpris.MediaPlayer2")
            player = proxy.get_interface("org.mpris.MediaPlayer2.Player")
            assert await root.get_desktop_entry() == "tidal-tui"
            assert await player.get_playback_status() == "Playing"
            metadata = await player.get_metadata()
            assert metadata["xesam:title"].value == "First"
            assert metadata["xesam:artist"].value == ["Artist"]
            await player.call_pause()
            await pilot.pause(.1)
            assert app.paused
            await player.call_play()
            await pilot.pause(.1)
            assert not app.paused
            await player.call_next()
            await pilot.pause(.1)
            assert app.current.title == "Second"
            assert not await player.get_can_go_next()
            await player.set_loop_status("Playlist")
            assert app.repeat_mode == "all" and await player.get_can_go_next()
            await player.call_next()
            await pilot.pause(.1)
            assert app.current.title == "First"
            await player.set_shuffle(True)
            assert app.shuffled and await player.get_shuffle()
            await pilot.press("s", "r")
            assert not await player.get_shuffle()
            assert await player.get_loop_status() == "Track"
            await player.set_volume(.42)
            await pilot.pause(.1)
            assert app.volume == 42
            await player.call_stop()
            await pilot.pause(.1)
            assert await player.get_playback_status() == "Stopped"
        finally:
            client.disconnect()
    assert app.mpris.bus is None
