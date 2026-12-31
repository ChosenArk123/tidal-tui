"""Built-in, custom, and album-art adaptive themes for TIDAL TUI."""
from __future__ import annotations

import colorsys
import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from PIL import Image
from textual.theme import Theme

from .downloads import config_path

ADAPTIVE_THEME_NAME = "adaptive"
DEFAULT_THEME_NAME = ADAPTIVE_THEME_NAME
_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def themes_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "tidal-tui" / "themes.json"


def _normalize_hex(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    match = _HEX_RE.match(value.strip())
    if not match:
        return None
    return f"#{match.group(1).lower()}"


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    cleaned = value.lstrip("#")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(round(c)))) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def _rgb_to_hls(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    return colorsys.rgb_to_hls(*(c / 255.0 for c in rgb))


def _hls_to_hex(h: float, l: float, s: float) -> str:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return _rgb_to_hex((r * 255.0, g * 255.0, b * 255.0))


def _mix(hex_a: str, hex_b: str, t: float) -> str:
    ra, ga, ba = _hex_to_rgb(hex_a)
    rb, gb, bb = _hex_to_rgb(hex_b)
    return _rgb_to_hex((ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t))


def _relative_luminance(hex_color: str) -> float:
    def channel(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_to_rgb(hex_color)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    la = _relative_luminance(fg_hex)
    lb = _relative_luminance(bg_hex)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _ensure_contrast(fg_hex: str, bg_hex: str, min_ratio: float = 4.5) -> str:
    if _contrast_ratio(fg_hex, bg_hex) >= min_ratio:
        return fg_hex
    h, l, s = _rgb_to_hls(_hex_to_rgb(fg_hex))
    for step in range(1, 30):
        candidate = _hls_to_hex(h, min(0.94, l + step * 0.025), max(0.0, s * 0.96))
        if _contrast_ratio(candidate, bg_hex) >= min_ratio:
            return candidate
    return "#f0f4ff"


@dataclass(frozen=True)
class ThemePalette:
    name: str
    label: str
    base: str
    panel: str
    line: str
    soft: str
    ink: str
    accent: str
    accent2: str
    button_text: str
    button_hover: str
    button_active: str
    header_bg: str
    header_fg: str
    odd_row: str
    cursor_bg: str
    cursor_fg: str
    hover_bg: str
    album_fg: str
    transfer_bg: str
    transfer_fg: str
    bar_bg: str
    footer_bg: str
    footer_fg: str
    footer_key_bg: str
    scrim: str = "#02050b"

    def to_textual_theme(self, *, theme_name: str | None = None) -> Theme:
        return Theme(
            name=theme_name or self.name,
            primary=self.accent,
            secondary=self.accent2,
            accent=self.accent,
            foreground=self.ink,
            background=self.base,
            surface=self.panel,
            panel=self.panel,
            dark=True,
            variables={
                "tt-base": self.base,
                "tt-panel": self.panel,
                "tt-line": self.line,
                "tt-soft": self.soft,
                "tt-ink": self.ink,
                "tt-accent": self.accent,
                "tt-accent2": self.accent2,
                "tt-button-text": self.button_text,
                "tt-button-hover": self.button_hover,
                "tt-button-active": self.button_active,
                "tt-header-bg": self.header_bg,
                "tt-header-fg": self.header_fg,
                "tt-odd-row": self.odd_row,
                "tt-cursor-bg": self.cursor_bg,
                "tt-cursor-fg": self.cursor_fg,
                "tt-hover-bg": self.hover_bg,
                "tt-transfer-bg": self.transfer_bg,
                "tt-transfer-fg": self.transfer_fg,
                "tt-bar-bg": self.bar_bg,
                "tt-footer-bg": self.footer_bg,
                "tt-footer-fg": self.footer_fg,
                "tt-footer-key-bg": self.footer_key_bg,
                "tt-scrim": self.scrim,
            },
        )


def derive_palette(
    name: str,
    label: str,
    accent: str,
    accent2: str | None = None,
    *,
    base: str | None = None,
    panel: str | None = None,
) -> ThemePalette:
    """Build a cohesive, high-contrast dark palette from one or two accent colors."""
    ah, al, asat = _rgb_to_hls(_hex_to_rgb(accent))
    if accent2 is None:
        h2 = (ah + 0.14) % 1.0
        s2 = max(0.35, min(0.85, asat)) if asat > 0.12 else 0.12
        accent2 = _hls_to_hex(h2, 0.74, s2)

    surface_sat = min(0.34, asat * 0.48) if asat > 0.1 else 0.08
    resolved_base = base or _hls_to_hex(ah, 0.068, surface_sat)
    resolved_panel = panel or _mix(resolved_base, _hls_to_hex(ah, 0.115, surface_sat), 0.78)
    line = _mix(resolved_panel, accent, 0.14)
    odd_row = _mix(resolved_base, resolved_panel, 0.45)
    header_bg = _mix(resolved_panel, accent, 0.08)
    hover_bg = _mix(resolved_panel, accent, 0.16)
    button_hover = _mix(resolved_panel, accent, 0.22)
    button_active = _mix(resolved_panel, accent, 0.24)
    cursor_bg = _mix(resolved_panel, accent, 0.28)
    transfer_bg = _mix(resolved_panel, accent, 0.20)
    bar_bg = _mix(resolved_panel, line, 0.65)
    footer_bg = _mix(resolved_base, resolved_panel, 0.85)
    footer_key_bg = _mix(footer_bg, accent, 0.18)

    resolved_accent = _ensure_contrast(_hls_to_hex(ah, max(0.62, min(0.76, al)), min(0.92, asat)), resolved_panel, 4.6)
    h2, l2, s2 = _rgb_to_hls(_hex_to_rgb(accent2))
    resolved_accent2 = _ensure_contrast(_hls_to_hex(h2, max(0.66, min(0.82, l2)), min(0.90, s2)), resolved_panel, 4.2)

    ink = _ensure_contrast(_mix("#eef3ff", resolved_accent, 0.08), resolved_base, 11.0)
    soft = _ensure_contrast(_mix(_hls_to_hex(ah, 0.62, min(0.24, surface_sat + 0.06)), ink, 0.25), resolved_panel, 4.5)
    button_text = _ensure_contrast(_mix(ink, soft, 0.28), resolved_panel, 6.5)
    header_fg = _ensure_contrast(_mix(ink, soft, 0.48), header_bg, 5.2)
    album_fg = _ensure_contrast(_mix(ink, soft, 0.42), resolved_base, 5.5)
    cursor_fg = _ensure_contrast(_mix("#ffffff", resolved_accent, 0.16), cursor_bg, 8.0)
    transfer_fg = _ensure_contrast(_mix(resolved_accent, "#ffffff", 0.35), transfer_bg, 5.8)
    footer_fg = _ensure_contrast(_mix(ink, soft, 0.35), footer_bg, 5.5)

    return ThemePalette(
        name=name,
        label=label,
        base=resolved_base,
        panel=resolved_panel,
        line=line,
        soft=soft,
        ink=ink,
        accent=resolved_accent,
        accent2=resolved_accent2,
        button_text=button_text,
        button_hover=button_hover,
        button_active=button_active,
        header_bg=header_bg,
        header_fg=header_fg,
        odd_row=odd_row,
        cursor_bg=cursor_bg,
        cursor_fg=cursor_fg,
        hover_bg=hover_bg,
        album_fg=album_fg,
        transfer_bg=transfer_bg,
        transfer_fg=transfer_fg,
        bar_bg=bar_bg,
        footer_bg=footer_bg,
        footer_fg=footer_fg,
        footer_key_bg=footer_key_bg,
        scrim=_mix(resolved_base, "#000000", 0.72),
    )


MIDNIGHT = ThemePalette(
    name="midnight",
    label="Midnight",
    base="#0b101b",
    panel="#101827",
    line="#233045",
    soft="#8a9dbb",
    ink="#e5edff",
    accent="#58efd0",
    accent2="#b5a3ff",
    button_text="#c5d1ea",
    button_hover="#223456",
    button_active="#123b41",
    header_bg="#172238",
    header_fg="#9fb1cc",
    odd_row="#0f1624",
    cursor_bg="#15424a",
    cursor_fg="#e0fff9",
    hover_bg="#1a2a40",
    album_fg="#a2b3cd",
    transfer_bg="#152e38",
    transfer_fg="#84e8e2",
    bar_bg="#2b3a50",
    footer_bg="#152033",
    footer_fg="#c4d2e7",
    footer_key_bg="#1d2d43",
    scrim="#02050b",
)

BUILTIN_THEMES: dict[str, ThemePalette] = {
    "midnight": MIDNIGHT,
    "sunset": derive_palette("sunset", "Sunset", "#ff7b72", "#ffd27f", base="#171019", panel="#211623"),
    "forest": derive_palette("forest", "Forest", "#5ce69a", "#c5e898", base="#0c1512", panel="#12201b"),
    "violet": derive_palette("violet", "Violet", "#b589ff", "#f4a3d9", base="#110d1c", panel="#19132a"),
    "ocean": derive_palette("ocean", "Ocean", "#4dd8f0", "#88b8ff", base="#09141d", panel="#10202e"),
    "amber": derive_palette("amber", "Amber", "#f5b841", "#f08a5d", base="#16120c", panel="#211b12"),
    "rose": derive_palette("rose", "Rose", "#f47fa5", "#d8a6ff", base="#181016", panel="#241821"),
    "mono": derive_palette("mono", "Mono", "#dce4ee", "#9aa6b5", base="#101214", panel="#181b1f"),
    "vaporwave": derive_palette("vaporwave", "Vaporwave", "#ff71ce", "#01cdfe", base="#140a20", panel="#1e1030"),
    "synthwave": derive_palette("synthwave", "Synthwave", "#ff2a85", "#ffd319", base="#12091c", panel="#1c0e2b"),
    "matcha": derive_palette("matcha", "Matcha", "#98e08e", "#f5d796", base="#0e1410", panel="#152018"),
}


def party_palette_at(phase: float) -> ThemePalette:
    """Generate a vibrant, high-contrast neon palette rotating smoothly around the hue wheel."""
    h = phase % 1.0
    h2 = (h + 0.22) % 1.0
    accent = _hls_to_hex(h, 0.68, 0.90)
    accent2 = _hls_to_hex(h2, 0.72, 0.88)
    return derive_palette("party", "Party", accent, accent2)


def _hue_distance(bin_a: int, bin_b: int, num_bins: int) -> int:
    diff = abs(bin_a - bin_b)
    return min(diff, num_bins - diff)


def extract_palette_from_image(image: Image.Image, *, name: str = ADAPTIVE_THEME_NAME, label: str = "Adaptive") -> ThemePalette:
    """Extract a readable dark adaptive theme palette from an album cover image."""
    thumb = image.convert("RGB").resize((48, 48), Image.Resampling.BILINEAR)
    pixels = list(thumb.get_flattened_data() if hasattr(thumb, "get_flattened_data") else thumb.getdata())
    if not pixels:
        return replace(MIDNIGHT, name=name, label=label)

    num_bins = 24
    bin_weights = [0.0] * num_bins
    bin_rgb = [[0.0, 0.0, 0.0] for _ in range(num_bins)]
    total_r = total_g = total_b = 0.0

    for r, g, b in pixels:
        total_r += r
        total_g += g
        total_b += b
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if v < 0.14 or s < 0.18:
            continue
        # Favor rich, mid-to-bright colors over near-black or washed-out highlights.
        val_weight = 1.0 - abs(v - 0.68) * 0.65
        weight = (s ** 1.35) * max(0.25, val_weight)
        idx = int(h * num_bins) % num_bins
        bin_weights[idx] += weight
        bin_rgb[idx][0] += r * weight
        bin_rgb[idx][1] += g * weight
        bin_rgb[idx][2] += b * weight

    n = len(pixels)
    avg_rgb = (int(total_r / n), int(total_g / n), int(total_b / n))
    best_weight = max(bin_weights)
    if best_weight <= 0.0:
        # Monochrome / very desaturated cover art.
        ah, _, asat = _rgb_to_hls(avg_rgb)
        tint_sat = min(0.18, asat)
        accent = _hls_to_hex(ah, 0.74, tint_sat)
        accent2 = _hls_to_hex((ah + 0.08) % 1.0, 0.66, tint_sat)
        return derive_palette(name, label, accent, accent2)

    best_idx = max(range(num_bins), key=lambda i: bin_weights[i])
    w1 = bin_weights[best_idx]
    primary_rgb = tuple(int(c / w1) for c in bin_rgb[best_idx])
    accent = _rgb_to_hex(primary_rgb)

    # Pick a distinct secondary hue at least ~45 degrees away when present.
    secondary_candidates = [
        i for i in range(num_bins)
        if bin_weights[i] > best_weight * 0.18 and _hue_distance(i, best_idx, num_bins) >= 3
    ]
    if secondary_candidates:
        sec_idx = max(secondary_candidates, key=lambda i: bin_weights[i])
        w2 = bin_weights[sec_idx]
        accent2 = _rgb_to_hex(tuple(int(c / w2) for c in bin_rgb[sec_idx]))
    else:
        accent2 = None

    return derive_palette(name, label, accent, accent2)


def palette_from_colors(
    colors: tuple[tuple[int, int, int], ...],
    *,
    name: str = ADAPTIVE_THEME_NAME,
    label: str = "Adaptive",
) -> ThemePalette:
    """Build an adaptive palette from a small set of RGB tuples (e.g. fallback artwork)."""
    if not colors:
        return replace(MIDNIGHT, name=name, label=label)
    # Pick the most saturated color as primary, and a distinct one as secondary.
    scored = sorted(colors, key=lambda c: _rgb_to_hls(c)[2] * (0.4 + _rgb_to_hls(c)[1]), reverse=True)
    primary = scored[0]
    primary_h = _rgb_to_hls(primary)[0]
    secondary = None
    for candidate in scored[1:]:
        ch = _rgb_to_hls(candidate)[0]
        dist = min(abs(ch - primary_h), 1.0 - abs(ch - primary_h))
        if dist >= 0.08:
            secondary = _rgb_to_hex(candidate)
            break
    return derive_palette(name, label, _rgb_to_hex(primary), secondary)


def load_custom_themes(path: Path | str | None = None) -> dict[str, ThemePalette]:
    """Load optional user-defined themes from ~/.config/tidal-tui/themes.json."""
    target = Path(path).expanduser() if path is not None else themes_path()
    if not target.exists():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}

    custom: dict[str, ThemePalette] = {}
    for raw_name, spec in raw.items():
        if not isinstance(raw_name, str) or not isinstance(spec, dict):
            continue
        name = raw_name.strip().lower()
        if not name or name == ADAPTIVE_THEME_NAME:
            continue
        label = str(spec.get("label") or name.replace("-", " ").replace("_", " ").title()).strip()
        accent = _normalize_hex(spec.get("accent") or spec.get("primary"))
        accent2 = _normalize_hex(spec.get("accent2") or spec.get("secondary"))
        base = _normalize_hex(spec.get("base") or spec.get("background"))
        panel = _normalize_hex(spec.get("panel") or spec.get("surface"))
        if accent:
            palette = derive_palette(name, label, accent, accent2, base=base, panel=panel)
        else:
            palette = replace(MIDNIGHT, name=name, label=label)

        overrides: dict[str, str] = {}
        for field_name in (
            "base", "panel", "line", "soft", "ink", "accent", "accent2",
            "button_text", "button_hover", "button_active",
            "header_bg", "header_fg", "odd_row", "cursor_bg", "cursor_fg",
            "hover_bg", "album_fg", "transfer_bg", "transfer_fg",
            "bar_bg", "footer_bg", "footer_fg", "footer_key_bg", "scrim",
        ):
            hex_val = _normalize_hex(spec.get(field_name))
            if hex_val:
                overrides[field_name] = hex_val
        if overrides:
            palette = replace(palette, **overrides)
        custom[name] = palette
    return custom


def load_all_themes(path: Path | str | None = None) -> dict[str, ThemePalette]:
    """Return ordered built-in + custom themes (excluding the dynamic adaptive entry)."""
    themes = dict(BUILTIN_THEMES)
    themes.update(load_custom_themes(path))
    return themes


def load_theme_preference(path: Path | str | None = None) -> str:
    target = Path(path).expanduser() if path is not None else config_path()
    if not target.exists():
        return DEFAULT_THEME_NAME
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DEFAULT_THEME_NAME
    if isinstance(loaded, dict) and isinstance(loaded.get("theme"), str) and loaded["theme"].strip():
        return loaded["theme"].strip().lower()
    return DEFAULT_THEME_NAME


def save_theme_preference(theme_name: str, path: Path | str | None = None) -> Path:
    target = Path(path).expanduser() if path is not None else config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload: dict = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload = loaded
        except (OSError, json.JSONDecodeError):
            payload = {}
    payload["theme"] = str(theme_name).strip().lower() or DEFAULT_THEME_NAME
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return target
