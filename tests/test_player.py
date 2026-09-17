import shutil

import pytest

from tidal_tui.player import Player


@pytest.mark.skipif(not shutil.which("mpv"), reason="mpv not installed")
async def test_real_mpv_ipc_and_cleanup():
    player = Player()
    try:
        await player.start()
        socket = player.socket
        assert await player.command("get_property", "idle-active") is True
        await player.command("set_property", "volume", 37)
        assert await player.command("get_property", "volume") == 37
        await player.command("set_property", "pause", True)
        assert await player.command("get_property", "pause") is True
        await player.set_audio_mode("background_noise")
        await player.set_audio_mode("standard")
    finally:
        await player.close()
    assert player.process.returncode is not None
    assert not socket.exists()
