"""One-way TIDAL playlist synchronization for Snowsky/FiiO Echo Nano and its SD card."""
from __future__ import annotations

import fcntl
import getpass
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from mutagen.flac import FLAC
from mutagen.id3 import ID3, ID3NoHeaderError

from .downloads import (
    VALID_QUALITIES,
    DownloadConfig,
    Downloader,
    _MAX_COMPONENT_BYTES,
    _truncate_utf8,
    config_path,
    inspect_existing_flac,
    sanitize_name,
)
from .service import Item, Service

_TIDAL_COMMENT_RE = re.compile(r"tidal\.com/(?:browse/)?track/(\d+)", re.IGNORECASE)
_NORMALIZE_PUNCT_RE = re.compile(r"[^\w\s]")
_WHITESPACE_RE = re.compile(r"\s+")
_KEEP_EDITION_TAG_RE = re.compile(
    r"\b(?:pt\.?\s*(?:\d+|[ivx]+)|part\s+(?:\d+|[ivx]+)|acoustic|live|remix|instrumental|demo|cover|unplugged|reprise|karaoke|mashup|medley|slowed|sped\s+up)\b",
    re.IGNORECASE,
)
_EDITION_TAG_RE = re.compile(
    r"^(?:"
    r"(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?"
    r"|(?:album|single|radio|video|extended|original|clean|explicit|deluxe|bonus|anniversary|expanded|special|international|mono|stereo)\s+(?:version|edit|mix|edition|track)"
    r"|explicit|clean|mono|stereo|deluxe|remastered|bonus"
    r"|(?:feat\.?|ft\.?|featuring|with|from)\b.*"
    r")$",
    re.IGNORECASE,
)
_BRACKET_TAG_RE = re.compile(r"\s*[\(\[]([^\(\)\[\]]+)[\)\]]\s*$")
_DASH_SUFFIX_RE = re.compile(r"\s+-\s+([^-]+)$")
_PRIMARY_ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|&|/|\bfeat\.?\b|\bft\.?\b|\bfeaturing\b)\s*", re.IGNORECASE)
_RESERVED_DOS_NAMES = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_SKIP_DIR_NAMES = frozenset({"system volume information", "$recycle.bin"})


def default_state_dir() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "tidal-tui"


def service_unit_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "systemd" / "user" / "tidal-tui-echo-sync.service"


def _normalize_label(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", str(value or "").replace("_", " ")).strip().casefold()


def _normalize_text(value: str) -> str:
    cleaned = _NORMALIZE_PUNCT_RE.sub(" ", str(value or "").casefold())
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def _is_benign_edition_tag(tag: str) -> bool:
    cleaned = tag.strip()
    if not cleaned or _KEEP_EDITION_TAG_RE.search(cleaned):
        return False
    return _EDITION_TAG_RE.match(cleaned) is not None


def _normalize_base_title(value: str) -> str:
    text = str(value or "").strip()
    while True:
        match = _BRACKET_TAG_RE.search(text)
        if match and _is_benign_edition_tag(match.group(1)):
            text = text[:match.start()].strip()
            continue
        dash_match = _DASH_SUFFIX_RE.search(text)
        if dash_match and _is_benign_edition_tag(dash_match.group(1)):
            text = text[:dash_match.start()].strip()
            continue
        break
    return _normalize_text(text)


def _primary_artist(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    part = _PRIMARY_ARTIST_SPLIT_RE.split(raw, maxsplit=1)[0]
    return _normalize_text(part)


def _extract_tidal_id(audio: FLAC) -> str | None:
    values = audio.get("tidal_track_id")
    if values and str(values[0]).strip():
        return str(values[0]).strip()
    for comment in audio.get("comment") or ():
        match = _TIDAL_COMMENT_RE.search(str(comment))
        if match:
            return match.group(1)
    return None


def _read_mp3_meta(path: Path) -> dict | None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return None
    except Exception:
        return None

    tidal_id = None
    for frame in tags.getall("TXXX"):
        if frame.desc.lower() == "tidal_track_id" and frame.text:
            candidate = str(frame.text[0]).strip()
            if candidate:
                tidal_id = candidate
                break
    if tidal_id is None:
        for frame in tags.getall("COMM"):
            for text in frame.text or ():
                match = _TIDAL_COMMENT_RE.search(str(text))
                if match:
                    tidal_id = match.group(1)
                    break
            if tidal_id is not None:
                break

    def first_text(frame_id: str) -> str:
        frame = tags.get(frame_id)
        if frame is not None and getattr(frame, "text", None):
            return str(frame.text[0]).strip()
        return ""

    tpe1 = tags.get("TPE1")
    artists = [str(a).strip() for a in (tpe1.text if tpe1 and tpe1.text else ()) if str(a).strip()]
    return {
        "tidal_id": tidal_id,
        "isrc": first_text("TSRC").upper(),
        "title": first_text("TIT2"),
        "artists": artists,
        "album": first_text("TALB"),
    }


def _normalize_drive_letter(value: str, fallback: str) -> str:
    cleaned = str(value or "").strip().rstrip(":\\/")
    if len(cleaned) == 1 and cleaned.isascii() and cleaned.isalpha():
        return cleaned.lower()
    return fallback


@dataclass
class EchoSyncConfig:
    sd_label: str = "MUSIC"
    internal_label: str = "ECHO NANO"
    sd_mount: Path | None = None
    internal_mount: Path | None = None
    music_dir_name: str = "Music"
    playlists_dir_name: str = "Playlists"
    sd_drive_letter: str = "d"
    internal_drive_letter: str = "c"
    playlists: list[str] = field(default_factory=list)
    exclude_playlists: list[str] = field(default_factory=list)
    include_favorites: bool = False
    existing_only: bool = True
    auto_sync: bool = False
    quality: str = "lossless"
    embed_cover: bool = True

    def __post_init__(self):
        if self.sd_mount is not None:
            self.sd_mount = Path(self.sd_mount).expanduser()
        if self.internal_mount is not None:
            self.internal_mount = Path(self.internal_mount).expanduser()
        self.sd_drive_letter = _normalize_drive_letter(self.sd_drive_letter, "d")
        self.internal_drive_letter = _normalize_drive_letter(self.internal_drive_letter, "c")
        self.playlists = [str(p).strip() for p in self.playlists if str(p).strip()]
        self.exclude_playlists = [str(p).strip() for p in self.exclude_playlists if str(p).strip()]
        if self.quality not in VALID_QUALITIES:
            raise ValueError(f"Invalid quality {self.quality!r}. Expected one of: {', '.join(VALID_QUALITIES)}.")


def _read_config_json(target: Path) -> dict:
    if not target.exists():
        return {}
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_echo_sync_config(
    path: Path | str | None = None,
    **overrides,
) -> EchoSyncConfig:
    target = Path(path).expanduser() if path is not None else config_path()
    full = _read_config_json(target)
    saved = full.get("echo_sync") if isinstance(full.get("echo_sync"), dict) else {}

    def pick(key: str, default):
        if key in overrides and overrides[key] is not None:
            return overrides[key]
        if key in saved and saved[key] is not None:
            return saved[key]
        return default

    sd_mount_raw = pick("sd_mount", None)
    internal_mount_raw = pick("internal_mount", None)
    default_quality = full.get("quality") if full.get("quality") in VALID_QUALITIES else "lossless"
    default_cover = bool(full.get("embed_cover", True))

    return EchoSyncConfig(
        sd_label=str(pick("sd_label", "MUSIC")),
        internal_label=str(pick("internal_label", "ECHO NANO")),
        sd_mount=Path(sd_mount_raw).expanduser() if sd_mount_raw else None,
        internal_mount=Path(internal_mount_raw).expanduser() if internal_mount_raw else None,
        music_dir_name=str(pick("music_dir_name", "Music")),
        playlists_dir_name=str(pick("playlists_dir_name", "Playlists")),
        sd_drive_letter=str(pick("sd_drive_letter", "d")),
        internal_drive_letter=str(pick("internal_drive_letter", "c")),
        playlists=list(pick("playlists", [])),
        exclude_playlists=list(pick("exclude_playlists", [])),
        include_favorites=bool(pick("include_favorites", False)),
        existing_only=bool(pick("existing_only", True)),
        auto_sync=bool(pick("auto_sync", False)),
        quality=str(pick("quality", default_quality)),
        embed_cover=bool(pick("embed_cover", default_cover)),
    )


def save_echo_sync_config(config: EchoSyncConfig, path: Path | str | None = None) -> Path:
    target = Path(path).expanduser() if path is not None else config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = _read_config_json(target)
    echo_section: dict = {
        "sd_label": config.sd_label,
        "internal_label": config.internal_label,
        "music_dir_name": config.music_dir_name,
        "playlists_dir_name": config.playlists_dir_name,
        "sd_drive_letter": config.sd_drive_letter,
        "internal_drive_letter": config.internal_drive_letter,
        "playlists": list(config.playlists),
        "exclude_playlists": list(config.exclude_playlists),
        "include_favorites": bool(config.include_favorites),
        "existing_only": bool(config.existing_only),
        "auto_sync": bool(config.auto_sync),
        "quality": config.quality,
        "embed_cover": bool(config.embed_cover),
    }
    if config.sd_mount is not None:
        echo_section["sd_mount"] = str(config.sd_mount)
    if config.internal_mount is not None:
        echo_section["internal_mount"] = str(config.internal_mount)
    payload["echo_sync"] = echo_section

    fd, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".config-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(temp_name, target)
    finally:
        Path(temp_name).unlink(missing_ok=True)
    return target


@dataclass(frozen=True)
class EchoVolume:
    role: str
    mount_point: Path
    drive_letter: str
    label: str
    device: str = ""
    uuid: str = ""
    free_bytes: int = 0
    total_bytes: int = 0

    @property
    def display_name(self) -> str:
        name = self.label or self.role.upper()
        if self.total_bytes > 0:
            free_gb = self.free_bytes / (1024 ** 3)
            if free_gb >= 1:
                return f"{name} ({self.drive_letter}:\\ · {free_gb:.1f} GB free)"
            free_mb = self.free_bytes / (1024 ** 2)
            return f"{name} ({self.drive_letter}:\\ · {free_mb:.0f} MB free)"
        return f"{name} ({self.drive_letter}:\\)"


@dataclass(frozen=True)
class EchoDevice:
    sd: EchoVolume | None = None
    internal: EchoVolume | None = None

    @property
    def connected(self) -> bool:
        return self.sd is not None or self.internal is not None

    @property
    def target_volume(self) -> EchoVolume | None:
        return self.sd if self.sd is not None else self.internal

    @property
    def volumes(self) -> tuple[EchoVolume, ...]:
        items: list[EchoVolume] = []
        if self.sd is not None:
            items.append(self.sd)
        if self.internal is not None:
            items.append(self.internal)
        return tuple(items)

    @property
    def fingerprint(self) -> str:
        parts = []
        for vol in self.volumes:
            ident = vol.uuid or vol.device or str(vol.mount_point)
            parts.append(f"{vol.role}:{ident}:{vol.mount_point}")
        return "|".join(parts)


def _volume_space(mount_point: Path) -> tuple[int, int]:
    try:
        usage = shutil.disk_usage(mount_point)
        return int(usage.free), int(usage.total)
    except OSError:
        return 0, 0


def _make_volume(
    role: str,
    mount_point: Path,
    drive_letter: str,
    label: str,
    device: str = "",
    uuid: str = "",
) -> EchoVolume:
    free_bytes, total_bytes = _volume_space(mount_point)
    return EchoVolume(
        role=role,
        mount_point=mount_point,
        drive_letter=drive_letter,
        label=label,
        device=device,
        uuid=uuid,
        free_bytes=free_bytes,
        total_bytes=total_bytes,
    )


def _query_lsblk() -> dict | None:
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-b", "-o", "NAME,LABEL,MOUNTPOINT,MODEL,VENDOR,TRAN,UUID,FSTYPE"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def _flatten_blockdevices(nodes: Sequence[dict], parent_vendor="", parent_model="", parent_tran="") -> list[dict]:
    entries: list[dict] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        vendor = str(node.get("vendor") or parent_vendor or "").strip()
        model = str(node.get("model") or parent_model or "").strip()
        tran = str(node.get("tran") or parent_tran or "").strip()
        mountpoint = node.get("mountpoint")
        if not mountpoint:
            mountpoints = node.get("mountpoints")
            if isinstance(mountpoints, list):
                mountpoint = next((m for m in mountpoints if m), None)
        if mountpoint and str(mountpoint) not in ("/", "/boot", "/boot/efi", "[SWAP]"):
            name = str(node.get("name") or "")
            entries.append({
                "device": f"/dev/{name}" if name and not name.startswith("/dev/") else name,
                "label": str(node.get("label") or "").strip(),
                "mountpoint": str(mountpoint),
                "vendor": vendor,
                "model": model,
                "tran": tran,
                "uuid": str(node.get("uuid") or "").strip(),
            })
        children = node.get("children")
        if isinstance(children, list) and children:
            entries.extend(_flatten_blockdevices(children, vendor, model, tran))
    return entries


def _is_echo_vendor_or_model(entry: dict) -> bool:
    vendor = entry["vendor"].upper()
    model = entry["model"].upper()
    return "ECHO" in vendor or "NANO" in model


def _default_search_roots() -> list[Path]:
    user = getpass.getuser()
    roots = [
        Path("/run/media") / user,
        Path("/media") / user,
        Path("/media"),
        Path("/mnt"),
    ]
    return [r for r in roots if r.is_dir()]


def detect_echo_nano(
    config: EchoSyncConfig | None = None,
    *,
    search_roots: Sequence[Path] | None = None,
    lsblk_data: dict | None = None,
) -> EchoDevice:
    cfg = config or EchoSyncConfig()
    sd_vol: EchoVolume | None = None
    internal_vol: EchoVolume | None = None

    if cfg.sd_mount is not None and cfg.sd_mount.is_dir():
        sd_vol = _make_volume("sd", cfg.sd_mount, cfg.sd_drive_letter, cfg.sd_label or cfg.sd_mount.name)
    if cfg.internal_mount is not None and cfg.internal_mount.is_dir():
        internal_vol = _make_volume(
            "internal", cfg.internal_mount, cfg.internal_drive_letter, cfg.internal_label or cfg.internal_mount.name
        )

    if sd_vol is not None and internal_vol is not None:
        return EchoDevice(sd=sd_vol, internal=internal_vol)

    data = lsblk_data if lsblk_data is not None else _query_lsblk()
    target_sd_label = _normalize_label(cfg.sd_label)
    target_internal_label = _normalize_label(cfg.internal_label)

    if isinstance(data, dict):
        entries = _flatten_blockdevices(data.get("blockdevices") or [])
        sd_candidates: list[tuple[int, dict]] = []
        internal_candidates: list[tuple[int, dict]] = []

        for entry in entries:
            norm_lbl = _normalize_label(entry["label"])
            vendor = entry["vendor"].upper()
            model = entry["model"].upper()
            tran = entry["tran"].lower()
            is_echo = _is_echo_vendor_or_model(entry)

            if internal_vol is None:
                if norm_lbl and norm_lbl == target_internal_label:
                    score = 3 if is_echo else 1
                    internal_candidates.append((score, entry))
                elif "ECHO" in vendor and "NANO" in model and "SD" not in model:
                    internal_candidates.append((2, entry))

            if sd_vol is None and norm_lbl and norm_lbl == target_sd_label:
                if is_echo and "SD" in model:
                    score = 4
                elif is_echo:
                    score = 3
                elif tran == "usb":
                    score = 2
                else:
                    score = 1
                sd_candidates.append((score, entry))

        if sd_vol is None and sd_candidates:
            best = max(sd_candidates, key=lambda pair: pair[0])[1]
            sd_vol = _make_volume(
                "sd",
                Path(best["mountpoint"]),
                cfg.sd_drive_letter,
                best["label"] or cfg.sd_label,
                device=best["device"],
                uuid=best["uuid"],
            )
        if internal_vol is None and internal_candidates:
            best = max(internal_candidates, key=lambda pair: pair[0])[1]
            internal_vol = _make_volume(
                "internal",
                Path(best["mountpoint"]),
                cfg.internal_drive_letter,
                best["label"] or cfg.internal_label,
                device=best["device"],
                uuid=best["uuid"],
            )

    if sd_vol is None or internal_vol is None:
        require_ismount = search_roots is None
        roots = list(search_roots) if search_roots is not None else _default_search_roots()
        for root in roots:
            try:
                children = list(root.iterdir())
            except OSError:
                continue
            for child in children:
                if not child.is_dir():
                    continue
                if require_ismount and not os.path.ismount(child):
                    continue
                norm_name = _normalize_label(child.name)
                if sd_vol is None and target_sd_label and norm_name == target_sd_label:
                    sd_vol = _make_volume("sd", child, cfg.sd_drive_letter, child.name)
                elif internal_vol is None and target_internal_label and norm_name == target_internal_label:
                    internal_vol = _make_volume("internal", child, cfg.internal_drive_letter, child.name)

    return EchoDevice(sd=sd_vol, internal=internal_vol)


def sanitize_fat_name(value: str, fallback: str = "Unknown") -> str:
    text = sanitize_name(value, fallback=fallback)
    stem = text.split(".", 1)[0].strip().upper()
    if stem in _RESERVED_DOS_NAMES:
        text = _truncate_utf8(f"{text}_", _MAX_COMPONENT_BYTES)
    return text or fallback


def resolve_echo_track_path(item: Item, target_volume: EchoVolume, config: EchoSyncConfig) -> Path:
    artist_dir = sanitize_fat_name(item.album_artist or item.artist, "Unknown Artist")
    album_dir = sanitize_fat_name(item.album, "Singles")
    title = sanitize_fat_name(item.title, "Untitled")
    artist = sanitize_fat_name(item.artist, "") if item.artist else ""
    stem = f"{title} - {artist}" if artist else title
    stem = _truncate_utf8(stem) or "Untitled"
    root = target_volume.mount_point
    target = root / config.music_dir_name / artist_dir / album_dir / f"{stem}.flac"
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Resolved Echo Nano path escapes mount point: {target}")
    return target


def _find_case_insensitive_sibling(path: Path) -> Path | None:
    if path.exists():
        return path
    parent = path.parent
    if not parent.is_dir():
        return None
    target_key = path.name.casefold()
    try:
        for child in parent.iterdir():
            if child.name.casefold() == target_key:
                return child
    except OSError:
        return None
    return None


def _inspect_echo_flac_id(path: Path) -> tuple[bool, str | None]:
    is_valid, track_id = inspect_existing_flac(path)
    if not is_valid:
        return False, None
    if track_id is not None:
        return True, track_id
    try:
        return True, _extract_tidal_id(FLAC(path))
    except Exception:
        return True, None


def pick_echo_target_path(item: Item, target_volume: EchoVolume, config: EchoSyncConfig) -> tuple[Path, bool]:
    base_target = resolve_echo_track_path(item, target_volume, config)
    existing = _find_case_insensitive_sibling(base_target)
    if existing is None:
        return base_target, False

    is_valid, existing_id = _inspect_echo_flac_id(existing)
    if is_valid and (existing_id is None or existing_id == str(item.id)):
        return existing, True

    suffix = f" [{sanitize_fat_name(item.id, 'track')}]"
    max_stem = max(1, _MAX_COMPONENT_BYTES - len(suffix.encode("utf-8")))
    alt_stem = _truncate_utf8(base_target.stem, max_stem) + suffix
    alt_target = base_target.with_name(f"{alt_stem}.flac")
    alt_existing = _find_case_insensitive_sibling(alt_target)
    if alt_existing is not None:
        alt_valid, alt_id = _inspect_echo_flac_id(alt_existing)
        if alt_valid and (alt_id is None or alt_id == str(item.id)):
            return alt_existing, True
    return alt_target, False


def format_echo_m3u_line(volume: EchoVolume, track_path: Path) -> str:
    rel = track_path.resolve().relative_to(volume.mount_point.resolve())
    win_rel = rel.as_posix().replace("/", "\\")
    return f"{volume.drive_letter}:\\{win_rel}"


def _rename_case_preserving(path: Path) -> Path:
    """On case-insensitive filesystems (FAT32/vfat), os.replace keeps existing entry casing."""
    existing = _find_case_insensitive_sibling(path)
    if existing is None or existing.name == path.name:
        return path
    tmp = path.with_name(f".echo-rename-{os.getpid()}-{path.name}")
    os.replace(existing, tmp)
    os.replace(tmp, path)
    return path


def write_echo_m3u(m3u_path: Path, entries: Sequence[tuple[EchoVolume, Path]]) -> Path:
    m3u_path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(f"{format_echo_m3u_line(vol, path)}\r\n" for vol, path in entries)
    fd, temp_name = tempfile.mkstemp(dir=m3u_path.parent, prefix=".echo-m3u-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        existing = _find_case_insensitive_sibling(m3u_path)
        if existing is not None and existing.name != m3u_path.name:
            existing.unlink(missing_ok=True)
        os.replace(temp_name, m3u_path)
    finally:
        Path(temp_name).unlink(missing_ok=True)
    return m3u_path


def discover_device_playlists(device: EchoDevice, config: EchoSyncConfig | None = None) -> dict[str, Path]:
    """Return existing playlist .m3u/.m3u8 files on the device mapped by casefolded stem."""
    cfg = config or EchoSyncConfig()
    found: dict[str, Path] = {}
    for volume in device.volumes:
        pl_dir = volume.mount_point / cfg.playlists_dir_name
        if not pl_dir.is_dir():
            continue
        try:
            children = sorted(pl_dir.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            continue
        for child in children:
            if not child.is_file():
                continue
            if child.suffix.lower() not in (".m3u", ".m3u8"):
                continue
            key = child.stem.strip().casefold()
            if key and key not in found:
                found[key] = child
    return found


@dataclass(frozen=True)
class IndexedTrack:
    volume: EchoVolume
    path: Path
    tidal_id: str | None = None
    isrc: str = ""
    title: str = ""
    artists: tuple[str, ...] = ()
    album: str = ""


class DeviceLibraryIndex:
    """Fast stat-cached FLAC index across all connected Echo Nano volumes."""

    def __init__(self, volumes: Sequence[EchoVolume], state_dir: Path | None = None):
        self.volumes = list(volumes)
        self.state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
        self._by_tidal_id: dict[str, list[IndexedTrack]] = {}
        self._by_isrc: dict[str, list[IndexedTrack]] = {}
        self._by_title_artist: dict[tuple[str, str], list[IndexedTrack]] = {}
        self._by_base_title_artist: dict[tuple[str, str], list[IndexedTrack]] = {}
        self._caches: dict[str, dict[str, dict]] = {}
        self._dirty_caches: set[str] = set()
        self._track_count = 0

    @property
    def track_count(self) -> int:
        return self._track_count

    def _cache_path(self, volume: EchoVolume) -> Path:
        raw_key = volume.uuid or f"{volume.role}_{volume.label}_{volume.mount_point}"
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_key).strip("_")[:100] or volume.role
        return self.state_dir / f"echo_index_{safe}.json"

    def _load_cache(self, volume: EchoVolume) -> dict[str, dict]:
        path = self._cache_path(volume)
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_cache(self, volume: EchoVolume, cache: dict[str, dict]) -> None:
        path = self._cache_path(volume)
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(dir=self.state_dir, prefix=".echo-idx-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(cache, handle)
                os.replace(temp_name, path)
            finally:
                Path(temp_name).unlink(missing_ok=True)
        except OSError:
            pass

    def _add_entry(self, entry: IndexedTrack) -> None:
        self._track_count += 1
        if entry.tidal_id:
            self._by_tidal_id.setdefault(entry.tidal_id, []).append(entry)
        if entry.isrc:
            self._by_isrc.setdefault(entry.isrc, []).append(entry)
        norm_title = _normalize_text(entry.title)
        if norm_title:
            for artist in entry.artists:
                norm_artist = _normalize_text(artist)
                if norm_artist:
                    self._by_title_artist.setdefault((norm_title, norm_artist), []).append(entry)
        base_title = _normalize_base_title(entry.title)
        if base_title:
            for artist in entry.artists:
                primary = _primary_artist(artist)
                if primary:
                    self._by_base_title_artist.setdefault((base_title, primary), []).append(entry)

    def _entry_from_meta(self, volume: EchoVolume, path: Path, meta: dict) -> IndexedTrack:
        return IndexedTrack(
            volume=volume,
            path=path,
            tidal_id=meta.get("tidal_id") or None,
            isrc=str(meta.get("isrc") or "").upper(),
            title=str(meta.get("title") or ""),
            artists=tuple(str(a) for a in (meta.get("artists") or ()) if a),
            album=str(meta.get("album") or ""),
        )

    def scan(self) -> DeviceLibraryIndex:
        self._by_tidal_id.clear()
        self._by_isrc.clear()
        self._by_title_artist.clear()
        self._by_base_title_artist.clear()
        self._caches.clear()
        self._dirty_caches.clear()
        self._track_count = 0

        for volume in self.volumes:
            root = volume.mount_point
            if not root.is_dir():
                continue
            old_cache = self._load_cache(volume)
            new_cache: dict[str, dict] = {}
            dirty = False

            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(
                    d for d in dirnames
                    if d.casefold() not in _SKIP_DIR_NAMES
                    and not d.startswith(".")
                    and not d.casefold().startswith(".trash-")
                )
                for filename in sorted(filenames):
                    lower = filename.lower()
                    if not (lower.endswith(".flac") or lower.endswith(".mp3")) or lower.endswith(".part"):
                        continue
                    path = Path(dirpath) / filename
                    try:
                        st = path.stat()
                        rel_key = path.relative_to(root).as_posix()
                    except OSError:
                        continue

                    cached = old_cache.get(rel_key)
                    if (
                        isinstance(cached, dict)
                        and cached.get("size") == st.st_size
                        and cached.get("mtime_ns") == st.st_mtime_ns
                    ):
                        meta = cached
                    else:
                        dirty = True
                        if lower.endswith(".mp3"):
                            mp3_meta = _read_mp3_meta(path)
                            if mp3_meta is None:
                                continue
                            meta = {
                                "size": st.st_size,
                                "mtime_ns": st.st_mtime_ns,
                                **mp3_meta,
                            }
                        else:
                            try:
                                audio = FLAC(path)
                            except Exception:
                                continue
                            isrc_vals = audio.get("isrc") or ()
                            title_vals = audio.get("title") or ()
                            artist_vals = audio.get("artist") or ()
                            album_vals = audio.get("album") or ()
                            meta = {
                                "size": st.st_size,
                                "mtime_ns": st.st_mtime_ns,
                                "tidal_id": _extract_tidal_id(audio),
                                "isrc": str(isrc_vals[0]).strip().upper() if isrc_vals else "",
                                "title": str(title_vals[0]).strip() if title_vals else "",
                                "artists": [str(a).strip() for a in artist_vals if str(a).strip()],
                                "album": str(album_vals[0]).strip() if album_vals else "",
                            }
                    new_cache[rel_key] = meta
                    self._add_entry(self._entry_from_meta(volume, path, meta))

            if len(new_cache) != len(old_cache):
                dirty = True
            cache_key = str(self._cache_path(volume))
            self._caches[cache_key] = new_cache
            if dirty:
                self._dirty_caches.add(cache_key)

        return self

    def save(self) -> None:
        for volume in self.volumes:
            cache_key = str(self._cache_path(volume))
            if cache_key in self._dirty_caches and cache_key in self._caches:
                self._save_cache(volume, self._caches[cache_key])
                self._dirty_caches.discard(cache_key)

    def _pick_best(self, candidates: list[IndexedTrack], item: Item) -> IndexedTrack:
        target_album = _normalize_text(item.album)

        def rank(entry: IndexedTrack) -> tuple[int, int, int]:
            flac_pref = 1 if entry.path.suffix.lower() == ".flac" else 0
            sd_pref = 1 if entry.volume.role == "sd" else 0
            album_pref = 1 if target_album and _normalize_text(entry.album) == target_album else 0
            return (flac_pref, album_pref, sd_pref)

        return max(candidates, key=rank)

    def find(self, item: Item) -> IndexedTrack | None:
        item_id = str(item.id).strip()
        if item_id and item_id in self._by_tidal_id:
            return self._pick_best(self._by_tidal_id[item_id], item)

        isrc = str(item.isrc or "").strip().upper()
        if isrc and isrc in self._by_isrc:
            return self._pick_best(self._by_isrc[isrc], item)

        norm_title = _normalize_text(item.title)
        artist_candidates = list(item.artists) if item.artists else ([item.artist] if item.artist else [])
        best_match: IndexedTrack | None = None
        if norm_title:
            for artist in artist_candidates:
                norm_artist = _normalize_text(artist)
                if not norm_artist:
                    continue
                matches = self._by_title_artist.get((norm_title, norm_artist))
                if matches:
                    best_match = self._pick_best(matches, item)
                    if best_match.path.suffix.lower() == ".flac":
                        return best_match
                    break

        base_title = _normalize_base_title(item.title)
        if base_title:
            for artist in artist_candidates:
                primary = _primary_artist(artist)
                if not primary:
                    continue
                matches = self._by_base_title_artist.get((base_title, primary))
                if matches:
                    candidate = self._pick_best(matches, item)
                    if best_match is None or candidate.path.suffix.lower() == ".flac":
                        return candidate
        return best_match

    def register(self, volume: EchoVolume, path: Path, item: Item) -> IndexedTrack:
        artists = tuple(item.artists) if item.artists else ((item.artist,) if item.artist else ())
        entry = IndexedTrack(
            volume=volume,
            path=path,
            tidal_id=str(item.id).strip() or None,
            isrc=str(item.isrc or "").strip().upper(),
            title=item.title,
            artists=artists,
            album=item.album,
        )
        self._add_entry(entry)
        try:
            st = path.stat()
            rel_key = path.relative_to(volume.mount_point).as_posix()
            cache_key = str(self._cache_path(volume))
            cache = self._caches.setdefault(cache_key, {})
            cache[rel_key] = {
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "tidal_id": entry.tidal_id,
                "isrc": entry.isrc,
                "title": entry.title,
                "artists": list(entry.artists),
                "album": entry.album,
            }
            self._dirty_caches.add(cache_key)
        except OSError:
            pass
        return entry


@dataclass
class PlaylistSyncResult:
    name: str
    total_tracks: int = 0
    reused: int = 0
    downloaded: int = 0
    would_download: int = 0
    failed: int = 0
    cancelled: int = 0
    m3u_path: Path | None = None
    warning: str = ""
    errors: list[str] = field(default_factory=list)


@dataclass
class SyncReport:
    device: EchoDevice
    target_volume: EchoVolume
    playlists: list[PlaylistSyncResult] = field(default_factory=list)
    dry_run: bool = False
    cancelled: bool = False

    @property
    def playlists_synced(self) -> int:
        return sum(1 for p in self.playlists if p.m3u_path is not None)

    @property
    def downloaded(self) -> int:
        return sum(p.downloaded for p in self.playlists)

    @property
    def would_download(self) -> int:
        return sum(p.would_download for p in self.playlists)

    @property
    def reused(self) -> int:
        return sum(p.reused for p in self.playlists)

    @property
    def failed(self) -> int:
        return sum(p.failed for p in self.playlists)

    @property
    def summary_line(self) -> str:
        prefix = "Echo dry-run" if self.dry_run else "Echo sync"
        parts = [f"{len(self.playlists)} playlist(s)"]
        if self.dry_run:
            parts.append(f"{self.would_download} to download")
        else:
            parts.append(f"{self.downloaded} downloaded")
        parts.append(f"{self.reused} reused")
        if self.failed:
            parts.append(f"{self.failed} failed")
        if self.cancelled:
            parts.append("cancelled")
        return f"{prefix} ({self.target_volume.label}): " + " · ".join(parts)


class EchoSynchronizer:
    def __init__(
        self,
        service,
        config: EchoSyncConfig,
        downloader: Downloader | None = None,
        api_lock=None,
        state_dir: Path | None = None,
    ):
        self.service = service
        self.config = config
        self.api_lock = api_lock or nullcontext()
        self.state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
        if downloader is not None:
            self.downloader = downloader
        else:
            self.downloader = Downloader(
                service,
                DownloadConfig(
                    download_dir=Path.home() / "Music" / "TIDAL",
                    layout="library",
                    quality=config.quality,
                    embed_cover=config.embed_cover,
                ),
                api_lock=self.api_lock,
            )

    def _acquire_lock(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_dir / "echo-sync.lock"
        handle = lock_path.open("w", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            handle.close()
            raise RuntimeError("An Echo Nano sync is already in progress.") from error
        handle.write(str(os.getpid()))
        handle.flush()
        return handle

    def _browse(self, view: str, query: str = "", item: Item | None = None) -> list[Item]:
        with self.api_lock:
            return list(self.service.browse(view, query, item))

    def select_playlists(
        self,
        all_playlists: Sequence[Item],
        names: Sequence[str] | None = None,
        exclude: Sequence[str] | None = None,
        *,
        device: EchoDevice | None = None,
        existing_only: bool | None = None,
    ) -> list[Item]:
        wanted = list(names) if names is not None else list(self.config.playlists)
        excluded = {s.casefold() for s in (exclude if exclude is not None else self.config.exclude_playlists)}
        use_existing_only = self.config.existing_only if existing_only is None else existing_only

        if wanted:
            selected: list[Item] = []
            seen_ids: set[str] = set()
            for query in wanted:
                needle = query.strip().casefold()
                if not needle:
                    continue
                exact = [p for p in all_playlists if p.title.casefold() == needle or p.id.casefold() == needle]
                if len(exact) == 1:
                    match = exact[0]
                elif len(exact) > 1:
                    raise RuntimeError(f"Multiple playlists match '{query}'.")
                else:
                    partial = [p for p in all_playlists if needle in p.title.casefold()]
                    if len(partial) == 1:
                        match = partial[0]
                    elif len(partial) > 1:
                        raise RuntimeError(f"Multiple playlists match '{query}'.")
                    else:
                        raise RuntimeError(f"No playlist found matching '{query}'.")
                if match.id not in seen_ids:
                    selected.append(match)
                    seen_ids.add(match.id)
        elif use_existing_only and device is not None:
            on_device = set(discover_device_playlists(device, self.config))
            selected = [
                p for p in all_playlists
                if p.title.strip().casefold() in on_device
                or sanitize_fat_name(p.title, "Playlist").casefold() in on_device
            ]
        else:
            selected = list(all_playlists)

        return [
            p for p in selected
            if p.title.casefold() not in excluded and p.id.casefold() not in excluded
        ]

    def sync(
        self,
        device: EchoDevice,
        *,
        dry_run: bool = False,
        playlist_names: Sequence[str] | None = None,
        include_favorites: bool | None = None,
        existing_only: bool | None = None,
        on_progress: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        request_delay: float = 0.75,
    ) -> SyncReport:
        target_volume = device.target_volume
        if target_volume is None:
            raise RuntimeError("No Echo Nano storage volume is connected.")

        lock_handle = self._acquire_lock()
        try:
            if on_progress:
                on_progress("Scanning Echo Nano library…")
            index = DeviceLibraryIndex(device.volumes, state_dir=self.state_dir).scan()

            all_playlists = self._browse("playlists")
            selected = self.select_playlists(
                all_playlists,
                names=playlist_names,
                device=device,
                existing_only=existing_only,
            )
            collections: list[tuple[str, str, Item | None]] = [
                ("playlist", p.title, p) for p in selected
            ]
            use_favorites = self.config.include_favorites if include_favorites is None else include_favorites
            if use_favorites:
                collections.append(("favorites", "Favorites", None))

            report = SyncReport(device=device, target_volume=target_volume, dry_run=dry_run)
            total_collections = len(collections)
            planned_downloads: dict[str, Path] = {}
            downloads_attempted = 0
            rate_limit_abort: str | None = None
            prev_dl_quality = self.downloader.config.quality
            prev_dl_cover = self.downloader.config.embed_cover
            self.downloader.config.quality = self.config.quality
            self.downloader.config.embed_cover = self.config.embed_cover

            try:
                for p_idx, (kind, name, item) in enumerate(collections, start=1):
                    if cancel_event is not None and cancel_event.is_set():
                        report.cancelled = True
                        break
                    if rate_limit_abort is not None:
                        break

                    result = PlaylistSyncResult(name=name)
                    if on_progress:
                        on_progress(f"Playlist {p_idx}/{total_collections}: {name}…")

                    try:
                        tracks = self._browse("favorites") if kind == "favorites" else self._browse("playlist", item=item)
                    except Exception as error:
                        result.failed = 1
                        result.errors.append(str(error) if isinstance(error, RuntimeError) else f"Failed to fetch {name}.")
                        report.playlists.append(result)
                        continue

                    result.total_tracks = len(tracks)
                    if not tracks:
                        report.playlists.append(result)
                        continue

                    entries: list[tuple[EchoVolume, Path]] = []
                    for t_idx, track in enumerate(tracks, start=1):
                        if cancel_event is not None and cancel_event.is_set():
                            result.cancelled = len(tracks) - t_idx + 1
                            report.cancelled = True
                            break

                        found = index.find(track)
                        if found is not None:
                            result.reused += 1
                            entries.append((found.volume, found.path))
                            continue

                        target_path, already_exists = pick_echo_target_path(track, target_volume, self.config)
                        if already_exists:
                            index.register(target_volume, target_path, track)
                            result.reused += 1
                            entries.append((target_volume, target_path))
                            continue

                        if dry_run:
                            item_key = str(track.id).strip()
                            if item_key in planned_downloads:
                                result.reused += 1
                                entries.append((target_volume, planned_downloads[item_key]))
                            else:
                                planned_downloads[item_key] = target_path
                                result.would_download += 1
                                entries.append((target_volume, target_path))
                            continue

                        if downloads_attempted > 0 and request_delay > 0:
                            if cancel_event is not None:
                                if cancel_event.wait(request_delay):
                                    result.cancelled = len(tracks) - t_idx + 1
                                    report.cancelled = True
                                    break
                            else:
                                time.sleep(request_delay)
                        downloads_attempted += 1

                        if on_progress:
                            on_progress(f"[{p_idx}/{total_collections}] {name} · {t_idx}/{len(tracks)} · {track.title}")

                        dl_res = self.downloader.download_to_path(
                            track,
                            target_path,
                            on_progress=(
                                (lambda done, size, p=p_idx, tp=total_collections, nm=name, ti=t_idx, tt=len(tracks), tr=track: (
                                    on_progress(
                                        f"[{p}/{tp}] {nm} · {ti}/{tt} · "
                                        + (f"{min(100, done * 100 // size):3d}%" if size else f"{done / 1048576:.1f} MiB")
                                        + f" · {tr.title}"
                                    )
                                ))
                                if on_progress is not None
                                else None
                            ),
                            cancel_event=cancel_event,
                            max_attempts=2,
                            allow_mp3_fallback=True,
                        )
                        if dl_res.status == "cancelled":
                            result.cancelled = len(tracks) - t_idx + 1
                            report.cancelled = True
                            break
                        if dl_res.status == "downloaded" and dl_res.path is not None:
                            index.register(target_volume, dl_res.path, track)
                            result.downloaded += 1
                            entries.append((target_volume, dl_res.path))
                        else:
                            result.failed += 1
                            track_label = f"{track.artist} - {track.title}" if track.artist else track.title
                            detail = dl_res.error or "Download failed."
                            result.errors.append(f"{track_label}: {detail}")
                            if dl_res.retry_after is not None and dl_res.retry_after > 30:
                                rate_limit_abort = detail
                                remaining = len(tracks) - t_idx
                                if remaining > 0:
                                    result.failed += remaining
                                result.errors.append(
                                    f"Stopped sync early: {detail} Skipped remaining tracks to avoid extending the rate limit."
                                )
                                break

                    if not dry_run and not report.cancelled and (entries or result.failed > 0):
                        m3u_name = sanitize_fat_name(name, "Playlist") + ".m3u"
                        m3u_path = target_volume.mount_point / self.config.playlists_dir_name / m3u_name
                        if not m3u_path.resolve().is_relative_to(target_volume.mount_point.resolve()):
                            result.failed += 1
                            result.errors.append(f"Playlist path escapes mount point: {m3u_path}")
                        elif result.failed == 0 and entries:
                            try:
                                result.m3u_path = write_echo_m3u(m3u_path, entries)
                            except OSError as error:
                                result.failed += 1
                                result.errors.append(f"Failed to write {m3u_name}: {error}")
                        elif m3u_path.exists():
                            _rename_case_preserving(m3u_path)
                            result.warning = f"Kept existing {m3u_name} because {result.failed} track(s) failed."
                        elif entries:
                            try:
                                result.m3u_path = write_echo_m3u(m3u_path, entries)
                                result.warning = f"Wrote partial {m3u_name} ({result.failed} track(s) failed)."
                            except OSError as error:
                                result.failed += 1
                                result.errors.append(f"Failed to write {m3u_name}: {error}")

                    report.playlists.append(result)
            finally:
                self.downloader.config.quality = prev_dl_quality
                self.downloader.config.embed_cover = prev_dl_cover
                index.save()

            return report
        finally:
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            finally:
                lock_handle.close()


def send_notification(title: str, body: str, urgency: str = "normal") -> None:
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.run(
            ["notify-send", "--app-name=TIDAL TUI", "--icon=multimedia-player", f"--urgency={urgency}", title, body],
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def prompt_sync_notification(device: EchoDevice, *, timeout_seconds: int = 60) -> bool:
    if not shutil.which("notify-send"):
        return False
    volumes_desc = ", ".join(vol.display_name for vol in device.volumes)
    try:
        proc = subprocess.run(
            [
                "notify-send",
                "--app-name=TIDAL TUI",
                "--icon=multimedia-player",
                "--action=sync=Sync Now",
                "--action=dismiss=Later",
                "--wait",
                f"--expire-time={max(1000, int(timeout_seconds * 1000))}",
                "Echo Nano Connected",
                f"{volumes_desc}\nSync your TIDAL playlists?",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_seconds + 10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "sync"


def _default_watch_sync(device: EchoDevice, config: EchoSyncConfig, notify_fn: Callable[[str, str, str], None]) -> SyncReport | None:
    service = Service()
    if not service.restore():
        notify_fn("TIDAL TUI", "Not signed in to TIDAL. Run `tidal-tui` and press L to connect.", "normal")
        return None
    target = device.target_volume
    label = target.label if target else "Echo Nano"
    notify_fn("Echo Nano Sync Started", f"Syncing TIDAL playlists to {label}…", "low")
    try:
        report = EchoSynchronizer(service, config).sync(device)
    except Exception as error:
        notify_fn("Echo Nano Sync Failed", str(error), "critical")
        return None
    urgency = "normal" if report.failed == 0 else "critical"
    notify_fn("Echo Nano Sync Complete", report.summary_line, urgency)
    return report


def _start_udisks_monitor(events: queue.Queue[str], stop_event: threading.Event):
    if not shutil.which("gdbus"):
        return None
    try:
        proc = subprocess.Popen(
            ["gdbus", "monitor", "--system", "--dest", "org.freedesktop.UDisks2", "--object-path", "/org/freedesktop/UDisks2"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except OSError:
        return None

    def _reader():
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if stop_event.is_set():
                    break
                if "MountPoints" in line or "InterfacesAdded" in line or "InterfacesRemoved" in line:
                    events.put("udisks")
        except OSError:
            pass

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    return proc


def watch_echo_nano(
    config: EchoSyncConfig,
    *,
    auto_sync: bool | None = None,
    interval: float = 3.0,
    debounce_seconds: float = 1.5,
    once: bool = False,
    stop_event: threading.Event | None = None,
    detect_fn: Callable[[EchoSyncConfig], EchoDevice] | None = None,
    prompt_fn: Callable[[EchoDevice], bool] | None = None,
    notify_fn: Callable[[str, str, str], None] | None = None,
    sync_fn: Callable[[EchoDevice, EchoSyncConfig, Callable[[str, str, str], None]], SyncReport | None] | None = None,
) -> int:
    """Watch for Echo Nano plug-in events and prompt or auto-sync."""
    stopper = stop_event or threading.Event()
    detect = detect_fn or detect_echo_nano
    prompt = prompt_fn or prompt_sync_notification
    notify = notify_fn or send_notification
    do_sync = sync_fn or _default_watch_sync
    use_auto = config.auto_sync if auto_sync is None else auto_sync

    last_fingerprint: str | None = None
    events: queue.Queue[str] = queue.Queue()
    monitor_proc = None
    if not once and detect_fn is None:
        monitor_proc = _start_udisks_monitor(events, stopper)

    try:
        while not stopper.is_set():
            device = detect(config)
            if not device.connected:
                last_fingerprint = None
            elif device.fingerprint != last_fingerprint:
                last_fingerprint = device.fingerprint
                should_sync = use_auto or prompt(device)
                if should_sync:
                    do_sync(device, config, notify)

            if once:
                return 0

            try:
                events.get(timeout=max(0.2, interval))
                if debounce_seconds > 0 and not stopper.wait(debounce_seconds):
                    while not events.empty():
                        try:
                            events.get_nowait()
                        except queue.Empty:
                            break
            except queue.Empty:
                pass
        return 0
    finally:
        if monitor_proc is not None and monitor_proc.poll() is None:
            monitor_proc.terminate()
            try:
                monitor_proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                monitor_proc.kill()


def render_systemd_unit(exec_start: str) -> str:
    return (
        "[Unit]\n"
        "Description=Watch for Echo Nano and sync TIDAL playlists\n"
        "After=graphical-session.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={exec_start}\n"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def install_systemd_service(
    auto_sync: bool = False,
    enable: bool = True,
    *,
    unit_path: Path | None = None,
    executable: str | None = None,
) -> Path:
    target = Path(unit_path).expanduser() if unit_path is not None else service_unit_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    exe = executable or shutil.which("tidal-tui")
    if not exe:
        raise RuntimeError("Could not find 'tidal-tui' on PATH. Install it first with `uv tool install`.")
    args = [exe, "sync", "watch"]
    if auto_sync:
        args.append("--auto")
    exec_start = " ".join(shlex.quote(arg) for arg in args)
    target.write_text(render_systemd_unit(exec_start), encoding="utf-8")
    if enable and shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False, capture_output=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", target.name], check=False, capture_output=True)
    return target


def uninstall_systemd_service(
    disable: bool = True,
    *,
    unit_path: Path | None = None,
) -> bool:
    target = Path(unit_path).expanduser() if unit_path is not None else service_unit_path()
    if disable and shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "disable", "--now", target.name], check=False, capture_output=True)
    existed = target.exists()
    target.unlink(missing_ok=True)
    if disable and shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False, capture_output=True)
    return existed
