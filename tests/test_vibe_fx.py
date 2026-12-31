import shutil

import pytest
from textual.widgets import Button, Input, Static

from tidal_tui.app import TidalApp
from tidal_tui.fx import FX_MODES, render_fx, render_mini_meter, render_wordmark
from tidal_tui.lyrics import active_lyric_index, demo_lyrics_for, parse_lyrics, render_lyrics
from tidal_tui.player import Player
from tidal_tui.service import Item
from tidal_tui.themes import BUILTIN_THEMES, MIDNIGHT, _contrast_ratio, party_palette_at
from tidal_tui.vibe import ALL_BADGES, SessionStats, format_track_dna


async def settle(pilot):
    await pilot.pause(0.15)
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


def test_fx_renderers_all_modes_and_edge_sizes():
    for mode in FX_MODES:
        for size in ((6, 2), (28, 5), (80, 24)):
            w, h = size
            out = render_fx(
                mode,
                width=w,
                height=h,
                t=2.3,
                playing=True,
                palette=MIDNIGHT,
                seed="track-1",
                bpm=120,
                speed=1.22,
                volume=80,
            )
            if mode == "off":
                assert out.plain == ""
            else:
                assert out.plain.strip() != ""
            paused = render_fx(mode, width=w, height=h, t=2.3, playing=False, palette=MIDNIGHT)
            if mode != "off":
                assert isinstance(paused.plain, str)

    wm_play = render_wordmark(1.5, playing=True, palette=MIDNIGHT, demo=True, party=True)
    assert "T I D A L" in wm_play.plain
    assert "DEMO" in wm_play.plain
    assert "PARTY" in wm_play.plain

    assert "■" in render_mini_meter(1.0, playing=False, paused=False, stopped=True, palette=MIDNIGHT).plain
    assert "Ⅱ" in render_mini_meter(1.0, playing=False, paused=True, stopped=False, palette=MIDNIGHT).plain
    live = render_mini_meter(1.0, playing=True, paused=False, stopped=False, palette=MIDNIGHT, speed=1.2).plain
    assert len(live.strip()) == 3


def test_lyrics_parsing_sync_and_render():
    lrc = (
        "[00:10.50]Second line\n"
        "[00:02.00][00:20.000]Repeated line\n"
        "[00:05]First middle\n"
    )
    data = parse_lyrics(subtitles=lrc)
    assert data.synced
    assert [line.text for line in data.lines] == [
        "Repeated line",
        "First middle",
        "Second line",
        "Repeated line",
    ]
    assert active_lyric_index(data, 0.5) == -1
    assert active_lyric_index(data, 2.0) == 0
    assert active_lyric_index(data, 12.0) == 2

    rendered = render_lyrics(data, 5.2, MIDNIGHT, height=8, width=32)
    assert "▸ First middle" in rendered.plain

    plain_data = parse_lyrics(plain_text="Line one\n\nLine two\n")
    assert not plain_data.synced
    assert len(plain_data.lines) == 2
    assert "Line one" in render_lyrics(plain_data, 0.0, MIDNIGHT, title="Song").plain

    empty = parse_lyrics("", "")
    assert "No lyrics available" in render_lyrics(empty, 0.0, MIDNIGHT).plain

    demo_sub, _ = demo_lyrics_for(Item("0", "Weightless"))
    assert parse_lyrics(demo_sub).synced


def test_session_stats_badges_and_track_dna():
    stats = SessionStats()
    item = Item("1", "Open Eye Signal", "Jon Hopkins", "Immunity", 473, release_date="2013-06-03", bpm=125, key="Fm", audio_quality="HI_RES_LOSSLESS")
    assert format_track_dna(item, liked=True) == "♥  ·  HI-RES  ·  125 BPM  ·  Fm  ·  2013"

    first = stats.record_play(item)
    assert [b.id for b in first] == ["first_spin"]
    assert stats.record_play(item) == []
    third = stats.record_play(Item("2", "A Walk", "Tycho"))
    assert [b.id for b in third] == ["on_a_roll"]
    assert stats.top_artist() == ("Jon Hopkins", 2)

    assert "reverb_dreamer" in [b.id for b in stats.record_mode("slowed_reverb")]
    assert "hyperdrive" in [b.id for b in stats.record_speed(1.3)]
    assert "spatial_8d" in [b.id for b in stats.record_mode("spatial_8d")]
    assert "shower_singer" in [b.id for b in stats.record_lyrics()]
    assert "radio_surfer" in [b.id for b in stats.record_radio()]
    assert "feeling_lucky" in [b.id for b in stats.record_roulette()]
    assert "loop_architect" in [b.id for b in stats.record_loop()]
    assert "party_animal" in [b.id for b in stats.record_party()]
    assert "taste_maker" in [b.id for b in stats.record_heart()]
    stats.record_theme("a")
    stats.record_theme("b")
    assert "chameleon" in [b.id for b in stats.record_theme("c")]
    assert len(stats.unlocked) == len(ALL_BADGES)


def test_new_themes_and_party_palette_contrast():
    for name in ("vaporwave", "synthwave", "matcha"):
        assert name in BUILTIN_THEMES
        pal = BUILTIN_THEMES[name]
        assert _contrast_ratio(pal.ink, pal.base) >= 10.0
        assert _contrast_ratio(pal.accent, pal.panel) >= 4.5
    assert list(BUILTIN_THEMES)[0] == "midnight"

    for phase in (0.0, 0.25, 0.5, 0.75, 0.99):
        pal = party_palette_at(phase)
        assert _contrast_ratio(pal.ink, pal.base) >= 10.0
        assert _contrast_ratio(pal.accent, pal.panel) >= 4.5


@pytest.mark.skipif(not shutil.which("mpv"), reason="mpv not installed")
async def test_player_new_dsp_modes_and_speed():
    player = Player()
    try:
        for mode in ("slowed_reverb", "nightcore", "spatial_8d", "standard"):
            await player.set_audio_mode(mode)
            assert player.audio_mode == mode
            expected_speed, expected_pc = Player.AUDIO_MODE_PRESETS[mode]
            assert player.speed == pytest.approx(expected_speed)
            assert player.pitch_correction is expected_pc
        await player.set_speed(1.5)
        assert player.speed == pytest.approx(1.5)
        await player.set_speed(9.0)
        assert player.speed == pytest.approx(2.0)
        await player.set_speed(0.1)
        assert player.speed == pytest.approx(0.5)
    finally:
        await player.close()


async def test_tui_dynamic_features_end_to_end():
    app = TidalApp(demo=True)
    async with app.run_test(size=(120, 38)) as pilot:
        await settle(pilot)
        # Start playing first track.
        await pilot.press("enter")
        await settle(pilot)
        assert app.current.title == "Weightless"
        assert "LOSSLESS" in str(app.query_one("#track-badges", Static).content) or "FLAC" in str(app.query_one("#track-badges", Static).content)

        # Cycle FX modes with 'v'.
        initial_fx = app.fx_mode
        await pilot.press("v")
        await settle(pilot)
        assert app.fx_mode != initial_fx

        # Fullscreen FX stage with Shift+V.
        await pilot.press("V")
        await settle(pilot)
        assert app.fullscreen and app.fullscreen_stage == "fx"
        assert app.query_one("#fullscreen-fx").display

        # Toggle lyrics inside fullscreen with 'w'.
        await pilot.press("w")
        await settle(pilot)
        assert app.fullscreen_stage == "lyrics"
        assert app.query_one("#fullscreen-lyrics").display
        assert "Slow tide" in str(app.query_one("#fullscreen-lyrics-text", Static).content)

        # Exit fullscreen with escape and open sidebar lyrics with 'w'.
        await pilot.press("escape", "w")
        await settle(pilot)
        assert not app.fullscreen and app.lyrics_open
        assert app.query_one("#lyrics-panel").display
        await pilot.press("w")
        await settle(pilot)
        assert not app.lyrics_open

        # DSP modes and speed dial.
        await pilot.press("4")
        await settle(pilot)
        assert app.audio_mode == "slowed_reverb" and app.playback_speed == pytest.approx(0.84)
        await pilot.press("5")
        await settle(pilot)
        assert app.audio_mode == "nightcore" and app.playback_speed == pytest.approx(1.22)
        await pilot.press("6")
        await settle(pilot)
        assert app.audio_mode == "spatial_8d" and app.playback_speed == pytest.approx(1.0)
        await pilot.press("right_square_bracket", "right_square_bracket")
        await settle(pilot)
        assert app.playback_speed == pytest.approx(1.1)
        await pilot.press("backslash")
        await settle(pilot)
        assert app.playback_speed == pytest.approx(1.0)

        # Heart toggle.
        was_liked = app.current.id in app.favorite_ids
        await pilot.press("h")
        await settle(pilot)
        assert (app.current.id in app.favorite_ids) is (not was_liked)

        # A-B Loop: set A, advance, set B, clear.
        app.position = 5.0
        await pilot.press("c")
        assert app.loop_a is not None and app.loop_b is None
        app.position = 20.0
        await pilot.press("c")
        assert app.loop_b is not None and app.loop_b > app.loop_a
        await pilot.press("c")
        assert app.loop_a is None and app.loop_b is None

        # Sleep timer cycles through options.
        await pilot.press("z")
        assert app.sleep_option == 15
        assert "15m" in str(app.query_one("#sleep_timer", Button).label)

        # Party Mode toggles on and off cleanly.
        orig_theme = app.theme_name
        await pilot.press("P")
        await settle(pilot)
        assert app.party_mode and app.theme == "party"
        await pilot.press("P")
        await settle(pilot)
        assert not app.party_mode and app.theme == orig_theme

        # Track Radio.
        await pilot.press("g")
        await settle(pilot)
        assert "RADIO" in str(app.query_one("#heading", Static).content)

        # Vibe Roulette.
        await pilot.press("x")
        await settle(pilot)
        assert app.session_stats.roulettes_spun >= 1

        # Session Vibe modal opens & closes.
        await pilot.press("i")
        await settle(pilot)
        assert app.screen.query_one("#stats-sheet")
        await pilot.press("escape")
        await settle(pilot)

        # Typing new shortcut chars into search Input does NOT trigger actions.
        before_mode = app.audio_mode
        before_fx = app.fx_mode
        await pilot.press("slash", *"456[]\\vwghxcziP")
        await settle(pilot)
        assert app.query_one(Input).value == "456[]\\vwghxcziP"
        assert app.audio_mode == before_mode
        assert app.fx_mode == before_fx


async def test_performance_table_updates_and_idle_animation(monkeypatch):
    from tidal_tui.themes import BUILTIN_THEMES

    app = TidalApp(demo=True)
    async with app.run_test(size=(120, 36)) as pilot:
        await settle(pilot)
        table = app.query_one("#tracks")
        await pilot.press("down", "down")
        assert table.cursor_row == 2

        # TrackTable.set_palette must NOT call populate() / rebuild rows.
        populate_calls = 0
        orig_populate = table.populate

        def spy_populate(*args, **kwargs):
            nonlocal populate_calls
            populate_calls += 1
            return orig_populate(*args, **kwargs)

        monkeypatch.setattr(table, "populate", spy_populate)
        table.set_palette(BUILTIN_THEMES["sunset"])
        assert populate_calls == 0
        assert table.cursor_row == 2
        assert table.row_count == 6

        # TrackTable.set_favorites must only call update_cell for changed rows.
        cell_updates = []
        orig_update_cell = table.update_cell

        def spy_update_cell(row_key, col_key, value, *args, **kwargs):
            cell_updates.append((row_key, col_key))
            return orig_update_cell(row_key, col_key, value, *args, **kwargs)

        monkeypatch.setattr(table, "update_cell", spy_update_cell)
        table.set_favorites(table.favorite_ids | {"1"})
        assert len(cell_updates) == 1
        assert cell_updates[0][0] == "1"

        # When idle/paused, _animate_frame renders once to settle and then short-circuits.
        app._anim_was_active = True
        app._animate_frame()
        assert app._anim_was_active is False
        pill_calls = 0
        orig_pill_update = app._w_vibe_pill.update

        def spy_pill(*args, **kwargs):
            nonlocal pill_calls
            pill_calls += 1
            return orig_pill_update(*args, **kwargs)

        monkeypatch.setattr(app._w_vibe_pill, "update", spy_pill)
        app._animate_frame()
        app._animate_frame()
        assert pill_calls == 0

