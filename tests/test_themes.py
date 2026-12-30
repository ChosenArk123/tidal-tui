import json

from PIL import Image, ImageDraw
from textual.widgets import Button, Static

from tidal_tui.app import TidalApp
from tidal_tui.service import Item
from tidal_tui.themes import (
    ADAPTIVE_THEME_NAME,
    BUILTIN_THEMES,
    _contrast_ratio,
    extract_palette_from_image,
    load_all_themes,
    load_custom_themes,
    load_theme_preference,
    palette_from_colors,
    save_theme_preference,
)


def _solid_with_accent(bg, fg):
    img = Image.new("RGB", (64, 64), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, 48, 48], fill=fg)
    return img


def test_extract_palette_from_image_vibrant_and_monochrome():
    # Vibrant red/orange album cover produces readable warm palette.
    warm = _solid_with_accent((20, 10, 10), (245, 75, 45))
    warm_palette = extract_palette_from_image(warm)
    assert warm_palette.name == ADAPTIVE_THEME_NAME
    assert _contrast_ratio(warm_palette.ink, warm_palette.base) >= 10.0
    assert _contrast_ratio(warm_palette.accent, warm_palette.panel) >= 4.5
    # Red channel should dominate the extracted accent.
    r = int(warm_palette.accent[1:3], 16)
    b = int(warm_palette.accent[5:7], 16)
    assert r > b

    # Pure monochrome cover falls back gracefully without crashing.
    mono = Image.new("RGB", (64, 64), (120, 120, 120))
    mono_palette = extract_palette_from_image(mono)
    assert _contrast_ratio(mono_palette.ink, mono_palette.base) >= 10.0
    assert _contrast_ratio(mono_palette.accent, mono_palette.panel) >= 4.5


def test_palette_from_colors_and_custom_themes(tmp_path):
    pal = palette_from_colors(((15, 23, 70), (255, 109, 125), (255, 222, 144)))
    assert _contrast_ratio(pal.ink, pal.base) >= 10.0
    assert _contrast_ratio(pal.accent, pal.panel) >= 4.5

    themes_file = tmp_path / "themes.json"
    themes_file.write_text(
        json.dumps({
            "my-neon": {
                "label": "My Neon",
                "base": "#0d0814",
                "panel": "#150d21",
                "accent": "#ff2e97",
                "accent2": "#00f5d4",
            },
            "adaptive": {"accent": "#000000"},  # ignored: reserved
            "bad": "not a dict",
        }),
        encoding="utf-8",
    )
    custom = load_custom_themes(themes_file)
    assert "my-neon" in custom
    assert "adaptive" not in custom
    assert "bad" not in custom
    assert custom["my-neon"].label == "My Neon"
    assert custom["my-neon"].base == "#0d0814"

    all_themes = load_all_themes(themes_file)
    assert set(BUILTIN_THEMES).issubset(all_themes)
    assert "my-neon" in all_themes


def test_theme_preference_persistence(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"layout": "library"}), encoding="utf-8")
    assert load_theme_preference(cfg) == ADAPTIVE_THEME_NAME
    save_theme_preference("sunset", cfg)
    assert load_theme_preference(cfg) == "sunset"
    # Existing keys are preserved.
    assert json.loads(cfg.read_text(encoding="utf-8"))["layout"] == "library"


async def test_tui_theme_swivel_and_adaptive_update(tmp_path, monkeypatch):
    themes_file = tmp_path / "themes.json"
    themes_file.write_text(
        json.dumps({"cyber": {"label": "Cyber", "accent": "#00f5d4"}}),
        encoding="utf-8",
    )
    cfg_file = tmp_path / "config.json"

    class CoverService:
        demo = True
        ready = True

        def restore(self):
            return True

        def browse(self, view, query="", item=None):
            return [
                Item("1", "Red Track", "Artist A", "Red Album", 180, cover_url="https://example.test/red.jpg"),
                Item("2", "Blue Track", "Artist B", "Blue Album", 200, cover_url="https://example.test/blue.jpg"),
            ]

    red_img = _solid_with_accent((25, 8, 8), (240, 60, 50))
    blue_img = _solid_with_accent((8, 12, 32), (50, 140, 255))

    def fake_fetch_image(url):
        return red_img if "red" in url else blue_img

    monkeypatch.setattr("tidal_tui.app.fetch_cover_image", fake_fetch_image)
    monkeypatch.setattr("tidal_tui.app.fetch_cover", lambda url: "COVER")

    app = TidalApp(service=CoverService(), themes_file=themes_file, config_file=cfg_file)
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause(0.15)
        await app.workers.wait_for_complete()
        assert app.theme_name == ADAPTIVE_THEME_NAME
        assert "cyber" in app.theme_order

        # Play red track -> adaptive theme adapts to red.
        await pilot.press("enter")
        await pilot.pause(0.15)
        await app.workers.wait_for_complete()
        red_accent = app.theme_palette.accent
        assert int(red_accent[1:3], 16) > int(red_accent[5:7], 16)

        # Play blue track -> adaptive theme updates to blue.
        await pilot.press("n")
        await pilot.pause(0.15)
        await app.workers.wait_for_complete()
        blue_accent = app.theme_palette.accent
        assert int(blue_accent[5:7], 16) > int(blue_accent[1:3], 16)
        assert blue_accent != red_accent

        # Swivel forward with 't' -> midnight
        await pilot.press("t")
        await pilot.pause(0.1)
        assert app.theme_name == "midnight"
        assert load_theme_preference(cfg_file) == "midnight"
        assert "Midnight" in str(app.query_one("#next_theme", Button).label)
        assert "Theme: Midnight" in str(app.query_one("#status", Static).content)

        # Swivel backward with 'T' -> back to adaptive (retains blue track palette)
        await pilot.press("T")
        await pilot.pause(0.1)
        assert app.theme_name == ADAPTIVE_THEME_NAME
        assert app.theme_palette.accent == blue_accent
