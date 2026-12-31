"""Live session stats, track DNA formatting, and playful milestone badges."""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Badge:
    id: str
    icon: str
    title: str
    description: str


ALL_BADGES: tuple[Badge, ...] = (
    Badge("first_spin", "🎧", "First Spin", "Play your first track"),
    Badge("on_a_roll", "🔥", "On a Roll", "Spin 3+ tracks in one session"),
    Badge("reverb_dreamer", "🐌", "Reverb Dreamer", "Enter Slowed + Reverb mode"),
    Badge("hyperdrive", "⚡", "Hyperdrive", "Activate Nightcore or speed ≥ 1.25×"),
    Badge("spatial_8d", "🌀", "8D Voyager", "Activate 8D Spatial audio"),
    Badge("shower_singer", "🎤", "Shower Singer", "Open live synced lyrics"),
    Badge("radio_surfer", "📻", "Radio Surfer", "Launch Track Radio"),
    Badge("feeling_lucky", "🎰", "Feeling Lucky", "Spin Vibe Roulette"),
    Badge("loop_architect", "🔁", "Loop Architect", "Create an A-B Loop"),
    Badge("party_animal", "🌈", "Party Animal", "Activate Party Mode"),
    Badge("taste_maker", "♥", "Taste Maker", "Heart a track"),
    Badge("chameleon", "🎨", "Chameleon", "Try 3+ themes in one session"),
)

_BADGE_MAP: dict[str, Badge] = {b.id: b for b in ALL_BADGES}


def _short_quality(raw: str) -> str:
    q = (raw or "").strip().upper()
    if "HI_RES" in q:
        return "HI-RES"
    if "LOSSLESS" in q:
        return "FLAC"
    if "HIGH" in q:
        return "320K"
    if "LOW" in q:
        return "AAC"
    return q.replace("_", " ") if q else ""


def format_track_dna(item, *, liked: bool = False) -> str:
    """Format concise metadata badges for the currently playing track."""
    if item is None:
        return ""
    parts: list[str] = []
    if liked:
        parts.append("♥")
    quality = _short_quality(getattr(item, "audio_quality", ""))
    if quality:
        parts.append(quality)
    bpm = int(getattr(item, "bpm", 0) or 0)
    if bpm > 0:
        parts.append(f"{bpm} BPM")
    key = str(getattr(item, "key", "") or "").strip()
    if key:
        parts.append(key)
    release = str(getattr(item, "release_date", "") or "").strip()
    if len(release) >= 4 and release[:4].isdigit():
        parts.append(release[:4])
    return "  ·  ".join(parts)


@dataclass
class SessionStats:
    started_at: float = field(default_factory=time.monotonic)
    plays: int = 0
    listen_seconds: float = 0.0
    track_history: list[tuple[str, str]] = field(default_factory=list)
    artist_counts: Counter[str] = field(default_factory=Counter)
    hearts_toggled: int = 0
    radios_launched: int = 0
    roulettes_spun: int = 0
    loops_created: int = 0
    lyrics_opened: int = 0
    themes_tried: set[str] = field(default_factory=set)
    modes_used: set[str] = field(default_factory=set)
    fx_used: set[str] = field(default_factory=set)
    max_speed: float = 1.0
    party_enabled: bool = False
    unlocked: list[str] = field(default_factory=list)

    def _check_badges(self) -> list[Badge]:
        conditions = {
            "first_spin": self.plays >= 1,
            "on_a_roll": self.plays >= 3,
            "reverb_dreamer": "slowed_reverb" in self.modes_used,
            "hyperdrive": "nightcore" in self.modes_used or self.max_speed >= 1.25,
            "spatial_8d": "spatial_8d" in self.modes_used,
            "shower_singer": self.lyrics_opened >= 1,
            "radio_surfer": self.radios_launched >= 1,
            "feeling_lucky": self.roulettes_spun >= 1,
            "loop_architect": self.loops_created >= 1,
            "party_animal": self.party_enabled,
            "taste_maker": self.hearts_toggled >= 1,
            "chameleon": len(self.themes_tried) >= 3,
        }
        newly: list[Badge] = []
        unlocked_set = set(self.unlocked)
        for badge in ALL_BADGES:
            if badge.id not in unlocked_set and conditions.get(badge.id, False):
                self.unlocked.append(badge.id)
                unlocked_set.add(badge.id)
                newly.append(badge)
        return newly

    def record_play(self, item) -> list[Badge]:
        self.plays += 1
        title = getattr(item, "title", "") or "Unknown"
        artist = getattr(item, "artist", "") or ""
        self.track_history.append((title, artist))
        if artist:
            self.artist_counts[artist] += 1
        return self._check_badges()

    def record_listen(self, dt: float) -> None:
        if dt > 0:
            self.listen_seconds += dt

    def record_mode(self, mode: str) -> list[Badge]:
        if mode:
            self.modes_used.add(mode)
        return self._check_badges()

    def record_speed(self, speed: float) -> list[Badge]:
        if speed > self.max_speed:
            self.max_speed = speed
        return self._check_badges()

    def record_theme(self, theme_name: str) -> list[Badge]:
        if theme_name:
            self.themes_tried.add(theme_name)
        return self._check_badges()

    def record_fx(self, fx_mode: str) -> list[Badge]:
        if fx_mode:
            self.fx_used.add(fx_mode)
        return self._check_badges()

    def record_lyrics(self) -> list[Badge]:
        self.lyrics_opened += 1
        return self._check_badges()

    def record_radio(self) -> list[Badge]:
        self.radios_launched += 1
        return self._check_badges()

    def record_roulette(self) -> list[Badge]:
        self.roulettes_spun += 1
        return self._check_badges()

    def record_loop(self) -> list[Badge]:
        self.loops_created += 1
        return self._check_badges()

    def record_heart(self) -> list[Badge]:
        self.hearts_toggled += 1
        return self._check_badges()

    def record_party(self) -> list[Badge]:
        self.party_enabled = True
        return self._check_badges()

    def top_artist(self) -> tuple[str, int] | None:
        if not self.artist_counts:
            return None
        return self.artist_counts.most_common(1)[0]

    def unlocked_badges(self) -> list[Badge]:
        return [_BADGE_MAP[bid] for bid in self.unlocked if bid in _BADGE_MAP]
