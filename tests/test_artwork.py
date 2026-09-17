from io import BytesIO

from PIL import Image

from tidal_tui.artwork import render_cover


def test_cover_renders_as_true_color_terminal_cells():
    image = Image.new("RGB", (40, 40), "red")
    data = BytesIO()
    image.save(data, format="PNG")
    result = render_cover(data.getvalue())
    assert len(result.plain.splitlines()) == 14
    assert all(len(row) == 28 for row in result.plain.splitlines())
    assert result.spans[0].style.color.get_truecolor() == (255, 0, 0)


def test_full_resolution_cover_is_not_downsampled(monkeypatch):
    from tidal_tui.artwork import fetch_cover_image

    data = BytesIO()
    Image.new("RGB", (640, 640), "red").save(data, format="PNG")
    monkeypatch.setattr("tidal_tui.artwork.fetch_cover_data", lambda url: data.getvalue())
    assert fetch_cover_image("https://example.test/cover").size == (640, 640)
