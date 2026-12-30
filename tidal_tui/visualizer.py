"""Terminal visualizations of the current track's frequency bands."""
from collections import deque
from functools import lru_cache
from math import cos, pi, sin, tau

from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip
from textual.widget import Widget

from .meter import BANDS, SILENCE

MODES = ("Spectrum", "Mirror", "Waves", "Waterfall", "Orbit", "Off")
PALETTES = {
    "Aurora": ("#50f1be", "#29cef5", "#8984ff", "#f28edc"),
    "Sunset": ("#ac73ff", "#ff5987", "#ff8a58", "#ffe281"),
    "Arcade": ("#fa71ff", "#8e91ff", "#2bf5e8", "#b7f980"),
    "Glacier": ("#4a86ff", "#62ceff", "#87ffef", "#e4feff"),
}
BACKGROUND = "#0b101b"
BLANK = Style(bgcolor=BACKGROUND)
BLOCKS = " ▁▂▃▄▅▆▇█"
DOTS = ((1, 2, 4, 64), (8, 16, 32, 128))


def demo_levels(t, seed=0):
    """Deterministic motion for the silent, offline demo only."""
    t += 0.73 * seed
    beat = (1 - (t * (1.6 + seed * 0.06)) % 1) ** 3
    return tuple(
        min(1.0, 0.41 + 0.19 * sin(i * 1.34 + t * 3.5)
            + 0.13 * cos(i * 0.74 - t * 2.5) + 0.09 * sin(i * 3.8 + t * 7)
            + beat * (0.45 if i < 5 else 0.18))
        for i in range(BANDS)
    )


def _interpolate(values, fraction):
    x = fraction * (len(values) - 1)
    left = int(x)
    start = values[left]
    return start + (values[min(left + 1, len(values) - 1)] - start) * (x - left)


def _rgb(hex_color):
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


@lru_cache(maxsize=2048)
def _ink(palette, hue, brightness=8):
    stops = tuple(zip(*map(_rgb, PALETTES[palette])))
    rgb = tuple(round(_interpolate(channel, hue / 31) * brightness / 8) for channel in stops)
    return Style(color="#{:02x}{:02x}{:02x}".format(*rgb), bgcolor=BACKGROUND)


class _Dots:
    """A sparse canvas with 2 × 4 Braille dots per terminal cell."""

    def __init__(self, width, height, palette):
        self.width = width
        self.rows = [{} for _ in range(height)]
        self.palette = palette

    def plot(self, x, y, hue, brightness):
        x, y = round(x), round(y)
        if 0 <= x < self.width * 2 and 0 <= y < len(self.rows) * 4:
            row = self.rows[y // 4]
            bits, _, _ = row.get(x // 2, (0, 0, 0))
            row[x // 2] = (bits | DOTS[x % 2][y % 4], hue, brightness)

    def strips(self):
        lines = []
        for row in self.rows:
            segments = []
            cursor = 0
            for x in sorted(row):
                if x > cursor:
                    segments.append(Segment(" " * (x - cursor), BLANK))
                bits, hue, brightness = row[x]
                segments.append(Segment(chr(0x2800 + bits), _ink(self.palette, hue, brightness)))
                cursor = x + 1
            if cursor < self.width:
                segments.append(Segment(" " * (self.width - cursor), BLANK))
            lines.append(Strip(segments, self.width).simplify())
        return lines


class Visuals:
    def __init__(self):
        self.mode = MODES[0]
        self.palette = next(iter(PALETTES))
        self.history = deque(maxlen=100)
        self.reset()

    def reset(self):
        self.levels = self.peaks = SILENCE
        self.time = 0
        self.history.clear()

    def advance(self, levels, position):
        dt = min(0.25, max(0, position - self.time))
        self.time = position
        self.levels = tuple(max(new, old - dt * 1.8) for new, old in zip(levels, self.levels))
        self.peaks = tuple(max(new, old - dt * 0.48) for new, old in zip(self.levels, self.peaks))
        self.history.appendleft(self.levels)

    def render(self, width, height):
        if not width or not height or self.mode == "Off":
            return []
        if self.mode == "Waves":
            return self._waves(width, height)
        if self.mode == "Waterfall":
            return self._waterfall(width, height)
        if self.mode == "Orbit":
            return self._orbit(width, height)
        return self._bars(width, height, self.mode == "Mirror")

    def _bars(self, width, height, mirror):
        rows = [[] for _ in range(height)]
        count = max(1, min(width // (2 if mirror else 3), 64 if mirror else 48))
        for i in range(count):
            x = i / max(1, count - 1)
            band = abs(2 * x - 1) if mirror else x
            span = (i + 1) * width // count - i * width // count
            gap = int(span > 1)
            level = _interpolate(self.levels, band)
            peak = _interpolate(self.peaks, band)
            hue = round(31 * x)
            for y, row in enumerate(rows):
                if mirror:
                    distance = abs(height - 1 - 2 * y)
                    extent = height * level - distance + 1
                    char = "█" if extent >= 1.5 else "▄" if y < height / 2 else "▀"
                    if extent <= 0.5 or not level:
                        char = " "
                    ink = _ink(self.palette, hue, 8 - round(4 * distance / height))
                else:
                    offset = height - y - 1
                    fill = min(8, max(0, round(8 * (level * height - offset))))
                    char = BLOCKS[fill]
                    ink = _ink(self.palette, hue, 5 + round(3 * offset / max(1, height - 1)))
                    if not fill and peak > level and offset == min(height - 1, int(peak * height)):
                        char, ink = "─", _ink(self.palette, hue)
                row.append(Segment(char * (span - gap) + " " * gap, ink if char != " " else BLANK))
        return [Strip(row, width).simplify() for row in rows]

    def _waves(self, width, height):
        dots = _Dots(width, height, self.palette)
        mid = (height * 4 - 1) / 2
        for layer in range(3):
            last = None
            phase = self.time * (1.8 + layer * 0.6) + layer * 1.6
            for x in range(2 * width):
                u = x / (2 * width - 1)
                level = _interpolate(self.levels, u)
                wave = 0.73 * sin(u * 5 * pi + phase) + 0.27 * cos(u * 11 * pi - phase * 1.4)
                y = round(mid * (1 - wave * level * (0.7 + 0.15 * layer)))
                if last is None:
                    last = y
                # Connect steep slopes to keep the curves continuous.
                for v in range(min(y, last), max(y, last) + 1):
                    dots.plot(x, v, round(31 * u), 4 + 2 * layer)
                last = y
        return dots.strips()

    def _orbit(self, width, height):
        dots = _Dots(width, height, self.palette)
        # The compact strip has room for several rings, one per band group.
        count = min(7, max(1, width // (3 * height))) if height < 10 else 1
        radius = min(width / count, 2 * height) - 0.5
        rays = max(16, min(180, round(2 * radius)))
        cy = height * 2 - 0.5
        for ring in range(count):
            cx = (ring + 0.5) * 2 * width / count - 0.5
            bass = max(self.levels[:4]) if count == 1 else self.levels[ring * BANDS // count]
            core = radius * (0.24 + bass * 0.16)
            for i in range(rays):
                angle = tau * i / rays
                dx, dy = cos(angle), sin(angle)
                fraction = (ring + abs(2 * i / rays - 1)) / count
                level = _interpolate(self.levels, fraction)
                peak = _interpolate(self.peaks, fraction)
                hue = round(31 * ((ring + 0.5 + 0.5 * dx) / count))
                length = round(0.53 * radius * level)
                for j in range(length + 1):
                    distance = core + j
                    dots.plot(cx + dx * distance, cy + dy * distance, hue, 4 + round(4 * j / max(1, length)))
                if peak > 0.05:
                    distance = core + (0.06 + 0.53 * peak) * radius
                    dots.plot(cx + dx * distance, cy + dy * distance, hue, 8)
                if count == 1 and level > 0.08:
                    # A few drifting particles carry the band's color beyond its peak.
                    distance = radius * (0.85 + (i * 0.618 + self.time * 0.23) % 1 * 1.6)
                    dots.plot(cx + dx * distance, cy + dy * distance, hue, 3 + round(5 * level))
                inner = core * (0.75 + 0.13 * level * sin(angle * 6 + self.time * 3))
                dots.plot(cx + dx * inner, cy + dy * inner, hue, 8)
        return dots.strips()

    def _waterfall(self, width, height):
        rows = []
        count = min(64, width)
        for levels in self.history:
            row = []
            for i in range(count):
                level = _interpolate(levels, i / max(1, count - 1))
                span = (i + 1) * width // count - i * width // count
                char = " ░▒▓█"[min(4, round(level * 5))]
                ink = _ink(self.palette, round(31 * level), min(8, 2 + round(level * 8)))
                row.append(Segment(char * span, ink if char != " " else BLANK))
            rows.append(Strip(row, width).simplify())
            if len(rows) == height:
                break
        return rows + [Strip.blank(width, BLANK)] * (height - len(rows))


class Visualizer(Widget):
    """Render only the visible canvas. Animation never triggers a layout pass."""

    def __init__(self, visuals, *, id):
        super().__init__(id=id)
        self.visuals = visuals
        self.lines = []

    def redraw(self):
        self.lines = self.visuals.render(*self.size)
        self.refresh()

    def on_resize(self):
        self.redraw()

    def render_line(self, y):
        if y < len(self.lines):
            return self.lines[y]
        return Strip.blank(self.size.width, BLANK)
