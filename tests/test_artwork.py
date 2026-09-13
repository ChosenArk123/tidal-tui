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
