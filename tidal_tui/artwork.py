"""True-color album covers that work without graphics protocols."""
from functools import lru_cache
from io import BytesIO

import requests
from PIL import Image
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
            top = "#{:02x}{:02x}{:02x}".format(*pixels.getpixel((x, y)))
            bottom = "#{:02x}{:02x}{:02x}".format(*pixels.getpixel((x, y + 1)))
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


def fallback_cover_colors(key=""):
    """Deterministic RGB palette used by the generated fallback artwork."""
    from random import Random

    rng = Random(key)
    return rng.choice((
        ((15, 23, 70), (119, 99, 244), (112, 249, 231), (39, 49, 100)),
        ((23, 20, 71), (255, 109, 125), (255, 222, 144), (94, 46, 110)),
        ((24, 20, 77), (227, 109, 217), (249, 202, 244), (73, 53, 147)),
        ((6, 39, 73), (29, 205, 195), (194, 255, 218), (19, 95, 136)),
    ))


@lru_cache(maxsize=24)
def fallback_cover(key="", width=COVER_WIDTH):
    """A small, deterministic landscape for demos and tracks without artwork."""
    from math import sin
    from random import Random

    rng = Random(key)
    sky, light, sun, ridge = fallback_cover_colors(key)
    rng.choice((0, 1, 2, 3))
    horizon = 0.7
    cx, cy = rng.uniform(0.32, 0.68), rng.uniform(0.3, 0.43)
    phase = rng.random() * 6.28
    night = (10, 15, 39)

    def blend(a, b, t):
        return tuple(round(x + t * (y - x)) for x, y in zip(a, b))

    def pixel(x, y):
        if y >= horizon:
            distance = abs(x - cx) + 0.12 * rng.random()
            reflection = max(0, 1 - 4 * distance) * rng.uniform(0.3, 1)
            color = blend(ridge, night, (y - horizon) / (1 - horizon))
            return blend(color, sun, reflection)
        if y > 0.64 - 0.06 * sin(x * 7 + phase) + 0.02 * sin(x * 26):
            return night
        if y > 0.54 - 0.09 * sin(x * 9 - phase) + 0.03 * sin(x * 20):
            return ridge
        radius = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        if radius < 0.18 and (y < cy or int(y * width) % 3 != 0):
            return blend(sun, light, max(0, (y - cy) * 3))
        color = blend(sky, light, y / horizon)
        if y < 0.32 and rng.random() < 0.025:
            return blend(color, sun, 0.75)
        return blend(color, sun, max(0, 0.35 - radius))

    cover = Text(no_wrap=True)
    for y in range(0, width, 2):
        if y:
            cover.append("\n")
        for x in range(width):
            top = "#{:02x}{:02x}{:02x}".format(*pixel(x / width, y / width))
            bottom = "#{:02x}{:02x}{:02x}".format(*pixel(x / width, (y + 1) / width))
            cover.append("▀", Style(color=top, bgcolor=bottom))
    return cover
