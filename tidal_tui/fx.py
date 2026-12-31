"""Kinetic motion & live visual FX renderers driven by playback state."""
from __future__ import annotations

import hashlib
import math
from functools import lru_cache

from rich.style import Style
from rich.text import Text

from .themes import ThemePalette

FX_MODES: tuple[str, ...] = ("wave", "bars", "vinyl", "orbit", "rain", "off")
FX_LABELS: dict[str, str] = {
    "wave": "Wave",
    "bars": "Bars",
    "vinyl": "Vinyl",
    "orbit": "Orbit",
    "rain": "Cascade",
    "off": "Off",
}

_BAR_BLOCKS = " ▁▂▃▄▅▆▇█"
_MINI_BLOCKS = "▁▂▃▄▅▆▇█"
_CASCADE_GLYPHS = ("·", "⠁", "⠃", "⠇", "⡇", "⣿")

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


@lru_cache(maxsize=64)
def _wordmark_styles(accent: str, accent2: str) -> tuple[Style, Style]:
    """Precompute restrained accent styles for the header wordmark and mini meter."""
    return (
        Style(color=accent, bold=True),
        Style(color=accent2, bold=True),
    )


@lru_cache(maxsize=64)
def _fx_styles(
    accent: str,
    accent2: str,
    soft: str,
    line: str,
    ink: str,
    base: str,
) -> dict[str, Style]:
    """Cache Rich Style objects per palette to avoid per-character allocations."""
    return {
        "accent_bold": Style(color=accent, bold=True),
        "accent2": Style(color=accent2),
        "accent2_bold": Style(color=accent2, bold=True),
        "blend_bold": Style(color=_blend_hex(accent, accent2, 0.5), bold=True),
        "soft": Style(color=soft),
        "line": Style(color=line),
        "ink_bold": Style(color=ink, bold=True),
        "hole": Style(color=base, bgcolor=accent),
    }


def _append_runs(out: Text, chars: list[str], styles: list[Style | None]) -> None:
    """Append consecutive cells sharing the same style as a single Rich span."""
    n = len(chars)
    if n == 0:
        return
    start = 0
    cur_style = styles[0]
    for i in range(1, n):
        st = styles[i]
        if st is not cur_style:
            chunk = "".join(chars[start:i])
            if cur_style is None:
                out.append(chunk)
            else:
                out.append(chunk, cur_style)
            start = i
            cur_style = st
    chunk = "".join(chars[start:n])
    if cur_style is None:
        out.append(chunk)
    else:
        out.append(chunk, cur_style)


def render_wordmark(
    t: float,
    *,
    playing: bool,
    palette: ThemePalette,
    demo: bool = False,
    party: bool = False,
) -> Text:
    """Render a calm, authoritative TIDAL wordmark with a subtle pulsing diamond triad."""
    result = Text(no_wrap=True)
    style_accent, style_accent2 = _wordmark_styles(palette.accent, palette.accent2)

    if playing:
        pulse_idx = int(t * 2.0) % 3
        for i in range(3):
            result.append("◆", style_accent2 if i == pulse_idx else style_accent)
    else:
        result.append("◆◆◆", style_accent)

    result.append("  T I D A L", style_accent)

    if demo:
        result.append("   DEMO", style_accent2)
    if party:
        result.append("   PARTY", style_accent2)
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
    """Render a compact playback status symbol or subtle 3-bar level meter."""
    style_accent, style_accent2 = _wordmark_styles(palette.accent, palette.accent2)
    if stopped:
        return Text("■  ", style=style_accent)
    if paused or not playing:
        return Text("Ⅱ  ", style=style_accent)
    sp = max(0.5, min(2.0, speed))
    out = Text(no_wrap=True)
    chars: list[str] = []
    styles: list[Style | None] = []
    for i in range(3):
        val = (
            0.5
            + 0.32 * math.sin(t * 6.2 * sp + i * 1.9)
            + 0.18 * math.sin(t * 11.4 * sp + i * 0.7)
        )
        level = max(0, min(len(_MINI_BLOCKS) - 1, int(val * len(_MINI_BLOCKS))))
        chars.append(_MINI_BLOCKS[level])
        styles.append(style_accent2 if level >= 6 else style_accent)
    chars.append("  ")
    styles.append(None)
    _append_runs(out, chars, styles)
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
    st: dict[str, Style],
) -> Text:
    sub_w = width * 2
    sub_h = height * 4
    mid_y = (sub_h - 1) / 2.0
    freq_mul = (bpm / 110.0) * max(0.5, min(2.0, speed))
    phase_offset = (seed_val % 100) * 0.0628
    amp = (0.34 + 0.54 * energy) * (sub_h * 0.44) if playing else sub_h * 0.10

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
        if height >= 8:
            plot(primary_bits, sx, sy1 + 1)

    baseline_row = height // 2
    style_p = st["accent_bold"]
    style_s = st["accent2"]
    style_both = st["blend_bold"]
    style_base = st["line"]

    out = Text(no_wrap=True)
    row_chars: list[str] = [""] * width
    row_styles: list[Style | None] = [None] * width
    for row in range(height):
        p_row = primary_bits[row]
        s_row = secondary_bits[row]
        is_base = row == baseline_row
        for col in range(width):
            p = p_row[col]
            s = s_row[col]
            if p and s:
                row_chars[col] = chr(0x2800 | p | s)
                row_styles[col] = style_both
            elif p:
                row_chars[col] = chr(0x2800 | p)
                row_styles[col] = style_p
            elif s:
                row_chars[col] = chr(0x2800 | s)
                row_styles[col] = style_s
            elif is_base:
                row_chars[col] = "┄"
                row_styles[col] = style_base
            else:
                row_chars[col] = " "
                row_styles[col] = None
        _append_runs(out, row_chars, row_styles)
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
    st: dict[str, Style],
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
            p_val = min(1.0, val + 0.10 + 0.06 * abs(math.sin(t * 2.7 * sp + sym * 0.5)))
        else:
            val = 0.12 * tilt * (0.5 + 0.5 * math.sin(sym * 0.7 + seed_val * 0.1))
            p_val = val
        heights.append(max(0.02, min(1.0, val)) * height)
        peaks.append(max(0.02, min(1.0, p_val)) * height)

    style_soft = st["soft"]
    style_mid = st["accent_bold"]
    style_top = st["accent2_bold"]
    style_cap = st["ink_bold"]
    max_block = len(_BAR_BLOCKS) - 1

    out = Text(no_wrap=True)
    row_chars: list[str] = [""] * width
    row_styles: list[Style | None] = [None] * width
    for row in range(height):
        from_bottom = height - 1 - row
        frac = from_bottom / max(1, height - 1)
        band_style = style_soft if frac < 0.25 else (style_mid if frac < 0.72 else style_top)
        for col in range(width):
            bar_h = heights[col]
            peak_row = min(height - 1, int(peaks[col]))
            if bar_h >= from_bottom + 1:
                row_chars[col] = "█"
                row_styles[col] = band_style
            elif bar_h > from_bottom:
                idx = max(1, min(max_block, int((bar_h - from_bottom) * max_block)))
                row_chars[col] = _BAR_BLOCKS[idx]
                row_styles[col] = band_style
            elif playing and from_bottom == peak_row and bar_h < from_bottom:
                row_chars[col] = "▪"
                row_styles[col] = style_cap
            else:
                row_chars[col] = " "
                row_styles[col] = None
        _append_runs(out, row_chars, row_styles)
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
    st: dict[str, Style],
) -> Text:
    """High-resolution Unicode Braille turntable with concentric grooves and tonearm."""
    sub_w = width * 2
    sub_h = height * 4
    cx = (sub_w - 1) / 2.0
    cy = (sub_h - 1) / 2.0
    max_r = max(3.5, min(sub_w, sub_h) * 0.45)
    spin_angle = (t * 2.2 * max(0.5, min(2.0, speed))) if playing else 0.7

    groove_bits = [[0] * width for _ in range(height)]
    sheen_bits = [[0] * width for _ in range(height)]
    label_bits = [[0] * width for _ in range(height)]
    arm_bits = [[0] * width for _ in range(height)]

    def plot(grid: list[list[int]], sx: float, sy: float) -> None:
        ix, iy = round(sx), round(sy)
        if 0 <= ix < sub_w and 0 <= iy < sub_h:
            grid[iy // 4][ix // 2] |= _BRAILLE_DOTS[iy % 4][ix % 2]

    # Outer rim and concentric grooves.
    num_rings = max(3, min(7, int(max_r / 2.4)))
    for i in range(num_rings):
        r = max_r * (0.42 + 0.58 * (i / max(1, num_rings - 1)))
        steps = max(32, int(r * 4.5))
        for s in range(steps):
            ang = (s / steps) * math.tau
            px = cx + math.cos(ang) * r
            py = cy + math.sin(ang) * r
            if i == num_rings - 1 or s % 2 == 0:
                plot(groove_bits, px, py)

    # Rotating specular light arcs across the grooves.
    arc_span = 0.42 + (0.14 * energy if playing else 0.0)
    for base_ang in (spin_angle, spin_angle + math.pi):
        for r_frac in (0.54, 0.70, 0.86):
            r = max_r * r_frac
            for step in range(10):
                ang = base_ang - arc_span * 0.5 + (step / 9.0) * arc_span
                plot(sheen_bits, cx + math.cos(ang) * r, cy + math.sin(ang) * r)

    # Inner center label ring and spindle dot.
    label_r = max_r * 0.28
    for s in range(28):
        ang = (s / 28) * math.tau
        plot(label_bits, cx + math.cos(ang) * label_r, cy + math.sin(ang) * label_r)
    plot(label_bits, cx, cy)

    # Minimalist tonearm on the right side when canvas is wide enough.
    if width >= 16:
        pivot_x = min(sub_w - 2, cx + max_r * 1.12)
        pivot_y = max(1, cy - max_r * 0.78)
        tip_x = cx + max_r * (0.52 if playing else 0.98)
        tip_y = cy + max_r * (0.12 if playing else 0.58)
        arm_steps = max(12, int(math.hypot(tip_x - pivot_x, tip_y - pivot_y)))
        for s in range(arm_steps + 1):
            frac = s / arm_steps
            plot(arm_bits, pivot_x + (tip_x - pivot_x) * frac, pivot_y + (tip_y - pivot_y) * frac)

    style_groove = st["soft"]
    style_sheen = st["accent_bold"]
    style_label = st["accent2_bold"]
    style_arm = st["ink_bold"]

    out = Text(no_wrap=True)
    row_chars: list[str] = [""] * width
    row_styles: list[Style | None] = [None] * width
    for row in range(height):
        g_row = groove_bits[row]
        sh_row = sheen_bits[row]
        l_row = label_bits[row]
        a_row = arm_bits[row]
        for col in range(width):
            a = a_row[col]
            sh = sh_row[col]
            lb = l_row[col]
            g = g_row[col]
            if a:
                row_chars[col] = chr(0x2800 | a | g)
                row_styles[col] = style_arm
            elif lb:
                row_chars[col] = chr(0x2800 | lb)
                row_styles[col] = style_label
            elif sh:
                row_chars[col] = chr(0x2800 | sh | g)
                row_styles[col] = style_sheen
            elif g:
                row_chars[col] = chr(0x2800 | g)
                row_styles[col] = style_groove
            else:
                row_chars[col] = " "
                row_styles[col] = None
        _append_runs(out, row_chars, row_styles)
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
    st: dict[str, Style],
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

    core_r = (0.14 + 0.14 * energy) * min(sub_w, sub_h) if playing else 0.12 * min(sub_w, sub_h)
    steps = 36
    for i in range(steps):
        ang = (i / steps) * math.tau
        plot(core_bits, cx + math.cos(ang) * core_r, cy + math.sin(ang) * core_r * 0.9)

    for orb_idx, (scale_x, scale_y, tilt) in enumerate(((1.0, 0.52, 0.25), (0.72, 0.95, -0.45), (0.86, 0.72, 0.85))):
        if orb_idx == 2 and height < 6:
            continue
        cos_t, sin_t = math.cos(tilt), math.sin(tilt)
        for i in range(0, 42, 2):
            ang = (i / 42) * math.tau
            ex = math.cos(ang) * rx * scale_x
            ey = math.sin(ang) * ry * scale_y
            plot(ring_bits, cx + ex * cos_t - ey * sin_t, cy + ex * sin_t + ey * cos_t)
        sat_ang = phase * (1.0 + orb_idx * 0.45) * (-1 if orb_idx == 1 else 1)
        for trail in range(6):
            ta = sat_ang - trail * 0.14
            ex = math.cos(ta) * rx * scale_x
            ey = math.sin(ta) * ry * scale_y
            plot(sat_bits, cx + ex * cos_t - ey * sin_t, cy + ex * sin_t + ey * cos_t)

    style_core = st["accent_bold"]
    style_sat = st["accent2_bold"]
    style_ring = st["soft"]

    out = Text(no_wrap=True)
    row_chars: list[str] = [""] * width
    row_styles: list[Style | None] = [None] * width
    for row in range(height):
        c_row = core_bits[row]
        s_row = sat_bits[row]
        r_row = ring_bits[row]
        for col in range(width):
            c = c_row[col]
            s = s_row[col]
            r = r_row[col]
            if s:
                row_chars[col] = chr(0x2800 | s | r)
                row_styles[col] = style_sat
            elif c:
                row_chars[col] = chr(0x2800 | c)
                row_styles[col] = style_core
            elif r:
                row_chars[col] = chr(0x2800 | r)
                row_styles[col] = style_ring
            else:
                row_chars[col] = " "
                row_styles[col] = None
        _append_runs(out, row_chars, row_styles)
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
    st: dict[str, Style],
) -> Text:
    """Minimalist falling Braille raindrop cascade."""
    sp = max(0.5, min(2.0, speed))
    grid_chars = [[" "] * width for _ in range(height)]
    grid_styles: list[list[Style | None]] = [[None] * width for _ in range(height)]
    style_head = st["accent2_bold"]
    style_mid = st["accent_bold"]
    style_tail = st["soft"]

    tail_len = max(2, min(6, height - 1))
    col_step = 2 if width >= 20 else 1
    for col in range(0, width, col_step):
        col_hash = (seed_val ^ (col * 2654435761)) & 0xFFFFFFFF
        col_speed = (2.4 + (col_hash % 5) * 0.7) * (0.65 + 0.55 * energy) * sp
        offset = (col_hash % 97) * 0.37
        period = height + tail_len + 2 + (col_hash % 5)
        head_row = int(((t * col_speed if playing else 0.0) + offset) % period)
        for delta in range(tail_len):
            row = head_row - delta
            if 0 <= row < height:
                idx = max(0, min(len(_CASCADE_GLYPHS) - 1, len(_CASCADE_GLYPHS) - 1 - delta))
                grid_chars[row][col] = _CASCADE_GLYPHS[idx]
                if delta == 0:
                    grid_styles[row][col] = style_head
                elif delta <= tail_len // 2:
                    grid_styles[row][col] = style_mid
                else:
                    grid_styles[row][col] = style_tail

    out = Text(no_wrap=True)
    for row in range(height):
        _append_runs(out, grid_chars[row], grid_styles[row])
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
    st = _fx_styles(palette.accent, palette.accent2, palette.soft, palette.line, palette.ink, palette.base)

    if mode == "bars":
        return _render_bars(w, h, t, energy, seed_val, eff_bpm, speed, playing, st)
    if mode == "vinyl":
        return _render_vinyl(w, h, t, energy, speed, playing, st)
    if mode == "orbit":
        return _render_orbit(w, h, t, energy, seed_val, speed, playing, st)
    if mode == "rain":
        return _render_rain(w, h, t, energy, seed_val, speed, playing, st)
    return _render_wave(w, h, t, energy, seed_val, eff_bpm, speed, playing, st)
