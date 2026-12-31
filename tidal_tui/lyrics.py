"""LRC synced lyrics parser, renderer, and atmospheric demo lyrics."""
from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass

from rich.style import Style
from rich.text import Text

from .themes import ThemePalette

_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]")


@dataclass(frozen=True)
class LyricLine:
    time: float | None
    text: str


@dataclass(frozen=True)
class LyricsData:
    lines: tuple[LyricLine, ...]
    synced: bool
    source: str = ""


def parse_lyrics(subtitles: str = "", plain_text: str = "", source: str = "") -> LyricsData:
    """Parse LRC-formatted subtitles or fall back to plain unsynced lyrics."""
    parsed: list[LyricLine] = []
    if subtitles:
        for raw_line in subtitles.splitlines():
            tags = list(_LRC_TAG_RE.finditer(raw_line))
            if not tags:
                continue
            text = _LRC_TAG_RE.sub("", raw_line).strip()
            if not text:
                continue
            for match in tags:
                minutes = int(match.group(1))
                seconds = int(match.group(2))
                frac_raw = match.group(3)
                if frac_raw is None:
                    frac = 0.0
                elif len(frac_raw) == 1:
                    frac = int(frac_raw) / 10.0
                elif len(frac_raw) == 2:
                    frac = int(frac_raw) / 100.0
                else:
                    frac = int(frac_raw) / 1000.0
                parsed.append(LyricLine(time=minutes * 60 + seconds + frac, text=text))

    if parsed:
        parsed.sort(key=lambda line: line.time if line.time is not None else 0.0)
        return LyricsData(lines=tuple(parsed), synced=True, source=source)

    plain_source = plain_text or ""
    if not plain_source and subtitles:
        plain_source = _LRC_TAG_RE.sub("", subtitles)
    plain_lines = tuple(
        LyricLine(time=None, text=line.strip())
        for line in plain_source.splitlines()
        if line.strip()
    )
    return LyricsData(lines=plain_lines, synced=False, source=source)


def active_lyric_index(data: LyricsData, position: float) -> int:
    """Return the index of the active synced lyric line at playback `position`."""
    if not data.lines or not data.synced:
        return -1
    active = -1
    threshold = position + 0.15
    for idx, line in enumerate(data.lines):
        if line.time is not None and line.time <= threshold:
            active = idx
        elif line.time is not None and line.time > threshold:
            break
    return active


def _wrap_line(text: str, max_width: int) -> list[str]:
    wrapped = textwrap.wrap(text, width=max(10, max_width), break_long_words=True, break_on_hyphens=True)
    return wrapped or [""]


def render_lyrics(
    data: LyricsData,
    position: float,
    palette: ThemePalette,
    *,
    height: int = 14,
    width: int = 28,
    title: str = "",
    artist: str = "",
) -> Text:
    """Render synced or plain lyrics cleanly sized for a sidebar panel or fullscreen stage."""
    out = Text(no_wrap=True)
    if not data.lines:
        out.append("♪\n", Style(color=palette.accent, bold=True))
        out.append("No lyrics available\nfor this track", Style(color=palette.soft))
        return out

    wrap_w = max(12, width - 3)
    h = max(4, height)

    if not data.synced:
        # Gently display plain lyrics starting from the top (or scrollable container).
        if title:
            out.append(f"♪ {title}\n", Style(color=palette.accent, bold=True))
        if artist:
            out.append(f"{artist}\n\n", Style(color=palette.soft))
        rendered = 0
        for line in data.lines:
            for chunk in _wrap_line(line.text, wrap_w):
                out.append(chunk + "\n", Style(color=palette.ink))
                rendered += 1
                if rendered >= max(h * 3, 60):
                    return out
        return out

    active_idx = active_lyric_index(data, position)
    lines_out: list[tuple[str, Style]] = []

    if active_idx < 0:
        dots = "· · ♪ · ·" if int(position * 2) % 2 == 0 else "· ♪ · ♪ ·"
        lines_out.append((dots, Style(color=palette.accent, bold=True)))
        for idx, line in enumerate(data.lines[:h]):
            st = Style(color=palette.button_text if idx < 2 else palette.soft)
            for chunk in _wrap_line(line.text, wrap_w):
                lines_out.append((chunk, st))
    else:
        # Center active line within the viewport height.
        before_budget = max(1, (h - 2) // 2)
        start = max(0, active_idx - before_budget)
        end = min(len(data.lines), start + h + 2)
        for idx in range(start, end):
            line = data.lines[idx]
            if idx < active_idx:
                st = Style(color=palette.soft)
                prefix = "  "
            elif idx == active_idx:
                st = Style(color=palette.accent, bold=True)
                prefix = "▸ "
            else:
                distance = idx - active_idx
                st = Style(color=palette.button_text if distance <= 2 else palette.soft)
                prefix = "  "
            chunks = _wrap_line(line.text, wrap_w)
            for c_idx, chunk in enumerate(chunks):
                lead = prefix if c_idx == 0 else "  "
                lines_out.append((lead + chunk, st))

    # Trim vertically so the active line remains prominently centered.
    if active_idx >= 0 and len(lines_out) > h:
        target_row = next((i for i, (txt, _) in enumerate(lines_out) if txt.startswith("▸ ")), 0)
        top = max(0, target_row - h // 2)
        top = min(top, max(0, len(lines_out) - h))
        lines_out = lines_out[top : top + h]
    else:
        lines_out = lines_out[:h]

    for i, (txt, st) in enumerate(lines_out):
        out.append(txt, st)
        if i < len(lines_out) - 1:
            out.append("\n")
    return out


_DEMO_LRC: dict[str, str] = {
    "Weightless": (
        "[00:00.00]♪ Slow tide drifting beneath the glass\n"
        "[00:06.00]Breathe out the static, let the hour pass\n"
        "[00:13.50]Sixty beats down into silver air\n"
        "[00:21.00]No rush, no noise, nothing left to bear\n"
        "[00:30.00]Chimes hang quiet in the cobalt blue\n"
        "[00:40.00]Gravity loosens as the night rolls through\n"
        "[00:52.00]Soft low waves fold over every thought\n"
        "[01:05.00]Suspended gently where the clocks forgot\n"
        "[01:20.00]♪ Drift wider into warm reverb\n"
        "[01:40.00]Every pulse softer than the one before\n"
    ),
    "Open Eye Signal": (
        "[00:00.00]♪ Sub-bass waking up the midnight room\n"
        "[00:05.00]One crisp spark cutting through the gloom\n"
        "[00:11.00]Click, lock, shimmer — hear the engine rise\n"
        "[00:18.00]Neon reflections crossing open eyes\n"
        "[00:26.00]Kick hits deeper as the synth unfolds\n"
        "[00:35.00]Warm analog dust in the stereo hold\n"
        "[00:45.00]Ride the crescendo past the city lights\n"
        "[00:56.00]Everything vibrates in harmonic flight\n"
        "[01:10.00]♪ Hold the signal steady\n"
    ),
    "A Walk": (
        "[00:00.00]♪ Golden sunlight pouring through the blinds\n"
        "[00:05.50]Tape loops humming where the coast unwinds\n"
        "[00:12.00]Footsteps easy on the salt-washed pier\n"
        "[00:19.50]Every chord glowing bright and crystal clear\n"
        "[00:28.00]Chasing horizons down a pastel lane\n"
        "[00:37.00]Warm guitars dancing in the summer grain\n"
        "[00:47.00]No map needed when the rhythm leads\n"
        "[00:58.00]♪ Just the sky and the open breeze\n"
    ),
    "Kerala": (
        "[00:00.00]♪ Sliced vocal echoes spinning out in space\n"
        "[00:04.50]Harp strings sparkle in a shifting grace\n"
        "[00:10.00]Heartbeat skipping on the broken snare\n"
        "[00:16.50]Raindrops glittering in monsoon air\n"
        "[00:24.00]Flip the sample till it starts to soar\n"
        "[00:32.00]Light breaks softly on the temple floor\n"
        "[00:41.00]Turn it up louder, let the colors bleed\n"
        "[00:50.00]♪ Lost in the pocket at electric speed\n"
    ),
    "Says": (
        "[00:00.00]♪ Felt keys breathing in a wooden hall\n"
        "[00:06.00]Quiet arpeggios climb along the wall\n"
        "[00:13.00]Every note gathers like a coming storm\n"
        "[00:21.00]Delicate hammers glowing bright and warm\n"
        "[00:30.00]Layers multiplying in the candlelight\n"
        "[00:40.00]Building higher through the silent night\n"
        "[00:51.00]Hold your breath — wait for the bloom\n"
        "[01:02.00]♪ One vast chord fills the whole room\n"
    ),
    "Dayvan Cowboy": (
        "[00:00.00]♪ Distant radio crackles through the pines\n"
        "[00:06.00]Stratosphere falling into blurred white lines\n"
        "[00:13.00]Drums roll heavy off the canyon rim\n"
        "[00:20.00]Vintage tape glowing amber and dim\n"
        "[00:29.00]Surf guitar soaring over clouds of haze\n"
        "[00:38.00]Polaroid memories of brighter days\n"
        "[00:48.00]Catch the updraft past the setting sun\n"
        "[00:59.00]♪ Wide open sky till the fade-out runs\n"
    ),
}


def demo_lyrics_for(item) -> tuple[str, str]:
    """Return atmospheric synced demo lyrics for offline exploration."""
    title = getattr(item, "title", "") if item is not None else ""
    if title in _DEMO_LRC:
        return _DEMO_LRC[title], ""
    generic = (
        f"[00:00.00]♪ {title or 'Now Playing'}\n"
        "[00:05.00]Press W again to return to album art\n"
        "[00:11.00]Press V to switch visualizers · ⇧V for fullscreen FX\n"
        "[00:18.00]Try 4 Slowed+Reverb · 5 Nightcore · 6 8D Spatial\n"
        "[00:26.00]Press X for Vibe Roulette or G for Track Radio\n"
        "[00:35.00]♪ Enjoy the music\n"
    )
    return generic, ""
