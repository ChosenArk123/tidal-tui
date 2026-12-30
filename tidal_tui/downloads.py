"""Lossless FLAC downloading, organization, tagging, and playlist export."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from contextlib import nullcontext
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import requests
from mutagen.flac import FLAC, Picture
from mutagen.id3 import (
    APIC,
    ID3,
    ID3NoHeaderError,
    TALB,
    TCOP,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    TSRC,
    TXXX,
)
from PIL import Image

from .artwork import fetch_cover_data
from .service import FlacStream, Item, RateLimitError

VALID_LAYOUTS = ("folders", "library")
VALID_QUALITIES = ("hi_res", "lossless")
_FLAC_MAGIC = b"fLaC"
_CHUNK_SIZE = 65536
_MAX_COMPONENT_BYTES = 180
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_FORBIDDEN_CHARS_RE = re.compile(r'[<>:"|?*]')
_WHITESPACE_RE = re.compile(r"\s+")


class _Cancelled(Exception):
    """Internal signal raised when a download is cancelled mid-transfer."""


def default_download_dir() -> Path:
    music_dir = os.environ.get("XDG_MUSIC_DIR")
    if music_dir:
        return Path(music_dir).expanduser() / "TIDAL"
    return Path.home() / "Music" / "TIDAL"


def config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "tidal-tui" / "config.json"


@dataclass
class DownloadConfig:
    download_dir: Path
    layout: str = "folders"
    quality: str = "hi_res"
    embed_cover: bool = True
    overwrite: bool = False

    def __post_init__(self):
        self.download_dir = Path(self.download_dir).expanduser()
        if self.layout not in VALID_LAYOUTS:
            raise ValueError(f"Invalid layout {self.layout!r}. Expected one of: {', '.join(VALID_LAYOUTS)}.")
        if self.quality not in VALID_QUALITIES:
            raise ValueError(f"Invalid quality {self.quality!r}. Expected one of: {', '.join(VALID_QUALITIES)}.")


def load_download_config(
    path: Path | str | None = None,
    download_dir: Path | str | None = None,
    layout: str | None = None,
    quality: str | None = None,
    embed_cover: bool | None = None,
    overwrite: bool | None = None,
) -> DownloadConfig:
    target = Path(path).expanduser() if path is not None else config_path()
    saved = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                saved = loaded
        except (OSError, json.JSONDecodeError):
            saved = {}

    resolved_dir = (
        download_dir
        if download_dir is not None
        else os.environ.get("TIDAL_TUI_DOWNLOAD_DIR")
        or saved.get("download_dir")
        or default_download_dir()
    )
    resolved_layout = (
        layout
        if layout is not None
        else os.environ.get("TIDAL_TUI_DOWNLOAD_LAYOUT")
        or saved.get("layout")
        or "folders"
    )
    resolved_quality = (
        quality
        if quality is not None
        else os.environ.get("TIDAL_TUI_DOWNLOAD_QUALITY")
        or saved.get("quality")
        or "hi_res"
    )
    resolved_cover = bool(embed_cover) if embed_cover is not None else bool(saved.get("embed_cover", True))
    resolved_overwrite = bool(overwrite) if overwrite is not None else False

    return DownloadConfig(
        download_dir=Path(resolved_dir).expanduser(),
        layout=str(resolved_layout),
        quality=str(resolved_quality),
        embed_cover=resolved_cover,
        overwrite=resolved_overwrite,
    )


def save_download_config(config: DownloadConfig, path: Path | str | None = None) -> Path:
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
    payload.update({
        "download_dir": str(config.download_dir),
        "layout": config.layout,
        "quality": config.quality,
        "embed_cover": config.embed_cover,
    })
    fd, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".config-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(temp_name, target)
    finally:
        Path(temp_name).unlink(missing_ok=True)
    return target


@dataclass
class DownloadContext:
    kind: str = "track"
    name: str = ""
    artist: str = ""
    index: int | None = None
    total: int | None = None


@dataclass
class DownloadResult:
    item: Item
    path: Path | None
    status: str
    error: str = ""
    audio_quality: str = ""
    bit_depth: int = 0
    sample_rate: int = 0
    retry_after: float | None = None


@dataclass
class BatchResult:
    context: DownloadContext
    results: list[DownloadResult]
    playlist_path: Path | None = None
    playlist_error: str = ""

    @property
    def downloaded(self) -> int:
        return sum(1 for r in self.results if r.status == "downloaded")

    @property
    def skipped(self) -> int:
        return sum(1 for r in self.results if r.status == "skipped")

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status == "failed")

    @property
    def cancelled(self) -> int:
        return sum(1 for r in self.results if r.status == "cancelled")


def _truncate_utf8(text: str, max_bytes: int = _MAX_COMPONENT_BYTES) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(". ")


def sanitize_name(value: str, fallback: str = "Unknown") -> str:
    text = str(value or "")
    text = _CONTROL_CHARS_RE.sub("", text)
    text = text.replace("/", " - ").replace("\\", " - ")
    text = _FORBIDDEN_CHARS_RE.sub("_", text)
    text = _WHITESPACE_RE.sub(" ", text).strip().strip(". ")
    if not text or text in (".", ".."):
        return fallback
    truncated = _truncate_utf8(text)
    if not truncated or truncated in (".", ".."):
        return fallback
    return truncated


def format_track_stem(
    item: Item,
    context: DownloadContext,
    include_artist: bool = False,
    use_context_index: bool = False,
) -> str:
    title = sanitize_name(item.title, "Untitled")
    artist = sanitize_name(item.artist, "") if item.artist else ""

    if use_context_index and context.index:
        width = max(2, len(str(context.total or 0)))
        prefix = f"{context.index:0{width}d}"
        stem = f"{prefix} - {artist} - {title}" if artist else f"{prefix} - {title}"
    elif not include_artist:
        if (item.disc_number > 1 or item.total_discs > 1) and item.track_number > 0:
            stem = f"{item.disc_number}-{item.track_number:02d} - {title}"
        elif item.track_number > 0:
            stem = f"{item.track_number:02d} - {title}"
        elif context.index and context.kind == "album":
            stem = f"{context.index:02d} - {title}"
        else:
            stem = title
    else:
        stem = f"{artist} - {title}" if artist else title

    return _truncate_utf8(stem) or "Untitled"


def resolve_track_path(item: Item, config: DownloadConfig, context: DownloadContext) -> Path:
    root = config.download_dir
    if config.layout == "library":
        artist_dir = sanitize_name(item.album_artist or item.artist, "Unknown Artist")
        album_dir = sanitize_name(item.album, "Singles")
        filename = f"{format_track_stem(item, context, include_artist=False, use_context_index=False)}.flac"
        target = root / "Library" / artist_dir / album_dir / filename
    else:
        if context.kind == "playlist":
            playlist_dir = sanitize_name(context.name, "Playlist")
            filename = f"{format_track_stem(item, context, include_artist=True, use_context_index=True)}.flac"
            target = root / "Playlists" / playlist_dir / filename
        elif context.kind == "album":
            artist_dir = sanitize_name(context.artist or item.album_artist or item.artist, "Unknown Artist")
            album_dir = sanitize_name(context.name or item.album, "Unknown Album")
            filename = f"{format_track_stem(item, context, include_artist=False, use_context_index=False)}.flac"
            target = root / "Albums" / artist_dir / album_dir / filename
        elif context.kind == "artist":
            artist_dir = sanitize_name(context.name or item.artist, "Unknown Artist")
            album_dir = sanitize_name(item.album) if item.album else "Singles"
            filename = f"{format_track_stem(item, context, include_artist=False, use_context_index=False)}.flac"
            target = root / "Artists" / artist_dir / album_dir / filename
        elif context.kind == "favorites":
            filename = f"{format_track_stem(item, context, include_artist=True, use_context_index=False)}.flac"
            target = root / "Favorites" / filename
        elif context.kind == "queue":
            filename = f"{format_track_stem(item, context, include_artist=True, use_context_index=True)}.flac"
            target = root / "Queue" / filename
        else:
            filename = f"{format_track_stem(item, context, include_artist=True, use_context_index=False)}.flac"
            target = root / "Tracks" / filename

    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Resolved track path escapes download directory: {target}")
    return target


def resolve_m3u_path(config: DownloadConfig, context: DownloadContext) -> Path | None:
    if context.kind not in ("playlist", "favorites", "queue"):
        return None
    name = sanitize_name(context.name or context.kind.title(), context.kind.title())
    if config.layout == "library":
        target = config.download_dir / "Playlists" / f"{name}.m3u8"
    elif context.kind == "playlist":
        target = config.download_dir / "Playlists" / name / f"{name}.m3u8"
    elif context.kind == "favorites":
        target = config.download_dir / "Favorites" / "Favorites.m3u8"
    else:
        target = config.download_dir / "Queue" / "Queue.m3u8"
    if not target.resolve().is_relative_to(config.download_dir.resolve()):
        raise ValueError(f"Resolved playlist path escapes download directory: {target}")
    return target


def _is_flac_file(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) == _FLAC_MAGIC
    except OSError:
        return False


def _open_flac(path: Path) -> FLAC:
    audio = FLAC(path)
    # Mutagen accepts an intact metadata header even when the transfer ended
    # before the very first audio frame. Don't skip or publish such files.
    if (audio.info.length and not audio.info.bitrate) or path.stat().st_size <= 42:
        raise RuntimeError("Downloaded FLAC contains no audio frames.")
    return audio


def inspect_existing_flac(path: Path) -> tuple[bool, str | None]:
    if not path.is_file() or not _is_flac_file(path):
        return False, None
    try:
        audio = _open_flac(path)
        values = audio.get("tidal_track_id")
        track_id = str(values[0]) if values else None
        return True, track_id
    except Exception:
        return False, None


def pick_target_path(item: Item, config: DownloadConfig, context: DownloadContext) -> tuple[Path, bool]:
    base_target = resolve_track_path(item, config, context)
    is_valid, existing_id = inspect_existing_flac(base_target)
    if is_valid and (existing_id is None or existing_id == str(item.id)):
        return base_target, True
    if is_valid and existing_id != str(item.id):
        suffix = f" [{sanitize_name(item.id, 'track')}]"
        max_stem = max(1, _MAX_COMPONENT_BYTES - len(suffix.encode("utf-8")))
        alt_stem = _truncate_utf8(base_target.stem, max_stem) + suffix
        alt_target = base_target.with_name(f"{alt_stem}.flac")
        alt_valid, _ = inspect_existing_flac(alt_target)
        return alt_target, alt_valid
    return base_target, False


def _atomic_write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".playlist-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)
    return path


def _m3u_label(item: Item) -> str:
    label = f"{item.artist} - {item.title}" if item.artist else item.title
    return _CONTROL_CHARS_RE.sub(" ", label)


def _m3u_entry(item: Item, track_path: Path, m3u_path: Path) -> tuple[str, str]:
    rel_path = Path(os.path.relpath(track_path, m3u_path.parent)).as_posix()
    if rel_path.startswith("#"):
        rel_path = "./" + rel_path
    return f"#EXTINF:{int(item.duration or 0)},{_m3u_label(item)}", rel_path


def write_m3u8(m3u_path: Path, entries: list[tuple[Item, Path]], title: str = "") -> Path:
    lines = ["#EXTM3U"]
    if title:
        lines.append("#PLAYLIST:" + _CONTROL_CHARS_RE.sub(" ", title))
    for item, track_path in entries:
        lines.extend(_m3u_entry(item, track_path, m3u_path))
    return _atomic_write_text(m3u_path, "\n".join(lines) + "\n")


def append_to_m3u8(m3u_path: Path, item: Item, track_path: Path, title: str = "") -> Path:
    if not m3u_path.exists():
        return write_m3u8(m3u_path, [(item, track_path)], title=title)
    label, rel_path = _m3u_entry(item, track_path, m3u_path)
    existing = m3u_path.read_text(encoding="utf-8")
    existing_lines = existing.splitlines()
    if rel_path in existing_lines:
        return m3u_path
    if existing and not existing.endswith("\n"):
        existing += "\n"
    updated = f"{existing}{label}\n{rel_path}\n"
    return _atomic_write_text(m3u_path, updated)


@lru_cache(maxsize=64)
def fetch_album_art(cover_url: str) -> bytes | None:
    if not cover_url:
        return None
    if cover_url.endswith("/640x640.jpg") and "resources.tidal.com" in cover_url:
        hi_res_url = cover_url.replace("/640x640.jpg", "/1280x1280.jpg")
        try:
            return fetch_cover_data(hi_res_url)
        except Exception:
            pass
    try:
        return fetch_cover_data(cover_url)
    except Exception:
        return None


def tag_flac(
    flac_path: Path,
    item: Item,
    stream: FlacStream | None = None,
    embed_cover: bool = True,
    duration_us: int | None = None,
) -> tuple[int, int]:
    audio = _open_flac(flac_path)
    # A fragmented MP4 can have a zero sample count in its FLAC STREAMINFO
    # block. Use the remuxer's final timestamp so players can seek and show duration.
    if not audio.info.total_samples and duration_us:
        audio.info.total_samples = round(duration_us * audio.info.sample_rate / 1_000_000)
    if item.title:
        audio["title"] = item.title
    artists = list(item.artists) if item.artists else ([item.artist] if item.artist else [])
    if artists:
        audio["artist"] = artists
    if item.album:
        audio["album"] = item.album
    if item.album_artist or item.artist:
        audio["albumartist"] = item.album_artist or item.artist
    if item.track_number > 0:
        audio["tracknumber"] = str(item.track_number)
    if item.total_tracks > 0:
        audio["tracktotal"] = str(item.total_tracks)
        audio["totaltracks"] = str(item.total_tracks)
    if item.disc_number > 0:
        audio["discnumber"] = str(item.disc_number)
    if item.total_discs > 0:
        audio["disctotal"] = str(item.total_discs)
        audio["totaldiscs"] = str(item.total_discs)
    if item.release_date:
        audio["date"] = item.release_date
    if item.isrc:
        audio["isrc"] = item.isrc
    if item.copyright:
        audio["copyright"] = item.copyright
    audio["tidal_track_id"] = str(item.id)

    if stream is not None:
        if stream.track_replay_gain is not None:
            audio["replaygain_track_gain"] = f"{stream.track_replay_gain:+.2f} dB"
        if stream.track_peak_amplitude is not None:
            audio["replaygain_track_peak"] = f"{stream.track_peak_amplitude:.6f}"
        if stream.album_replay_gain is not None:
            audio["replaygain_album_gain"] = f"{stream.album_replay_gain:+.2f} dB"
        if stream.album_peak_amplitude is not None:
            audio["replaygain_album_peak"] = f"{stream.album_peak_amplitude:.6f}"

    if embed_cover and item.cover_url:
        art = fetch_album_art(item.cover_url)
        if art:
            try:
                with Image.open(BytesIO(art)) as img:
                    width, height = img.size
                    fmt = (img.format or "JPEG").upper()
                picture = Picture()
                picture.type = 3
                picture.desc = "Front Cover"
                picture.mime = "image/png" if fmt == "PNG" else "image/jpeg"
                picture.width = width
                picture.height = height
                picture.depth = 24
                picture.data = art
                audio.clear_pictures()
                audio.add_picture(picture)
            except Exception:
                pass

    audio.save()
    return audio.info.bits_per_sample, audio.info.sample_rate


def tag_mp3(
    mp3_path: Path,
    item: Item,
    embed_cover: bool = True,
) -> tuple[int, int]:
    try:
        tags = ID3(mp3_path)
    except ID3NoHeaderError:
        tags = ID3()

    if item.title:
        tags["TIT2"] = TIT2(encoding=3, text=item.title)
    artists = list(item.artists) if item.artists else ([item.artist] if item.artist else [])
    if artists:
        tags["TPE1"] = TPE1(encoding=3, text=artists)
    if item.album:
        tags["TALB"] = TALB(encoding=3, text=item.album)
    if item.album_artist or item.artist:
        tags["TPE2"] = TPE2(encoding=3, text=item.album_artist or item.artist)
    if item.track_number > 0:
        trck = f"{item.track_number}/{item.total_tracks}" if item.total_tracks > 0 else str(item.track_number)
        tags["TRCK"] = TRCK(encoding=3, text=trck)
    if item.disc_number > 0:
        tpos = f"{item.disc_number}/{item.total_discs}" if item.total_discs > 0 else str(item.disc_number)
        tags["TPOS"] = TPOS(encoding=3, text=tpos)
    if item.release_date:
        tags["TDRC"] = TDRC(encoding=3, text=item.release_date)
    if item.isrc:
        tags["TSRC"] = TSRC(encoding=3, text=item.isrc)
    if item.copyright:
        tags["TCOP"] = TCOP(encoding=3, text=item.copyright)
    tags.add(TXXX(encoding=3, desc="tidal_track_id", text=str(item.id)))

    if embed_cover and item.cover_url:
        art = fetch_album_art(item.cover_url)
        if art:
            try:
                with Image.open(BytesIO(art)) as img:
                    fmt = (img.format or "JPEG").upper()
                mime = "image/png" if fmt == "PNG" else "image/jpeg"
                tags.delall("APIC")
                tags.add(APIC(encoding=3, mime=mime, type=3, desc="Front Cover", data=art))
            except Exception:
                pass

    tags.save(mp3_path, v2_version=3)
    return 0, 44100


def _create_temp_file(directory: Path, prefix: str, suffix: str) -> Path:
    fd, name = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=suffix)
    os.close(fd)
    return Path(name)


class Downloader:
    def __init__(self, service, config: DownloadConfig, session: requests.Session | None = None, api_lock=None):
        self.service = service
        self.config = config
        self.session = session or requests.Session()
        self.api_lock = api_lock or nullcontext()

    @staticmethod
    def has_ffmpeg() -> bool:
        return shutil.which("ffmpeg") is not None

    @staticmethod
    def _remux_to_flac(raw_path: Path, flac_path: Path) -> int | None:
        # Always set the muxer explicitly for the temporary .flac.part file.
        # Stream copy also makes the FLAC muxer reject mislabeled lossy audio.
        proc = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-v", "error", "-xerror",
                "-abort_on", "empty_output", "-progress", "pipe:1",
                "-protocol_whitelist", "file", "-i", str(raw_path),
                "-map", "0:a:0", "-c:a", "copy", "-f", "flac", str(flac_path),
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip().splitlines()
            summary = detail[-1] if detail else f"exit code {proc.returncode}"
            raise RuntimeError(f"ffmpeg failed to remux stream to FLAC: {summary}")
        times = re.findall(r"^out_time_us=(\d+)$", getattr(proc, "stdout", "") or "", re.MULTILINE)
        return int(times[-1]) if times else None

    @staticmethod
    def _transcode_to_mp3(raw_path: Path, mp3_path: Path) -> None:
        proc = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-v", "error", "-xerror",
                "-abort_on", "empty_output",
                "-protocol_whitelist", "file", "-i", str(raw_path),
                "-map", "0:a:0", "-vn", "-c:a", "libmp3lame", "-b:a", "320k",
                "-f", "mp3", str(mp3_path),
            ],
            capture_output=True,
            text=True,
            timeout=240,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip().splitlines()
            summary = detail[-1] if detail else f"exit code {proc.returncode}"
            raise RuntimeError(f"ffmpeg failed to transcode stream to MP3: {summary}")

    def _transfer(
        self,
        url: str,
        handle,
        on_progress=None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise _Cancelled()
        if not url.startswith("https://"):
            raise RuntimeError("TIDAL returned a non-HTTPS download URL.")
        downloaded = 0
        with self.session.get(url, stream=True, timeout=(5, 30)) as response:
            response.raise_for_status()
            if not getattr(response, "url", url).startswith("https://"):
                raise RuntimeError("TIDAL redirected the download to a non-HTTPS URL.")
            # iter_content returns decoded bytes. Content-Length may describe a
            # compressed body, in which case there is no useful byte total.
            encoded = response.headers.get("Content-Encoding", "identity") != "identity"
            total = 0 if encoded else int(response.headers.get("Content-Length", 0) or 0)
            for chunk in response.iter_content(_CHUNK_SIZE):
                if cancel_event is not None and cancel_event.is_set():
                    raise _Cancelled()
                if not chunk:
                    continue
                handle.write(chunk)
                downloaded += len(chunk)
                if on_progress is not None:
                    on_progress(downloaded, total)
            if not downloaded or (total and downloaded != total):
                raise RuntimeError("Incomplete audio transfer. Retry the download.")

    def _append_playlist(self, ctx: DownloadContext, item: Item, path: Path) -> None:
        try:
            m3u_path = resolve_m3u_path(self.config, ctx)
            if m3u_path is not None:
                append_to_m3u8(m3u_path, item, path, title=ctx.name)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"Audio saved at {path}, but playlist update failed: {error}") from error

    def _download_mp3_fallback(
        self,
        item: Item,
        target_path: Path,
        on_progress=None,
        cancel_event: threading.Event | None = None,
    ) -> DownloadResult:
        mp3_target = target_path.with_suffix(".mp3")
        with self.api_lock:
            if cancel_event is not None and cancel_event.is_set():
                raise _Cancelled()
            stream = self.service.aac_stream(item)
        if not stream.urls:
            raise RuntimeError("Missing audio stream URL for MP3 fallback.")
        mp3_target.parent.mkdir(parents=True, exist_ok=True)
        raw_path = _create_temp_file(mp3_target.parent, ".tidal-", ".part")
        temp_mp3 = _create_temp_file(mp3_target.parent, ".tidal-", ".mp3.part")
        try:
            with raw_path.open("wb") as handle:
                self._transfer(stream.urls[0], handle, on_progress, cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                raise _Cancelled()
            self._transcode_to_mp3(raw_path, temp_mp3)
            if cancel_event is not None and cancel_event.is_set():
                raise _Cancelled()
            bit_depth, sample_rate = tag_mp3(temp_mp3, item, embed_cover=self.config.embed_cover)
            if cancel_event is not None and cancel_event.is_set():
                raise _Cancelled()
            os.replace(temp_mp3, mp3_target)
        finally:
            raw_path.unlink(missing_ok=True)
            temp_mp3.unlink(missing_ok=True)
        return DownloadResult(
            item,
            mp3_target,
            "downloaded",
            audio_quality="MP3_320",
            bit_depth=bit_depth,
            sample_rate=sample_rate,
        )

    @staticmethod
    def _is_non_retryable(error: Exception) -> bool:
        if isinstance(error, RateLimitError) and error.retry_after is not None and error.retry_after > 30:
            return True
        msg = str(error).lower()
        return (
            "encrypted" in msg
            or "requires ffmpeg" in msg
            or "non-flac" in msg
            or "non-https" in msg
            or "expected a flac stream" in msg
            or "stream unavailable" in msg
            or "not available" in msg
        )

    @staticmethod
    def _is_mp3_fallback_eligible(error: Exception) -> bool:
        if isinstance(error, (RateLimitError, requests.RequestException)):
            return False
        msg = str(error).lower()
        if any(token in msg for token in ("encrypted", "rate limit", "429", "login", "connect", "ffmpeg", "non-https")):
            return False
        return any(
            token in msg
            for token in (
                "non-flac",
                "expected a flac stream",
                "flac stream unavailable",
                "stream unavailable",
                "unsupported for flac",
            )
        )

    @staticmethod
    def _format_download_error(error: Exception) -> str:
        if isinstance(error, requests.RequestException):
            # requests exceptions often contain the entire signed CDN URL.
            code = f" (HTTP {error.response.status_code})" if error.response is not None else ""
            return f"Audio transfer failed{code}. Retry the download."
        return str(error)

    def _download_to_path_once(
        self,
        item: Item,
        target_path: Path,
        stream: FlacStream | None = None,
        on_progress=None,
        cancel_event: threading.Event | None = None,
    ) -> DownloadResult:
        if stream is None:
            # Only requests using the account session share the UI's lock.
            # CDN transfers, remuxing, and artwork must not block playback.
            with self.api_lock:
                if cancel_event is not None and cancel_event.is_set():
                    raise _Cancelled()
                stream = self.service.flac_stream(
                    item, quality=self.config.quality, allow_mpd=self.has_ffmpeg()
                )
        if stream.kind not in ("bts", "mpd") or not stream.urls:
            raise RuntimeError("Missing or unsupported FLAC stream.")
        if stream.kind == "mpd" and not self.has_ffmpeg():
            raise RuntimeError("This DASH FLAC stream requires ffmpeg. Install ffmpeg and retry.")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path = _create_temp_file(target_path.parent, ".tidal-", ".part")
        temp_flac = raw_path
        duration_us = None
        try:
            with raw_path.open("wb") as handle:
                if stream.kind == "bts":
                    self._transfer(stream.urls[0], handle, on_progress, cancel_event)
                else:
                    for index, url in enumerate(stream.urls, start=1):
                        self._transfer(url, handle, cancel_event=cancel_event)
                        if on_progress is not None:
                            on_progress(index, len(stream.urls))

            if cancel_event is not None and cancel_event.is_set():
                raise _Cancelled()
            if not _is_flac_file(raw_path):
                if not self.has_ffmpeg():
                    raise RuntimeError("This audio container requires ffmpeg. Install ffmpeg and retry.")
                temp_flac = _create_temp_file(target_path.parent, ".tidal-", ".flac.part")
                duration_us = self._remux_to_flac(raw_path, temp_flac)

            if cancel_event is not None and cancel_event.is_set():
                raise _Cancelled()
            if not _is_flac_file(temp_flac):
                raise RuntimeError("Downloaded file is not a valid FLAC stream.")
            bit_depth, sample_rate = tag_flac(
                temp_flac, item, stream=stream, embed_cover=self.config.embed_cover, duration_us=duration_us
            )
            if cancel_event is not None and cancel_event.is_set():
                raise _Cancelled()
            os.replace(temp_flac, target_path)
        finally:
            raw_path.unlink(missing_ok=True)
            if temp_flac != raw_path:
                temp_flac.unlink(missing_ok=True)

        return DownloadResult(
            item,
            target_path,
            "downloaded",
            audio_quality=stream.audio_quality,
            bit_depth=bit_depth,
            sample_rate=sample_rate,
        )

    def download_to_path(
        self,
        item: Item,
        target_path: Path,
        stream: FlacStream | None = None,
        on_progress=None,
        cancel_event: threading.Event | None = None,
        *,
        max_attempts: int = 2,
        allow_mp3_fallback: bool = False,
        retry_delay: float = 1.0,
    ) -> DownloadResult:
        """Download, verify, and tag a single track directly to target_path."""
        if cancel_event is not None and cancel_event.is_set():
            return DownloadResult(item, None, "cancelled")

        attempts = max(1, int(max_attempts))
        last_error: Exception | None = None

        for attempt in range(1, attempts + 1):
            try:
                return self._download_to_path_once(
                    item, target_path, stream=stream, on_progress=on_progress, cancel_event=cancel_event
                )
            except _Cancelled:
                return DownloadResult(item, None, "cancelled")
            except Exception as error:
                last_error = error
                if self._is_non_retryable(error) or attempt >= attempts:
                    break
                if isinstance(error, RateLimitError):
                    wait = min(30.0, float(error.retry_after)) if error.retry_after else max(retry_delay, 2.0)
                else:
                    wait = retry_delay
                if cancel_event is not None:
                    if cancel_event.wait(wait):
                        return DownloadResult(item, None, "cancelled")
                elif wait > 0:
                    import time
                    time.sleep(wait)

        # Optional 320 kbps MP3 fallback only when FLAC is genuinely unavailable (e.g., AAC-only tracks).
        flac_error = last_error
        fallback_error: Exception | None = None
        if (
            allow_mp3_fallback
            and stream is None
            and self.has_ffmpeg()
            and hasattr(self.service, "aac_stream")
            and flac_error is not None
            and self._is_mp3_fallback_eligible(flac_error)
        ):
            for attempt in range(1, attempts + 1):
                try:
                    return self._download_mp3_fallback(
                        item, target_path, on_progress=on_progress, cancel_event=cancel_event
                    )
                except _Cancelled:
                    return DownloadResult(item, None, "cancelled")
                except Exception as error:
                    fallback_error = error
                    if self._is_non_retryable(error) or attempt >= attempts:
                        break
                    if isinstance(error, RateLimitError):
                        wait = min(30.0, float(error.retry_after)) if error.retry_after else max(retry_delay, 2.0)
                    else:
                        wait = retry_delay
                    if cancel_event is not None:
                        if cancel_event.wait(wait):
                            return DownloadResult(item, None, "cancelled")
                    elif wait > 0:
                        import time
                        time.sleep(wait)

        retry_after = (
            flac_error.retry_after
            if isinstance(flac_error, RateLimitError)
            else (fallback_error.retry_after if isinstance(fallback_error, RateLimitError) else None)
        )
        if flac_error is not None and fallback_error is not None:
            return DownloadResult(
                item,
                None,
                "failed",
                error=(
                    f"{self._format_download_error(flac_error)} "
                    f"(MP3 fallback failed: {self._format_download_error(fallback_error)})"
                ),
                retry_after=retry_after,
            )
        if flac_error is not None:
            return DownloadResult(
                item,
                None,
                "failed",
                error=self._format_download_error(flac_error),
                retry_after=retry_after,
            )
        return DownloadResult(item, None, "failed", error="Download failed.")

    def download_track(
        self,
        item: Item,
        context: DownloadContext | None = None,
        stream: FlacStream | None = None,
        on_progress=None,
        cancel_event: threading.Event | None = None,
        update_playlist: bool = False,
    ) -> DownloadResult:
        ctx = context or DownloadContext()
        if cancel_event is not None and cancel_event.is_set():
            return DownloadResult(item, None, "cancelled")

        try:
            target_path, already_exists = pick_target_path(item, self.config, ctx)
            if already_exists and not self.config.overwrite:
                if update_playlist:
                    self._append_playlist(ctx, item, target_path)
                return DownloadResult(item, target_path, "skipped")

            result = self.download_to_path(
                item,
                target_path,
                stream=stream,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
            if result.status == "downloaded" and update_playlist:
                self._append_playlist(ctx, item, target_path)
            return result
        except _Cancelled:
            return DownloadResult(item, None, "cancelled")
        except Exception as error:
            return DownloadResult(item, None, "failed", error=str(error))

    def download_collection(
        self,
        tracks: list[Item],
        context: DownloadContext,
        on_item_start=None,
        on_progress=None,
        on_item_done=None,
        cancel_event: threading.Event | None = None,
    ) -> BatchResult:
        results: list[DownloadResult] = []
        total = len(tracks)
        for index, track in enumerate(tracks, start=1):
            if cancel_event is not None and cancel_event.is_set():
                break
            track_ctx = DownloadContext(
                kind=context.kind,
                name=context.name,
                artist=context.artist,
                index=index,
                total=total,
            )
            if on_item_start is not None:
                on_item_start(index, total, track)
            progress_cb = (
                (lambda done, size, i=index, t=total, tr=track: on_progress(i, t, tr, done, size))
                if on_progress is not None
                else None
            )
            result = self.download_track(
                track,
                context=track_ctx,
                on_progress=progress_cb,
                cancel_event=cancel_event,
                update_playlist=False,
            )
            results.append(result)
            if on_item_done is not None:
                on_item_done(index, total, result)

        batch = BatchResult(context=context, results=results)
        entries = [(r.item, r.path) for r in results if r.status in ("downloaded", "skipped") and r.path is not None]
        # A cancelled or failed refresh must never replace a complete playlist
        # with the first few entries of a batch.
        if entries and len(entries) == total and not (cancel_event and cancel_event.is_set()):
            try:
                m3u_path = resolve_m3u_path(self.config, context)
                if m3u_path is not None:
                    batch.playlist_path = write_m3u8(m3u_path, entries, title=context.name)
            except (OSError, ValueError) as error:
                batch.playlist_error = f"Playlist update failed: {error}"

        return batch
