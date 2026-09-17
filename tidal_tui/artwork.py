"""True-color album covers that work without graphics protocols."""
from functools import lru_cache
from io import BytesIO

from PIL import Image
import requests
from rich.style import Style
from rich.text import Text

COVER_WIDTH = 28
COVER_HEIGHT = 28


def render_cover(data, width=COVER_WIDTH, height=COVER_HEIGHT):
    with Image.open(BytesIO(data)) as image:
        if image.width * image.height > 4_000_000:
            raise ValueError("Cover is too large")
        pixels = image.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
    result = Text()
    for y in range(0, height, 2):
        for x in range(width):
            top = "#%02x%02x%02x" % pixels.getpixel((x, y))
            bottom = "#%02x%02x%02x" % pixels.getpixel((x, y + 1))
            result.append("▀", Style(color=top, bgcolor=bottom))
        if y < height - 2:
            result.append("\n")
    return result


@lru_cache(maxsize=64)
def fetch_cover_data(url):
    if not url.startswith("https://"):
        raise ValueError("Expected an HTTPS cover URL")
    data = bytearray()
    with requests.get(url, stream=True, timeout=(5, 10)) as response:
        response.raise_for_status()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > 2_000_000:
                raise ValueError("Cover is too large")
    return bytes(data)


def fetch_cover(url):
    return render_cover(fetch_cover_data(url))


def fetch_cover_image(url):
    """Decode the original artwork without reducing its resolution."""
    with Image.open(BytesIO(fetch_cover_data(url))) as image:
        if image.width * image.height > 4_000_000:
            raise ValueError("Cover is too large")
        return image.convert("RGB")
