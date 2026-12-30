import asyncio
import shutil
import wave
from math import sin, tau
from struct import pack

import pytest
from rich.cells import cell_len

from tidal_tui.meter import BANDS, SILENCE, Meter, meter_supported
from tidal_tui.player import Player
from tidal_tui.visualizer import MODES, PALETTES, Visuals, demo_levels


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("size", [(1, 1), (17, 3), (72, 6), (133, 37)])
def test_canvas_size_colors_and_motion(mode, size):
    visuals = Visuals()
    visuals.mode = mode
    width, height = size
    for i in range(4):
        visuals.advance(demo_levels(i / 10), i / 10)
    frame = visuals.render(width, height)
    if mode == "Off":
        assert not frame
        return
    assert len(frame) == height
    assert all(cell_len(line.text) == width for line in frame)
    if height >= 6:
        assert any(line.text.strip() for line in frame)
        visuals.palette = list(PALETTES)[1]
        assert frame != visuals.render(width, height)
        visuals.advance(demo_levels(0.8), 0.8)
        assert [line.text for line in frame] != [line.text for line in visuals.render(width, height)]


def test_meter_history_decays_and_resets():
    visuals = Visuals()
    visuals.advance((1.0,) * BANDS, 2)
    visuals.advance(SILENCE, 2.1)
    assert 0 < visuals.levels[0] < visuals.peaks[0] < 1
    for i in range(200):
        visuals.advance(SILENCE, 2.2 + i / 18)
    assert visuals.levels == visuals.peaks == SILENCE
    assert len(visuals.history) == 100
    visuals.reset()
    assert not visuals.history and visuals.time == 0


async def test_meter_uses_playback_clock_and_drops_malformed_or_stale_frames():
    meter = Meter()

    async def feed(*frames):
        reader = asyncio.StreamReader()
        reader.feed_data(b"garbage\nframe:0 pts_time:invalid\nlavfi.astats.1.RMS_level=oops\n")
        for timestamp, db in frames:
            reader.feed_data(f"frame:10 pts:42 pts_time:{timestamp}\n".encode())
            for i in range(BANDS):
                reader.feed_data(f"lavfi.astats.{i + 1}.RMS_level={db}\n".encode())
        reader.feed_eof()
        await meter.read(reader)

    await feed((0, "-inf"), (0.1, -30), (0.2, -1), (0.3, "nan"))
    assert len(meter.frames) == 4
    assert meter.at(0) == meter.at(0.3) == meter.at(20) == SILENCE
    assert 0.5 < meter.at(0.11)[0] < 0.8
    assert meter.at(0.21) == (1.0,) * BANDS
    await feed((0.01, -45))
    assert len(meter.frames) == 1


def write_tone(path, frequency):
    rate = 44100
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        second = b"".join(pack("<h", round(10000 * sin(tau * frequency * i / rate))) * 2 for i in range(rate))
        output.writeframes(second * 8)


@pytest.mark.skipif(not shutil.which("mpv"), reason="mpv not installed")
async def test_real_mpv_meter_is_frequency_selective_and_survives_presets(tmp_path, monkeypatch):
    if not meter_supported():
        pytest.skip("mpv build does not provide the analysis filters")
    original_spawn = asyncio.create_subprocess_exec

    async def silent(*args, **kwargs):
        return await original_spawn(*args, "--ao=null", **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", silent)
    player = Player()

    async def next_frame():
        async with asyncio.timeout(4):
            while len(player.meter.frames) < 3:
                await asyncio.sleep(0.03)
        return player.meter.frames[-1][1]

    low = tmp_path / "low.wav"
    high = tmp_path / "high.wav"
    write_tone(low, 100)
    write_tone(high, 6000)
    try:
        await player.play(str(low))
        levels = await next_frame()
        assert max(levels[:5]) > 0.4 and max(levels[10:]) < 0.05
        params = await player.command("get_property", "audio-out-params")
        assert params["samplerate"] == 44100 and params["channel-count"] == 2
        await player.play(str(high))
        levels = await next_frame()
        assert max(levels[10:]) > 0.4 and max(levels[:5]) < 0.05
        for mode in ("cinematic", "background_noise", "standard"):
            await player.set_audio_mode(mode)
            player.meter.clear()
            assert max((await next_frame())[10:]) > 0.3
        await player.set_meter(False)
        assert await player.command("get_property", "af") == []
        await player.set_meter(True)
        assert max((await next_frame())[10:]) > 0.4
        await player.command("seek", 5, "absolute")
        async with asyncio.timeout(3):
            while max(player.meter.at(5)) == 0:
                await asyncio.sleep(0.03)
    finally:
        await player.close()
    assert not player.meter.frames
    assert player._reader is None


@pytest.mark.skipif(not shutil.which("mpv"), reason="mpv not installed")
async def test_missing_audio_filters_leave_player_usable(monkeypatch):
    monkeypatch.setattr("tidal_tui.player.meter_supported", lambda: False)
    player = Player()
    try:
        await player.start()
        assert not player.meter_available
        assert await player.command("get_property", "af") == []
    finally:
        await player.close()
