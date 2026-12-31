"""Synced LRC karaoke lyrics parser, renderers, and atmospheric demo lyrics."""
from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass
from functools import lru_cache

from rich.style import Style
from rich.text import Text

from .themes import ThemePalette

_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]")

LYRIC_STYLES: tuple[str, ...] = ("spotlight", "typewriter", "banner")
LYRIC_STYLE_LABELS: dict[str, str] = {
    "spotlight": "Spotlight",
    "typewriter": "Typewriter",
    "banner": "Banner",
}
_STYLE_SHORT_LABELS: dict[str, str] = {
    "spotlight": "Spot",
    "typewriter": "Type",
    "banner": "Banner",
}

_DOT_FRAMES: tuple[str, ...] = (
    "●  ·  ·",
    "·  ●  ·",
    "·  ·  ●",
    "·  ●  ·",
)


def lyric_style_short_label(style_mode: str) -> str:
    return _STYLE_SHORT_LABELS.get(style_mode, style_mode.title())


@dataclass(frozen=True)
class LyricLine:
    time: float | None
    text: str


@dataclass(frozen=True)
class LyricsData:
    lines: tuple[LyricLine, ...]
    synced: bool
    source: str = ""


@lru_cache(maxsize=64)
def _lyric_styles(
    accent: str,
    accent2: str,
    ink: str,
    button_text: str,
    soft: str,
    line: str,
) -> dict[str, Style]:
    """Cache Rich Style objects per palette so karaoke sweeps allocate zero Styles."""
    return {
        "sung": Style(color=accent, bold=True),
        "spark": Style(color=accent2, bold=True),
        "unsung": Style(color=ink, bold=True),
        "near": Style(color=button_text),
        "far": Style(color=soft),
        "dim": Style(color=soft, dim=True),
        "border": Style(color=line),
        "bar_fill": Style(color=accent, bold=True),
        "bar_head": Style(color=accent2, bold=True),
        "bar_empty": Style(color=line),
        "header": Style(color=accent, bold=True),
        "badge": Style(color=soft),
        "plain": Style(color=ink),
    }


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


def line_timing(
    data: LyricsData,
    active_idx: int,
    position: float,
    duration: float = 0.0,
) -> tuple[float, float]:
    """Return `(progress_0_to_1, seconds_until_next)` for the active lyric line."""
    if not data.synced or not data.lines:
        return 0.0, 0.0
    if active_idx < 0:
        first_t = data.lines[0].time or 0.0
        return 0.0, max(0.0, first_t - position)
    start = data.lines[active_idx].time or 0.0
    if active_idx + 1 < len(data.lines) and data.lines[active_idx + 1].time is not None:
        raw_next = data.lines[active_idx + 1].time or start
    elif duration > start:
        raw_next = min(duration, start + 5.0)
    else:
        raw_next = start + 5.0
    span = max(1.2, min(12.0, raw_next - start))
    progress = max(0.0, min(1.0, (position - start) / span))
    return progress, max(0.0, raw_next - position)


def _wrap_line(text: str, max_width: int) -> list[str]:
    wrapped = textwrap.wrap(text, width=max(10, max_width), break_long_words=True, break_on_hyphens=True)
    return wrapped or [""]


def _append_karaoke_text(
    out: Text,
    text: str,
    progress: float,
    style_mode: str,
    st: dict[str, Style],
) -> None:
    """Append a single lyric line with karaoke sweep or typewriter reveal."""
    if not text:
        return
    p = max(0.0, min(1.0, progress))
    if style_mode == "typewriter":
        words = text.split(" ")
        n_words = len(words)
        shown = min(n_words, max(1, int(p * (n_words + 0.35))))
        sung_part = " ".join(words[: max(0, shown - 1)])
        cur_word = words[shown - 1]
        rest_part = " ".join(words[shown:])
        if sung_part:
            out.append(sung_part + " ", st["sung"])
        out.append(cur_word, st["spark"])
        if p < 0.99:
            out.append("▌", st["spark"])
        if rest_part:
            out.append(" " + rest_part, st["dim"])
        return

    split = int(round(p * len(text)))
    if split <= 0:
        out.append(text[0], st["spark"])
        if len(text) > 1:
            out.append(text[1:], st["unsung"])
    elif split >= len(text):
        out.append(text, st["sung"])
    else:
        out.append(text[:split], st["sung"])
        out.append(text[split], st["spark"])
        if split + 1 < len(text):
            out.append(text[split + 1 :], st["unsung"])


def _append_progress_bar(
    out: Text,
    width: int,
    progress: float,
    st: dict[str, Style],
    *,
    fill_char: str = "━",
    head_char: str = "╸",
    empty_char: str = "─",
) -> None:
    w = max(4, width)
    filled = max(0, min(w, int(round(max(0.0, min(1.0, progress)) * w))))
    if filled > 0:
        out.append(fill_char * (filled - (1 if filled < w else 0)), st["bar_fill"])
    if filled < w:
        out.append(head_char, st["bar_head"])
        rem = w - filled - (1 if filled > 0 else 0)
        if filled == 0:
            rem = w - 1
        if rem > 0:
            out.append(empty_char * rem, st["bar_empty"])


def _instrumental_cue_text(t: float, seconds_until_next: float, st: dict[str, Style]) -> Text:
    cue = Text(no_wrap=True)
    cue.append(_DOT_FRAMES[int(t * 2.5) % len(_DOT_FRAMES)], st["sung"])
    if 1.0 <= seconds_until_next <= 30.0:
        cue.append(f"  {int(seconds_until_next) + 1}s", st["far"])
    return cue


def _center_pad(content_len: int, width: int) -> str:
    if width <= content_len:
        return ""
    return " " * ((width - content_len) // 2)


def render_lyrics(
    data: LyricsData,
    position: float,
    palette: ThemePalette,
    *,
    height: int = 14,
    width: int = 28,
    title: str = "",
    artist: str = "",
    style_mode: str = "spotlight",
    fullscreen: bool = False,
    t: float = 0.0,
    duration: float = 0.0,
    source: str = "",
    playing: bool = True,
) -> Text:
    """Render clean, restrained karaoke-synced or plain scrolled lyrics."""
    st = _lyric_styles(palette.accent, palette.accent2, palette.ink, palette.button_text, palette.soft, palette.line)
    out = Text(no_wrap=True)
    if not data.lines:
        if fullscreen and title:
            hdr = f"◆  {title}" + (f"  ·  {artist}" if artist else "")
            out.append(_center_pad(len(hdr), width) + hdr + "\n\n", st["header"])
        out.append((_center_pad(1, width) if fullscreen else "") + "♪\n", st["sung"])
        msg = "No lyrics available"
        out.append((_center_pad(len(msg), width) if fullscreen else "") + msg, st["far"])
        return out

    mode = style_mode if style_mode in LYRIC_STYLES else "spotlight"
    resolved_source = source or data.source
    wrap_w = max(12, min(width - (10 if fullscreen else 4), 66 if fullscreen else width - 4))
    h = max(4, height)

    if not data.synced:
        header_lines = 0
        if title:
            hdr = f"◆  {title}" if fullscreen else title
            out.append((_center_pad(len(hdr), width) if fullscreen else "") + hdr + "\n", st["header"])
            header_lines += 1
        if artist:
            sub = artist + (f"  ·  {resolved_source}" if resolved_source else "")
            out.append((_center_pad(len(sub), width) if fullscreen else "") + sub + "\n\n", st["far"])
            header_lines += 2
        expanded: list[str] = []
        for line in data.lines:
            expanded.extend(_wrap_line(line.text, wrap_w))
        view_h = max(3, h - header_lines)
        if duration > 0 and len(expanded) > view_h:
            frac = max(0.0, min(1.0, position / duration))
            start = int(frac * (len(expanded) - view_h))
        else:
            start = 0
        visible = expanded[start : start + view_h]
        for row_idx, chunk in enumerate(visible):
            if fullscreen:
                out.append(_center_pad(len(chunk), width))
            out.append(chunk, st["plain"])
            if row_idx < len(visible) - 1:
                out.append("\n")
        return out

    active_idx = active_lyric_index(data, position)
    progress, until_next = line_timing(data, active_idx, position, duration)

    header_rows: list[Text] = []
    if fullscreen:
        if title:
            hdr = Text(no_wrap=True)
            hdr.append("◆  ", st["sung"])
            hdr.append(title, st["header"])
            if artist:
                hdr.append(f"  ·  {artist}", st["near"])
            header_rows.append(hdr)
        badge_parts = [LYRIC_STYLE_LABELS.get(mode, mode)]
        if resolved_source:
            badge_parts.append(resolved_source)
        badge_parts.append("Synced")
        header_rows.append(Text("  ·  ".join(badge_parts), style=st["badge"], no_wrap=True))
        header_rows.append(Text(""))

    footer_bar = fullscreen and mode != "banner"
    body_budget = max(3, h - len(header_rows) - (2 if footer_bar else 0))

    rows: list[tuple[int, object, bool]] = []
    if active_idx < 0:
        cue = _instrumental_cue_text(t, until_next, st)
        rows.append((len(cue.plain), lambda o, c=cue: o.append_text(c), True))
        if fullscreen:
            rows.append((0, lambda o: None, False))
        for idx, line in enumerate(data.lines[:body_budget]):
            line_style = st["near"] if idx < 2 else (st["far"] if idx < 4 else st["dim"])
            for chunk in _wrap_line(line.text, wrap_w):
                rows.append((len(chunk), lambda o, ch=chunk, s=line_style: o.append(ch, s), False))
    else:
        before_budget = max(1, (body_budget - (4 if fullscreen else 2)) // 2)
        start = max(0, active_idx - before_budget)
        end = min(len(data.lines), start + body_budget + 2)
        for idx in range(start, end):
            line = data.lines[idx]
            dist = abs(idx - active_idx)
            if idx == active_idx:
                if fullscreen and rows:
                    rows.append((0, lambda o: None, False))
                chunks = _wrap_line(line.text, wrap_w - (6 if mode == "banner" else 2))
                total_chars = sum(len(c) for c in chunks)
                if mode == "banner":
                    inner_w = max(len(c) for c in chunks) + 4
                    inner_w = min(max(14, width - (12 if fullscreen else 4)), inner_w)
                    top = f"╭{'─' * inner_w}╮"
                    rows.append((len(top), lambda o, tx=top: o.append(tx, st["border"]), True))
                    consumed = 0
                    for chunk in chunks:
                        seg_p = (
                            max(0.0, min(1.0, (progress * total_chars - consumed) / max(1, len(chunk))))
                            if total_chars > 0
                            else progress
                        )
                        consumed += len(chunk)
                        pad_r = max(0, inner_w - 4 - len(chunk))

                        def _append_banner_line(o, ch=chunk, sp=seg_p, pr=pad_r):
                            o.append("│  ", st["border"])
                            _append_karaoke_text(o, ch, sp, "spotlight", st)
                            if pr:
                                o.append(" " * pr)
                            o.append("  │", st["border"])

                        rows.append((inner_w + 2, _append_banner_line, True))

                    def _append_banner_bot(o, iw=inner_w, prg=progress):
                        o.append("╰", st["border"])
                        _append_progress_bar(o, iw, prg, st)
                        o.append("╯", st["border"])

                    rows.append((inner_w + 2, _append_banner_bot, True))
                else:
                    consumed = 0
                    for c_idx, chunk in enumerate(chunks):
                        lead = "▸ " if c_idx == 0 else "  "
                        seg_p = (
                            max(0.0, min(1.0, (progress * total_chars - consumed) / max(1, len(chunk))))
                            if total_chars > 0
                            else progress
                        )
                        consumed += len(chunk)
                        extra_cursor = 1 if (mode == "typewriter" and seg_p < 0.99) else 0

                        def _append_active(o, ld=lead, ch=chunk, sp=seg_p):
                            o.append(ld, st["sung"])
                            _append_karaoke_text(o, ch, sp, mode, st)

                        rows.append((len(lead) + len(chunk) + extra_cursor, _append_active, True))
                if fullscreen:
                    rows.append((0, lambda o: None, False))
            else:
                line_style = st["near"] if dist == 1 else (st["far"] if dist == 2 else st["dim"])
                lead = "" if fullscreen else "  "
                for chunk in _wrap_line(line.text, wrap_w):
                    txt = lead + chunk
                    rows.append((len(txt), lambda o, tx=txt, s=line_style: o.append(tx, s), False))

    if active_idx >= 0 and len(rows) > body_budget:
        active_row = next((i for i, (_, _, is_act) in enumerate(rows) if is_act), 0)
        top_idx = max(0, active_row - body_budget // 2)
        top_idx = min(top_idx, max(0, len(rows) - body_budget))
        rows = rows[top_idx : top_idx + body_budget]
    else:
        rows = rows[:body_budget]

    # Vertically center the lyric block inside the fullscreen stage so there's no dead bottom gap.
    if fullscreen:
        used_rows = len(header_rows) + len(rows) + (2 if footer_bar else 0)
        top_pad = max(0, (h - used_rows) // 2)
        if top_pad:
            out.append("\n" * top_pad)

    for h_row in header_rows:
        if fullscreen:
            out.append(_center_pad(len(h_row.plain), width))
        out.append_text(h_row)
        out.append("\n")

    for row_idx, (content_len, append_fn, _) in enumerate(rows):
        if fullscreen and content_len > 0:
            out.append(_center_pad(content_len, width))
        append_fn(out)
        if row_idx < len(rows) - 1:
            out.append("\n")

    if footer_bar:
        bar_w = max(16, min(36, width - 16))
        out.append("\n\n" + _center_pad(bar_w, width))
        _append_progress_bar(out, bar_w, progress, st)

    return out


def render_lyric_ticker(
    data: LyricsData,
    position: float,
    palette: ThemePalette,
    *,
    width: int = 80,
    style_mode: str = "spotlight",
    t: float = 0.0,
    duration: float = 0.0,
    playing: bool = True,
) -> Text:
    """Render a restrained 1-line karaoke subtitle strip above the player bar."""
    st = _lyric_styles(palette.accent, palette.accent2, palette.ink, palette.button_text, palette.soft, palette.line)
    out = Text(no_wrap=True)
    if not data.lines or not data.synced:
        return out

    w = max(24, width)
    active_idx = active_lyric_index(data, position)
    progress, until_next = line_timing(data, active_idx, position, duration)
    icon = "♪ "
    out.append(icon, st["sung"])

    bar_w = 8 if w >= 60 else 0
    reserved = len(icon) + (bar_w + 3 if bar_w else 0)
    text_budget = max(10, w - reserved)

    if active_idx < 0:
        cue = _instrumental_cue_text(t, until_next, st)
        out.append_text(cue)
        used = len(icon) + len(cue.plain)
        teaser = data.lines[0].text
        rem = w - used - 5
        if rem >= 8:
            clipped = teaser if len(teaser) <= rem else teaser[: rem - 1] + "…"
            out.append("  ·  " + clipped, st["far"])
    else:
        raw_text = data.lines[active_idx].text
        clipped = raw_text if len(raw_text) <= text_budget else raw_text[: max(4, text_budget - 1)] + "…"
        mode = "typewriter" if style_mode == "typewriter" else "spotlight"
        _append_karaoke_text(out, clipped, progress, mode, st)
        if bar_w:
            out.append("   ")
            _append_progress_bar(out, bar_w, progress, st)

    return out


_DEMO_LRC: dict[str, str] = {
    "Weightless": (
        "[00:00.00]Slow tide drifting beneath the glass\n"
        "[00:06.00]Breathe out the static, let the hour pass\n"
        "[00:13.50]Sixty beats down into silver air\n"
        "[00:21.00]No rush, no noise, nothing left to bear\n"
        "[00:30.00]Chimes hang quiet in the cobalt blue\n"
        "[00:40.00]Gravity loosens as the night rolls through\n"
        "[00:52.00]Soft low waves fold over every thought\n"
        "[01:05.00]Suspended gently where the clocks forgot\n"
        "[01:20.00]Drift wider into warm reverb\n"
        "[01:40.00]Every pulse softer than the one before\n"
    ),
    "Open Eye Signal": (
        "[00:00.00]Sub-bass waking up the midnight room\n"
        "[00:05.00]One crisp spark cutting through the gloom\n"
        "[00:11.00]Click, lock, shimmer — hear the engine rise\n"
        "[00:18.00]Neon reflections crossing open eyes\n"
        "[00:26.00]Kick hits deeper as the synth unfolds\n"
        "[00:35.00]Warm analog dust in the stereo hold\n"
        "[00:45.00]Ride the crescendo past the city lights\n"
        "[00:56.00]Everything vibrates in harmonic flight\n"
        "[01:10.00]Hold the signal steady\n"
    ),
    "A Walk": (
        "[00:00.00]Golden sunlight pouring through the blinds\n"
        "[00:05.50]Tape loops humming where the coast unwinds\n"
        "[00:12.00]Footsteps easy on the salt-washed pier\n"
        "[00:19.50]Every chord glowing bright and crystal clear\n"
        "[00:28.00]Chasing horizons down a pastel lane\n"
        "[00:37.00]Warm guitars dancing in the summer grain\n"
        "[00:47.00]No map needed when the rhythm leads\n"
        "[00:58.00]Just the sky and the open breeze\n"
    ),
    "Kerala": (
        "[00:00.00]Sliced vocal echoes spinning out in space\n"
        "[00:04.50]Harp strings sparkle in a shifting grace\n"
        "[00:10.00]Heartbeat skipping on the broken snare\n"
        "[00:16.50]Raindrops glittering in monsoon air\n"
        "[00:24.00]Flip the sample till it starts to soar\n"
        "[00:32.00]Light breaks softly on the temple floor\n"
        "[00:41.00]Turn it up louder, let the colors bleed\n"
        "[00:50.00]Lost in the pocket at electric speed\n"
    ),
    "Says": (
        "[00:00.00]Felt keys breathing in a wooden hall\n"
        "[00:06.00]Quiet arpeggios climb along the wall\n"
        "[00:13.00]Every note gathers like a coming storm\n"
        "[00:21.00]Delicate hammers glowing bright and warm\n"
        "[00:30.00]Layers multiplying in the candlelight\n"
        "[00:40.00]Building higher through the silent night\n"
        "[00:51.00]Hold your breath — wait for the bloom\n"
        "[01:02.00]One vast chord fills the whole room\n"
    ),
    "Dayvan Cowboy": (
        "[00:00.00]Distant radio crackles through the pines\n"
        "[00:06.00]Stratosphere falling into blurred white lines\n"
        "[00:13.00]Drums roll heavy off the canyon rim\n"
        "[00:20.00]Vintage tape glowing amber and dim\n"
        "[00:29.00]Surf guitar soaring over clouds of haze\n"
        "[00:38.00]Polaroid memories of brighter days\n"
        "[00:48.00]Catch the updraft past the setting sun\n"
        "[00:59.00]Wide open sky till the fade-out runs\n"
    ),
}


def demo_lyrics_for(item) -> tuple[str, str]:
    """Return atmospheric synced demo lyrics for offline exploration."""
    title = getattr(item, "title", "") if item is not None else ""
    if title in _DEMO_LRC:
        return _DEMO_LRC[title], ""
    generic = (
        f"[00:00.00]{title or 'Now Playing'}\n"
        "[00:05.00]Press W for sidebar lyrics · ⇧W for stage view\n"
        "[00:11.00]Press K to switch Spotlight · Typewriter · Banner\n"
        "[00:18.00]Jump lines with , and .\n"
    )
    return generic, ""
