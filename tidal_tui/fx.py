"""Kinetic motion & live visual FX renderers driven by playback state."""
from __future__ import annotations

import hashlib
import math

from rich.style import Style
from rich.text import Text

from .themes import ThemePalette

FX_MODES: tuple[str, ...] = ("wave", "bars", "vinyl", "orbit", "rain", "off")
FX_LABELS: dict[str, str] = {
    "wave": "Wave",
    "bars": "Neon Bars",
    "vinyl": "Vinyl",
    "orbit": "Orbit",
    "rain": "Sonic Rain",
    "off": "Off",
}

_BAR_BLOCKS = " ▁▂▃▄▅▆▇█"
_MINI_BLOCKS = "▁▂▃▄▅▆▇█"
_RAIN_GLYPHS = ("♪", "♫", "♬", "♩", "◆", "·")

# Braille dot bitmask for a 2x4 subpixel cell (col in 0..1, row in 0..3).
_BRAILLE_DOTS = (
    (0x01, 0x08),
    (0x02, 0x10),
    (0x04, 0x20),
    (0x40, 0x80),
)


def _seed_hash(seed: str) -> int:
    return int(hashlib.blake2b(seed.encode("utf-8", errors="ignore"), digest_size=4).hexdigest(), 16)


def _effective_bpm(seed: str, bpm: int) -> float:
    if bpm and bpm > 0:
        return float(max(50, min(220, bpm)))
    return float(92 + (_seed_hash(seed or "tidal") % 37))


def _beat_energy(t: float, bpm: float, speed: float, volume: float, playing: bool) -> float:
    if not playing:
        return 0.0
    vol_factor = max(0.25, min(1.0, volume / 100.0))
    freq = (bpm / 60.0) * max(0.5, min(2.0, speed))
    phase = (t * freq) % 1.0
    # Sharp punchy attack, smooth exponential decay per beat.
    pulse = math.exp(-phase * 4.5)
    swell = 0.5 + 0.5 * math.sin(t * freq * math.pi * 0.5)
    return (0.42 + 0.43 * pulse + 0.15 * swell) * vol_factor


def _blend_hex(hex_a: str, hex_b: str, frac: float) -> str:
    frac = max(0.0, min(1.0, frac))
    a = hex_a.lstrip("#")
    b = hex_b.lstrip("#")
    if len(a) != 6 or len(b) != 6:
        return hex_a
    ra, ga, ba = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
    rb, gb, bb = int(b[0:2], 16), int(b[2:4], 16), int(b[4:6], 16)
    r = round(ra + (rb - ra) * frac)
    g = round(ga + (gb - ga) * frac)
    bl = round(ba + (bb - ba) * frac)
    return f"#{r:02x}{g:02x}{bl:02x}"


def render_wordmark(
    t: float,
    *,
    playing: bool,
    palette: ThemePalette,
    demo: bool = False,
    party: bool = False,
) -> Text:
    """Render the animated TIDAL header wordmark."""
    result = Text(no_wrap=True)
    if playing:
        pulse_idx = int(t * 4.0) % 4
        diamonds = "".join("◆" if i != pulse_idx else "◇" for i in range(3))
    else:
        diamonds = "◆◆◆"
    brand = f"{diamonds}  T I D A L"
    for idx, ch in enumerate(brand):
        if ch == " ":
            result.append(" ")
            continue
        if playing:
            wave = 0.5 + 0.5 * math.sin(t * 3.8 - idx * 0.55)
            color = _blend_hex(palette.accent, palette.accent2, wave)
            result.append(ch, Style(color=color, bold=True))
        else:
            result.append(ch, Style(color=palette.accent, bold=True))
    if demo:
        result.append("   DEMO", Style(color=palette.accent2, bold=True))
    if party:
        star_color = palette.accent if int(t * 5.0) % 2 == 0 else palette.accent2
        result.append("   ★ PARTY", Style(color=star_color, bold=True))
    return result


def render_mini_meter(
    t: float,
    *,
    playing: bool,
    paused: bool,
    stopped: bool,
    palette: ThemePalette,
    speed: float = 1.0,
) -> Text:
    """Render a compact playback status symbol or dancing 3-bar groove meter."""
    if stopped:
        return Text("■  ", style=f"bold {palette.accent}")
    if paused or not playing:
        return Text("Ⅱ  ", style=f"bold {palette.accent}")
    sp = max(0.5, min(2.0, speed))
    out = Text(no_wrap=True)
    for i in range(3):
        val = (
            0.5
            + 0.32 * math.sin(t * 6.2 * sp + i * 1.9)
            + 0.18 * math.sin(t * 11.4 * sp + i * 0.7)
        )
        level = max(0, min(len(_MINI_BLOCKS) - 1, int(val * len(_MINI_BLOCKS))))
        color = palette.accent2 if level >= 6 else palette.accent
        out.append(_MINI_BLOCKS[level], Style(color=color, bold=True))
    out.append("  ")
    return out


def _render_wave(
    width: int,
    height: int,
    t: float,
    energy: float,
    seed_val: int,
    bpm: float,
    speed: float,
    playing: bool,
    palette: ThemePalette,
) -> Text:
    sub_w = width * 2
    sub_h = height * 4
    mid_y = (sub_h - 1) / 2.0
    freq_mul = (bpm / 110.0) * max(0.5, min(2.0, speed))
    phase_offset = (seed_val % 100) * 0.0628
    amp = (0.34 + 0.54 * energy) * (sub_h * 0.44) if playing else sub_h * 0.10

    # Grid stores bitmasks separately for primary and secondary ribbons.
    primary_bits = [[0] * width for _ in range(height)]
    secondary_bits = [[0] * width for _ in range(height)]

    def plot(grid: list[list[int]], sx: int, sy: int) -> None:
        if 0 <= sx < sub_w and 0 <= sy < sub_h:
            grid[sy // 4][sx // 2] |= _BRAILLE_DOTS[sy % 4][sx % 2]

    for sx in range(sub_w):
        nx = sx / max(1, sub_w - 1)
        envelope = math.sin(nx * math.pi) ** 0.55
        if playing:
            y1 = mid_y + amp * envelope * (
                0.72 * math.sin(nx * 10.5 - t * 5.2 * freq_mul + phase_offset)
                + 0.28 * math.sin(nx * 21.0 + t * 7.8 * freq_mul)
            )
            y2 = mid_y + amp * 0.78 * envelope * (
                0.68 * math.cos(nx * 8.5 + t * 4.1 * freq_mul - phase_offset)
                + 0.32 * math.sin(nx * 17.5 - t * 6.3 * freq_mul)
            )
        else:
            y1 = mid_y + amp * envelope * math.sin(nx * 8.0 + phase_offset)
            y2 = mid_y - amp * 0.65 * envelope * math.sin(nx * 8.0 + phase_offset)
        sy1 = round(y1)
        sy2 = round(y2)
        plot(primary_bits, sx, sy1)
        plot(secondary_bits, sx, sy2)
        # Thicken peak slightly on tall canvases.
        if height >= 8:
            plot(primary_bits, sx, sy1 + 1)

    baseline_row = height // 2
    style_p = Style(color=palette.accent, bold=True)
    style_s = Style(color=palette.accent2)
    style_both = Style(color=_blend_hex(palette.accent, palette.accent2, 0.5), bold=True)
    style_base = Style(color=palette.line)

    out = Text(no_wrap=True)
    for row in range(height):
        for col in range(width):
            p = primary_bits[row][col]
            s = secondary_bits[row][col]
            if p and s:
                out.append(chr(0x2800 | p | s), style_both)
            elif p:
                out.append(chr(0x2800 | p), style_p)
            elif s:
                out.append(chr(0x2800 | s), style_s)
            elif row == baseline_row:
                out.append("┄", style_base)
            else:
                out.append(" ")
        if row < height - 1:
            out.append("\n")
    return out


def _render_bars(
    width: int,
    height: int,
    t: float,
    energy: float,
    seed_val: int,
    bpm: float,
    speed: float,
    playing: bool,
    palette: ThemePalette,
) -> Text:
    sp = max(0.5, min(2.0, speed)) * (bpm / 110.0)
    center = (width - 1) / 2.0
    heights: list[float] = []
    peaks: list[float] = []
    for col in range(width):
        dist = abs(col - center) / max(1.0, center)
        sym = col if col <= center else (width - 1 - col)
        tilt = 1.0 - dist * 0.42
        if playing:
            h1 = 0.5 + 0.5 * math.sin(t * 5.8 * sp + sym * 0.85 + seed_val * 0.13)
            h2 = 0.5 + 0.5 * math.cos(t * 9.3 * sp - sym * 1.41 + seed_val * 0.07)
            val = (0.14 + 0.86 * energy) * tilt * (0.62 * h1 + 0.38 * h2)
            # Peak cap hovers just above the moving bar.
            p_val = min(1.0, val + 0.10 + 0.06 * abs(math.sin(t * 2.7 * sp + sym * 0.5)))
        else:
            val = 0.12 * tilt * (0.5 + 0.5 * math.sin(sym * 0.7 + seed_val * 0.1))
            p_val = val
        heights.append(max(0.02, min(1.0, val)) * height)
        peaks.append(max(0.02, min(1.0, p_val)) * height)

    style_soft = Style(color=palette.soft)
    style_mid = Style(color=palette.accent, bold=True)
    style_top = Style(color=palette.accent2, bold=True)
    style_cap = Style(color=palette.ink, bold=True)

    out = Text(no_wrap=True)
    for row in range(height):
        # Row index from bottom (0 = bottom).
        from_bottom = height - 1 - row
        for col in range(width):
            bar_h = heights[col]
            peak_row = min(height - 1, int(peaks[col]))
            frac = from_bottom / max(1, height - 1)
            style = style_soft if frac < 0.25 else (style_mid if frac < 0.72 else style_top)
            if bar_h >= from_bottom + 1:
                out.append("█", style)
            elif bar_h > from_bottom:
                idx = max(1, min(len(_BAR_BLOCKS) - 1, int((bar_h - from_bottom) * (len(_BAR_BLOCKS) - 1))))
                out.append(_BAR_BLOCKS[idx], style)
            elif playing and from_bottom == peak_row and bar_h < from_bottom:
                out.append("▪", style_cap)
            else:
                out.append(" ")
        if row < height - 1:
            out.append("\n")
    return out


def _render_vinyl(
    width: int,
    height: int,
    t: float,
    energy: float,
    speed: float,
    playing: bool,
    palette: ThemePalette,
) -> Text:
    cx = (width - 1) / 2.0
    cy = (height - 1) / 2.0
    # Compensate for terminal cell ~2:1 height/width aspect ratio.
    aspect = 2.0
    max_r = min(width / (2.0 * aspect), height / 2.0) * 0.94
    max_r = max(1.4, max_r)
    spin_angle = (t * 2.4 * max(0.5, min(2.0, speed))) if playing else 0.7

    style_outer = Style(color=palette.line)
    style_groove = Style(color=palette.soft)
    style_sheen = Style(color=palette.accent, bold=True)
    style_label = Style(color=palette.accent2, bold=True)
    style_hole = Style(color=palette.base, bgcolor=palette.accent)
    style_arm = Style(color=palette.ink, bold=True)

    arm_x = min(width - 1, round(cx + max_r * aspect * 0.95))
    arm_bottom = round(cy + max_r * 0.15) if playing else round(cy + max_r * 0.65)

    out = Text(no_wrap=True)
    for row in range(height):
        dy = row - cy
        for col in range(width):
            dx = (col - cx) / aspect
            dist = math.hypot(dx, dy)
            r = dist / max_r

            # Tonearm overlay on the right edge when canvas is wide enough.
            if width >= 18 and col == arm_x and 0 <= row <= arm_bottom:
                ch = "╲" if playing and row >= arm_bottom - 1 else ("●" if row == 0 else "│")
                out.append(ch, style_arm)
                continue

            if r > 1.03:
                out.append(" ")
            elif r > 0.93:
                out.append("●" if width < 14 else "█", style_outer)
            elif r > 0.34:
                angle = math.atan2(dy, dx)
                # Two rotating specular highlights simulate a spinning LP sheen.
                delta = abs(math.sin(angle - spin_angle))
                groove_idx = round(r * 10) % 2
                if delta < 0.14 + (0.08 * energy if playing else 0.0):
                    out.append("✦" if delta < 0.05 and playing else "░", style_sheen)
                elif groove_idx == 0:
                    out.append("◎" if height < 6 else "▒", style_groove)
                else:
                    out.append("─" if abs(dy) > abs(dx) else "·", style_outer)
            elif r > 0.12:
                out.append("█" if width >= 16 else "●", style_label)
            else:
                out.append("•", style_hole)
        if row < height - 1:
            out.append("\n")
    return out


def _render_orbit(
    width: int,
    height: int,
    t: float,
    energy: float,
    seed_val: int,
    speed: float,
    playing: bool,
    palette: ThemePalette,
) -> Text:
    sub_w = width * 2
    sub_h = height * 4
    cx = (sub_w - 1) / 2.0
    cy = (sub_h - 1) / 2.0
    rx = sub_w * 0.40
    ry = sub_h * 0.36
    sp = max(0.5, min(2.0, speed)) if playing else 0.0
    phase = t * 1.9 * sp + (seed_val % 50) * 0.1

    core_bits = [[0] * width for _ in range(height)]
    ring_bits = [[0] * width for _ in range(height)]
    sat_bits = [[0] * width for _ in range(height)]

    def plot(grid: list[list[int]], sx: float, sy: float) -> None:
        ix, iy = round(sx), round(sy)
        if 0 <= ix < sub_w and 0 <= iy < sub_h:
            grid[iy // 4][ix // 2] |= _BRAILLE_DOTS[iy % 4][ix % 2]

    # Pulsing central core.
    core_r = (0.14 + 0.14 * energy) * min(sub_w, sub_h) if playing else 0.12 * min(sub_w, sub_h)
    steps = 36
    for i in range(steps):
        ang = (i / steps) * math.tau
        plot(core_bits, cx + math.cos(ang) * core_r, cy + math.sin(ang) * core_r * 0.9)

    # Elliptical orbital paths.
    for orb_idx, (scale_x, scale_y, tilt) in enumerate(((1.0, 0.52, 0.25), (0.72, 0.95, -0.45), (0.86, 0.72, 0.85))):
        if orb_idx == 2 and height < 6:
            continue
        cos_t, sin_t = math.cos(tilt), math.sin(tilt)
        for i in range(42):
            ang = (i / 42) * math.tau
            ex = math.cos(ang) * rx * scale_x
            ey = math.sin(ang) * ry * scale_y
            px = cx + ex * cos_t - ey * sin_t
            py = cy + ex * sin_t + ey * cos_t
            if i % 2 == 0:
                plot(ring_bits, px, py)
        # Orbiting satellite + short trailing arc.
        sat_ang = phase * (1.0 + orb_idx * 0.45) * (-1 if orb_idx == 1 else 1)
        for trail in range(6):
            ta = sat_ang - trail * 0.14
            ex = math.cos(ta) * rx * scale_x
            ey = math.sin(ta) * ry * scale_y
            px = cx + ex * cos_t - ey * sin_t
            py = cy + ex * sin_t + ey * cos_t
            plot(sat_bits, px, py)

    style_core = Style(color=palette.accent, bold=True)
    style_sat = Style(color=palette.accent2, bold=True)
    style_ring = Style(color=palette.soft)

    out = Text(no_wrap=True)
    for row in range(height):
        for col in range(width):
            c = core_bits[row][col]
            s = sat_bits[row][col]
            r = ring_bits[row][col]
            if s:
                out.append(chr(0x2800 | s | r), style_sat)
            elif c:
                out.append(chr(0x2800 | c), style_core)
            elif r:
                out.append(chr(0x2800 | r), style_ring)
            else:
                out.append(" ")
        if row < height - 1:
            out.append("\n")
    return out


def _render_rain(
    width: int,
    height: int,
    t: float,
    energy: float,
    seed_val: int,
    speed: float,
    playing: bool,
    palette: ThemePalette,
) -> Text:
    sp = max(0.5, min(2.0, speed))
    grid: list[list[tuple[str, Style]]] = [
        [(" ", Style())] * width for _ in range(height)
    ]
    style_head = Style(color=palette.accent2, bold=True)
    style_mid = Style(color=palette.accent, bold=True)
    style_tail = Style(color=palette.soft)

    tail_len = max(2, min(6, height - 1))
    col_step = 2 if width >= 20 else 1
    for col in range(0, width, col_step):
        col_hash = (seed_val ^ (col * 2654435761)) & 0xFFFFFFFF
        col_speed = (2.6 + (col_hash % 5) * 0.75) * (0.65 + 0.55 * energy) * sp
        offset = (col_hash % 97) * 0.37
        period = height + tail_len + 2 + (col_hash % 5)
        head = ((t * col_speed if playing else 0.0) + offset) % period
        head_row = int(head)
        for delta in range(tail_len):
            row = head_row - delta
            if 0 <= row < height:
                glyph = _RAIN_GLYPHS[(col_hash + row + (int(t * 2) if playing and delta == 0 else 0)) % len(_RAIN_GLYPHS)]
                if delta == 0:
                    grid[row][col] = (glyph, style_head)
                elif delta <= tail_len // 2:
                    grid[row][col] = (glyph if delta == 1 else "│", style_mid)
                else:
                    grid[row][col] = ("·", style_tail)

    out = Text(no_wrap=True)
    for row in range(height):
        for col in range(width):
            ch, st = grid[row][col]
            out.append(ch, st)
        if row < height - 1:
            out.append("\n")
    return out


def render_fx(
    mode: str,
    *,
    width: int,
    height: int,
    t: float,
    playing: bool,
    palette: ThemePalette,
    seed: str = "",
    bpm: int = 0,
    speed: float = 1.0,
    volume: float = 60.0,
) -> Text:
    """Render a frame of the requested visual FX mode into a Rich Text block."""
    if mode == "off":
        return Text()
    w = max(8, width)
    h = max(3, height)
    seed_val = _seed_hash(seed or "tidal")
    eff_bpm = _effective_bpm(seed, bpm)
    energy = _beat_energy(t, eff_bpm, speed, volume, playing)

    if mode == "bars":
        return _render_bars(w, h, t, energy, seed_val, eff_bpm, speed, playing, palette)
    if mode == "vinyl":
        return _render_vinyl(w, h, t, energy, speed, playing, palette)
    if mode == "orbit":
        return _render_orbit(w, h, t, energy, seed_val, speed, playing, palette)
    if mode == "rain":
        return _render_rain(w, h, t, energy, seed_val, speed, playing, palette)
    return _render_wave(w, h, t, energy, seed_val, eff_bpm, speed, playing, palette)
